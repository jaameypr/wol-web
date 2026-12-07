import time

import flask
import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from jwt.algorithms import RSAAlgorithm

from app.security import (
    ACCESS_EMAIL_HEADER,
    ACCESS_JWT_HEADER,
    CSRF_FORM_FIELD,
    CSRF_HEADER,
    CSRF_SESSION_KEY,
    AccessVerifier,
    RateLimiter,
    apply_security_headers,
    client_ip,
    csrf_valid,
    get_csrf_token,
    rotate_csrf_token,
)

# ---------------------------------------------------------------- Hilfen

KID = "test-kid-1"
_PRIVATE_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
PRIVATE_PEM = _PRIVATE_KEY.private_bytes(
    serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
)
_JWK = RSAAlgorithm.to_jwk(_PRIVATE_KEY.public_key(), as_dict=True)
_JWK["kid"] = KID
JWKS = {"keys": [_JWK]}

_flask_app = flask.Flask(__name__)


def make_token(headers=None, **overrides):
    now = int(time.time())
    claims = {
        "aud": "aud-123",
        "iss": "https://team.cloudflareaccess.com",
        "email": "me@example.com",
        "exp": now + 300,
        "iat": now,
    }
    claims.update(overrides)
    return jwt.encode(claims, PRIVATE_PEM, algorithm="RS256", headers=headers or {"kid": KID})


class Fetcher:
    def __init__(self, jwks=JWKS):
        self.jwks = jwks
        self.urls = []

    def __call__(self, url):
        self.urls.append(url)
        return self.jwks


def make_verifier(fetcher=None):
    return AccessVerifier("team", "aud-123", "me@example.com", jwks_fetcher=fetcher or Fetcher())


def verify_with(verifier, headers):
    with _flask_app.test_request_context(headers=headers):
        return verifier.verify(flask.request)


# ---------------------------------------------------------------- RateLimiter


def test_rate_limiter_blocks_after_max_in_window():
    t = [0.0]
    rl = RateLimiter(5, 900, clock=lambda: t[0])
    for _ in range(5):
        assert not rl.is_blocked("1.2.3.4")
        rl.record("1.2.3.4")
    assert rl.is_blocked("1.2.3.4")
    assert not rl.is_blocked("5.6.7.8")


def test_rate_limiter_sliding_window():
    t = [0.0]
    rl = RateLimiter(5, 900, clock=lambda: t[0])
    for i in range(5):
        t[0] = i * 10
        rl.record("ip")
    t[0] = 899
    assert rl.is_blocked("ip")
    t[0] = 901
    assert not rl.is_blocked("ip")  # erster Versuch (t=0) ist aus dem Fenster


def test_rate_limiter_try_acquire_global_throttle():
    t = [0.0]
    rl = RateLimiter(1, 10, clock=lambda: t[0])
    assert rl.try_acquire("wake") and not rl.try_acquire("wake")
    t[0] = 10.1
    assert rl.try_acquire("wake")


def test_rate_limiter_reset():
    rl = RateLimiter(1, 10)
    rl.record("ip")
    rl.reset("ip")
    assert not rl.is_blocked("ip")


def test_rate_limiter_forgets_stale_keys():
    t = [0.0]
    rl = RateLimiter(5, 900, clock=lambda: t[0])
    for i in range(100):
        rl.record(f"10.0.0.{i}")
    t[0] = 2000
    rl.record("neu")
    assert list(rl._hits) == ["neu"]  # alte IPs wachsen nicht unbegrenzt


# ---------------------------------------------------------------- client_ip


def test_client_ip_prefers_cf_header():
    with _flask_app.test_request_context(
        headers={"CF-Connecting-IP": " 203.0.113.9 "}, environ_base={"REMOTE_ADDR": "127.0.0.1"}
    ):
        assert client_ip(flask.request) == "203.0.113.9"


def test_client_ip_falls_back_to_remote_addr():
    with _flask_app.test_request_context(environ_base={"REMOTE_ADDR": "192.0.2.7"}):
        assert client_ip(flask.request) == "192.0.2.7"


# ---------------------------------------------------------------- CSRF


