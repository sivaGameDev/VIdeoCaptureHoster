// Points the download buttons at the newest published release. Nothing to edit when a new version comes out:
// GitHub is asked each time. Without JavaScript, or if GitHub cannot be reached, the buttons keep their
// normal address, GitHub's own "latest release" page.
(async () => {
  try {
    const r = await fetch("https://api.github.com/repos/sivaGameDev/VIdeoCaptureHoster/releases/latest");
    if (!r.ok) return;
    const rel = await r.json();
    const zip = rel.assets.find(a => a.name.endsWith("-windows-x64.zip"));
    if (!zip || !zip.browser_download_url.startsWith("https://github.com/sivaGameDev/")) return;
    const version = rel.tag_name.replace(/^v/, "");
    const day = new Date(rel.published_at).toLocaleDateString("en-GB", {day: "numeric", month: "long", year: "numeric"});
    for (const a of document.querySelectorAll("[data-download]")) {
      a.href = zip.browser_download_url;
      a.textContent = `Download CaptureStream ${version}`;
    }
    for (const el of document.querySelectorAll("[data-release]"))
      el.textContent = `Version ${version} · ${day} · ${Math.round(zip.size / 1048576)} MB zip · Windows 10 or 11, 64-bit`;
  } catch { /* offline or blocked: the normal links still work */ }
})();
