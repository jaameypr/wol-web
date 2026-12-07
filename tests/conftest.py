import re

import pytest

from app import Config, create_app
from app.hashpw import hash_password

PASSWORD = "richtig-passwort-1"
HASH = hash_password(PASSWORD)


def make_config(**over) -> Config:
    base = dict(secret_key="s" * 64, password_hash=HASH, target_mac="aa:bb:cc:dd:ee:ff", device_name="Test-PC",
                target_ip="", status_port=3389, broadcast_addr="127.255.255.255", session_days=30,
                access_team_domain="", access_aud="", allowed_email="")
    base.update(over)
    return Config(**base)


@pytest.fixture
def app():
    return create_app(make_config(), testing=True)


@pytest.fixture
def client(app):
    return app.test_client()


def csrf_from_html(html: str) -> str:
    m = re.search(r'name="csrf_token" value="([^"]+)"', html) or re.search(r'name="csrf-token" content="([^"]+)"', html)
    return m.group(1)


def login(client, password=PASSWORD, **kw):
    token = csrf_from_html(client.get("/login").get_data(as_text=True))
    return client.post("/login", data={"password": password, "csrf_token": token}, **kw)