def test_csrf_constants():
    assert (CSRF_SESSION_KEY, CSRF_FORM_FIELD, CSRF_HEADER) == ("csrf", "csrf_token", "X-CSRF-Token")


def test_csrf_token_stable_and_validates_form_and_header():
    session = {}
    token = get_csrf_token(session)
    assert len(token) >= 32 and get_csrf_token(session) == token and session[CSRF_SESSION_KEY] == token

    with _flask_app.test_request_context(method="POST", data={CSRF_FORM_FIELD: token}):
        assert csrf_valid(session, flask.request) is True
    with _flask_app.test_request_context(method="POST", headers={CSRF_HEADER: token}):
        assert csrf_valid(session, flask.request) is True
    with _flask_app.test_request_context(method="POST", headers={CSRF_HEADER: token + "x"}):
        assert csrf_valid(session, flask.request) is False
    with _flask_app.test_request_context(method="POST", data={CSRF_FORM_FIELD: "ä-nicht-ascii"}):
        assert csrf_valid(session, flask.request) is False
    with _flask_app.test_request_context(method="POST"):
        assert csrf_valid(session, flask.request) is False


def test_csrf_invalid_without_session_token():
    with _flask_app.test_request_context(method="POST", data={CSRF_FORM_FIELD: ""}):
        assert csrf_valid({}, flask.request) is False


def test_rotate_csrf_token_replaces_token():
    session = {}
    old = get_csrf_token(session)
    new = rotate_csrf_token(session)
    assert new != old and session[CSRF_SESSION_KEY] == new


# ---------------------------------------------------------------- Security-Header


def test_security_headers_set():
    resp = apply_security_headers(flask.Response("x"))
    assert resp.headers["Content-Security-Policy"] == (
        "default-src 'self'; frame-ancestors 'none'; base-uri 'self'; form-action 'self'"
    )
    assert resp.headers["X-Frame-Options"] == "DENY"
    assert resp.headers["Referrer-Policy"] == "no-referrer"
    assert resp.headers["X-Content-Type-Options"] == "nosniff"


# ---------------------------------------------------------------- AccessVerifier


def test_access_disabled_when_any_value_missing():
    assert not AccessVerifier("team", "aud", "").enabled
    assert not AccessVerifier("", "aud", "me@example.com").enabled
    assert not AccessVerifier("team", "", "me@example.com").enabled
    assert AccessVerifier("team", "aud", "me@example.com").enabled


def test_access_team_host_normalization():
    assert AccessVerifier("team", "a", "e").team_host == "team.cloudflareaccess.com"
    v = AccessVerifier("https://team.cloudflareaccess.com/", "a", "e")
    assert v.jwks_url == "https://team.cloudflareaccess.com/cdn-cgi/access/certs"
    assert v.issuer == "https://team.cloudflareaccess.com"


def test_access_valid_token_returns_email():
    fetcher = Fetcher()
    assert verify_with(make_verifier(fetcher), {ACCESS_JWT_HEADER: make_token()}) == "me@example.com"
    assert fetcher.urls == ["https://team.cloudflareaccess.com/cdn-cgi/access/certs"]


def test_access_email_compare_is_case_insensitive():
    token = make_token(email="Me@Example.COM")
    assert verify_with(make_verifier(), {ACCESS_JWT_HEADER: token}) == "Me@Example.COM"


def test_access_wrong_aud_rejected():
    assert verify_with(make_verifier(), {ACCESS_JWT_HEADER: make_token(aud="other")}) is None


def test_access_wrong_email_rejected():
    assert verify_with(make_verifier(), {ACCESS_JWT_HEADER: make_token(email="other@example.com")}) is None


def test_access_missing_email_rejected():
    token = make_token()
    claims = jwt.decode(token, options={"verify_signature": False})
    del claims["email"]
    token = jwt.encode(claims, PRIVATE_PEM, algorithm="RS256", headers={"kid": KID})
    assert verify_with(make_verifier(), {ACCESS_JWT_HEADER: token}) is None


def test_access_expired_rejected():
    token = make_token(exp=int(time.time()) - 10)
    assert verify_with(make_verifier(), {ACCESS_JWT_HEADER: token}) is None


def test_access_wrong_issuer_rejected():
    token = make_token(iss="https://evil.cloudflareaccess.com")
    assert verify_with(make_verifier(), {ACCESS_JWT_HEADER: token}) is None


