"""Local account and session infrastructure for a privately hosted D2C Ops instance."""

import argparse
from contextlib import contextmanager
from dataclasses import dataclass
from getpass import getpass
from hashlib import sha256, scrypt
from hmac import compare_digest
import json
import os
from pathlib import Path
import re
import secrets
import sqlite3
from threading import Semaphore
from time import time
from urllib.parse import urlsplit

TENANTS = ("northstar", "daymark", "shopify-dev")
ROLES = {"operator", "viewer"}
USERNAME = re.compile(r"[a-zA-Z0-9_.@-]{3,80}")
SESSION_TTL = 8 * 60 * 60
IDLE_TTL = 30 * 60
HASH_SLOTS = Semaphore(2)
SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions (
    token_hash TEXT PRIMARY KEY,
    username TEXT NOT NULL,
    credential_version TEXT NOT NULL,
    csrf TEXT NOT NULL,
    created_at INTEGER NOT NULL,
    last_seen INTEGER NOT NULL,
    expires_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS login_attempts (
    subject TEXT NOT NULL,
    attempted_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS login_attempts_subject ON login_attempts(subject, attempted_at);
CREATE TABLE IF NOT EXISTS security_audit (
    id INTEGER PRIMARY KEY,
    recorded_at INTEGER NOT NULL,
    username TEXT,
    tenant TEXT,
    action TEXT NOT NULL,
    status INTEGER NOT NULL
);
"""


@dataclass(frozen=True)
class Account:
    username: str
    password_hash: str
    stores: dict[str, str]

    @property
    def version(self):
        return sha256(self.password_hash.encode()).hexdigest()


@dataclass(frozen=True)
class AuthConfig:
    mode: str
    origin: str | None
    accounts: dict[str, Account]

    @property
    def secure_cookie(self):
        return bool(self.origin and urlsplit(self.origin).scheme == "https")

    @property
    def cookie_name(self):
        return "__Host-d2c_session" if self.secure_cookie else "d2c_session"

    @classmethod
    def from_env(cls):
        mode = os.environ.get("D2C_AUTH_MODE", "demo")
        origin = os.environ.get("D2C_PUBLIC_ORIGIN")
        if mode == "demo" and not origin:
            return cls(mode, None, {})
        if mode != "secure":
            raise ValueError("A configured public origin requires D2C_AUTH_MODE=secure.")
        if not origin:
            raise ValueError("Set D2C_PUBLIC_ORIGIN to the dashboard's exact origin.")
        try:
            parsed = urlsplit(origin)
            port = parsed.port
            host = parsed.hostname
        except ValueError:
            raise ValueError("Use an exact HTTPS public origin, or HTTP loopback for local development.") from None
        if (not host or parsed.username or parsed.password or parsed.path or parsed.query or parsed.fragment
                or parsed.scheme not in {"http", "https"}
                or (parsed.scheme == "http" and host not in {"localhost", "127.0.0.1", "::1"})):
            raise ValueError("Use an exact HTTPS public origin, or HTTP loopback for local development.")
        canonical_host = f"[{host}]" if ":" in host else host
        default_port = 443 if parsed.scheme == "https" else 80
        canonical = f"{parsed.scheme}://{canonical_host}" + (f":{port}" if port and port != default_port else "")
        if origin != canonical:
            raise ValueError("D2C_PUBLIC_ORIGIN must match the browser's canonical origin.")
        path = os.environ.get("D2C_AUTH_USERS_FILE")
        if not path:
            raise ValueError("Set D2C_AUTH_USERS_FILE to a provisioned account file.")
        return cls(mode, origin, load_accounts(Path(path)))


def derive_password(password: str, salt: bytes) -> bytes:
    with HASH_SLOTS:
        return scrypt(password.encode(), salt=salt, n=2**15, r=8, p=3, dklen=32, maxmem=64 * 1024 * 1024)


def hash_password(password: str) -> str:
    if not 14 <= len(password) <= 256:
        raise ValueError("Use a password between 14 and 256 characters.")
    salt = secrets.token_bytes(16)
    return f"scrypt${salt.hex()}${derive_password(password, salt).hex()}"


def verify_password(password: str, encoded: str) -> bool:
    try:
        algorithm, salt, digest = encoded.split("$")
        if algorithm != "scrypt" or len(salt) != 32 or len(digest) != 64:
            return False
        return compare_digest(derive_password(password, bytes.fromhex(salt)), bytes.fromhex(digest))
    except (ValueError, UnicodeError):
        return False


def load_accounts(path: Path) -> dict[str, Account]:
    try:
        records = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(records, list) or not records:
            raise ValueError()
        accounts = {}
        for entry in records:
            username, encoded, stores = entry["username"], entry["password_hash"], entry["stores"]
            if (not isinstance(username, str) or not USERNAME.fullmatch(username)
                    or not isinstance(encoded, str) or not re.fullmatch(r"scrypt\$[a-f0-9]{32}\$[a-f0-9]{64}", encoded)
                    or not isinstance(stores, dict) or not stores
                    or any(key not in TENANTS or role not in ROLES for key, role in stores.items())
                    or username.lower() in accounts):
                raise ValueError()
            accounts[username.lower()] = Account(username.lower(), encoded, stores)
        return accounts
    except (OSError, ValueError, TypeError, KeyError):
        raise ValueError("The account file is unavailable or invalid; provision accounts before startup.") from None


class AuthStore:
    def __init__(self, path: Path, config: AuthConfig):
        self.path = path
        self.config = config
        with self.connection() as db:
            db.execute("PRAGMA journal_mode = WAL")
            db.executescript(SCHEMA)
        # Restrict filesystem access on systems supporting POSIX permissions.
        if os.name != "nt":
            os.chmod(path, 0o600)

    @contextmanager
    def connection(self):
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def audit(self, username, tenant, action, status):
        with self.connection() as db:
            db.execute(
                "INSERT INTO security_audit (recorded_at, username, tenant, action, status) VALUES (?, ?, ?, ?, ?)",
                (int(time()), username, tenant, action, status),
            )

    def events(self, username, tenant):
        with self.connection() as db:
            return [dict(row) for row in db.execute(
                """SELECT recorded_at, username, tenant, action, status FROM security_audit
                   WHERE tenant = ? OR (tenant IS NULL AND username = ?) ORDER BY id DESC LIMIT 100""",
                (tenant, username),
            )]

    def allow_login(self, username):
        now = int(time())
        subject = sha256(username.lower().encode()).hexdigest()
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("DELETE FROM login_attempts WHERE attempted_at < ?", (now - 300,))
            individual = db.execute(
                "SELECT count(*) FROM login_attempts WHERE subject = ?", (subject,)
            ).fetchone()[0]
            global_count = db.execute(
                "SELECT count(*) FROM login_attempts WHERE attempted_at >= ?", (now - 60,)
            ).fetchone()[0]
            if individual >= 5 or global_count >= 30:
                return False
            db.execute("INSERT INTO login_attempts VALUES (?, ?)", (subject, now))
            return True

    def authenticate(self, username, password):
        account = self.config.accounts.get(username.lower())
        # Unknown usernames perform equivalent password-hash work.
        encoded = account.password_hash if account else "scrypt$" + "00" * 16 + "$" + "00" * 32
        verified = verify_password(password, encoded)
        return account if account and verified else None

    def create_session(self, account: Account, prior_token: str | None = None):
        now = int(time())
        token = secrets.token_urlsafe(32)
        csrf = secrets.token_urlsafe(32)
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("DELETE FROM sessions WHERE expires_at <= ? OR last_seen <= ?", (now, now - IDLE_TTL))
            if prior_token:
                db.execute("DELETE FROM sessions WHERE token_hash = ?", (sha256(prior_token.encode()).hexdigest(),))
            db.execute("INSERT INTO sessions VALUES (?, ?, ?, ?, ?, ?, ?)",
                       (sha256(token.encode()).hexdigest(), account.username, account.version, csrf, now, now, now + SESSION_TTL))
        return token, csrf

    def session(self, token):
        if not token or not re.fullmatch(r"[A-Za-z0-9_-]{43}", token):
            return None
        now = int(time())
        digest = sha256(token.encode()).hexdigest()
        with self.connection() as db:
            row = db.execute("SELECT * FROM sessions WHERE token_hash = ?", (digest,)).fetchone()
            if not row:
                return None
            account = self.config.accounts.get(row["username"])
            if (not account or row["credential_version"] != account.version
                    or row["expires_at"] <= now or row["last_seen"] <= now - IDLE_TTL):
                db.execute("DELETE FROM sessions WHERE token_hash = ?", (digest,))
                return None
            if row["last_seen"] < now - 60:
                db.execute("UPDATE sessions SET last_seen = ? WHERE token_hash = ?", (now, digest))
            return account, row["csrf"]

    def revoke(self, token):
        if token:
            with self.connection() as db:
                db.execute("DELETE FROM sessions WHERE token_hash = ?", (sha256(token.encode()).hexdigest(),))


def main():
    parser = argparse.ArgumentParser(description="Provision a D2C Ops account with an interactive password prompt.")
    parser.add_argument("--file", type=Path, required=True)
    parser.add_argument("--username", required=True)
    parser.add_argument("--grant", action="append", required=True, help="Store and role, e.g. shopify-dev:operator")
    arguments = parser.parse_args()
    username = arguments.username.lower()
    if not USERNAME.fullmatch(username):
        parser.error("Use a username of 3–80 letters, digits or ._@- characters.")
    stores = {}
    for grant in arguments.grant:
        tenant, separator, role = grant.partition(":")
        if not separator or tenant not in TENANTS or role not in ROLES:
            parser.error("Grant must be northstar, daymark, or shopify-dev followed by :operator or :viewer.")
        stores[tenant] = role
    password = getpass("Password (14–256 characters): ")
    if password != getpass("Confirm password: "):
        parser.error("Passwords do not match.")
    try:
        encoded = hash_password(password)
        accounts = load_accounts(arguments.file) if arguments.file.exists() else {}
    except ValueError as error:
        parser.error(str(error))
    accounts[username] = Account(username, encoded, stores)
    arguments.file.parent.mkdir(parents=True, exist_ok=True)
    temporary = arguments.file.with_name("." + arguments.file.name + "." + secrets.token_hex(6))
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as output:
            json.dump([{"username": account.username, "password_hash": account.password_hash,
                        "stores": account.stores} for account in accounts.values()], output, indent=2)
            output.write("\n")
        os.replace(temporary, arguments.file)
    finally:
        if temporary.exists():
            temporary.unlink()
    print("Account provisioned. Restart FastAPI to apply account changes.")


if __name__ == "__main__":
    main()
