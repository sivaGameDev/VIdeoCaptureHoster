# SPDX-License-Identifier: GPL-3.0-only
"""Render Screen video view with AMD FidelityFX Super Resolution 1 (FSR 1).

The captured frame is uploaded to the GPU and drawn in three passes:
  1. YUV -> RGB at the capture resolution,
  2. EASU (Edge Adaptive Spatial Upsampling) to the size the video fills on screen,
  3. RCAS (Robust Contrast Adaptive Sharpening).
When the window is not bigger than the capture there is nothing to upscale, so step 2 is a plain
resize and only RCAS sharpening is applied.

EASU and RCAS below are GLSL ports of AMD FidelityFX FSR 1 (ffx_fsr1.h):
Copyright (c) 2021 Advanced Micro Devices, Inc. All rights reserved.
Permission is hereby granted, free of charge, to any person obtaining a copy of this software and
associated documentation files (the "Software"), to deal in the Software without restriction,
including without limitation the rights to use, copy, modify, merge, publish, distribute,
sublicense, and/or sell copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions: The above copyright notice and this
permission notice shall be included in all copies or substantial portions of the Software.
THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED.
"""
import time

from PySide6.QtCore import QSize, Qt, QTimer, Signal
from PySide6.QtGui import QSurfaceFormat, QVector2D, QVector3D
from PySide6.QtMultimedia import QVideoFrame, QVideoFrameFormat, QVideoSink
from PySide6.QtOpenGL import (QOpenGLFramebufferObject, QOpenGLFramebufferObjectFormat, QOpenGLPixelTransferOptions,
                              QOpenGLShader, QOpenGLShaderProgram, QOpenGLTexture, QOpenGLVertexArrayObject)
from PySide6.QtOpenGLWidgets import QOpenGLWidget
from PySide6.QtGui import QImage

GL_TEXTURE_2D = 0x0DE1
GL_TEXTURE0 = 0x84C0
GL_FRAMEBUFFER = 0x8D40
GL_COLOR_BUFFER_BIT = 0x4000
GL_TRIANGLES = 0x0004
GL_TEXTURE_MIN_FILTER = 0x2801
GL_TEXTURE_MAG_FILTER = 0x2800
GL_LINEAR = 0x2601
GL_RGBA8 = 0x8058
GL_BLEND = 0x0BE2
GL_RGBA16F = 0x881A
GL_ONE = 1
GL_ZERO = 0
GL_ONE_MINUS_SRC_ALPHA = 0x0303

VERT = """#version 330 core
void main() {
    vec2 p = vec2((gl_VertexID << 1) & 2, gl_VertexID & 2);
    gl_Position = vec4(p * 2.0 - 1.0, 0.0, 1.0);
}
"""

# Pass 1: YUV/RGB planes -> RGB. Rows are flipped so later passes work bottom-up like GL.
CONVERT = """#version 330 core
uniform sampler2D tY; uniform sampler2D tU; uniform sampler2D tV;
uniform int uMode;          // 0 NV12, 1 I420, 2 RGBA, 3 YUYV, 4 UYVY
uniform vec2 uSize;
uniform vec3 uOff; uniform vec3 uScl;
uniform vec3 uR; uniform vec3 uG; uniform vec3 uB;
out vec4 o;
void main() {
    ivec2 ip = ivec2(gl_FragCoord.xy);
    ip.y = int(uSize.y) - 1 - ip.y;
    if (uMode == 2) { o = vec4(texelFetch(tY, ip, 0).rgb, 1.0); return; }
    float y;
    vec2 uv;
    if (uMode >= 3) {       // two pixels packed in one texel: Y0 U Y1 V, or U Y0 V Y1
        vec4 t = texelFetch(tY, ivec2(ip.x / 2, ip.y), 0);
        if (uMode == 4) t = t.grab;
        y = (ip.x & 1) == 0 ? t.r : t.b;
        uv = t.ga;
    } else y = texelFetch(tY, ip, 0).r;
    if (uMode >= 3) {}
    else if (uMode == 0) uv = texelFetch(tU, ip / 2, 0).rg;
    else uv = vec2(texelFetch(tU, ip / 2, 0).r, texelFetch(tV, ip / 2, 0).r);
    vec3 yuv = (vec3(y, uv) - uOff) * uScl;
    o = vec4(clamp(vec3(dot(uR, yuv), dot(uG, yuv), dot(uB, yuv)), 0.0, 1.0), 1.0);
}
"""

# Plain bilinear resize (FSR off, or a window that is not bigger than the capture).
BLIT = """#version 330 core
uniform sampler2D src; uniform vec2 uOrigin; uniform vec2 uOut;
out vec4 o;
void main() { o = vec4(texture(src, (gl_FragCoord.xy - uOrigin) / uOut).rgb, 1.0); }
"""

