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
    row.append(name, btn);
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
    btn.addEventListener("click", () => {
      startOtherSiteGrant(domain);
    });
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

// chrome.permissions.request() only shows a prompt in the same turn as the
// click or Enter key. Do not await anything before calling it.
function startOtherSiteGrant(raw) {
  const domain = normalizeOtherSite(raw);
  const err = otherSiteError(domain);
  if (err) {
    setOtherStatus(err, true);
    return Promise.resolve(false);
  }
  let request;
  try {
    request = chrome.permissions.request({ origins: otherSiteOrigins(domain) });
  } catch (e) {
    return showNeedsGrant(domain);
  }
  return Promise.resolve(request).then(
    (granted) => (granted ? showTracking(domain) : showNeedsGrant(domain)),
    () => showNeedsGrant(domain)
  );
}

async function showTracking(domain) {
  try {
    const status = await chrome.runtime.sendMessage({ type: "other-site-granted", domain });
    renderOtherSites(status);
  } catch (e) {
    renderOtherSites({ tracked: [domain], pending: [] });
  }
  setOtherStatus(`Tracking ${domain}. Open tabs on that site are included.`);
  return true;
}

async function showNeedsGrant(domain) {
  try {
    const status = await chrome.runtime.sendMessage({ type: "other-site-needs-grant", domain });
    renderOtherSites(status);
  } catch (e) {
    renderOtherSites({ tracked: [], pending: [domain] });
  }
  setOtherStatus(
    `Access to ${domain} was not granted, so it isn't being tracked. Click Grant access to try again.`,
    true
  );
  return false;
}

async function removeOtherSite(domain) {
  const status = await chrome.runtime.sendMessage({ type: "other-site-remove", domain });
  renderOtherSites(status);
  setOtherStatus(`Removed ${domain}.`);
}

function onAddOtherSite() {
  const raw = $("otherSiteInput").value;
  startOtherSiteGrant(raw).then((ok) => {
    if (ok) $("otherSiteInput").value = "";
  });
}

$("addOtherSite").addEventListener("click", onAddOtherSite);

$("otherSiteInput").addEventListener("keydown", (e) => {
  if (e.key !== "Enter") return;
  e.preventDefault();
  onAddOtherSite();
});

load();
refreshOtherSites();
setInterval(refreshQueue, 10_000);
