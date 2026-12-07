"""Sicherheitsbausteine: Client-IP, Rate-Limiter, CSRF, Security-Header, Cloudflare-Access-JWT."""

from __future__ import annotations

import hmac
import json
import logging
import secrets
import threading
import time
import urllib.request
from collections import deque
from collections.abc import Callable, MutableMapping

import jwt

log = logging.getLogger("wol")

# ---------------------------------------------------------------- Client-IP


def client_ip(request) -> str:
    """IP des Aufrufers: ``CF-Connecting-IP`` (vom Tunnel gesetzt), sonst ``remote_addr``."""
    return request.headers.get("CF-Connecting-IP", "").strip() or request.remote_addr or "unbekannt"


# ---------------------------------------------------------------- Rate-Limiter


class RateLimiter:
    """Gleitendes Fenster: höchstens ``max_attempts`` Einträge je Schlüssel in ``window_seconds``.

    Alles liegt im Arbeitsspeicher dieses Prozesses (gunicorn läuft mit genau einem Worker).
    """

    def __init__(self, max_attempts: int, window_seconds: float, clock: Callable[[], float] = time.monotonic):
        self.max_attempts = max_attempts
        self.window_seconds = window_seconds
        self._clock = clock
        self._hits: dict[str, deque[float]] = {}
        self._lock = threading.Lock()
        self._last_sweep = clock()

    def _prune(self, key: str, now: float) -> deque[float] | None:
        hits = self._hits.get(key)
        if hits is None:
            return None
        while hits and now - hits[0] >= self.window_seconds:
            hits.popleft()
        if not hits:
            del self._hits[key]
            return None
        return hits

    def _sweep(self, now: float) -> None:
        # Einmal je Fenster alle Schlüssel aufräumen, damit Einträge längst
        # verschwundener IPs den Speicher nicht dauerhaft belegen.
        if now - self._last_sweep < self.window_seconds:
            return
        self._last_sweep = now
        for key in list(self._hits):
            self._prune(key, now)

    def _count(self, key: str, now: float) -> int:
        self._sweep(now)
        hits = self._prune(key, now)
        return len(hits) if hits else 0

    def is_blocked(self, key: str) -> bool:
        with self._lock:
            return self._count(key, self._clock()) >= self.max_attempts

    def record(self, key: str) -> None:
        with self._lock:
            now = self._clock()
            self._count(key, now)
            self._hits.setdefault(key, deque()).append(now)

    def reset(self, key: str) -> None:
        with self._lock:
            self._hits.pop(key, None)

    def try_acquire(self, key: str) -> bool:
        """Atomar: ist noch Platz im Fenster, wird ein Eintrag angelegt und True geliefert."""
        with self._lock:
            now = self._clock()
            if self._count(key, now) >= self.max_attempts:
                return False
            self._hits.setdefault(key, deque()).append(now)
            return True


# ---------------------------------------------------------------- CSRF

CSRF_SESSION_KEY = "csrf"
CSRF_FORM_FIELD = "csrf_token"
CSRF_HEADER = "X-CSRF-Token"


def get_csrf_token(session: MutableMapping) -> str:
    token = session.get(CSRF_SESSION_KEY)
    if not isinstance(token, str) or not token:
        token = secrets.token_urlsafe(32)
        session[CSRF_SESSION_KEY] = token
    return token


def rotate_csrf_token(session: MutableMapping) -> str:
    token = secrets.token_urlsafe(32)
    session[CSRF_SESSION_KEY] = token
    return token


def csrf_valid(session: MutableMapping, request) -> bool:
    """Token aus Formularfeld oder Header muss dem Token in der Session entsprechen."""
    expected = session.get(CSRF_SESSION_KEY)
    if not isinstance(expected, str) or not expected:
        return False
    supplied = request.form.get(CSRF_FORM_FIELD) or request.headers.get(CSRF_HEADER) or ""
    return hmac.compare_digest(expected.encode("utf-8"), supplied.encode("utf-8"))


# ---------------------------------------------------------------- Security-Header

SECURITY_HEADERS = {
    "Content-Security-Policy": "default-src 'self'; frame-ancestors 'none'; base-uri 'self'; form-action 'self'",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
}


def apply_security_headers(response):
    for name, value in SECURITY_HEADERS.items():
        response.headers[name] = value
    return response


# ---------------------------------------------------------------- Cloudflare Access