EASU = """#version 330 core
uniform sampler2D src;
uniform vec2 uIn; uniform vec2 uOut;
out vec4 o;
vec3 F(ivec2 p) { return texelFetch(src, clamp(p, ivec2(0), ivec2(uIn) - 1), 0).rgb; }
float L(vec3 c) { return c.b * 0.5 + (c.r * 0.5 + c.g); }
void SetF(inout vec2 dir, inout float len, float w, float lA, float lB, float lC, float lD, float lE) {
    float dc = lD - lC; float cb = lC - lB;
    float lenX = max(abs(dc), abs(cb));
    lenX = lenX > 0.0 ? 1.0 / lenX : 0.0;
    float dirX = lD - lB;
    dir.x += dirX * w;
    lenX = clamp(abs(dirX) * lenX, 0.0, 1.0);
    lenX *= lenX;
    len += lenX * w;
    float ec = lE - lC; float ca = lC - lA;
    float lenY = max(abs(ec), abs(ca));
    lenY = lenY > 0.0 ? 1.0 / lenY : 0.0;
    float dirY = lE - lA;
    dir.y += dirY * w;
    lenY = clamp(abs(dirY) * lenY, 0.0, 1.0);
    lenY *= lenY;
    len += lenY * w;
}
void Tap(inout vec3 aC, inout float aW, vec2 off, vec2 dir, vec2 len, float lob, float clp, vec3 c) {
    vec2 v = vec2(off.x * dir.x + off.y * dir.y, off.x * (-dir.y) + off.y * dir.x) * len;
    float d2 = min(dot(v, v), clp);
    float wB = 2.0 / 5.0 * d2 - 1.0;
    float wA = lob * d2 - 1.0;
    wB *= wB; wA *= wA;
    wB = 25.0 / 16.0 * wB - (25.0 / 16.0 - 1.0);
    float w = wB * wA;
    aC += c * w; aW += w;
}
void main() {
    vec2 ip = floor(gl_FragCoord.xy);
    vec2 pp = (ip + 0.5) * (uIn / uOut) - 0.5;
    vec2 fp = floor(pp);
    pp -= fp;
    ivec2 f0 = ivec2(fp);
    //    b c
    //  e f g h
    //  i j k l
    //    n o
    vec3 b = F(f0 + ivec2(0, -1)), c = F(f0 + ivec2(1, -1));
    vec3 e = F(f0 + ivec2(-1, 0)), f = F(f0), g = F(f0 + ivec2(1, 0)), h = F(f0 + ivec2(2, 0));
    vec3 i = F(f0 + ivec2(-1, 1)), j = F(f0 + ivec2(0, 1)), k = F(f0 + ivec2(1, 1)), l = F(f0 + ivec2(2, 1));
    vec3 n = F(f0 + ivec2(0, 2)), oo = F(f0 + ivec2(1, 2));
    float bL = L(b), cL = L(c), eL = L(e), fL = L(f), gL = L(g), hL = L(h);
    float iL = L(i), jL = L(j), kL = L(k), lL = L(l), nL = L(n), oL = L(oo);
    vec2 dir = vec2(0.0); float len = 0.0;
    SetF(dir, len, (1.0 - pp.x) * (1.0 - pp.y), bL, eL, fL, gL, jL);
    SetF(dir, len, pp.x * (1.0 - pp.y), cL, fL, gL, hL, kL);
    SetF(dir, len, (1.0 - pp.x) * pp.y, fL, iL, jL, kL, nL);
    SetF(dir, len, pp.x * pp.y, gL, jL, kL, lL, oL);
    vec2 dir2 = dir * dir;
    float dirR = dir2.x + dir2.y;
    bool zro = dirR < 1.0 / 32768.0;
    dirR = inversesqrt(max(dirR, 1e-20));
    dirR = zro ? 1.0 : dirR;
    dir.x = zro ? 1.0 : dir.x;
    dir *= dirR;
    len = len * 0.5;
    len *= len;
    float stretch = (dir.x * dir.x + dir.y * dir.y) / max(abs(dir.x), abs(dir.y));
    vec2 len2 = vec2(1.0 + (stretch - 1.0) * len, 1.0 - 0.5 * len);
    float lob = 0.5 + ((1.0 / 4.0 - 0.04) - 0.5) * len;
    float clp = 1.0 / lob;
    vec3 mn4 = min(min(f, g), min(j, k));
    vec3 mx4 = max(max(f, g), max(j, k));
    vec3 aC = vec3(0.0); float aW = 0.0;
    Tap(aC, aW, vec2(0.0, -1.0) - pp, dir, len2, lob, clp, b);
    Tap(aC, aW, vec2(1.0, -1.0) - pp, dir, len2, lob, clp, c);
    Tap(aC, aW, vec2(-1.0, 1.0) - pp, dir, len2, lob, clp, i);
    Tap(aC, aW, vec2(0.0, 1.0) - pp, dir, len2, lob, clp, j);
    Tap(aC, aW, vec2(0.0, 0.0) - pp, dir, len2, lob, clp, f);
    Tap(aC, aW, vec2(-1.0, 0.0) - pp, dir, len2, lob, clp, e);
    Tap(aC, aW, vec2(1.0, 1.0) - pp, dir, len2, lob, clp, k);
    Tap(aC, aW, vec2(2.0, 1.0) - pp, dir, len2, lob, clp, l);
    Tap(aC, aW, vec2(2.0, 0.0) - pp, dir, len2, lob, clp, h);
    Tap(aC, aW, vec2(1.0, 0.0) - pp, dir, len2, lob, clp, g);
    Tap(aC, aW, vec2(1.0, 2.0) - pp, dir, len2, lob, clp, oo);
    Tap(aC, aW, vec2(0.0, 2.0) - pp, dir, len2, lob, clp, n);
    o = vec4(min(mx4, max(mn4, aC / aW)), 1.0);
}
"""

RCAS = """#version 330 core
uniform sampler2D src;
uniform vec2 uOrigin; uniform vec2 uSize;
uniform float uSharp;       // exp2(-stops): 1.0 = strongest
out vec4 o;
vec3 F(ivec2 p) { return texelFetch(src, clamp(p, ivec2(0), ivec2(uSize) - 1), 0).rgb; }
float L(vec3 c) { return c.b * 0.5 + (c.r * 0.5 + c.g); }
void main() {
    ivec2 ip = ivec2(floor(gl_FragCoord.xy - uOrigin));
    vec3 b = F(ip + ivec2(0, 1)), d = F(ip + ivec2(-1, 0)), e = F(ip);
    vec3 f = F(ip + ivec2(1, 0)), h = F(ip + ivec2(0, -1));
    float bL = L(b), dL = L(d), eL = L(e), fL = L(f), hL = L(h);
    // noise detection: soften the effect on grainy areas
    float nz = 0.25 * bL + 0.25 * dL + 0.25 * fL + 0.25 * hL - eL;
    float rng = max(max(max(bL, dL), max(eL, fL)), hL) - min(min(min(bL, dL), min(eL, fL)), hL);
    nz = clamp(abs(nz) / max(rng, 1e-5), 0.0, 1.0);
    nz = -0.5 * nz + 1.0;
    vec3 mn4 = min(min(b, d), min(f, h));
    vec3 mx4 = max(max(b, d), max(f, h));
    vec3 hitMin = min(mn4, e) / max(4.0 * mx4, vec3(1e-5));
    vec3 hitMax = (1.0 - max(mx4, e)) / min(4.0 * mn4 - 4.0, vec3(-1e-5));
    vec3 lobeRGB = max(-hitMin, hitMax);
    float lobe = max(-(0.25 - 1.0 / 16.0), min(max(lobeRGB.r, max(lobeRGB.g, lobeRGB.b)), 0.0)) * uSharp;
    lobe *= nz;
    float rcpL = 1.0 / (4.0 * lobe + 1.0);
    o = vec4(clamp((lobe * (b + d + h + f) + e) * rcpL, 0.0, 1.0), 1.0);
}
"""

