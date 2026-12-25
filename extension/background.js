// Service worker: receive heartbeats, queue them, batch-flush to API.

importScripts("other-sites.js");

const QUEUE_KEY = "hb_queue";
const FLUSH_ALARM = "flush";
const FLUSH_INTERVAL_MINUTES = 0.5;  // 30 seconds — MV3 minimum
const MAX_QUEUE = 5000;

// Recreate alarm if the service worker was evicted and restarted
chrome.alarms.get(FLUSH_ALARM, (alarm) => {
  if (!alarm) chrome.alarms.create(FLUSH_ALARM, { periodInMinutes: FLUSH_INTERVAL_MINUTES });
});

async function getSettings() {
  const {
    apiUrl, apiKey, clientId, cfAccessClientId, cfAccessClientSecret,
  } = await chrome.storage.local.get(
    ["apiUrl", "apiKey", "clientId", "cfAccessClientId", "cfAccessClientSecret"]
  );
  return { apiUrl, apiKey, clientId, cfAccessClientId, cfAccessClientSecret };
}

function watchtimeConfigured(settings) {
  if (!settings.apiUrl) return false;
  if (settings.apiKey) return true;
  return Boolean(settings.cfAccessClientId && settings.cfAccessClientSecret);
}

function watchtimeHeaders(settings, extra) {
  const headers = Object.assign({}, extra || {});
  if (settings.apiKey) headers["X-API-Key"] = settings.apiKey;
  if (settings.cfAccessClientId && settings.cfAccessClientSecret) {
    headers["CF-Access-Client-Id"] = settings.cfAccessClientId;
    headers["CF-Access-Client-Secret"] = settings.cfAccessClientSecret;
  }
  return headers;
}

async function ensureClientId() {
  let { clientId } = await chrome.storage.local.get("clientId");
  if (!clientId) {
    clientId = crypto.randomUUID();
    await chrome.storage.local.set({ clientId });
  }
  return clientId;
}

async function enqueue(hb) {
  const clientId = await ensureClientId();
  hb.client_id = clientId;
  const { [QUEUE_KEY]: queue = [] } = await chrome.storage.local.get(QUEUE_KEY);
  queue.push(hb);
  // Hard cap so we don't grow unbounded if the API is offline for weeks
  if (queue.length > MAX_QUEUE) queue.splice(0, queue.length - MAX_QUEUE);
  await chrome.storage.local.set({ [QUEUE_KEY]: queue });
}

async function flushQueue(queueKey, endpoint) {
  const settings = await getSettings();
  if (!watchtimeConfigured(settings)) return;

  const { [queueKey]: queue = [] } = await chrome.storage.local.get(queueKey);
  if (queue.length === 0) return;

  const batch = queue.slice(0, 500);

  try {
    const res = await fetch(`${settings.apiUrl.replace(/\/$/, "")}${endpoint}`, {
      method: "POST",
      headers: watchtimeHeaders(settings, { "Content-Type": "application/json" }),
      body: JSON.stringify({ heartbeats: batch }),
    });
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const { [queueKey]: latest = [] } = await chrome.storage.local.get(queueKey);
    await chrome.storage.local.set({ [queueKey]: latest.slice(batch.length) });
  } catch (err) {
    console.warn(`[watchtime] flush failed for ${endpoint}:`, err.message);
  }
}

async function flush() {
  await flushQueue(QUEUE_KEY, "/heartbeats");
  await flushQueue("yt_queue", "/youtube/heartbeats");
  await flushQueue("media_queue", "/media/heartbeats");
  try {
    await syncOtherSites();
  } catch (err) {
    console.warn("[watchtime] other-sites sync failed:", err && err.message);
  }
}

async function enqueueYoutube(hb) {
  const clientId = await ensureClientId();
  hb.client_id = clientId;
  const { yt_queue: queue = [] } = await chrome.storage.local.get("yt_queue");
  queue.push(hb);
  if (queue.length > MAX_QUEUE) queue.splice(0, queue.length - MAX_QUEUE);
  await chrome.storage.local.set({ yt_queue: queue });
}

// Generic queue for the additional video sources (x, facebook, instagram).
// Each heartbeat keeps its own `platform` field so the backend can route it.
async function enqueueMedia(hb) {
  const clientId = await ensureClientId();
  hb.client_id = clientId;
  const { media_queue: queue = [] } = await chrome.storage.local.get("media_queue");
  queue.push(hb);
  if (queue.length > MAX_QUEUE) queue.splice(0, queue.length - MAX_QUEUE);
  await chrome.storage.local.set({ media_queue: queue });
}

const MEDIA_PLATFORMS = new Set(["x", "facebook", "instagram", "tiktok", "other"]);

function otherApiBase() {
  return getSettings().then((settings) => {
    if (!watchtimeConfigured(settings)) return null;
    return { url: settings.apiUrl.replace(/\/$/, ""), settings };
  });
}