ACCESS_JWT_HEADER = "Cf-Access-Jwt-Assertion"
ACCESS_EMAIL_HEADER = "Cf-Access-Authenticated-User-Email"

# Mindestabstand zwischen zwei außerplanmäßigen JWKS-Abrufen wegen unbekannter ``kid``.
# Verhindert, dass Tokens mit erfundener ``kid`` bei jeder Anfrage einen Abruf auslösen.
_FORCED_REFRESH_INTERVAL = 60.0


def _default_jwks_fetcher(url: str) -> dict:
    with urllib.request.urlopen(url, timeout=5) as resp:  # noqa: S310 – feste https-URL
        return json.load(resp)


def _normalize_team_host(team_domain: str) -> str:
    host = (team_domain or "").strip().lower()
    for prefix in ("https://", "http://"):
        if host.startswith(prefix):
            host = host[len(prefix) :]
    host = host.split("/", 1)[0]
    if host and "." not in host:
        host += ".cloudflareaccess.com"
    return host


class AccessVerifier:
    """Prüft ``Cf-Access-Jwt-Assertion`` gegen die JWKS des Access-Teams (RS256, aud, iss, exp).

    Der E-Mail-Header allein wird nie ausgewertet.
    """

    def __init__(
        self,
        team_domain: str,
        aud: str,
        allowed_email: str,
        *,
        jwks_fetcher: Callable[[str], dict] | None = None,
        cache_ttl: float = 3600,
        clock: Callable[[], float] = time.monotonic,
    ):
        self.aud = (aud or "").strip()
        self.allowed_email = (allowed_email or "").strip()
        self.team_host = _normalize_team_host(team_domain)
        self.enabled = bool(self.team_host and self.aud and self.allowed_email)
        self.jwks_url = f"https://{self.team_host}/cdn-cgi/access/certs"
        self.issuer = f"https://{self.team_host}"
        self._fetch = jwks_fetcher or _default_jwks_fetcher
        self._cache_ttl = cache_ttl
        self._clock = clock
        self._lock = threading.Lock()
        self._keys: dict[str, dict] = {}
        self._fetched_at: float | None = None
        self._forced_at: float | None = None

    def _refresh(self, now: float) -> None:
        data = self._fetch(self.jwks_url)
        keys = {}
        for jwk in data.get("keys", []):
            if isinstance(jwk, dict) and jwk.get("kid"):
                keys[jwk["kid"]] = jwk
        self._keys = keys
        self._fetched_at = now

    def _jwk_for(self, kid: str) -> dict | None:
        with self._lock:
            now = self._clock()
            if self._fetched_at is None or now - self._fetched_at >= self._cache_ttl:
                self._refresh(now)
            jwk = self._keys.get(kid)
            if jwk is None and (self._forced_at is None or now - self._forced_at >= _FORCED_REFRESH_INTERVAL):
                # Schlüsselrotation bei Cloudflare: genau ein erneuter Abruf.
                self._forced_at = now
                self._refresh(now)
                jwk = self._keys.get(kid)
            return jwk

    def verify(self, request) -> str | None:
        """Gibt die freigegebene E-Mail zurück, wenn das JWT gültig ist, sonst None."""
        if not self.enabled:
            return None
        token = request.headers.get(ACCESS_JWT_HEADER, "").strip()
        if not token:
            return None
        try:
            kid = jwt.get_unverified_header(token).get("kid")
            if not isinstance(kid, str) or not kid:
                log.warning("Cloudflare-Access-JWT abgelehnt: keine kid im Header")
                return None
            jwk = self._jwk_for(kid)
            if jwk is None:
                log.warning("Cloudflare-Access-JWT abgelehnt: unbekannter Schlüssel (kid)")
                return None
            claims = jwt.decode(
                token,
                key=jwt.PyJWK.from_dict(jwk).key,
                algorithms=["RS256"],
                audience=self.aud,
                issuer=self.issuer,
                options={"require": ["exp", "aud", "iss"]},
            )
            email = claims["email"]
        except (jwt.PyJWTError, KeyError, OSError, ValueError, TypeError) as exc:
            log.warning("Cloudflare-Access-JWT abgelehnt: %s: %s", type(exc).__name__, exc)
            return None
        if not isinstance(email, str) or email.strip().lower() != self.allowed_email.lower():
            log.warning("Cloudflare-Access-JWT abgelehnt: E-Mail ist nicht freigegeben")
            return None
        return email
