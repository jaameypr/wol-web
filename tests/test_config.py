import os
import subprocess
import sys
from datetime import timedelta
from pathlib import Path

import pytest

from app import Config, ConfigError, create_app

REPO_ROOT = Path(__file__).resolve().parents[1]
HASH = "$argon2id$v=19$m=65536,t=3,p=4$c2FsdHNhbHQ$aGFzaGhhc2hoYXNo"
BASE = {"SECRET_KEY": "s" * 64, "PASSWORD_HASH": HASH, "TARGET_MAC": "aa:bb:cc:dd:ee:ff"}
CONFIG_KEYS = ["SECRET_KEY", "PASSWORD_HASH", "TARGET_MAC", "DEVICE_NAME", "TARGET_IP", "STATUS_PORT",
               "BROADCAST_ADDR", "SESSION_DAYS", "ACCESS_TEAM_DOMAIN", "ACCESS_AUD", "ALLOWED_EMAIL"]


def env(**over):
    e = dict(BASE)
    e.update(over)
    return e


def clean_os_env():
    return {k: v for k, v in os.environ.items() if k not in CONFIG_KEYS}


def test_from_env_defaults():
    c = Config.from_env(env())
    assert c.secret_key == "s" * 64 and c.password_hash == HASH and c.target_mac == "aa:bb:cc:dd:ee:ff"
    assert c.device_name == "Haupt-PC"
    assert c.status_port == 3389
    assert c.broadcast_addr == "255.255.255.255"
    assert c.session_days == 30
    assert c.target_ip == ""
    assert (c.access_team_domain, c.access_aud, c.allowed_email) == ("", "", "")


def test_from_env_reads_all_values():
    c = Config.from_env(env(DEVICE_NAME="Büro-PC", TARGET_IP="192.168.1.20", STATUS_PORT="22",
                            BROADCAST_ADDR="192.168.1.255", SESSION_DAYS="7", ACCESS_TEAM_DOMAIN="team",
                            ACCESS_AUD="aud", ALLOWED_EMAIL="me@example.com"))
    assert (c.device_name, c.target_ip, c.status_port, c.broadcast_addr, c.session_days) == (
        "Büro-PC", "192.168.1.20", 22, "192.168.1.255", 7)
    assert (c.access_team_domain, c.access_aud, c.allowed_email) == ("team", "aud", "me@example.com")


def test_from_env_normalizes_mac():
    assert Config.from_env(env(TARGET_MAC="AA-BB-CC-DD-EE-FF")).target_mac == "aa:bb:cc:dd:ee:ff"


@pytest.mark.parametrize("mac", ["aa:bb:cc:dd:ee", "zz:bb:cc:dd:ee:ff", "aa.bb.cc.dd.ee.ff"])
def test_config_rejects_invalid_mac(mac):
    with pytest.raises(ConfigError, match="TARGET_MAC"):
        Config.from_env(env(TARGET_MAC=mac))


@pytest.mark.parametrize("missing", ["SECRET_KEY", "PASSWORD_HASH", "TARGET_MAC"])
def test_config_requires(missing):
    e = env()
    del e[missing]
    with pytest.raises(ConfigError, match=f"{missing} fehlt"):
        Config.from_env(e)
    with pytest.raises(ConfigError, match=f"{missing} fehlt"):
        Config.from_env(env(**{missing: "  ''  "}))


def test_config_strips_whitespace_and_quotes():
    assert Config.from_env(env(PASSWORD_HASH=" '$argon2id$x' ")).password_hash == "$argon2id$x"
    assert Config.from_env(env(PASSWORD_HASH='"$argon2id$x"\n')).password_hash == "$argon2id$x"
    c = Config.from_env(env(TARGET_MAC=" 'AA-BB-CC-DD-EE-FF' ", DEVICE_NAME="'Mein PC'", STATUS_PORT="'22'"))
    assert (c.target_mac, c.device_name, c.status_port) == ("aa:bb:cc:dd:ee:ff", "Mein PC", 22)


