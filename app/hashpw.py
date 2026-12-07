"""argon2id-Passwort-Hash: Bibliotheksfunktionen und CLI.

Aufruf: ``printf %s "$PASSWORT" | python -m app.hashpw``
Schreibt genau eine Zeile ``$argon2id$...`` nach stdout und sonst nichts.
"""

from __future__ import annotations

import hashlib
import sys

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError

_hasher = PasswordHasher()  # Standardtyp: argon2id


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def verify_password(password_hash: str, password: str) -> bool:
    """True nur bei Treffer; falsches Passwort oder unbrauchbarer Hash -> False."""
    try:
        return _hasher.verify(password_hash, password)
    except (VerificationError, InvalidHashError):  # VerifyMismatchError erbt von VerificationError
        return False


def fingerprint(password_hash: str) -> str:
    """Kurzer Fingerabdruck des Hashs für die Session (ändert sich bei Passwortwechsel)."""
    return hashlib.sha256(password_hash.encode()).hexdigest()[:16]


def _read_password(stdin) -> str:
    buffer = getattr(stdin, "buffer", None) if stdin is sys.stdin else None
    if buffer is not None:
        # Bytes lesen, damit die Locale (z. B. cp1252 unter Windows) nichts umkodiert.
        data = buffer.read().decode("utf-8")
    else:
        data = stdin.read()
        if isinstance(data, bytes):
            data = data.decode("utf-8")
    # Genau ein abschließendes Zeilenende entfernen (z. B. von echo oder Here-Strings).
    if data.endswith("\r\n"):
        return data[:-2]
    if data.endswith("\n"):
        return data[:-1]
    return data


def _write_line(stdout, line: str) -> None:
    buffer = getattr(stdout, "buffer", None) if stdout is sys.stdout else None
    if buffer is not None:
        # Binär schreiben: genau ein "\n", auch unter Windows kein "\r\n".
        buffer.write((line + "\n").encode("ascii"))
        buffer.flush()
    else:
        stdout.write(line + "\n")
        stdout.flush()


def main(stdin=sys.stdin, stdout=sys.stdout, stderr=sys.stderr) -> int:
    try:
        password = _read_password(stdin)
    except UnicodeDecodeError:
        print("Fehler: Das Passwort ist kein gültiges UTF-8.", file=stderr)
        return 1
    if not password:
        print(
            "Fehler: Leeres Passwort. Das Passwort wird über stdin erwartet, "
            "z. B.: printf %s 'mein-passwort' | python -m app.hashpw",
            file=stderr,
        )
        return 1
    password_hash = hash_password(password)
    del password
    _write_line(stdout, password_hash)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
