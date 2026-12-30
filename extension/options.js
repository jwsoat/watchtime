const $ = (id) => document.getElementById(id);

const USER_FIELDS = [
  "twitchUser", "youtubeUser", "xUser",
  "facebookUser", "instagramUser", "plexUser",
];

async function load() {
  const stored = await chrome.storage.local.get([
    "apiUrl", "apiKey", "cfAccessClientId", "cfAccessClientSecret",
    "clientId", "hb_queue", "yt_queue", "media_queue",
    ...USER_FIELDS,
  ]);
  $("apiUrl").value = stored.apiUrl || "";
  $("apiKey").value = stored.apiKey || "";
  $("cfAccessClientId").value = stored.cfAccessClientId || "";
  $("cfAccessClientSecret").value = stored.cfAccessClientSecret || "";
  for (const f of USER_FIELDS) $(f).value = stored[f] || "";
  $("clientId").textContent = stored.clientId || "(not yet assigned)";
  $("queueLen").textContent = stored.hb_queue ? stored.hb_queue.length : 0;
  $("ytQueueLen").textContent = stored.yt_queue ? stored.yt_queue.length : 0;
}

async function refreshQueue() {
  const { hb_queue, yt_queue } = await chrome.storage.local.get(["hb_queue", "yt_queue"]);
  $("queueLen").textContent = hb_queue ? hb_queue.length : 0;
  $("ytQueueLen").textContent = yt_queue ? yt_queue.length : 0;
}

$("save").addEventListener("click", async () => {
  const updates = {
    apiUrl: $("apiUrl").value.trim().replace(/\/$/, ""),
    apiKey: $("apiKey").value.trim(),
    cfAccessClientId: $("cfAccessClientId").value.trim(),
    cfAccessClientSecret: $("cfAccessClientSecret").value.trim(),
  };
  for (const f of USER_FIELDS) updates[f] = $(f).value.trim().toLowerCase();
  await chrome.storage.local.set(updates);
  const msg = $("statusMsg");
  msg.textContent = "Saved.";
  msg.className = "status-msg";
  setTimeout(() => { msg.textContent = ""; }, 2000);
});

function setOtherStatus(text, isError) {
  const msg = $("otherSiteStatus");
  msg.textContent = text || "";
  msg.className = isError ? "status-msg error" : "status-msg";
}

function renderOtherSites(status) {
  const root = $("otherSites");
  root.replaceChildren();
  const tracked = status?.tracked || [];
  const pending = status?.pending || [];
  const needsPlayer = status?.needsPlayer || [];
  if (!tracked.length && !pending.length) {
    root.textContent = "No sites yet.";
    return;
  }
  for (const domain of tracked) {
    const row = document.createElement("div");
    row.className = "site-row";
    const name = document.createElement("span");
    name.textContent = domain;
    const btn = document.createElement("button");
    btn.type = "button";
    btn.textContent = "Remove";
    btn.addEventListener("click", () => removeOtherSite(domain));
    row.append(name);
    if (needsPlayer.includes(domain)) {
      const tag = document.createElement("span");
      tag.className = "pending-tag";
      tag.textContent = "player " + otherPlayerHosts(domain).join(", ") + " needs permission";
      const allow = document.createElement("button");
      allow.type = "button";
      allow.textContent = "Allow player";
      allow.addEventListener("click", () => grantOtherSite(domain));
      row.append(tag, allow);
    }
    row.append(btn);
    root.append(row);
  }
  for (const domain of pending) {
    const row = document.createElement("div");
    row.className = "site-row";
    const name = document.createElement("span");
    name.textContent = domain;
    const tag = document.createElement("span");
    tag.className = "pending-tag";
    tag.textContent = "needs permission";
    const btn = document.createElement("button");
    btn.type = "button";
    btn.textContent = "Grant access";
    btn.addEventListener("click", () => grantOtherSite(domain));
    row.append(name, tag, btn);
    root.append(row);
  }
}

async function refreshOtherSites() {
  try {
    const status = await chrome.runtime.sendMessage({ type: "other-sites-sync" });
    renderOtherSites(status);
  } catch (err) {
    setOtherStatus("Could not read the site list.", true);
  }
}

// permissions.request has to run in this click handler. Awaiting anything
// before it drops Chrome's user-gesture bit and the prompt is rejected.
async function grantOtherSite(raw) {
  const domain = normalizeOtherSite(raw);
  const err = otherSiteError(domain);
  if (err) {
    setOtherStatus(err, true);
    return;
  }
  let granted = false;
  try {
    granted = await chrome.permissions.request({ origins: otherSitePermissionOrigins(domain) });
  } catch (e) {
    setOtherStatus("Chrome did not show the permission prompt. Use the Add button on this page.", true);
    return;
  }
  if (!granted) {
    setOtherStatus("Permission was not granted.", true);
    return;
  }
  const status = await chrome.runtime.sendMessage({ type: "other-site-granted", domain });
  renderOtherSites(status);
  const players = otherPlayerHosts(domain);
  setOtherStatus(players.length
    ? "Tracking " + domain + ". Its player runs on " + players.join(", ") + ", which is included in the permission."
    : "Tracking " + domain + ".");
}

async function removeOtherSite(domain) {
  const status = await chrome.runtime.sendMessage({ type: "other-site-remove", domain });
  renderOtherSites(status);
  setOtherStatus(`Removed ${domain}.`);
}

$("addOtherSite").addEventListener("click", async () => {
  await grantOtherSite($("otherSiteInput").value);
  if (!$("otherSiteStatus").classList.contains("error")) {
    $("otherSiteInput").value = "";
  }
});

$("otherSiteInput").addEventListener("keydown", (e) => {
  if (e.key === "Enter") $("addOtherSite").click();
});

load();
refreshOtherSites();
setInterval(refreshQueue, 10_000);
