import os
import subprocess
import sys
from pathlib import Path

from app.hashpw import fingerprint, hash_password, verify_password

REPO_ROOT = Path(__file__).resolve().parents[1]
# Die CLI läuft im frisch gebauten Image ohne App-Konfiguration – hier ebenso.
_CONFIG_KEYS = {"SECRET_KEY", "PASSWORD_HASH", "TARGET_MAC"}


def test_hash_is_argon2id_and_verifies():
    h = hash_password("geheim-1234")
    assert h.startswith("$argon2id$") and "$" in h[1:]
    assert verify_password(h, "geheim-1234") is True
    assert verify_password(h, "falsch") is False


def test_verify_tolerates_garbage_hash():
    assert verify_password("kein-hash", "x") is False


def test_fingerprint_changes_with_hash():
    assert fingerprint("a") != fingerprint("b") and len(fingerprint("a")) == 16


def run_cli(data: bytes):
    env = {k: v for k, v in os.environ.items() if k not in _CONFIG_KEYS}
    return subprocess.run(
        [sys.executable, "-m", "app.hashpw"], input=data, capture_output=True, cwd=REPO_ROOT, env=env
    )


def test_cli_prints_single_hash_line_and_nothing_else():
    r = run_cli(b"geheim-1234")
    assert r.returncode == 0 and r.stderr == b""
    lines = r.stdout.decode().splitlines()
    assert len(lines) == 1 and lines[0].startswith("$argon2id$")
    assert verify_password(lines[0], "geheim-1234")


def test_cli_strips_single_trailing_newline():
    r = run_cli(b"geheim-1234\n")
    assert verify_password(r.stdout.decode().strip(), "geheim-1234")


def test_cli_rejects_empty_password():
    r = run_cli(b"")
    assert r.returncode == 1 and r.stdout == b"" and r.stderr != b""


def test_cli_output_is_exactly_one_lf_terminated_line():
    r = run_cli(b"geheim-1234")
    assert r.stdout.endswith(b"\n") and r.stdout.count(b"\n") == 1 and b"\r" not in r.stdout


def test_cli_strips_crlf_but_only_one_newline():
    r = run_cli(b"geheim-1234\r\n")
    assert verify_password(r.stdout.decode().strip(), "geheim-1234")
    r = run_cli(b"geheim-1234\n\n")
    assert verify_password(r.stdout.decode().strip(), "geheim-1234\n")


def test_cli_reads_utf8_password():
    r = run_cli("Pässwört-€-1234".encode("utf-8"))
    assert r.returncode == 0
    assert verify_password(r.stdout.decode().strip(), "Pässwört-€-1234")
