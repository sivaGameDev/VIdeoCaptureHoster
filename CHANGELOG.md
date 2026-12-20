# Changes

## 2.1.0

- Display capture: a screen of this PC as the source, when there is no capture card or by choice. Needs FFmpeg 6 or newer.
  It is never chosen by itself, and it runs without a Render Screen.
- Ending a stream no longer cuts off its last seconds: everything captured is sent first, and the broadcast is closed
  only after the viewers, who are some seconds behind, have seen it.
- New start-up picture.

## 2.0.0

First public release.

- Preview of capture cards and webcams with audio, measured frame rates and PC statistics.
- Render Screen with optional FSR 1 upscaling and frame generation.
- Go Live on YouTube in H.265 or H.264, of your choice, with a direct stream that sends the captured picture untouched.
- Recording through the same encoder as the stream.
- Scenes with text, pictures, video (with or without loop), music, countdown and a logo of their own.
- Choice of graphics card for drawing and for encoding.
- Two designs: New and Classic.