# The stats panel picture (premultiplied RGBA, top row first) blended on top of the video.
OVERLAY = """#version 330 core
uniform sampler2D src; uniform vec2 uOrigin; uniform vec2 uSize;
out vec4 o;
void main() {
    ivec2 ip = ivec2(floor(gl_FragCoord.xy - uOrigin));
    ip.y = int(uSize.y) - 1 - ip.y;
    o = texelFetch(src, clamp(ip, ivec2(0), ivec2(uSize) - 1), 0);
}
"""

# ---------------- frame generation (motion-compensated interpolation) ----------------
# Luma pyramid: full-res RGB -> 1/4 size, then 1/4 -> 1/8 size.
LUMA4 = """#version 330 core
uniform sampler2D src; uniform vec2 uSrc;
out vec4 o;
void main() {
    ivec2 b = ivec2(gl_FragCoord.xy) * 4;
    ivec2 mx = ivec2(uSrc) - 1;
    float s = 0.0;
    for (int y = 0; y < 4; y++)
        for (int x = 0; x < 4; x++)
            s += dot(texelFetch(src, min(b + ivec2(x, y), mx), 0).rgb, vec3(0.299, 0.587, 0.114));
    o = vec4(s / 16.0, 0.0, 0.0, 1.0);
}
"""
HALF = """#version 330 core
uniform sampler2D src; uniform vec2 uSrc;
out vec4 o;
void main() {
    ivec2 b = ivec2(gl_FragCoord.xy) * 2;
    ivec2 mx = ivec2(uSrc) - 1;
    float s = texelFetch(src, min(b, mx), 0).r + texelFetch(src, min(b + ivec2(1, 0), mx), 0).r
            + texelFetch(src, min(b + ivec2(0, 1), mx), 0).r + texelFetch(src, min(b + ivec2(1, 1), mx), 0).r;
    o = vec4(s * 0.25, 0.0, 0.0, 1.0);
}
"""
# Block matching. For each pixel: try a few candidate vectors (zero, the coarser level's vector here and
# at its 4 neighbours, last refresh's vector), then search around the best one. v = motion previous ->
# current, cost = patch SAD between cur(p + k) and prev(p + k - v). xy = vector, z = cost.
MOTION = """#version 330 core
uniform sampler2D tCur; uniform sampler2D tPrev; uniform sampler2D tGuess; uniform sampler2D tTemporal;
uniform vec2 uSize; uniform vec2 uGuessSize; uniform vec2 uTempSize;
uniform int uRange; uniform int uPatch; uniform int uUseGuess; uniform int uUseTemporal; uniform int uSub;
uniform float uTempScale; uniform float uLambda; uniform int uZeroRule;
uniform int uTapStep;     // spacing of the patch taps (2 = a 5x5 area read with 9 taps)
uniform int uSearchStep;  // 2 = test every other position, then the 8 around the best one
out vec4 o;
float L(sampler2D t, ivec2 q) { return texelFetch(t, clamp(q, ivec2(0), ivec2(uSize) - 1), 0).r; }
float sad(ivec2 p, ivec2 v) {
    float s = 0.0;
    for (int y = -uPatch; y <= uPatch; y++)
        for (int x = -uPatch; x <= uPatch; x++) {
            ivec2 k = ivec2(x, y) * uTapStep;
            s += abs(L(tCur, p + k) - L(tPrev, p + k - v));
        }
    return s;
}
void main() {
    ivec2 p = ivec2(gl_FragCoord.xy);
    ivec2 cand[11];
    int n = 0;
    cand[n++] = ivec2(0);
    if (uUseGuess == 1) {
        ivec2 gp = ivec2((vec2(p) + 0.5) * uGuessSize / uSize);
        ivec2 offs[9] = ivec2[9](ivec2(0), ivec2(1, 0), ivec2(-1, 0), ivec2(0, 1), ivec2(0, -1),
                                 ivec2(2, 0), ivec2(-2, 0), ivec2(0, 2), ivec2(0, -2));
        for (int i = 0; i < 9; i++) {
            vec2 g = texelFetch(tGuess, clamp(gp + offs[i], ivec2(0), ivec2(uGuessSize) - 1), 0).xy * 2.0;
            cand[n++] = ivec2(round(g));
        }
    }
    if (uUseTemporal == 1) {
        ivec2 tp = ivec2((vec2(p) + 0.5) * uTempSize / uSize);
        vec2 g = texelFetch(tTemporal, clamp(tp, ivec2(0), ivec2(uTempSize) - 1), 0).xy * uTempScale;
        cand[n++] = ivec2(round(g));
    }
    // prior = what the surroundings say (coarser level, else last refresh, else no motion).
    // Costs are penalised by the distance from it, so flat areas with no detail follow their
    // surroundings instead of snapping to "no motion" (that left pixels behind at moving edges).
    vec2 prior = vec2(0.0);
    if (uUseGuess == 1) prior = vec2(cand[1]);
    else if (uUseTemporal == 1) prior = vec2(cand[n - 1]);
    float best = 1e9; ivec2 centre = ivec2(0);
    for (int i = 0; i < n; i++) {
        float c = sad(p, cand[i]) + uLambda * length(vec2(cand[i]) - prior);
        if (c < best) { best = c; centre = cand[i]; }
    }
    ivec2 bv = centre; float bc = best;
    for (int dy = -uRange; dy <= uRange; dy += uSearchStep)
        for (int dx = -uRange; dx <= uRange; dx += uSearchStep) {
            if (dx == 0 && dy == 0) continue;
            ivec2 v = centre + ivec2(dx, dy);
            float c = sad(p, v) + uLambda * length(vec2(v) - prior);
            if (c < bc) { bc = c; bv = v; }
        }
    if (uSearchStep > 1) {                       // fill in the positions the coarse grid skipped
        ivec2 c0v = bv;
        for (int dy = -1; dy <= 1; dy++)
            for (int dx = -1; dx <= 1; dx++) {
                if (dx == 0 && dy == 0) continue;
                ivec2 v = c0v + ivec2(dx, dy);
                float c = sad(p, v) + uLambda * length(vec2(v) - prior);
                if (c < bc) { bc = c; bv = v; }
            }
    }
    if (uZeroRule == 1 && sad(p, ivec2(0)) <= bc * 1.02 + 1e-4) bv = ivec2(0);    // still things stay still
    float c0 = sad(p, bv);
    vec2 sub = vec2(0.0);
    if (uSub == 1) {
        float cx0 = sad(p, bv - ivec2(1, 0)), cx1 = sad(p, bv + ivec2(1, 0));
        float cy0 = sad(p, bv - ivec2(0, 1)), cy1 = sad(p, bv + ivec2(0, 1));
        float dx2 = cx0 - 2.0 * c0 + cx1, dy2 = cy0 - 2.0 * c0 + cy1;
        if (dx2 > 1e-4) sub.x = clamp((cx0 - cx1) / (2.0 * dx2), -0.5, 0.5);
        if (dy2 > 1e-4) sub.y = clamp((cy0 - cy1) / (2.0 * dy2), -0.5, 0.5);
    }
    o = vec4(vec2(bv) + sub, c0, 1.0);
}
"""
# Vector median of the 3x3 neighbourhood: removes stray vectors without blurring motion edges.
VMEDIAN = """#version 330 core
uniform sampler2D src; uniform vec2 uSize;
out vec4 o;
void main() {
    ivec2 p = ivec2(gl_FragCoord.xy);
    vec2 v[9]; int n = 0;
    for (int y = -1; y <= 1; y++)
        for (int x = -1; x <= 1; x++)
            v[n++] = texelFetch(src, clamp(p + ivec2(x, y), ivec2(0), ivec2(uSize) - 1), 0).xy;
    float best = 1e9; vec2 bv = v[4];
    for (int i = 0; i < 9; i++) {
        float d = 0.0;
        for (int j = 0; j < 9; j++) d += abs(v[i].x - v[j].x) + abs(v[i].y - v[j].y);
        if (d < best) { best = d; bv = v[i]; }
    }
    o = vec4(bv, 0.0, 1.0);
}
"""
# The in-between picture at time t (0 = previous frame, 1 = current frame). Each pixel tries its own
# vector, its neighbours' vectors (8 px away) and no motion, and keeps the one where the two warped
# pictures agree best: this stops pixels being pulled along by the wrong object at motion edges.
INTERP = """#version 330 core
uniform sampler2D tPrev; uniform sampler2D tCur; uniform sampler2D tVec;
uniform vec2 uIn; uniform vec2 uVecSize; uniform float uT; uniform float uVecScale;
uniform int uCand; uniform float uBias;
out vec4 o;
float lum(vec3 c) { return dot(c, vec3(0.299, 0.587, 0.114)); }
float err(vec2 pa, vec2 pb, out vec3 a, out vec3 b) {
    a = texture(tPrev, pa / uIn).rgb; b = texture(tCur, pb / uIn).rgb;
    return length(a - b)
         + abs(lum(texture(tPrev, (pa + vec2(3.0, 2.0)) / uIn).rgb) - lum(texture(tCur, (pb + vec2(3.0, 2.0)) / uIn).rgb))
         + abs(lum(texture(tPrev, (pa - vec2(2.0, 3.0)) / uIn).rgb) - lum(texture(tCur, (pb - vec2(2.0, 3.0)) / uIn).rgb));
}
void main() {
    vec2 p = gl_FragCoord.xy;
    vec2 v = texture(tVec, p / uIn).xy * uVecScale;          // own vector, smoothly interpolated
    ivec2 c = ivec2(p / uVecScale);
    ivec2 offs[4] = ivec2[4](ivec2(2, 0), ivec2(-2, 0), ivec2(0, 2), ivec2(0, -2));
    vec2 w[4];
    float spread = 0.0;
    for (int i = 0; i < 4; i++) {
        w[i] = texelFetch(tVec, clamp(c + offs[i], ivec2(0), ivec2(uVecSize) - 1), 0).xy * uVecScale;
        spread = max(spread, length(w[i] - v));
    }
    vec3 bestA, bestB;
    float bestE;
    if (uCand == 0 || spread < 0.75) {
        // same motion all around (most of the picture): one cheap lookup per frame
        bestA = texture(tPrev, (p - uT * v) / uIn).rgb;
        bestB = texture(tCur, (p + (1.0 - uT) * v) / uIn).rgb;
        bestE = 1.6 * length(bestA - bestB);
    } else {
        // a motion edge: try the neighbours' vectors too, keep the best match
        bestE = err(p - uT * v, p + (1.0 - uT) * v, bestA, bestB);
        for (int i = 0; i < 4; i++) {
            vec3 a, b;
            float e = err(p - uT * w[i], p + (1.0 - uT) * w[i], a, b) + uBias;
            if (e < bestE) { bestE = e; bestA = a; bestB = b; }
        }
    }
    vec3 m = mix(bestA, bestB, uT);
    vec3 side = uT < 0.5 ? bestA : bestB;
    o = vec4(mix(m, side, smoothstep(0.18, 0.5, bestE)), 1.0);
}
"""

