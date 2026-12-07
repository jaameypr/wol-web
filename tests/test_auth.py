import re

import pytest
from conftest import HASH, PASSWORD, csrf_from_html, login, make_config

import app.views as views
from app import create_app
from app.hashpw import hash_password
from app.security import ACCESS_EMAIL_HEADER

CSP = "default-src 'self'; frame-ancestors 'none'; base-uri 'self'; form-action 'self'"
ACCESS = dict(access_team_domain="team", access_aud="aud-123", allowed_email="me@example.com")


def api_token(client) -> str:
    """CSRF-Token aus <meta name="csrf-token"> der Hauptseite (nach dem Login rotiert)."""
    html = client.get("/").get_data(as_text=True)
    return re.search(r'name="csrf-token" content="([^"]+)"', html).group(1)


def wake(client, token):
    return client.post("/api/wake", headers={"X-CSRF-Token": token})


@pytest.fixture
def fake_send(monkeypatch):
    calls = []

    def fake(*args, **kwargs):
        calls.append((args, kwargs))
        return 6

    monkeypatch.setattr(views, "send_magic_packet", fake)
    return calls


# ---------------------------------------------------------------- ohne Login


def test_healthz_without_login(client):
    r = client.get("/healthz")
    assert r.status_code == 200 and r.get_json() == {"status": "ok"}


def test_index_redirects_to_login(client):
    r = client.get("/")
    assert r.status_code == 302 and r.headers["Location"].endswith("/login")


def test_api_without_login_is_401_json(client):
    r = client.get("/api/status")
    assert r.status_code == 401 and r.is_json and r.get_json() == {"error": "Nicht angemeldet"}
    r = client.post("/api/wake")
    assert r.status_code == 401 and r.is_json and "error" in r.get_json()


def test_login_page_has_csrf_field_and_sets_session_cookie(client):
    r = client.get("/login")
    html = r.get_data(as_text=True)
    assert r.status_code == 200
    assert re.search(r'<input type="hidden" name="csrf_token" value="[^"]+">', html)
    assert 'name="password"' in html and "Anmelden" in html and "Test-PC" in html
    assert any(c.startswith("session=") for c in r.headers.getlist("Set-Cookie"))


# ---------------------------------------------------------------- Login


def test_login_success_sets_session_and_shows_device(client):
    r = login(client)
    assert r.status_code == 302 and r.headers["Location"] == "/"
    r = client.get("/")
    html = r.get_data(as_text=True)
    assert r.status_code == 200 and "Test-PC" in html
    assert re.search(r'<meta name="csrf-token" content="[^"]+">', html)


def test_login_rotates_csrf_token(client):
    before = csrf_from_html(client.get("/login").get_data(as_text=True))
    client.post("/login", data={"password": PASSWORD, "csrf_token": before})
    assert api_token(client) != before


def test_login_page_redirects_when_logged_in(client):
    login(client)
    r = client.get("/login")
    assert r.status_code == 302 and r.headers["Location"] == "/"


def test_login_wrong_password_401(client, caplog):
    with caplog.at_level("INFO", logger="wol"):
        r = login(client, "falsch", headers={"CF-Connecting-IP": "198.51.100.4"})
    html = r.get_data(as_text=True)
    assert r.status_code == 401 and "Falsches Passwort." in html
    assert re.search(r'name="csrf_token" value="[^"]+"', html)
    assert "Fehlgeschlagener Login von 198.51.100.4" in caplog.text
    assert client.get("/").status_code == 302


def test_login_without_csrf_403(client):
    client.get("/login")
    r = client.post("/login", data={"password": PASSWORD})
    assert r.status_code == 403 and "CSRF-Prüfung fehlgeschlagen" in r.get_data(as_text=True)
    r = client.post("/login", data={"password": PASSWORD, "csrf_token": "falsch"})
    assert r.status_code == 403
    assert client.get("/").status_code == 302


def test_login_locked_after_5_failures(client):
    for _ in range(5):
        assert login(client, "falsch").status_code == 401
    r = login(client, "falsch")
    assert r.status_code == 429 and "Zu viele Fehlversuche" in r.get_data(as_text=True)


def test_login_locked_even_with_correct_password(client, caplog):
    for _ in range(5):
        login(client, "falsch")
    with caplog.at_level("INFO", logger="wol"):
        assert login(client).status_code == 429
    assert "Login gesperrt (Rate-Limit) für 127.0.0.1" in caplog.text
    assert client.get("/").status_code == 302


def test_successful_login_resets_failure_counter(client):
    for _ in range(4):
        login(client, "falsch")
    assert login(client).status_code == 302
    client.post("/logout", data={"csrf_token": api_token(client)})
    for _ in range(5):
        assert login(client, "falsch").status_code == 401


