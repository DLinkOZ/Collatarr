"""The optional login. Only a salted hash of the password is stored.

Locked out? Turn the login off with:  docker exec collatarr python -m app.login off
"""
import base64
import hashlib
import json
import os
import secrets
import sys


def _hash(password, salt):
    return hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1).hex()


def make_record(username, password):
    salt = secrets.token_bytes(16)
    return json.dumps({"username": username, "salt": salt.hex(), "hash": _hash(password, salt)})


class Gate:
    """Checks Basic sign-ins, remembering the last good one so each request isn't slowed by hashing."""

    def __init__(self):
        self.good = None

    def allows(self, record, header):
        if record in ("", "off"):
            return True
        scheme, _, sent = header.partition(" ")
        if scheme.lower() != "basic":
            return False
        seen = (record, hashlib.sha256(sent.encode()).digest())
        if self.good == seen:
            return True
        try:
            username, _, password = base64.b64decode(sent).decode().partition(":")
        except ValueError:
            return False
        want = json.loads(record)
        ok = secrets.compare_digest(_hash(password, bytes.fromhex(want["salt"])), want["hash"])
        ok = secrets.compare_digest(username.encode(), want["username"].encode()) and ok
        if ok:
            self.good = seen
        return ok


if __name__ == "__main__":
    if sys.argv[1:] != ["off"]:
        sys.exit("Usage: python -m app.login off")
    from .db import Database
    Database(os.path.join(os.environ.get("CONFIG_DIR", "/config"), "collatarr.db")).set_meta("login", "off")
    print("Login turned off. Set a new one in Settings.")