# (Kr, Kb) per colour space
_COEFFS = {"709": (0.2126, 0.0722), "601": (0.299, 0.114), "2020": (0.2627, 0.0593)}


def _yuv_matrix(space):
    kr, kb = _COEFFS[space]
    kg = 1.0 - kr - kb
    return ((1.0, 0.0, 2 - 2 * kr),
            (1.0, -(2 - 2 * kb) * kb / kg, -(2 - 2 * kr) * kr / kg),
            (1.0, 2 - 2 * kb, 0.0))


def _set(prog, name, value):
    """Set a uniform by name (ints for samplers/modes, floats otherwise)."""
    loc = prog.uniformLocation(name)
    if loc < 0:
        return
    if isinstance(value, float):
        prog.setUniformValue1f(loc, value)
    elif isinstance(value, int):
        prog.setUniformValue1i(loc, value)
    else:
        prog.setUniformValue(loc, value)


class FsrVideoView(QOpenGLWidget):
    """Drop-in for the Render Screen's QVideoWidget: owns a QVideoSink and draws with FSR 1."""

    doubleClicked = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        fmt = QSurfaceFormat()
        fmt.setVersion(3, 3)
        fmt.setProfile(QSurfaceFormat.CoreProfile)
        self.setFormat(fmt)
        self.setStyleSheet("background: black;")
        self._sink = QVideoSink(self)
        self._sink.videoFrameChanged.connect(self._on_frame)
        self._frame = None
        self._new = False
        self.fsr = True
        self.sharpness = 80          # percent; 100 = strongest (0 stops), 0 = 2 stops
        self.ok = None               # None until the GL context is up; then True/False
        self.error = ""
        self.in_size = QSize()
        self.out_size = QSize()
        self.upscaling = False
        self.submit_ms = 0.0            # CPU time to submit the passes (not GPU time)
        self._tex = [None, None, None]
        self._tex_key = None
        self._fbo_in = self._fbo_out = None
        self._progs = {}
        self._vao = None
        # stats panel drawn inside the picture (no separate overlay window)
        self._panel = None
        self._panel_pos = None       # top-left in widget pixels, or None when hidden
        self._panel_dirty = True
        self._panel_tex = None
        self._panel_px = QSize()
        # frame generation
        self.framegen = False
        self._rgb = [None, None]       # [previous, current] frame in RGB at capture size
        self._pyr = [None, None]       # [previous, current] (1/4 luma, 1/8 luma)
        self._have_prev = False
        self._fresh = 0
        self._vec16 = self._vec8 = self._vec4 = None
        self._vecm = [None, None]       # final vectors: [last captured frame's, the one before]
        self._have_temporal = False
        self._pred = None              # smoothed arrival clock for even pacing
        # tuned on a synthetic fast-motion test (pans of 24-140 px per frame, objects moving against
        # the background): average 4.4 % badly placed pixels, was 13.3 % in the first version
        self.fg_cand = 1               # also try neighbours' vectors at motion edges
        self.fg_bias = 0.05            # how much better a neighbour's vector must match
        self.fg_r4 = 1                 # +-1 refinement on the 1/4 level
        self.fg_p16, self.fg_tap16, self.fg_step16 = 1, 2, 1   # 1/16 level: 9 taps over 5x5, full search
        self.fg_r8 = 3                 # +-3 refinement on the 1/8 level
        self.fg_lam = 0.006            # smoothness: stay near what the surroundings say
        self.fg_zero = 0
        self._fbo_mix = None
        self._arrive = 0.0             # when the current frame arrived (perf_counter)
        self._interval = 1 / 60        # smoothed time between captured frames
        self._paints = []              # recent paint times -> shown frame rate
        self.display_fps = 0.0
        self.capture_fps = 0.0
        self._arrivals = []
        # pace the in-between pictures to the monitor's refresh rate ourselves: the driver does not
        # always hold drawing to vsync, and drawing 400+ pictures a second on a 144 Hz screen wastes GPU
        self._tick = QTimer(self)
        self._tick.setSingleShot(True)
        self._tick.setTimerType(Qt.PreciseTimer)
        self._tick.timeout.connect(self.update)
        self._due = 0.0
        self.frameSwapped.connect(self._next_frame)

    # ---- public API used by the Render Screen / main window
    def videoSink(self):
        return self._sink

    def set_fsr(self, on):
        self.fsr = bool(on)
        self.update()

    def set_sharpness(self, pct):
        self.sharpness = max(0, min(100, int(pct)))
        self.update()

    def status_text(self):
        if self.ok is False:
            return "FSR UNAVAILABLE"
        if not self.fsr:
            return "OFF"
        if self.in_size.isEmpty():
            return "FSR 1"
        a = f"{self.in_size.width()}x{self.in_size.height()}"
        if self.upscaling:
            return f"{a}>{self.out_size.width()}x{self.out_size.height()}"
        return "RCAS ONLY"

    def set_framegen(self, on):
        self.framegen = bool(on)
        self._have_prev = False
        self._have_temporal = False
        self._fresh = 0                # frames converted since frame generation was (re)started
        self.update()

    def framegen_status(self):
        if self.ok is False:
            return "UNAVAILABLE"
        if not self.framegen:
            return "OFF"
        hz = self.screen().refreshRate() if self.screen() else 0
        if hz and self.capture_fps and hz <= self.capture_fps * 1.05:
            return f"NO GAIN ON {hz:.0f}HZ SCREEN"
        return f"{self.capture_fps:.0f} > {self.display_fps:.0f} FPS"

    def _fg_active(self):
        """Frame generation only runs when the screen is faster than the capture (else it is wasted GPU)."""
        if not self.framegen:
            return False
        hz = self.screen().refreshRate() if self.screen() else 0
        return not (hz and self.capture_fps and hz <= self.capture_fps * 1.05)

    def _next_frame(self):
        if not self._fg_active() or self._tick.isActive():
            return
        hz = (self.screen().refreshRate() if self.screen() else 0) or 60.0
        period = 1.0 / hz
        now = time.perf_counter()
        self._due += period
        if self._due < now - period or self._due > now + 2 * period:   # fell behind or first run: re-sync
            self._due = now + period
        self._tick.start(max(0, int((self._due - now) * 1000)))

    def set_overlay(self, panel):
        """panel: a StatsPanel used only as a painter; its picture is drawn into the video."""
        self._panel = panel
        panel.changed.connect(self._overlay_changed)
        self._overlay_changed()

    def set_overlay_pos(self, pos):
        if pos != self._panel_pos:
            self._panel_pos = pos
            self.update()

    def _overlay_changed(self):
        self._panel_dirty = True
        self.update()

    def mouseDoubleClickEvent(self, e):
        self.doubleClicked.emit()

    # ---- frames
    def _on_frame(self, frame):
        if frame.isValid():
            now = time.perf_counter()
            self._arrivals = [t for t in self._arrivals if now - t < 1.0] + [now]
            self.capture_fps = max(0, len(self._arrivals) - 1) / max(1e-3, now - self._arrivals[0])
            if self._arrive:
                gap = min(1 / 15, max(1 / 240, now - self._arrive))
                self._interval += (gap - self._interval) * 0.1
            self._arrive = now
            # smoothed clock: USB frames arrive a little unevenly; pace the in-between pictures evenly
            expect = (self._pred + self._interval) if self._pred is not None else None
            if expect is None or abs(now - expect) > 0.5 * self._interval:
                self._pred = now
            else:
                self._pred = expect + 0.15 * (now - expect)
            self._frame = QVideoFrame(frame)
            self._new = True
            if not self._fg_active():
                self.update()
            elif not self._tick.isActive():
                self._tick.start(0)   # frame generation: the paced timer draws (no extra pictures)

    # ---- GL
    def initializeGL(self):
        self.card = str(self.context().functions().glGetString(0x1F01) or "")       # GL_RENDERER
        try:
            self._vao = QOpenGLVertexArrayObject(self)
            self._vao.create()
            for name, src in (("convert", CONVERT), ("blit", BLIT), ("easu", EASU), ("rcas", RCAS), ("overlay", OVERLAY),
                              ("luma4", LUMA4), ("half", HALF), ("motion", MOTION), ("vmedian", VMEDIAN),
                              ("interp", INTERP)):
                p = QOpenGLShaderProgram(self)
                if not p.addShaderFromSourceCode(QOpenGLShader.Vertex, VERT):
                    raise RuntimeError(p.log())
                if not p.addShaderFromSourceCode(QOpenGLShader.Fragment, src):
                    raise RuntimeError(f"{name}: {p.log()}")
                if not p.link():
                    raise RuntimeError(f"{name}: {p.log()}")
                self._progs[name] = p
            self.ok = True
        except Exception as ex:  # no OpenGL 3.3: draw nothing, report it on the panel
            self.ok = False
            self.error = str(ex)
            print("FSR view:", ex)

    def _make_tex(self, w, h, fmt):
        t = QOpenGLTexture(QOpenGLTexture.Target2D)
        t.setSize(w, h)
        t.setFormat(fmt)
        t.setMipLevels(1)
        t.setMinMagFilters(QOpenGLTexture.Nearest, QOpenGLTexture.Nearest)
        t.setWrapMode(QOpenGLTexture.ClampToEdge)
        t.allocateStorage()
        return t

    def _upload(self):
        """Upload the newest frame's planes. Returns the mode (0 NV12, 1 I420, 2 RGBA, 3 YUYV, 4 UYVY) or None."""
        fr = self._frame
        if fr is None:
            return None
        PF = QVideoFrameFormat.PixelFormat
        pf = fr.pixelFormat()
        w, h = fr.width(), fr.height()
        if pf == PF.Format_NV12:
            mode, planes = 0, [(w, h, QOpenGLTexture.R8_UNorm, QOpenGLTexture.Red, 1),
                               (w // 2, h // 2, QOpenGLTexture.RG8_UNorm, QOpenGLTexture.RG, 2)]
        elif pf == PF.Format_YUV420P:
            mode, planes = 1, [(w, h, QOpenGLTexture.R8_UNorm, QOpenGLTexture.Red, 1),
                               (w // 2, h // 2, QOpenGLTexture.R8_UNorm, QOpenGLTexture.Red, 1),
                               (w // 2, h // 2, QOpenGLTexture.R8_UNorm, QOpenGLTexture.Red, 1)]
        elif pf in (PF.Format_YUYV, PF.Format_UYVY):     # unpacked on the GPU; Qt would do it on the CPU
            mode, planes = 3 if pf == PF.Format_YUYV else 4, [
                (w // 2, h, QOpenGLTexture.RGBA8_UNorm, QOpenGLTexture.RGBA, 4)]
        else:
            mode, planes = 2, [(w, h, QOpenGLTexture.RGBA8_UNorm, QOpenGLTexture.RGBA, 4)]
        key = (mode, w, h)
        if key != self._tex_key:
            for t in self._tex:
                if t is not None:
                    t.destroy()
            self._tex = [None, None, None]
            for i, (pw, ph, tf, _, _) in enumerate(planes):
                self._tex[i] = self._make_tex(pw, ph, tf)
            self._tex_key = key
        if mode == 2:
            img = fr.toImage().convertToFormat(QImage.Format_RGBA8888)
            opt = QOpenGLPixelTransferOptions()
            opt.setRowLength(img.bytesPerLine() // 4)
            opt.setAlignment(1)
            self._tex[0].setData(QOpenGLTexture.RGBA, QOpenGLTexture.UInt8, img.constBits(), opt)
        else:
            if not fr.map(QVideoFrame.ReadOnly):
                return None
            try:
                for i, (pw, ph, tf, pfmt, bpp) in enumerate(planes):
                    opt = QOpenGLPixelTransferOptions()
                    opt.setRowLength(fr.bytesPerLine(i) // bpp)
                    opt.setAlignment(1)
                    self._tex[i].setData(pfmt, QOpenGLTexture.UInt8, fr.bits(i), opt)
            finally:
                fr.unmap()
        return mode

    def _colour(self, prog):
        sf = self._frame.surfaceFormat()
        CS = QVideoFrameFormat.ColorSpace
        cs = sf.colorSpace()
        h = self._frame.height()
        space = {CS.ColorSpace_BT601: "601", CS.ColorSpace_BT709: "709", CS.ColorSpace_BT2020: "2020"}.get(
            cs, "709" if h >= 720 else "601")
        full = sf.colorRange() == QVideoFrameFormat.ColorRange.ColorRange_Full
        if full:
            off, scl = (0.0, 0.5, 0.5), (1.0, 1.0, 1.0)
        else:
            off, scl = (16 / 255, 128 / 255, 128 / 255), (255 / 219, 255 / 224, 255 / 224)
        m = _yuv_matrix(space)
        _set(prog, "uOff", QVector3D(*off))
        _set(prog, "uScl", QVector3D(*scl))
        _set(prog, "uR", QVector3D(*m[0]))
        _set(prog, "uG", QVector3D(*m[1]))
        _set(prog, "uB", QVector3D(*m[2]))

    @staticmethod
    def _fbo(old, w, h, internal=GL_RGBA8):
        if old is not None and old.width() == w and old.height() == h:
            return old
        fmt = QOpenGLFramebufferObjectFormat()
        fmt.setInternalTextureFormat(internal)
        return QOpenGLFramebufferObject(w, h, fmt)

    def _draw(self, f, prog, fbo_id, x, y, w, h):
        f.glBindFramebuffer(GL_FRAMEBUFFER, fbo_id)
        f.glViewport(x, y, w, h)
        prog.bind()
        f.glDrawArrays(GL_TRIANGLES, 0, 3)

    def _bind_tex(self, f, unit, tex_id, linear=False):
        f.glActiveTexture(GL_TEXTURE0 + unit)
        f.glBindTexture(GL_TEXTURE_2D, tex_id)
        filt = GL_LINEAR if linear else 0x2600  # GL_NEAREST
        f.glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MIN_FILTER, filt)
        f.glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MAG_FILTER, filt)

    def paintGL(self):
        f = self.context().functions()
        dpr = self.devicePixelRatioF()
        W, H = int(self.width() * dpr), int(self.height() * dpr)
        screen_fbo = self.defaultFramebufferObject()
        f.glBindFramebuffer(GL_FRAMEBUFFER, screen_fbo)
        f.glViewport(0, 0, W, H)
        f.glClearColor(0, 0, 0, 1)
        f.glClear(GL_COLOR_BUFFER_BIT)
        if not self.ok:
            return
        t0 = time.perf_counter()
        self._paints = [t for t in self._paints if t0 - t < 1.0] + [t0]
        self.display_fps = max(0, len(self._paints) - 1) / max(1e-3, t0 - self._paints[0])
        self._vao.bind()
        if self._frame is not None:
            self._paint_video(f, W, H, screen_fbo)
        self._paint_overlay(f, W, H, dpr, screen_fbo)
        f.glBindFramebuffer(GL_FRAMEBUFFER, screen_fbo)
        self._vao.release()
        self.submit_ms = 1000 * (time.perf_counter() - t0)

    def _paint_overlay(self, f, W, H, dpr, screen_fbo):
        panel, pos = self._panel, self._panel_pos
        if panel is None or pos is None:
            return
        if self._panel_dirty or self._panel_tex is None:
            img = panel.render_image(dpr).convertToFormat(QImage.Format_RGBA8888_Premultiplied)
            if img.size() != self._panel_px or self._panel_tex is None:
                if self._panel_tex is not None:
                    self._panel_tex.destroy()
                self._panel_tex = self._make_tex(img.width(), img.height(), QOpenGLTexture.RGBA8_UNorm)
                self._panel_px = img.size()
            opt = QOpenGLPixelTransferOptions()
            opt.setRowLength(img.bytesPerLine() // 4)
            opt.setAlignment(1)
            self._panel_tex.setData(QOpenGLTexture.RGBA, QOpenGLTexture.UInt8, img.constBits(), opt)
            self._panel_dirty = False
        pw, ph = self._panel_px.width(), self._panel_px.height()
        x = int(round(pos.x() * dpr))
        y = H - int(round(pos.y() * dpr)) - ph          # GL counts rows from the bottom
        p = self._progs["overlay"]
        p.bind()
        self._panel_tex.bind(0)
        _set(p, "src", 0)
        _set(p, "uOrigin", QVector2D(x, y))
        _set(p, "uSize", QVector2D(pw, ph))
        f.glEnable(GL_BLEND)
        f.glBlendFuncSeparate(GL_ONE, GL_ONE_MINUS_SRC_ALPHA, GL_ZERO, GL_ONE)
        self._draw(f, p, screen_fbo, x, y, pw, ph)
        f.glDisable(GL_BLEND)

    def _paint_video(self, f, W, H, screen_fbo):
        new = self._new or self._tex_key is None
        mode = self._upload() if new else self._tex_key[0]
        self._new = False
        if mode is None:
            return
        iw, ih = self._tex_key[1], self._tex_key[2]
        self.in_size = QSize(iw, ih)
        s = min(W / iw, H / ih)
        ow, oh = max(1, round(iw * s)), max(1, round(ih * s))
        ox, oy = (W - ow) // 2, (H - oh) // 2
        self.out_size = QSize(ow, oh)

        # 1. YUV -> RGB at capture size (only when a new frame came in)
        if self._fg_active():
            src_fbo = self._framegen_step(f, mode, iw, ih, new)
        else:
            self._have_prev = False
            if new or self._fbo_in is None or self._fbo_in.width() != iw or self._fbo_in.height() != ih:
                self._fbo_in = self._fbo(self._fbo_in, iw, ih)
                self._convert(f, mode, iw, ih, self._fbo_in)
            src_fbo = self._fbo_in
        self._present(f, src_fbo, iw, ih, ow, oh, ox, oy, screen_fbo)

    def _convert(self, f, mode, iw, ih, target):
        p = self._progs["convert"]
        p.bind()
        for i, t in enumerate(self._tex):
            if t is not None:
                t.bind(i)
        _set(p, "tY", 0)
        _set(p, "tU", 1)
        _set(p, "tV", 2)
        _set(p, "uMode", mode)
        _set(p, "uSize", QVector2D(iw, ih))
        if mode != 2:
            self._colour(p)
        self._draw(f, p, target.handle(), 0, 0, iw, ih)

    def _pass(self, f, name, target, w, h, textures, **uniforms):
        p = self._progs[name]
        p.bind()
        for unit, (uname, tex_id, linear) in enumerate(textures):
            self._bind_tex(f, unit, tex_id, linear)
            _set(p, uname, unit)
        for k, v in uniforms.items():
            _set(p, k, v)
        self._draw(f, p, target.handle(), 0, 0, w, h)

    def _framegen_step(self, f, mode, iw, ih, new):
        """Keep the last two frames + motion between them; return the picture for this refresh."""
        w4, h4 = max(1, iw // 4), max(1, ih // 4)
        w8, h8 = max(1, w4 // 2), max(1, h4 // 2)
        w16, h16 = max(1, w8 // 2), max(1, h8 // 2)
        F16 = GL_RGBA16F
        if new:
            prev_rgb, prev_pyr = self._rgb[1], self._pyr[1]
            cur_rgb = self._fbo(self._rgb[0], iw, ih)            # reuse the oldest buffers
            old = self._pyr[0]
            l4 = self._fbo(old[0] if old else None, w4, h4)
            l8 = self._fbo(old[1] if old else None, w8, h8)
            l16 = self._fbo(old[2] if old else None, w16, h16)
            self._convert(f, mode, iw, ih, cur_rgb)
            self._pass(f, "luma4", l4, w4, h4, [("src", cur_rgb.texture(), False)], uSrc=QVector2D(iw, ih))
            self._pass(f, "half", l8, w8, h8, [("src", l4.texture(), False)], uSrc=QVector2D(w4, h4))
            self._pass(f, "half", l16, w16, h16, [("src", l8.texture(), False)], uSrc=QVector2D(w8, h8))
            self._rgb = [prev_rgb, cur_rgb]
            self._pyr = [prev_pyr, (l4, l8, l16)]
            self._fresh += 1
            ok_prev = (self._fresh >= 2 and prev_rgb is not None and prev_rgb.width() == iw
                       and prev_rgb.height() == ih and prev_pyr is not None)
            if ok_prev:
                self._vec16 = self._fbo(self._vec16, w16, h16, F16)
                self._vec8 = self._fbo(self._vec8, w8, h8, F16)
                self._vec4 = self._fbo(self._vec4, w4, h4, F16)
                last = self._vecm[0]
                use_t = 1 if (self._have_temporal and last is not None and last.width() == w4) else 0
                temporal = last.texture() if use_t else l16.texture()
                out = self._fbo(self._vecm[1], w4, h4, F16)
                common = dict(uTempSize=QVector2D(w4, h4), uUseTemporal=use_t)
                # 1/16 size: +-10 px search (= +-160 px at full size), 5x5 patch
                self._pass(f, "motion", self._vec16, w16, h16,
                           [("tCur", l16.texture(), False), ("tPrev", prev_pyr[2].texture(), False),
                            ("tGuess", l16.texture(), False), ("tTemporal", temporal, False)],
                           uSize=QVector2D(w16, h16), uGuessSize=QVector2D(w16, h16), uRange=10, uPatch=self.fg_p16, uTapStep=self.fg_tap16, uSearchStep=self.fg_step16,
                           uUseGuess=0, uSub=0, uTempScale=0.25, uLambda=0.004, uZeroRule=0, **common)
                # 1/8 size: refine +-2 around the best candidate
                self._pass(f, "motion", self._vec8, w8, h8,
                           [("tCur", l8.texture(), False), ("tPrev", prev_pyr[1].texture(), False),
                            ("tGuess", self._vec16.texture(), False), ("tTemporal", temporal, False)],
                           uSize=QVector2D(w8, h8), uGuessSize=QVector2D(w16, h16), uRange=self.fg_r8, uPatch=1, uTapStep=1, uSearchStep=1,
                           uUseGuess=1, uSub=0, uTempScale=0.5, uLambda=self.fg_lam, uZeroRule=self.fg_zero, **common)
                # 1/4 size: refine +-2, 5x5 patch, sub-pixel
                self._pass(f, "motion", self._vec4, w4, h4,
                           [("tCur", l4.texture(), False), ("tPrev", prev_pyr[0].texture(), False),
                            ("tGuess", self._vec8.texture(), False), ("tTemporal", temporal, False)],
                           uSize=QVector2D(w4, h4), uGuessSize=QVector2D(w8, h8), uRange=self.fg_r4, uPatch=1, uTapStep=2, uSearchStep=1,
                           uUseGuess=1, uSub=1, uTempScale=1.0, uLambda=self.fg_lam * 1.6, uZeroRule=self.fg_zero, **common)
                self._pass(f, "vmedian", out, w4, h4, [("src", self._vec4.texture(), False)],
                           uSize=QVector2D(w4, h4))
                self._vecm = [out, last]
                self._have_temporal = True
            self._have_prev = ok_prev
        cur = self._rgb[1]
        if not self._have_prev:
            return cur
        start = self._pred if self._pred is not None else self._arrive
        t = (time.perf_counter() - start) / max(1e-3, self._interval)
        if t >= 0.999:
            return cur
        t = max(0.0, t)
        self._fbo_mix = self._fbo(self._fbo_mix, iw, ih)
        self._pass(f, "interp", self._fbo_mix, iw, ih,
                   [("tPrev", self._rgb[0].texture(), True), ("tCur", cur.texture(), True),
                    ("tVec", self._vecm[0].texture(), True)],
                   uIn=QVector2D(iw, ih), uVecSize=QVector2D(w4, h4), uT=float(t), uVecScale=4.0,
                   uCand=self.fg_cand, uBias=self.fg_bias)
        return self._fbo_mix

    def _present(self, f, src_fbo, iw, ih, ow, oh, ox, oy, screen_fbo):
        src_tex = src_fbo.texture()
        if not self.fsr:
            self.upscaling = False
            p = self._progs["blit"]
            p.bind()
            self._bind_tex(f, 0, src_tex, linear=True)
            _set(p, "src", 0)
            _set(p, "uOrigin", QVector2D(ox, oy))
            _set(p, "uOut", QVector2D(ow, oh))
            self._draw(f, p, screen_fbo, ox, oy, ow, oh)
        else:
            # 2. EASU upscale (or a plain resize when not enlarging)
            self.upscaling = ow > iw or oh > ih
            self._fbo_out = self._fbo(self._fbo_out, ow, oh)
            if self.upscaling:
                p = self._progs["easu"]
                p.bind()
                self._bind_tex(f, 0, src_tex)
                _set(p, "src", 0)
                _set(p, "uIn", QVector2D(iw, ih))
                _set(p, "uOut", QVector2D(ow, oh))
            else:
                p = self._progs["blit"]
                p.bind()
                self._bind_tex(f, 0, src_tex, linear=True)
                _set(p, "src", 0)
                _set(p, "uOrigin", QVector2D(0, 0))
                _set(p, "uOut", QVector2D(ow, oh))
            self._draw(f, p, self._fbo_out.handle(), 0, 0, ow, oh)
            # 3. RCAS sharpen straight onto the screen
            p = self._progs["rcas"]
            p.bind()
            self._bind_tex(f, 0, self._fbo_out.texture())
            _set(p, "src", 0)
            _set(p, "uOrigin", QVector2D(ox, oy))
            _set(p, "uSize", QVector2D(ow, oh))
            _set(p, "uSharp", 2.0 ** (-2.0 * (1.0 - self.sharpness / 100.0)))
            self._draw(f, p, screen_fbo, ox, oy, ow, oh)