def test_rate_limit_is_per_ip(client):
    for _ in range(5):
        login(client, "falsch", headers={"CF-Connecting-IP": "10.0.0.1"})
    assert login(client, "falsch", headers={"CF-Connecting-IP": "10.0.0.1"}).status_code == 429
    assert login(client, headers={"CF-Connecting-IP": "10.0.0.2"}).status_code == 302


def test_logs_never_contain_password_or_hash(client, caplog, fake_send):
    with caplog.at_level("DEBUG"):
        login(client, "falsch-geheim-77")
        login(client)
        wake(client, api_token(client))
    assert "falsch-geheim-77" not in caplog.text and PASSWORD not in caplog.text and HASH not in caplog.text


# ---------------------------------------------------------------- Wecken


def test_wake_sends_packet_and_logs(client, fake_send, caplog):
    login(client)
    token = api_token(client)
    with caplog.at_level("INFO", logger="wol"):
        r = client.post("/api/wake", headers={"X-CSRF-Token": token, "CF-Connecting-IP": "203.0.113.5"})
    assert r.status_code == 200 and r.get_json() == {"ok": True}
    assert fake_send == [(("aa:bb:cc:dd:ee:ff", "127.255.255.255"), {})]
    assert "Wake-on-LAN gesendet" in caplog.text and "203.0.113.5" in caplog.text


def test_wake_requires_csrf_header(client, fake_send):
    login(client)
    r = client.post("/api/wake")
    assert r.status_code == 403 and r.is_json and "error" in r.get_json()
    assert wake(client, "falsch").status_code == 403
    assert fake_send == []


def test_wake_throttled_within_10s(client, fake_send):
    login(client)
    token = api_token(client)
    assert wake(client, token).status_code == 200
    r = wake(client, token)
    assert r.status_code == 429 and r.is_json and r.get_json()["error"]
    assert len(fake_send) == 1


def test_wake_throttle_is_global(app, fake_send):
    c1, c2 = app.test_client(), app.test_client()
    login(c1)
    login(c2, headers={"CF-Connecting-IP": "10.9.9.9"})
    assert wake(c1, api_token(c1)).status_code == 200
    assert wake(c2, api_token(c2)).status_code == 429


def test_wake_send_error_is_500_json_without_traceback(client, monkeypatch, caplog):
    def broken(*a, **kw):
        raise OSError("Network is unreachable")

    monkeypatch.setattr(views, "send_magic_packet", broken)
    login(client)
    token = api_token(client)
    with caplog.at_level("INFO", logger="wol"):
        r = wake(client, token)
    body = r.get_data(as_text=True)
    assert r.status_code == 500 and r.is_json and r.get_json()["error"]
    assert "Traceback" not in body and "Network is unreachable" not in body
    assert "Network is unreachable" in caplog.text
    assert r.headers["Content-Security-Policy"] == CSP
    # Fehlschlag verbraucht die 10-s-Sperre nicht: sofort erneut versuchen geht.
    monkeypatch.setattr(views, "send_magic_packet", lambda *a, **kw: 6)
    assert wake(client, token).status_code == 200


# ---------------------------------------------------------------- Status


def test_status_disabled_without_target_ip(client):
    login(client)
    r = client.get("/api/status")
    assert r.status_code == 200 and r.get_json() == {"enabled": False}
    assert 'data-status-enabled="false"' in client.get("/").get_data(as_text=True)


@pytest.mark.parametrize("online", [True, False])
def test_status_reports_online(monkeypatch, online):
    app = create_app(make_config(target_ip="127.0.0.1", status_port=3390), testing=True)
    calls = []

    def fake_is_online(ip, port, timeout=1.0):
        calls.append((ip, port, timeout))
        return online

    monkeypatch.setattr(views, "is_online", fake_is_online)
    client = app.test_client()
    login(client)
    r = client.get("/api/status")
    assert r.status_code == 200 and r.get_json() == {"enabled": True, "online": online}
    assert calls == [("127.0.0.1", 3390, 1.0)]
    assert 'data-status-enabled="true"' in client.get("/").get_data(as_text=True)


# ---------------------------------------------------------------- Logout und Session


def test_logout_clears_session(client):
    login(client)
    r = client.post("/logout", data={"csrf_token": api_token(client)})
    assert r.status_code == 302 and r.headers["Location"] == "/login"
    assert client.get("/").status_code == 302
    assert client.get("/api/status").status_code == 401


def test_logout_requires_csrf(client):
    login(client)
    assert client.post("/logout").status_code == 403
    assert client.get("/").status_code == 200