def test_access_foreign_signature_rejected():
    other = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = other.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    )
    now = int(time.time())
    claims = {"aud": "aud-123", "iss": "https://team.cloudflareaccess.com", "email": "me@example.com",
              "exp": now + 300, "iat": now}
    token = jwt.encode(claims, pem, algorithm="RS256", headers={"kid": KID})
    assert verify_with(make_verifier(), {ACCESS_JWT_HEADER: token}) is None


def test_access_hs256_token_rejected():
    now = int(time.time())
    claims = {"aud": "aud-123", "iss": "https://team.cloudflareaccess.com", "email": "me@example.com",
              "exp": now + 300}
    token = jwt.encode(claims, "x" * 32, algorithm="HS256", headers={"kid": KID})
    assert verify_with(make_verifier(), {ACCESS_JWT_HEADER: token}) is None


def test_access_unknown_kid_rejected():
    fetcher = Fetcher()
    token = make_token(headers={"kid": "nope"})
    assert verify_with(make_verifier(fetcher), {ACCESS_JWT_HEADER: token}) is None
    assert len(fetcher.urls) == 2


def test_access_unknown_kid_does_not_refetch_every_request():
    fetcher = Fetcher()
    verifier = make_verifier(fetcher)
    token = make_token(headers={"kid": "nope"})
    for _ in range(5):
        assert verify_with(verifier, {ACCESS_JWT_HEADER: token}) is None
    assert len(fetcher.urls) == 2


def test_access_email_header_only_rejected():
    fetcher = Fetcher()
    assert verify_with(make_verifier(fetcher), {ACCESS_EMAIL_HEADER: "me@example.com"}) is None
    assert fetcher.urls == []


def test_access_garbage_token_rejected():
    assert verify_with(make_verifier(), {ACCESS_JWT_HEADER: "kein.gültiges.jwt"}) is None


def test_access_fetch_error_rejected():
    def broken(url):
        raise OSError("Netzwerk weg")

    assert verify_with(make_verifier(broken), {ACCESS_JWT_HEADER: make_token()}) is None


def test_access_jwks_cached_between_calls():
    fetcher = Fetcher()
    verifier = make_verifier(fetcher)
    assert verify_with(verifier, {ACCESS_JWT_HEADER: make_token()}) == "me@example.com"
    assert verify_with(verifier, {ACCESS_JWT_HEADER: make_token(iat=int(time.time()) - 1)}) == "me@example.com"
    assert len(fetcher.urls) == 1


def test_access_jwks_refetched_after_ttl():
    t = [0.0]
    fetcher = Fetcher()
    verifier = AccessVerifier("team", "aud-123", "me@example.com", jwks_fetcher=fetcher, cache_ttl=3600,
                              clock=lambda: t[0])
    assert verify_with(verifier, {ACCESS_JWT_HEADER: make_token()}) == "me@example.com"
    t[0] = 3601
    assert verify_with(verifier, {ACCESS_JWT_HEADER: make_token()}) == "me@example.com"
    assert len(fetcher.urls) == 2


def test_access_verify_returns_none_when_disabled():
    fetcher = Fetcher()
    verifier = AccessVerifier("team", "aud-123", "", jwks_fetcher=fetcher)
    assert verify_with(verifier, {ACCESS_JWT_HEADER: make_token()}) is None
    assert fetcher.urls == []


def test_access_rejection_does_not_log_token(caplog):
    token = make_token(aud="other")
    with caplog.at_level("DEBUG", logger="wol"):
        assert verify_with(make_verifier(), {ACCESS_JWT_HEADER: token}) is None
    assert caplog.records, "Ablehnungsgrund soll geloggt werden"
    assert token not in caplog.text and token.split(".")[1] not in caplog.text


@pytest.mark.parametrize("domain", ["team", "team.cloudflareaccess.com", "https://team.cloudflareaccess.com/x/y"])
def test_access_issuer_variants(domain):
    verifier = AccessVerifier(domain, "aud-123", "me@example.com", jwks_fetcher=Fetcher())
    assert verify_with(verifier, {ACCESS_JWT_HEADER: make_token()}) == "me@example.com"
