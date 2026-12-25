"""Cloudflare Access JWT auth, API-key compatibility, and CORS."""
import json
import time

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from jwt.algorithms import RSAAlgorithm

import cf_access

TEST_API_KEY = "test-key-12345"

TEAM_DOMAIN = "https://jwsoat.cloudflareaccess.com"
AUD = "test-aud-tag-from-env"
KID = "test-kid-1"
ROTATED_KID = "test-kid-2"


def _rsa_pair():
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    public_key = private_key.public_key()
    return private_key, public_key


def _jwk(public_key, kid):
    data = json.loads(RSAAlgorithm.to_jwk(public_key))
    data["kid"] = kid
    data["use"] = "sig"
    data["alg"] = "RS256"
    return data


@pytest.fixture
def rsa_keys():
    private_key, public_key = _rsa_pair()
    other_private, _ = _rsa_pair()
    return {
        "private": private_key,
        "public": public_key,
        "other_private": other_private,
        "jwk": _jwk(public_key, KID),
    }


@pytest.fixture
def cf_enabled(monkeypatch, rsa_keys):
    monkeypatch.setenv("CF_ACCESS_TEAM_DOMAIN", TEAM_DOMAIN)
    monkeypatch.setenv("CF_ACCESS_AUD", AUD)
    cf_access.reset_cache()

    def _download(url):
        assert url == f"{TEAM_DOMAIN}/cdn-cgi/access/certs"
        return {"keys": [rsa_keys["jwk"]]}

    monkeypatch.setattr(cf_access, "_download_jwks", _download)
    yield rsa_keys
    cf_access.reset_cache()


def _user_claims(**overrides):
    now = int(time.time())
    claims = {
        "aud": [AUD],
        "email": "dylan@example.com",
        "exp": now + 600,
        "iat": now,
        "nbf": now - 5,
        "iss": TEAM_DOMAIN,
        "sub": "user-sub",
        "type": "app",
    }
    claims.update(overrides)
    return claims


def _service_claims(**overrides):
    now = int(time.time())
    claims = {
        "aud": [AUD],
        "common_name": "88bf3b6d86161464f6509f7219099e57.access",
        "exp": now + 600,
        "iat": now,
        "nbf": now - 5,
        "iss": TEAM_DOMAIN,
        "sub": "",
        "type": "app",
    }
    claims.update(overrides)
    return claims


def _sign(private_key, claims, kid=KID):
    return jwt.encode(claims, private_key, algorithm="RS256", headers={"kid": kid})


def test_header_jwt_authenticates_without_api_key(client, cf_enabled):
    token = _sign(cf_enabled["private"], _user_claims())
    res = client.get("/stats/users", headers={"Cf-Access-Jwt-Assertion": token})
    assert res.status_code == 200


def test_cookie_jwt_authenticates_without_api_key(client, cf_enabled):
    token = _sign(cf_enabled["private"], _user_claims())
    client.cookies.set("CF_Authorization", token)
    try:
        res = client.get("/stats/users")
        assert res.status_code == 200
    finally:
        client.cookies.clear()


def test_service_token_jwt_without_email_authenticates(client, cf_enabled):
    claims = _service_claims()
    assert "email" not in claims
    token = _sign(cf_enabled["private"], claims)
    res = client.get("/stats/users", headers={"Cf-Access-Jwt-Assertion": token})
    assert res.status_code == 200
    status = client.get("/auth/status", headers={"Cf-Access-Jwt-Assertion": token})
    assert status.status_code == 200
    assert status.json()["method"] == "cloudflare_access"


def test_auth_status_reports_api_key(client, auth_headers):
    res = client.get("/auth/status", headers=auth_headers)
    assert res.status_code == 200
    assert res.json()["method"] == "api_key"


def test_invalid_signature_returns_401(client, cf_enabled):
    token = _sign(cf_enabled["other_private"], _user_claims())
    res = client.get("/stats/users", headers={"Cf-Access-Jwt-Assertion": token})
    assert res.status_code == 401


def test_wrong_aud_returns_401(client, cf_enabled):
    token = _sign(cf_enabled["private"], _user_claims(aud=["some-other-app"]))
    res = client.get("/stats/users", headers={"Cf-Access-Jwt-Assertion": token})
    assert res.status_code == 401