async function otherApi(method, path, body) {
  const api = await otherApiBase();
  if (!api) return null;
  try {
    const res = await fetch(`${api.url}${path}`, {
      method,
      headers: watchtimeHeaders(api.settings, { "Content-Type": "application/json" }),
      body: body ? JSON.stringify(body) : undefined,
    });
    if (method === "DELETE" && res.status === 404) return { ok: true };
    if (!res.ok) return null;
    if (res.status === 204) return {};
    return await res.json();
  } catch (err) {
    return null;
  }
}

async function injectOpenTabs(domain) {
  // registerContentScripts only runs on the next navigation. Tabs already
  // open on this site stay invisible to the tracker until we inject.
  let tabs = [];
  try {
    tabs = await chrome.tabs.query({ url: otherSiteOrigins(domain) });
  } catch (err) {
    return;
  }
  await Promise.all(tabs.map(async (tab) => {
    if (tab.id == null) return;
    try {
      await chrome.scripting.executeScript({
        target: { tabId: tab.id, allFrames: true },
        files: ["other-content.js"],
      });
    } catch (err) {
      console.warn("[watchtime] could not inject", domain, err && err.message);
    }
  }));
}

async function activateOtherSite(domain, { inject = false } = {}) {
  const id = otherSiteScriptId(domain);
  let registered = false;
  try {
    const existing = await chrome.scripting.getRegisteredContentScripts({ ids: [id] });
    registered = !!(existing && existing.length);
  } catch (err) {}
  if (!registered) {
    await registerOtherScript(domain);
    inject = true;
  }
  if (inject) await injectOpenTabs(domain);
}

async function registerOtherScript(domain) {
  const id = otherSiteScriptId(domain);
  try {
    await chrome.scripting.unregisterContentScripts({ ids: [id] });
  } catch (err) {}
  const spec = {
    id,
    matches: otherSiteOrigins(domain),
    js: ["other-content.js"],
    runAt: "document_idle",
    allFrames: true,
    persistAcrossSessions: true,
  };
  try {
    await chrome.scripting.registerContentScripts([spec]);
  } catch (err) {
    delete spec.persistAcrossSessions;
    await chrome.scripting.registerContentScripts([spec]);
  }
}

async function dropOtherSite(domain) {
  try {
    await chrome.permissions.remove({ origins: otherSiteOrigins(domain) });
  } catch (err) {}
  try {
    await chrome.scripting.unregisterContentScripts({ ids: [otherSiteScriptId(domain)] });
  } catch (err) {}
}

async function otherSitesGranted(domain) {
  try {
    return await chrome.permissions.contains({ origins: otherSiteOrigins(domain) });
  } catch (err) {
    return false;
  }
}

async function loadOtherSiteState() {
  const stored = await chrome.storage.local.get([
    "otherSites", "otherPendingDelete", "otherPendingGrant",
  ]);
  return {
    sites: Array.isArray(stored.otherSites) ? stored.otherSites : [],
    pendingDelete: Array.isArray(stored.otherPendingDelete) ? stored.otherPendingDelete : [],
    pendingGrant: Array.isArray(stored.otherPendingGrant) ? stored.otherPendingGrant : [],
  };
}

