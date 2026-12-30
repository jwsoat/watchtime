// Shared by the options page and the service worker.
// Opt-in "Other streaming" domains: Chrome optional host permissions, one
// site at a time. Nothing here runs until a function is called, so the
// content-script world can load this file without touching permissions.

const OTHER_SITE_RE = /^(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$/;

// Already covered by dedicated content scripts. Granting them again would
// double-count watch time.
const OTHER_BUILTIN_SITES = [
  "twitch.tv",
  "youtube.com",
  "youtu.be",
  "youtube-nocookie.com",
  "x.com",
  "twitter.com",
  "facebook.com",
  "instagram.com",
  "tiktok.com",
];

function normalizeOtherSite(raw) {
  let s = String(raw || "").trim().toLowerCase();
  s = s.replace(/^[a-z][a-z0-9+.-]*:\/\//, "");
  s = s.split("/")[0].split("?")[0].split("#")[0];
  if (s.includes("@")) s = s.split("@").pop();
  s = s.split(":")[0].replace(/^\.+|\.+$/g, "");
  if (s.startsWith("www.")) s = s.slice(4);
  return s;
}

function isBuiltinOtherSite(domain) {
  return OTHER_BUILTIN_SITES.some((base) => domain === base || domain.endsWith("." + base));
}

function otherSiteError(domain) {
  if (!domain || domain.length > 253 || !OTHER_SITE_RE.test(domain)) {
    return "Enter a domain like nebula.tv";
  }
  if (isBuiltinOtherSite(domain)) {
    return "That site already has its own tracker.";
  }
  return "";
}

function otherSiteOrigins(domain) {
  return [
    `https://${domain}/*`,
    `http://${domain}/*`,
    `https://*.${domain}/*`,
    `http://*.${domain}/*`,
  ];
}

function otherSiteScriptId(domain) {
  const slug = domain.replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "");
  return ("other-site-" + slug).slice(0, 80);
}

// Some opt-in sites play video in a cross-origin iframe on a player host.
// Trilogy (Vimeo OTT) embeds https://embed.vhx.tv/videos/..., and the <video>
// element lives inside that frame, so the site's own permission is not enough:
// the player host needs access too, and the frame credits the embedding site.
const OTHER_PLAYER_HOSTS = {
  "trilogyplus.com": ["embed.vhx.tv"],
};

function otherPlayerHosts(domain) {
  for (const [site, hosts] of Object.entries(OTHER_PLAYER_HOSTS)) {
    if (domain === site || domain.endsWith("." + site)) return hosts.slice();
  }
  return [];
}

function otherPlayerOrigins(domain) {
  const out = [];
  for (const host of otherPlayerHosts(domain)) {
    out.push(`https://${host}/*`, `https://*.${host}/*`);
  }
  return out;
}

// What Add / Grant access asks Chrome for: the site, plus its player hosts.
function otherSitePermissionOrigins(domain) {
  return otherSiteOrigins(domain).concat(otherPlayerOrigins(domain));
}
