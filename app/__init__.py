"""Wake-on-LAN-Web-App: Konfiguration aus ENV und App-Factory.

Der Import dieses Pakets hat bewusst keine Seiteneffekte (kein ENV-Zugriff, kein
Logging, keine Ausgabe), weil ``python -m app.hashpw`` es im frisch gebauten Image
ohne Konfiguration importiert. gunicorn startet die App mit ``'app:create_app()'``.
"""

from __future__ import annotations

import ipaddress
import logging
import os
import sys
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import timedelta
from types import SimpleNamespace

from flask import Flask

from .security import AccessVerifier, RateLimiter, apply_security_headers
from .wol import normalize_mac

log = logging.getLogger("wol")


class ConfigError(ValueError):
    """Fehlerhafte oder unvollständige Konfiguration (Meldung enthält nie ein Geheimnis)."""


def _clean(value: str | None) -> str:
    """Trimmt und entfernt ein umschließendes Paar einfacher oder doppelter Anführungszeichen."""
    v = (value or "").strip()
    if len(v) >= 2 and v[0] == v[-1] and v[0] in "'\"":
        v = v[1:-1].strip()
    return v


def _required(env: Mapping[str, str], key: str) -> str:
    value = _clean(env.get(key))
    if not value:
        raise ConfigError(f"{key} fehlt")
    return value


def _int(env: Mapping[str, str], key: str, default: int, minimum: int, maximum: int) -> int:
    raw = _clean(env.get(key))
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        raise ConfigError(f"{key} muss eine ganze Zahl sein (erhalten: {raw!r})") from None
    if not minimum <= value <= maximum:
        raise ConfigError(f"{key} muss zwischen {minimum} und {maximum} liegen (erhalten: {value})")
    return value


@dataclass(frozen=True)
class Config:
    secret_key: str = field(repr=False)
    password_hash: str = field(repr=False)
    target_mac: str
    device_name: str
    target_ip: str
    status_port: int
    broadcast_addr: str
    session_days: int
    access_team_domain: str
    access_aud: str
    allowed_email: str

    @classmethod
    def from_env(cls, env: Mapping[str, str] = os.environ) -> Config:
        secret_key = _required(env, "SECRET_KEY")
        password_hash = _required(env, "PASSWORD_HASH")
        if not password_hash.startswith("$argon2"):
            # Wert bewusst nicht in die Meldung: könnte ein Klartext-Passwort sein.
            raise ConfigError("PASSWORD_HASH ist kein argon2-Hash (erwartet: $argon2id$…, erzeugt von install.sh)")
        try:
            target_mac = normalize_mac(_required(env, "TARGET_MAC"))
        except ValueError as exc:
            if isinstance(exc, ConfigError):
                raise
            raise ConfigError(f"TARGET_MAC ungültig: {exc}") from None

        target_ip = _clean(env.get("TARGET_IP"))
        if target_ip:
            try:
                ipaddress.ip_address(target_ip)
            except ValueError:
                raise ConfigError(f"TARGET_IP ist keine gültige IP-Adresse (erhalten: {target_ip!r})") from None

        broadcast_addr = _clean(env.get("BROADCAST_ADDR")) or "255.255.255.255"
        try:
            ipaddress.IPv4Address(broadcast_addr)
        except ValueError:
            raise ConfigError(
                f"BROADCAST_ADDR ist keine gültige IPv4-Adresse (erhalten: {broadcast_addr!r})"
            ) from None

        return cls(
            secret_key=secret_key,
            password_hash=password_hash,
            target_mac=target_mac,
            device_name=_clean(env.get("DEVICE_NAME")) or "Haupt-PC",
            target_ip=target_ip,
            status_port=_int(env, "STATUS_PORT", 3389, 1, 65535),
            broadcast_addr=broadcast_addr,
            session_days=_int(env, "SESSION_DAYS", 30, 1, 3650),
            access_team_domain=_clean(env.get("ACCESS_TEAM_DOMAIN")),
            access_aud=_clean(env.get("ACCESS_AUD")),
            allowed_email=_clean(env.get("ALLOWED_EMAIL")),
        )


def _configure_logging() -> None:
    if not logging.getLogger().handlers:
        logging.basicConfig(level=logging.INFO, stream=sys.stdout, format="%(asctime)s %(levelname)s %(message)s")
    log.setLevel(logging.INFO)


def create_app(config: Config | None = None, *, testing: bool = False) -> Flask:
    _configure_logging()
    config = config or Config.from_env()

    app = Flask(__name__)
    app.config.update(
        SECRET_KEY=config.secret_key,
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SECURE=not testing,
        SESSION_COOKIE_SAMESITE="Strict",
        PERMANENT_SESSION_LIFETIME=timedelta(days=config.session_days),
        MAX_CONTENT_LENGTH=64 * 1024,
        TESTING=testing,
    )
    app.extensions["wol"] = SimpleNamespace(
        config=config,
        login_limiter=RateLimiter(5, 900),
        wake_limiter=RateLimiter(1, 10),
        access=AccessVerifier(config.access_team_domain, config.access_aud, config.allowed_email),
    )
    app.after_request(apply_security_headers)

    from .views import bp  # spät importiert: ``python -m app.hashpw`` braucht die Routen nicht

    app.register_blueprint(bp)

    if len(config.secret_key) < 32:
        log.warning("SECRET_KEY ist kürzer als 32 Zeichen – bitte mit 'openssl rand -hex 32' erzeugen.")
    return app
