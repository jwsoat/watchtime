"""Optional Cloudflare Access JWT verification.

When CF_ACCESS_TEAM_DOMAIN and CF_ACCESS_AUD are both set, a request is
treated as authenticated if it carries a valid Access JWT in the
Cf-Access-Jwt-Assertion header or the CF_Authorization cookie.

Interactive browser logins include an email claim. Service Token and
Gateway JWTs carry common_name (the client id) and no email. Verification
checks signature, iss, aud, and exp only — email is never required.

CF_ACCESS_AUD is read from the environment on every check so recreating
the Access application (which issues a new AUD tag) only needs an env
update.
"""
from __future__ import annotations

import json
import os
import threading
import time
import urllib.request
from typing import Optional

import jwt
from jwt.algorithms import RSAAlgorithm

JWKS_TTL_SECONDS = 3600
_HTTP_TIMEOUT = 10

_lock = threading.Lock()
_cache = {"keys": {}, "fetched_at": 0.0, "url": ""}


def reset_cache():
    with _lock:
        _cache["keys"] = {}
        _cache["fetched_at"] = 0.0
        _cache["url"] = ""


def team_domain() -> str:
    raw = (os.environ.get("CF_ACCESS_TEAM_DOMAIN") or "").strip().rstrip("/")
    if not raw:
        return ""
    if not raw.startswith("http://") and not raw.startswith("https://"):
        raw = "https://" + raw
    return raw


def audience() -> str:
    return (os.environ.get("CF_ACCESS_AUD") or "").strip()


def enabled() -> bool:
    return bool(team_domain() and audience())


def _download_jwks(url: str) -> dict:
    req = urllib.request.Request(url, headers={"Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=_HTTP_TIMEOUT) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _jwks_url() -> str:
    return f"{team_domain()}/cdn-cgi/access/certs"


def _parse_keys(payload: dict) -> dict:
    keys = {}
    for item in payload.get("keys") or []:
        kid = item.get("kid")
        if not kid:
            continue
        keys[kid] = RSAAlgorithm.from_jwk(json.dumps(item))
    return keys


def _load_keys(force: bool = False) -> dict:
    url = _jwks_url()
    now = time.time()
    with _lock:
        fresh = (
            not force
            and _cache["url"] == url
            and _cache["keys"]
            and (now - _cache["fetched_at"]) < JWKS_TTL_SECONDS
        )
        if fresh:
            return dict(_cache["keys"])
    payload = _download_jwks(url)
    keys = _parse_keys(payload)
    with _lock:
        _cache["keys"] = keys
        _cache["fetched_at"] = time.time()
        _cache["url"] = url
        return dict(keys)


def _public_key_for(kid: Optional[str]):
    keys = _load_keys()
    if kid and kid in keys:
        return keys[kid]
    keys = _load_keys(force=True)
    if kid:
        return keys.get(kid)
    if len(keys) == 1:
        return next(iter(keys.values()))
    return None


def verify_token(token: str) -> bool:
    if not token or not enabled():
        return False
    try:
        header = jwt.get_unverified_header(token)
    except jwt.PyJWTError:
        return False
    kid = header.get("kid")
    try:
        key = _public_key_for(kid)
    except Exception:
        return False
    if key is None:
        return False
    try:
        jwt.decode(
            token,
            key=key,
            algorithms=["RS256"],
            audience=audience(),
            issuer=team_domain(),
            options={"require": ["exp", "iss", "aud"]},
        )
        return True
    except jwt.PyJWTError:
        return False


def token_from_request(request) -> str:
    header = request.headers.get("cf-access-jwt-assertion") or ""
    if header.strip():
        return header.strip()
    cookie = request.cookies.get("CF_Authorization") or ""
    return cookie.strip()


def request_authenticated(request) -> bool:
    if not enabled():
        return False
    token = token_from_request(request)
    if not token:
        return False
    return verify_token(token)
