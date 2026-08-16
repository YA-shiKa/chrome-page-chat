// Minimal service worker. Sets a sane default server URL on install so the
// popup has something to talk to out of the box.
chrome.runtime.onInstalled.addListener(async () => {
  const stored = await chrome.storage.local.get(["server_url"]);
  if (!stored.server_url) {
    await chrome.storage.local.set({ server_url: "http://localhost:8000" });
  }
});
