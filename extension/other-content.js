// Generic watch-time detector for opt-in sites (Nebula, Trilogy, …).
// Injected only after Chrome grants that site's host permission.
// One heartbeat per qualifying <video> in this document, including open
// shadow roots. Same-origin and cross-origin iframes are separate documents:
// with allFrames, the frame that actually contains the element reports it,
// so a player in an iframe is not also counted by the parent.
// Cross-origin embeds (a YouTube iframe on the page) are out of reach unless
// that origin was opted in on its own.

if (globalThis.__watchtimeOtherInstalled) {
  // Already running in this document. A grant injects into open tabs, and a
  // later sync must not start a second timer in the same isolated world.
} else {
globalThis.__watchtimeOtherInstalled = true;

const HEARTBEAT_MS = 10 * 1000;
const IDLE_THRESHOLD_MS = 5 * 60 * 1000;
const MIN_WIDTH = 280;
const MIN_HEIGHT = 160;
// Ads and hover-previews are almost always under this. Live streams report
// Infinity and are kept. Unknown duration (NaN) is kept when the picture is
// large and unmuted — the next ticks drop it if it turns out to be a bumper.
const MIN_DURATION_S = 20;

let lastActivity = Date.now();
["mousemove", "keydown", "click", "wheel", "touchstart"].forEach((evt) => {
  window.addEventListener(evt, () => { lastActivity = Date.now(); }, { passive: true });
});

function clip(value, max) {
  if (value == null) return null;
  const text = String(value).replace(/\s+/g, " ").trim();
  if (!text) return null;
  return text.slice(0, max);
}

function siteDomain() {
  let host;
  try {
    host = window.top.location.hostname;
  } catch (e) {
    host = location.hostname;
  }
  host = String(host || "").toLowerCase().replace(/\.$/, "");
  if (host.startsWith("www.")) host = host.slice(4);
  return host;
}

function pageDocument() {
  try {
    if (window.top.document) return window.top.document;
  } catch (e) {}
  return document;
}

function pagePath() {
  try {
    return String(window.top.location.pathname || "/").slice(0, 128);
  } catch (e) {
    return String(location.pathname || "/").slice(0, 128);
  }
}

function metaContent(doc, name) {
  try {
    const el = doc.querySelector(
      `meta[property="${name}"], meta[name="${name}"]`
    );
    return el?.content ? clip(el.content, 512) : null;
  } catch (e) {
    return null;
  }
}

function authorName(author) {
  if (!author) return null;
  if (typeof author === "string") {
    const text = author.trim();
    if (!text || /^https?:/i.test(text)) return null;
    return clip(text, 128);
  }
  if (Array.isArray(author)) {
    for (const item of author) {
      const name = authorName(item);
      if (name) return name;
    }
    return null;
  }
  if (typeof author === "object") return authorName(author.name);
  return null;
}

const VIDEO_TYPES = new Set([
  "videoobject", "movie", "tvepisode", "episode", "clip", "tvseries",
]);

function findJsonLdAuthor(node, depth) {
  if (node == null || depth > 8) return null;
  if (Array.isArray(node)) {
    for (const item of node) {
      const found = findJsonLdAuthor(item, depth + 1);
      if (found) return found;
    }
    return null;
  }
  if (typeof node !== "object") return null;
  const rawType = node["@type"];
  const types = (Array.isArray(rawType) ? rawType : [rawType])
    .map((t) => String(t || "").toLowerCase());
  if (types.some((t) => VIDEO_TYPES.has(t))) {
    const name = authorName(node.author) || authorName(node.creator)
      || authorName(node.actor) || authorName(node.director);
    if (name) return name;
  }
  if (node["@graph"]) return findJsonLdAuthor(node["@graph"], depth + 1);
  return null;
}

function jsonLdAuthor(doc) {
  let scripts;
  try {
    scripts = doc.querySelectorAll('script[type="application/ld+json"]');
  } catch (e) {
    return null;
  }
  for (const script of scripts) {
    const raw = script.textContent || "";
    if (!raw || raw.length > 100000) continue;
    try {
      const name = findJsonLdAuthor(JSON.parse(raw), 0);
      if (name) return name;
    } catch (e) {}
  }
  return null;
}

function pickTitle(doc, siteName) {
  const og = metaContent(doc, "og:title") || metaContent(doc, "twitter:title");
  if (og) return og;
  let title = doc.title || "";
  if (siteName && title) {
    const parts = title.split(/\s+[|\-—–]\s+/);
    if (parts.length > 1) {
      const kept = parts.filter(
        (part) => part.trim().toLowerCase() !== siteName.trim().toLowerCase()
      );
      if (kept.length) title = kept.join(" - ");
    }
  }
  return clip(title, 512);
}

function pickCreator(doc, host) {
  const fromLd = jsonLdAuthor(doc);
  if (fromLd) return fromLd;
  const author = metaContent(doc, "author") || metaContent(doc, "article:author");
  if (author && !/^https?:/i.test(author)) return clip(author, 128);
  // og:site_name is usually the product ("Nebula"), which is the domain, not
  // a creator. Use it only when it doesn't just repeat the host label.
  const siteName = metaContent(doc, "og:site_name");
  if (!siteName) return null;
  const hostLabel = host.split(".")[0] || "";
  const folded = siteName.toLowerCase().replace(/[^a-z0-9]/g, "");
  if (!folded || folded === hostLabel.toLowerCase()) return null;
  return clip(siteName, 128);
}

function collectVideos(root, out, seen) {
  if (!root || seen.has(root)) return;
  seen.add(root);
  let videos;
  let all;
  try {
    videos = root.querySelectorAll ? root.querySelectorAll("video") : [];
  } catch (e) {
    videos = [];
  }
  for (const video of videos) out.push(video);
  try {
    all = root.querySelectorAll ? root.querySelectorAll("*") : [];
  } catch (e) {
    all = [];
  }
  for (const el of all) {
    if (el.shadowRoot) collectVideos(el.shadowRoot, out, seen);
  }
}

function isQualifying(video) {
  if (!video || video.paused || video.ended || video.readyState < 2) return false;
  // Muted / silent clips are previews and ads. A real watch is unmuted.
  if (video.muted || video.volume === 0) return false;
  const duration = video.duration;
  if (Number.isFinite(duration) && duration > 0 && duration < MIN_DURATION_S) return false;
  const rect = video.getBoundingClientRect();
  if (rect.width < MIN_WIDTH || rect.height < MIN_HEIGHT) return false;
  const viewW = window.innerWidth || 0;
  const viewH = window.innerHeight || 0;
  const visibleW = Math.max(0, Math.min(rect.right, viewW) - Math.max(rect.left, 0));
  const visibleH = Math.max(0, Math.min(rect.bottom, viewH) - Math.max(rect.top, 0));
  if (visibleW < MIN_WIDTH * 0.6 || visibleH < MIN_HEIGHT * 0.6) return false;
  // A small iframe is a card or an ad slot, not the thing being watched.
  if (window.top !== window && (window.innerWidth < 320 || window.innerHeight < 180)) {
    return false;
  }
  return true;
}

function bestVideo() {
  const videos = [];
  collectVideos(document, videos, new Set());
  let best = null;
  let bestArea = 0;
  for (const video of videos) {
    if (!isQualifying(video)) continue;
    const rect = video.getBoundingClientRect();
    const area = rect.width * rect.height;
    if (area > bestArea) {
      bestArea = area;
      best = video;
    }
  }
  return best;
}

let tickInterval = null;
let firstTick = null;

function stopTicking() {
  if (tickInterval) { clearInterval(tickInterval); tickInterval = null; }
  if (firstTick) { clearTimeout(firstTick); firstTick = null; }
}

function tick() {
  if (!chrome.runtime?.id) { stopTicking(); return; }
  if (document.visibilityState !== "visible") return;
  if (!bestVideo()) return;

  const domain = siteDomain();
  if (!domain || domain.indexOf(".") === -1) return;

  const doc = pageDocument();
  const siteName = metaContent(doc, "og:site_name");
  const creator = pickCreator(doc, domain);
  const title = pickTitle(doc, siteName);
  const idle = Date.now() - lastActivity > IDLE_THRESHOLD_MS;

  const heartbeat = {
    ts: Math.floor(Date.now() / 1000),
    platform: "other",
    channel: creator || domain,
    title,
    video_id: pagePath(),
    state: idle ? "passive" : "active",
    tab_visible: true,
    media_user: null,
    display_name: creator,
    site: domain,
  };

  try {
    chrome.runtime.sendMessage({ type: "heartbeat", payload: heartbeat });
  } catch (e) {
    stopTicking();
  }
}

tickInterval = setInterval(tick, HEARTBEAT_MS);
firstTick = setTimeout(tick, 5000);
}
