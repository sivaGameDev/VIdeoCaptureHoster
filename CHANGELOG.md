# Changes

## 2.2.2

- Stream shape: Landscape 16:9 as before, or Square 1:1 and Vertical 9:16 for viewers on phones. Square and
  Vertical send the middle of the picture (the sides are cut off). Resolution then sets the short side, so 1080p
  vertical is 1080x1920. A logo stays in its corner of the picture that is sent, and a recording made while live
  has the same shape.

## 2.2.1

- Test encoder shows its result in a box of its own in the Encoder panel, instead of in the Go Live message line.
- New logo and start-up picture without other companies' marks.

## 2.2.0

- Sign in with Google: connect your YouTube channel from the Go Live panel with no setup, then set the title,
  visibility, description, category, thumbnail and schedule in the app before going live. Only permission to manage
  your live broadcasts is asked for; see the privacy policy on the CaptureStream website.
- If you had loaded your own Google Cloud project in an earlier version, sign in once more: release builds now use
  CaptureStream's own sign-in only.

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
