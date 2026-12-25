// Shared dashboard auth. Same-origin fetches send the Cloudflare Access
// cookie automatically; a valid Access JWT is enough for the API, so the
// API-key modal is skipped when /auth/status succeeds without a stored key.

const WATCHTIME_STORAGE_KEY = "watchtime_api_key";

function watchtimeApiHeaders(apiKey, extra) {
  const headers = extra ? Object.assign({}, extra) : {};
  if (apiKey) headers["X-API-Key"] = apiKey;
  return headers;
}

async function watchtimeProbeAuth(apiKey) {
  try {
    const res = await fetch("/auth/status", { headers: watchtimeApiHeaders(apiKey) });
    return res.ok;
  } catch (err) {
    return false;
  }
}

async function watchtimeStartDashboard(state, hideGate, showGate, boot) {
  if (state.apiKey) {
    hideGate();
    boot();
    return;
  }
  if (await watchtimeProbeAuth(null)) {
    state.cfAccess = true;
    hideGate();
    boot();
    return;
  }
  showGate();
}