def test_wrong_iss_returns_401(client, cf_enabled):
    token = _sign(
        cf_enabled["private"],
        _user_claims(iss="https://other-team.cloudflareaccess.com"),
    )
    res = client.get("/stats/users", headers={"Cf-Access-Jwt-Assertion": token})
    assert res.status_code == 401


def test_expired_jwt_returns_401(client, cf_enabled):
    now = int(time.time())
    token = _sign(cf_enabled["private"], _user_claims(exp=now - 30, iat=now - 90))
    res = client.get("/stats/users", headers={"Cf-Access-Jwt-Assertion": token})
    assert res.status_code == 401


def test_api_key_still_works_when_cf_access_enabled(client, cf_enabled, auth_headers):
    res = client.get("/stats/users", headers=auth_headers)
    assert res.status_code == 200


def test_cf_jwt_ignored_when_env_unset(client, rsa_keys, monkeypatch):
    monkeypatch.delenv("CF_ACCESS_TEAM_DOMAIN", raising=False)
    monkeypatch.delenv("CF_ACCESS_AUD", raising=False)
    cf_access.reset_cache()
    token = _sign(rsa_keys["private"], _user_claims())
    res = client.get("/stats/users", headers={"Cf-Access-Jwt-Assertion": token})
    assert res.status_code == 401
    ok = client.get("/stats/users", headers={"X-API-Key": TEST_API_KEY})
    assert ok.status_code == 200


def test_missing_auth_still_401(client, cf_enabled):
    res = client.get("/stats/users")
    assert res.status_code == 401


def test_team_domain_without_scheme_is_accepted(client, cf_enabled, monkeypatch):
    monkeypatch.setenv("CF_ACCESS_TEAM_DOMAIN", "jwsoat.cloudflareaccess.com")
    token = _sign(cf_enabled["private"], _user_claims())
    res = client.get("/stats/users", headers={"Cf-Access-Jwt-Assertion": token})
    assert res.status_code == 200


def test_unknown_kid_refreshes_jwks(client, cf_enabled, monkeypatch, rsa_keys):
    rotated_private, rotated_public = _rsa_pair()
    calls = {"n": 0}

    def _download(url):
        calls["n"] += 1
        if calls["n"] == 1:
            return {"keys": [rsa_keys["jwk"]]}
        return {"keys": [rsa_keys["jwk"], _jwk(rotated_public, ROTATED_KID)]}

    monkeypatch.setattr(cf_access, "_download_jwks", _download)
    cf_access.reset_cache()

    first = _sign(rsa_keys["private"], _user_claims())
    assert client.get("/stats/users", headers={"Cf-Access-Jwt-Assertion": first}).status_code == 200

    rotated = _sign(rotated_private, _user_claims(), kid=ROTATED_KID)
    res = client.get("/stats/users", headers={"Cf-Access-Jwt-Assertion": rotated})
    assert res.status_code == 200
    assert calls["n"] >= 2


def test_gdrive_connect_accepts_cf_jwt_instead_of_query_key(client, cf_enabled):
    token = _sign(cf_enabled["private"], _user_claims())
    denied = client.get("/settings/gdrive/connect")
    assert denied.status_code == 401
    res = client.get(
        "/settings/gdrive/connect",
        headers={"Cf-Access-Jwt-Assertion": token},
        follow_redirects=False,
    )
    assert res.status_code != 401


def test_cors_preflight_allows_cf_access_headers(client):
    res = client.options(
        "/stats/users",
        headers={
            "Origin": "https://stats.jwsoat.co.nz",
            "Access-Control-Request-Method": "GET",
            "Access-Control-Request-Headers": (
                "CF-Access-Client-Id, CF-Access-Client-Secret, "
                "Cf-Access-Jwt-Assertion, X-API-Key, Content-Type"
            ),
        },
    )
    assert res.status_code in (200, 204)
    allowed = res.headers.get("access-control-allow-headers", "").lower()
    for header in (
        "cf-access-client-id",
        "cf-access-client-secret",
        "cf-access-jwt-assertion",
        "x-api-key",
        "content-type",
    ):
        assert header in allowed