async function syncOtherSites(opts = {}) {
  let { sites, pendingDelete, pendingGrant } = await loadOtherSiteState();
  const injectNow = new Set();
  if (opts.grant) {
    const clean = normalizeOtherSite(opts.grant);
    if (!otherSiteError(clean)) {
      sites = sites.filter((s) => s.domain !== clean);
      sites.push({ domain: clean, synced: false });
      pendingGrant = pendingGrant.filter((d) => d !== clean);
      pendingDelete = pendingDelete.filter((d) => d !== clean);
      injectNow.add(clean);
    }
  }
  if (opts.needsGrant) {
    const clean = normalizeOtherSite(opts.needsGrant);
    if (!otherSiteError(clean)) {
      sites = sites.filter((s) => s.domain !== clean);
      if (!pendingGrant.includes(clean)) pendingGrant.push(clean);
      pendingDelete = pendingDelete.filter((d) => d !== clean);
    }
  }
  const api = await otherApiBase();

  if (api) {
    const stillDeleting = [];
    for (const domain of pendingDelete) {
      const res = await otherApi("DELETE", `/settings/other-sites/${encodeURIComponent(domain)}`);
      if (res) sites = sites.filter((s) => s.domain !== domain);
      else stillDeleting.push(domain);
    }
    pendingDelete = stillDeleting;
    sites = sites.filter((s) => !pendingDelete.includes(s.domain));

    const remote = await otherApi("GET", "/settings/other-sites");
    if (remote && Array.isArray(remote.sites)) {
      const remoteSet = new Set(remote.sites.map((s) => s.domain));
      for (const entry of sites) {
        if (!entry.synced) {
          const posted = await otherApi("POST", "/settings/other-sites", { domain: entry.domain });
          entry.synced = Boolean(posted && posted.domain);
          if (entry.synced) remoteSet.add(entry.domain);
        }
      }
      const kept = [];
      for (const entry of sites) {
        // A site we already told the API about, that the API no longer lists,
        // was removed on the dashboard. Drop the Chrome permission.
        if (entry.synced && !remoteSet.has(entry.domain)) {
          await dropOtherSite(entry.domain);
          continue;
        }
        kept.push(entry);
      }
      sites = kept;
    }
  }

  const stillPending = [];
  for (const domain of pendingGrant) {
    if (pendingDelete.includes(domain) || sites.some((s) => s.domain === domain)) continue;
    if (await otherSitesGranted(domain)) {
      sites.push({ domain, synced: false });
      injectNow.add(domain);
    } else {
      stillPending.push(domain);
    }
  }
  pendingGrant = stillPending;

  const stillGranted = [];
  for (const entry of sites) {
    if (!(await otherSitesGranted(entry.domain))) {
      // Permission was denied, dismissed, or removed. Keep the row so the
      // options page can offer Grant access again. The server list is separate.
      if (!pendingGrant.includes(entry.domain) && !pendingDelete.includes(entry.domain)) {
        pendingGrant.push(entry.domain);
      }
      try {
        await chrome.scripting.unregisterContentScripts({ ids: [otherSiteScriptId(entry.domain)] });
      } catch (err) {}
      continue;
    }
    try {
      await activateOtherSite(entry.domain, { inject: injectNow.has(entry.domain) });
    } catch (err) {
      console.warn("[watchtime] could not register", entry.domain, err && err.message);
    }
    stillGranted.push(entry);
  }
  sites = stillGranted;
  await chrome.storage.local.set({
    otherSites: sites,
    otherPendingDelete: pendingDelete,
    otherPendingGrant: pendingGrant,
  });

  const pending = pendingGrant.filter(
    (domain) => !pendingDelete.includes(domain) && !sites.some((s) => s.domain === domain)
  );
  if (api) {
    const remote = await otherApi("GET", "/settings/other-sites");
    if (remote && Array.isArray(remote.sites)) {
      const tracked = new Set(sites.map((s) => s.domain));
      for (const domain of remote.sites.map((s) => s.domain)) {
        if (!tracked.has(domain) && !pendingDelete.includes(domain) && !pending.includes(domain)) {
          pending.push(domain);
        }
      }
    }
  }
  return { tracked: sites.map((s) => s.domain), pending };
}

async function rememberOtherSite(domain) {
  return syncOtherSites({ grant: domain });
}

async function noteOtherSiteNeedsGrant(domain) {
  return syncOtherSites({ needsGrant: domain });
}

async function forgetOtherSite(domain) {
  const clean = normalizeOtherSite(domain);
  await dropOtherSite(clean);
  const { sites, pendingDelete, pendingGrant } = await loadOtherSiteState();
  const nextDelete = pendingDelete.includes(clean) ? pendingDelete : pendingDelete.concat(clean);
  await chrome.storage.local.set({
    otherSites: sites.filter((s) => s.domain !== clean),
    otherPendingDelete: nextDelete,
    otherPendingGrant: pendingGrant.filter((d) => d !== clean),
  });
  return syncOtherSites();
}

chrome.runtime.onMessage.addListener((msg, _sender, sendResponse) => {
  if (msg?.type === "other-sites-sync") {
    syncOtherSites().then(sendResponse);
    return true;
  }
  if (msg?.type === "other-site-granted") {
    rememberOtherSite(msg.domain).then(sendResponse);
    return true;
  }
  if (msg?.type === "other-site-needs-grant") {
    noteOtherSiteNeedsGrant(msg.domain).then(sendResponse);
    return true;
  }
  if (msg?.type === "other-site-remove") {
    forgetOtherSite(msg.domain).then(sendResponse);
    return true;
  }
  if (msg?.type === "heartbeat") {
    const { platform } = msg.payload;
    if (platform === "youtube") {
      const { platform: _p, ...hb } = msg.payload;
      enqueueYoutube(hb).then(() => sendResponse({ ok: true }));
    } else if (MEDIA_PLATFORMS.has(platform)) {
      // Keep `platform` in the payload — the /media endpoint needs it.
      enqueueMedia({ ...msg.payload }).then(() => sendResponse({ ok: true }));
    } else {
      const { platform: _p, ...hb } = msg.payload;
      enqueue(hb).then(() => sendResponse({ ok: true }));
    }
    return true;
  }
});

chrome.action.onClicked.addListener(() => {
  chrome.runtime.openOptionsPage();
});

chrome.runtime.onInstalled.addListener(() => {
  chrome.alarms.create(FLUSH_ALARM, {
    periodInMinutes: FLUSH_INTERVAL_MINUTES,
  });
  syncOtherSites().catch(() => {});
});

chrome.runtime.onStartup.addListener(() => {
  chrome.alarms.create(FLUSH_ALARM, {
    periodInMinutes: FLUSH_INTERVAL_MINUTES,
  });
  syncOtherSites().catch(() => {});
});

chrome.alarms.onAlarm.addListener((alarm) => {
  if (alarm.name === FLUSH_ALARM) flush();
});
