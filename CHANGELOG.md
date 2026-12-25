# Changes

## 2.3.1

- The stream key is now the main way to connect: it comes first in both designs, and **Get key** opens the YouTube Studio
  page that shows it. Signing in with Google stays, as an optional extra below it.

## 2.3.0

- Dual output: Go Live can start two streams at once, the normal landscape one and a portrait one (9:16, the middle of
  the picture) for phones. The portrait stream gets the same title with "| Portrait" after it (the title box keeps room for that), its
  own resolution, frame rate and bitrate, and its own page and chat on YouTube. Test encoder times both together. If the
  portrait stream fails, the landscape one goes on. With stream keys instead of the Google sign-in, it needs a second key.
- Scale for portrait pictures: the game fills 100% of the height as before, or 85% to 50% of it in the middle, which shows more
  of its width, or the whole game. The empty space above and below is filled with the blurred game, or black.
- Kick: "Stream to" sends the stream to YouTube, to Kick, or to both at once. Paste Kick's server URL and stream key, or sign in
  with your own Kick app, which brings both in by itself and lets you set the title, category and tags here. Kick always gets
  landscape H.264 at a constant bitrate, within its limits (1080p60, 8 Mbps), as an encode of its own. If Kick fails, YouTube
  goes on. The upload and the GPU carry one more stream.
- Command line: capturestream-cli.exe controls the app from a terminal or a script: open, go live, end, scenes, recording,
  screenshots, settings, the whole YouTube page, scheduled streams, translations, the Kick category, changes to a live stream,
  stream keys, encoder test and status (also as JSON). Going live in public needs --yes. Only your own
  Windows user on this PC can use it; nothing listens on the network.
- New YouTube page, there while you are signed in, with everything YouTube lets an app set: title, visibility, description
  (now up to 5,000 characters), tags, thumbnail, playlist, languages and translations, licence, paid promotion, altered
  content, embedding, likes, delay, rewind, and streams scheduled for later (with Dual output, both at once). It is saved as
  you type. While live it shows both streams with their links. Channels that YouTube allows ads on also get an Ads box.
- The Streaming page now holds only stream settings and the account. Without the sign-in it asks for a stream key, and with
  Dual output a second one for the portrait stream; what needs the sign-in is hidden.
- Changing the visibility while live no longer resets the video's other settings, such as embedding.
- Waiting scenes fit Square and Vertical streams: titles, countdown and logo are drawn inside the part that is sent
  instead of being cut off at the sides.
- Classic design: the "Direct stream" box no longer lies on top of the encoding GPU's.
- A new setup guide and help pages on the website, whose download button always gives the newest version.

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
