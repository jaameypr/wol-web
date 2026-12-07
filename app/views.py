"""Routen: Login/Logout, Hauptseite, Wake- und Status-API, Healthcheck."""

from __future__ import annotations

import functools
import logging

from flask import Blueprint, current_app, g, jsonify, redirect, render_template, request, session, url_for

from .hashpw import fingerprint, verify_password
from .security import client_ip, csrf_valid, get_csrf_token, rotate_csrf_token
from .status import is_online
from .wol import send_magic_packet

log = logging.getLogger("wol")

bp = Blueprint("views", __name__)

MSG_WRONG_PASSWORD = "Falsches Passwort."
MSG_LOCKED = "Zu viele Fehlversuche. Bitte in 15 Minuten erneut versuchen."
MSG_CSRF = "CSRF-Prüfung fehlgeschlagen. Bitte erneut versuchen."
MSG_NOT_LOGGED_IN = "Nicht angemeldet"
MSG_WAKE_THROTTLED = "Bitte 10 Sekunden warten, bevor erneut geweckt wird."
MSG_WAKE_FAILED = "Das Magic Packet konnte nicht gesendet werden. Details stehen im Server-Log."


def _wol():
    return current_app.extensions["wol"]


def _is_api() -> bool:
    return request.path.startswith("/api/")


def is_authenticated() -> bool:
    """Gültige Session (mit aktuellem Hash-Fingerabdruck) oder gültiges Cloudflare-Access-JWT."""
    if "wol_auth" not in g:
        wol = _wol()
        ok = False
        if session.get("auth") is True:
            if session.get("fp") == fingerprint(wol.config.password_hash):
                ok = True
            else:
                session.clear()  # Passwort wurde geändert: alte Session verwerfen
        if not ok:
            ok = wol.access.enabled and wol.access.verify(request) is not None
        g.wol_auth = ok
    return g.wol_auth


def login_required(view):
    @functools.wraps(view)
    def wrapper(*args, **kwargs):
        if not is_authenticated():
            if _is_api():
                return jsonify(error=MSG_NOT_LOGGED_IN), 401
            return redirect(url_for("views.login"))
        return view(*args, **kwargs)

    return wrapper


@bp.before_request
def require_csrf():
    if request.method != "POST":
        return None
    if _is_api() and not is_authenticated():
        return None  # login_required antwortet mit 401
    if not csrf_valid(session, request):
        return _csrf_failed()
    return None


def _csrf_failed():
    if _is_api():
        return jsonify(error=MSG_CSRF), 403
    return _render_login(MSG_CSRF, 403)


@bp.after_request
def no_store(response):
    response.headers.setdefault("Cache-Control", "no-store")
    return response


def _render_login(error: str | None = None, status: int = 200):
    return (
        render_template(
            "login.html",
            device_name=_wol().config.device_name,
            csrf_token=get_csrf_token(session),
            error=error,
        ),
        status,
    )


# ---------------------------------------------------------------- Routen


@bp.get("/healthz")
def healthz():
    return jsonify(status="ok")


@bp.get("/login")
def login():
    if is_authenticated():
        return redirect(url_for("views.index"))
    return _render_login()


@bp.post("/login")
def login_post():
    wol = _wol()
    ip = client_ip(request)
    # Atomar prüfen und vormerken; ein erfolgreicher Login setzt den Zähler zurück,
    # damit zählen effektiv nur Fehlversuche (5 je IP in 15 Minuten, gleitend).
    if not wol.login_limiter.try_acquire(ip):
        log.warning("Login gesperrt (Rate-Limit) für %s", ip)
        return _render_login(MSG_LOCKED, 429)
    if not verify_password(wol.config.password_hash, request.form.get("password", "")):
        log.warning("Fehlgeschlagener Login von %s", ip)
        return _render_login(MSG_WRONG_PASSWORD, 401)

    wol.login_limiter.reset(ip)
    session.clear()
    session.permanent = True
    session["auth"] = True
    session["fp"] = fingerprint(wol.config.password_hash)
    rotate_csrf_token(session)
    log.info("Erfolgreicher Login von %s", ip)
    return redirect(url_for("views.index"))


@bp.post("/logout")
def logout():
    session.clear()
    return redirect(url_for("views.login"))


@bp.get("/")
@login_required
def index():
    cfg = _wol().config
    return render_template(
        "index.html",
        device_name=cfg.device_name,
        csrf_token=get_csrf_token(session),
        status_enabled=bool(cfg.target_ip),
    )


@bp.post("/api/wake")
@login_required
def api_wake():
    wol = _wol()
    cfg = wol.config
    ip = client_ip(request)
    if not wol.wake_limiter.try_acquire("wake"):
        log.info("Wecken abgelehnt (Rate-Limit) – Anfrage von %s", ip)
        return jsonify(error=MSG_WAKE_THROTTLED), 429
    try:
        send_magic_packet(cfg.target_mac, cfg.broadcast_addr)
    except OSError as exc:
        wol.wake_limiter.reset("wake")  # fehlgeschlagener Versuch blockiert keinen neuen
        log.error("Wake-on-LAN fehlgeschlagen an %s über %s – Anfrage von %s: %s",
                  cfg.target_mac, cfg.broadcast_addr, ip, exc)
        return jsonify(error=MSG_WAKE_FAILED), 500
    log.info("Wake-on-LAN gesendet an %s über %s – Anfrage von %s", cfg.target_mac, cfg.broadcast_addr, ip)
    return jsonify(ok=True)


@bp.get("/api/status")
@login_required
def api_status():
    cfg = _wol().config
    if not cfg.target_ip:
        return jsonify(enabled=False)
    return jsonify(enabled=True, online=is_online(cfg.target_ip, cfg.status_port, timeout=1.0))
