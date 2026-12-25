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

async function ensureOtherScript(domain) {
  const id = otherSiteScriptId(domain);
  try {
    const existing = await chrome.scripting.getRegisteredContentScripts({ ids: [id] });
    if (existing && existing.length) return;
  } catch (err) {}
  await registerOtherScript(domain);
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
  const stored = await chrome.storage.local.get(["otherSites", "otherPendingDelete"]);
  return {
    sites: Array.isArray(stored.otherSites) ? stored.otherSites : [],
    pendingDelete: Array.isArray(stored.otherPendingDelete) ? stored.otherPendingDelete : [],
  };
}

async function syncOtherSites() {
  let { sites, pendingDelete } = await loadOtherSiteState();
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

  const stillGranted = [];
  for (const entry of sites) {
    if (!(await otherSitesGranted(entry.domain))) {
      // Dashboard row can stay; the options page shows Grant access until
      // Chrome has the host permission. Don't delete it from here.
      continue;
    }
    try {
      await ensureOtherScript(entry.domain);
    } catch (err) {
      console.warn("[watchtime] could not register", entry.domain, err && err.message);
    }
    stillGranted.push(entry);
  }
  sites = stillGranted;
  await chrome.storage.local.set({ otherSites: sites, otherPendingDelete: pendingDelete });

  let pending = [];
  if (api) {
    const remote = await otherApi("GET", "/settings/other-sites");
    if (remote && Array.isArray(remote.sites)) {
      const tracked = new Set(sites.map((s) => s.domain));
      pending = remote.sites
        .map((s) => s.domain)
        .filter((domain) => !tracked.has(domain) && !pendingDelete.includes(domain));
    }
  }
  return { tracked: sites.map((s) => s.domain), pending };
}

async function rememberOtherSite(domain) {
  const clean = normalizeOtherSite(domain);
  if (otherSiteError(clean)) return syncOtherSites();
  const { sites, pendingDelete } = await loadOtherSiteState();
  const next = sites.filter((s) => s.domain !== clean);
  next.push({ domain: clean, synced: false });
  await chrome.storage.local.set({
    otherSites: next,
    otherPendingDelete: pendingDelete.filter((d) => d !== clean),
  });
  return syncOtherSites();
}

async function forgetOtherSite(domain) {
  const clean = normalizeOtherSite(domain);
  await dropOtherSite(clean);
  const { sites, pendingDelete } = await loadOtherSiteState();
  const nextDelete = pendingDelete.includes(clean) ? pendingDelete : pendingDelete.concat(clean);
  await chrome.storage.local.set({
    otherSites: sites.filter((s) => s.domain !== clean),
    otherPendingDelete: nextDelete,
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
