# SPDX-License-Identifier: GPL-3.0-only
"""Keeps secrets (stream key, sign-in tokens) encrypted in the settings.

Uses Windows DPAPI: the value can only be decrypted by the same Windows user on the same PC, so a copied
settings file or registry export is useless elsewhere. Nothing is ever written in clear text.
"""
import base64
import ctypes
from ctypes import wintypes


class _Blob(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]


def _blob(data):
    buf = ctypes.create_string_buffer(data, len(data))
    return _Blob(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char))), buf


def _crypt(fn, data):
    src, _keep = _blob(data)
    out = _Blob()
    if not fn(ctypes.byref(src), None, None, None, None, 0, ctypes.byref(out)):
        raise OSError("Windows could not protect/unprotect the value")
    try:
        return ctypes.string_at(out.pbData, out.cbData)
    finally:
        ctypes.windll.kernel32.LocalFree(out.pbData)


def protect(text):
    """Encrypt text for this Windows user; returns a printable string ('' for empty text)."""
    if not text:
        return ""
    return base64.b64encode(_crypt(ctypes.windll.crypt32.CryptProtectData, text.encode("utf-8"))).decode("ascii")


def unprotect(stored):
    """Decrypt a value made by protect(); '' if it is empty or cannot be read on this PC / user."""
    if not stored:
        return ""
    try:
        return _crypt(ctypes.windll.crypt32.CryptUnprotectData, base64.b64decode(stored)).decode("utf-8")
    except Exception:
        return ""


def save(settings, name, text):
    settings.setValue(name, protect(text))


def load(settings, name):
    return unprotect(str(settings.value(name, "") or ""))
