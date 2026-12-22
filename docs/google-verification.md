# Built-in Google sign-in: setup and verification

The release build of CaptureStream can include its own Google OAuth client, so users press
**Sign in with Google** with no setup. The client lives in `oauth_client.json` at the repository root.
It is in `.gitignore` and is never committed. `packaging/build.ps1` bundles it into `CaptureStream.exe`
when the file is there. Without it (forks, running from source) the app asks for a client from the user's own
Google project, as before; release builds have no such option.

A desktop client's secret is not really secret (Google says installed apps cannot keep one). The sign-in
is protected by PKCE and the loopback redirect. The file stays out of git only so that forks and
source builds don't use up this project's YouTube API allowance.

The permission CaptureStream asks for, `https://www.googleapis.com/auth/youtube.force-ssl`, is a
**sensitive** scope. That means Google verifies the app (brand and scope review, with a demo video), but no
paid security assessment is needed (that applies to *restricted* scopes only).

---

## 1. Google Cloud project (once)

Do all of this signed in to the Google account that should own CaptureStream.

1. <https://console.cloud.google.com> → create a project named **CaptureStream**.
2. **APIs & Services → Library** → enable **YouTube Data API v3**.
3. **Google Auth Platform → Branding**
   - App name: `CaptureStream` (exactly as on the home page)
   - User support email and developer contact email: an address you read
   - App logo: `assets/CaptureStream.png` (120×120 px or larger, square). A logo adds a short extra review.
   - Application home page: `https://sivagamedev.github.io/VIdeoCaptureHoster/`
   - Privacy policy: `https://sivagamedev.github.io/VIdeoCaptureHoster/privacy.html`
   - Authorized domain: `sivagamedev.github.io`
4. **Audience** → User type **External**. While still in Testing, add your own account under Test users.
5. **Data access → Add or remove scopes** → add `.../auth/youtube.force-ssl` only.
6. **Clients → Create client → Desktop app**, name `CaptureStream desktop`. Download the JSON and save it
   as `oauth_client.json` in the repository root. Do not commit it, paste it anywhere public, or share
   the client secret.

### Releases built on GitHub

A tag like `v2.2.0` builds the release on GitHub, where `oauth_client.json` does not exist. Add it as a secret
once: repository **Settings → Secrets and variables → Actions → New repository secret**, name
`OAUTH_CLIENT_JSON`, value: the whole content of `oauth_client.json`. The workflow writes it into the build
and refuses to make a release without it, so a release never ships without the sign-in.

## 2. Publish the home page (GitHub Pages)

1. Commit and push the `docs/` folder (`index.html`, `privacy.html`, `style.css`, `icon.png`).
2. GitHub → repository **Settings → Pages** → Source: *Deploy from a branch*, branch `main`, folder `/docs`.
3. Check that both pages open at the addresses above. They must be public and need no sign-in.

## 3. Prove you own the domain (Search Console)

1. <https://search.google.com/search-console> → add a **URL prefix** property
   `https://sivagamedev.github.io/VIdeoCaptureHoster/`. Use the same Google account as the Cloud project,
   or add that account as an owner.
2. Choose **HTML file**: download the `google….html` file, put it in `docs/`, push, then press Verify.
3. `github.io` is on the Public Suffix List, so `sivagamedev.github.io` counts as its own domain. If Google's
   reviewers still refuse it, buy a cheap domain, point it at GitHub Pages (custom domain in
   Settings → Pages), verify that domain instead, and update the three URLs in Branding.

## 4. Test it before submitting

1. Run `packaging\build.ps1`. It should print `Google sign-in: built in`.
2. Start the built exe, go to the Go Live panel and press **Sign in with Google**. Approve in the browser.
   The channel name should appear. Make a private test broadcast, go live briefly, then stop.
3. While the app is unverified, Google shows "Google hasn't verified this app" and only test users can
   sign in. That is expected until verification is approved.

## 5. Demo video (unlisted on YouTube)

Google wants a screen recording that shows the **full sign-in** and **every use of the scope**. Record
at 1080p, in English, with no music. Narration is optional; on-screen captions are enough.

| # | Show | Caption / say |
|---|------|---------------|
| 1 | The CaptureStream home page in the browser, then the app starting | "CaptureStream, a desktop app for live streaming a capture card to YouTube." |
| 2 | Go Live panel, press **Sign in with Google** | "The user signs in with Google to let the app create their live broadcast." |
| 3 | Google's consent screen. **Zoom on the address bar so the `client_id=` part is readable**, then on the app name and the permission | "OAuth client ID shown in the URL. The app requests youtube.force-ssl only." |
| 4 | Approve. Back in the app the channel name appears | "Reads the channel name to show which account is connected (channels.list)." |
| 5 | Set title, visibility Private, open the dashboard, set description, category, thumbnail | "These settings are sent to YouTube for the user's broadcast." |
| 6 | Press **Go live**, then show the broadcast in YouTube Studio | "Creates the broadcast and binds the stream (liveBroadcasts.insert, liveStreams, liveBroadcasts.bind)." |
| 7 | Stats while live; change visibility Private → Unlisted in the app | "Reads stream health and changes visibility on request (videos.update)." |
| 8 | Schedule a stream in the dashboard, then delete it | "Plans and deletes a broadcast only when the user asks (liveBroadcasts.delete)." |
| 9 | Stop the stream: the broadcast ends in YouTube Studio | "Ends the broadcast (liveBroadcasts.transition)." |
| 10 | Press **Sign out** | "Sign out revokes the token at Google and deletes it from the PC." |

Upload it as **Unlisted** and paste the link into the verification form.

## 6. Scope justification (paste into Data access)

> CaptureStream is a desktop app that streams a capture card live to the user's own YouTube channel.
> It uses youtube.force-ssl to read the signed-in channel's name; create a reusable live stream and live
> broadcasts with the title, description, visibility, category, audience setting and thumbnail the user
> chooses; bind them; change visibility, title or description on request; read broadcast status and
> stream health while live; end the broadcast; and delete a planned broadcast the user removes.
> These calls (liveBroadcasts.insert/bind/transition/delete, liveStreams.insert/list, videos.update,
> thumbnails.set) need write access to the user's live broadcasts, which youtube.readonly does not give.
> All data stays on the user's PC and goes only to Google; the app has no servers.

## 7. Submit

**Audience → Publish app** (to In production), then **Verification centre → Prepare for verification**.
Check the branding, the scope and the justification, add the demo video link, and submit. Reply quickly to
any email from Google's Trust & Safety team; the review usually takes a few days to a few weeks. Until it
is approved, only the test users can sign in; everyone else can still go live with a stream key.

## 8. YouTube API allowance

All users of the built-in client share this project's YouTube Data API allowance (10,000 units a day by
default). Going live uses several calls, and creating a broadcast is among the more expensive ones. If
users start hitting "allowance used up", apply for more through the **YouTube API Services audit and quota
extension form**. That is a separate review of the app against the YouTube API Services Terms. The app
already tells users who hit the limit that they can still go live with a stream key.