def test_session_invalid_after_password_change():
    app1 = create_app(make_config(), testing=True)
    client1 = app1.test_client()
    assert login(client1).status_code == 302
    cookie = client1.get_cookie("session").value

    app2 = create_app(make_config(password_hash=hash_password("neu-passwort-99")), testing=True)
    client2 = app2.test_client()
    client2.set_cookie("session", cookie)
    r = client2.get("/")
    assert r.status_code == 302 and r.headers["Location"].endswith("/login")
    assert client2.get("/api/status").status_code == 401


def test_secure_cookie_flags_and_permanent_session():
    app = create_app(make_config())  # testing=False -> Secure-Cookie
    client = app.test_client()
    r = client.get("/login", base_url="https://localhost")
    cookie = next(c for c in r.headers.getlist("Set-Cookie") if c.startswith("session="))
    assert "Secure" in cookie and "HttpOnly" in cookie and "SameSite=Strict" in cookie
    token = csrf_from_html(r.get_data(as_text=True))
    r = client.post("/login", data={"password": PASSWORD, "csrf_token": token}, base_url="https://localhost")
    assert r.status_code == 302
    cookie = next(c for c in r.headers.getlist("Set-Cookie") if c.startswith("session="))
    assert "Expires=" in cookie and "Secure" in cookie and "SameSite=Strict" in cookie
    assert client.get("/", base_url="https://localhost").status_code == 200


# ---------------------------------------------------------------- Cloudflare Access


def test_access_jwt_logs_in_without_password(monkeypatch, fake_send):
    app = create_app(make_config(**ACCESS), testing=True)
    monkeypatch.setattr(app.extensions["wol"].access, "verify", lambda request: "me@example.com")
    client = app.test_client()
    r = client.get("/")
    assert r.status_code == 200 and "Test-PC" in r.get_data(as_text=True)
    assert client.get("/api/status").status_code == 200
    assert wake(client, api_token(client)).status_code == 200


def test_access_email_header_alone_does_not_log_in():
    app = create_app(make_config(**ACCESS), testing=True)
    client = app.test_client()
    r = client.get("/", headers={ACCESS_EMAIL_HEADER: "me@example.com"})
    assert r.status_code == 302 and r.headers["Location"].endswith("/login")
    assert client.get("/api/status", headers={ACCESS_EMAIL_HEADER: "me@example.com"}).status_code == 401


# ---------------------------------------------------------------- Header und Templates


def _assert_security_headers(r):
    assert r.headers["Content-Security-Policy"] == CSP
    assert r.headers["X-Frame-Options"] == "DENY"
    assert r.headers["Referrer-Policy"] == "no-referrer"
    assert r.headers["X-Content-Type-Options"] == "nosniff"


def test_security_headers_on_every_response(client, fake_send):
    for r in (client.get("/healthz"), client.get("/login"), client.get("/"), client.get("/gibt-es-nicht"),
              client.get("/static/app.js"), client.get("/static/style.css"), client.post("/api/wake"),
              client.post("/login", data={})):
        _assert_security_headers(r)
    login(client)
    for r in (client.get("/"), client.get("/api/status"), wake(client, api_token(client))):
        _assert_security_headers(r)


def test_static_assets_served(client):
    assert client.get("/static/app.js").status_code == 200
    assert client.get("/static/style.css").status_code == 200


def _tags(html):
    return re.findall(r"<[^>]+>", html)


def test_csp_has_no_inline_script_in_templates(client):
    pages = [client.get("/login").get_data(as_text=True)]
    login(client)
    pages.append(client.get("/").get_data(as_text=True))
    for html in pages:
        for tag in _tags(html):
            assert not re.match(r"<script\b(?![^>]*\bsrc=)", tag, re.I), tag
            assert not re.search(r"\son[a-z]+\s*=", tag, re.I), tag
            assert not re.search(r"\sstyle\s*=", tag, re.I), tag
        assert "<style" not in html.lower()
        assert "http://" not in html and "https://" not in html  # kein CDN


def test_index_template_contract(client):
    login(client)
    html = client.get("/").get_data(as_text=True)
    for needle in ('id="status"', 'id="status-icon"', 'id="status-text"', '<button id="wake" type="button"',
                   "Aufwecken", 'id="message"', 'action="/logout"', "Abmelden", "/static/style.css",
                   "/static/app.js", "Test-PC wecken"):
        assert needle in html, needle
    assert re.search(r'<script src="/static/app\.js[^"]*" defer></script>', html)
    assert re.search(r"<h1[^>]*>[^<]*Test-PC", html)