def test_config_rejects_plaintext_password_hash_without_echoing_it():
    with pytest.raises(ConfigError, match="PASSWORD_HASH") as exc:
        Config.from_env(env(PASSWORD_HASH="mein-klartext-passwort"))
    assert "mein-klartext-passwort" not in str(exc.value)


@pytest.mark.parametrize("key,value", [("STATUS_PORT", "abc"), ("STATUS_PORT", "0"), ("STATUS_PORT", "70000"),
                                       ("SESSION_DAYS", "x"), ("SESSION_DAYS", "0")])
def test_config_rejects_non_numeric_port(key, value):
    with pytest.raises(ConfigError, match=key):
        Config.from_env(env(**{key: value}))


@pytest.mark.parametrize("key,value", [("TARGET_IP", "192.168.1"), ("TARGET_IP", "pc.local"),
                                       ("BROADCAST_ADDR", "999.1.1.1")])
def test_config_rejects_invalid_ip(key, value):
    with pytest.raises(ConfigError, match=key):
        Config.from_env(env(**{key: value}))


def test_config_repr_hides_secrets():
    c = Config.from_env(env())
    assert "s" * 64 not in repr(c) and HASH not in repr(c)


def test_create_app_sets_cookie_flags():
    app = create_app(Config.from_env(env()))
    assert app.config["SESSION_COOKIE_SECURE"] is True
    assert app.config["SESSION_COOKIE_SAMESITE"] == "Strict"
    assert app.config["SESSION_COOKIE_HTTPONLY"] is True
    assert app.config["PERMANENT_SESSION_LIFETIME"] == timedelta(days=30)
    assert app.config["SECRET_KEY"] == "s" * 64
    assert app.config["TESTING"] is False


def test_create_app_testing_allows_insecure_cookie():
    app = create_app(Config.from_env(env(SESSION_DAYS="7")), testing=True)
    assert app.config["SESSION_COOKIE_SECURE"] is False and app.config["TESTING"] is True
    assert app.config["PERMANENT_SESSION_LIFETIME"] == timedelta(days=7)


def test_create_app_builds_limiters_and_access():
    app = create_app(Config.from_env(env(ACCESS_TEAM_DOMAIN="team", ACCESS_AUD="aud", ALLOWED_EMAIL="a@b.de")))
    wol = app.extensions["wol"]
    assert (wol.login_limiter.max_attempts, wol.login_limiter.window_seconds) == (5, 900)
    assert (wol.wake_limiter.max_attempts, wol.wake_limiter.window_seconds) == (1, 10)
    assert wol.access.enabled and wol.access.team_host == "team.cloudflareaccess.com"
    assert wol.config.target_mac == "aa:bb:cc:dd:ee:ff"


def test_create_app_without_args_reads_env(monkeypatch):
    for k, v in env(DEVICE_NAME="Env-PC").items():
        monkeypatch.setenv(k, v)
    assert create_app().extensions["wol"].config.device_name == "Env-PC"


def test_create_app_without_env_raises_config_error(monkeypatch):
    for k in CONFIG_KEYS:
        monkeypatch.delenv(k, raising=False)
    with pytest.raises(ConfigError, match="SECRET_KEY fehlt"):
        create_app()


def test_import_app_has_no_side_effects():
    r = subprocess.run([sys.executable, "-c", "import app"], capture_output=True, cwd=REPO_ROOT,
                       env=clean_os_env())
    assert (r.returncode, r.stdout, r.stderr) == (0, b"", b"")


def test_logging_goes_to_stdout_with_timestamp():
    code = (
        "import logging\n"
        "from app import Config, create_app\n"
        f"create_app(Config.from_env({BASE!r}))\n"
        "logging.getLogger('wol').info('Testzeile')\n"
    )
    r = subprocess.run([sys.executable, "-c", code], capture_output=True, cwd=REPO_ROOT, env=clean_os_env())
    assert r.returncode == 0 and r.stderr == b""
    lines = r.stdout.decode().splitlines()
    assert len(lines) == 1 and lines[0].endswith("INFO Testzeile")
    assert lines[0][:4].isdigit()  # beginnt mit Zeitstempel (Jahr)
