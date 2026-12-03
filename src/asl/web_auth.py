"""Private local account directory and revocable browser sessions."""
from __future__ import annotations

import hashlib
import os
import secrets
import sqlite3
import sys
import time
from contextlib import closing, contextmanager
from getpass import getpass
from pathlib import Path

from werkzeug.security import check_password_hash, generate_password_hash

from .capability import ID

SESSION_SECONDS = 8 * 60 * 60
WINDOW_SECONDS = 60
SCHEMA = """
CREATE TABLE accounts (
    username TEXT PRIMARY KEY COLLATE NOCASE, password_hash TEXT NOT NULL,
    enabled INTEGER NOT NULL CHECK(enabled IN (0, 1)),
    may_create INTEGER NOT NULL CHECK(may_create IN (0, 1))
);
CREATE TABLE sessions (
    token_hash TEXT PRIMARY KEY, username TEXT NOT NULL REFERENCES accounts(username),
    expires INTEGER NOT NULL
);
CREATE INDEX sessions_username ON sessions(username);
CREATE INDEX sessions_expires ON sessions(expires);
CREATE TABLE login_limits (
    bucket TEXT PRIMARY KEY, expires INTEGER NOT NULL, attempts INTEGER NOT NULL
);
PRAGMA user_version = 1;
"""
DUMMY_HASH = generate_password_hash(secrets.token_urlsafe(32))


def _private_file(path, content):
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as stream:
        stream.write(content)


def _token_hash(token):
    return hashlib.sha256(token.encode("ascii")).hexdigest()


class AuthStore:
    def __init__(self, path):
        self.path = Path(path)

    def initialize(self):
        _private_file(self.path, b"")
        with closing(sqlite3.connect(self.path)) as db:
            db.executescript("BEGIN IMMEDIATE;\n" + SCHEMA + "\nCOMMIT;")

    @contextmanager
    def connect(self, write=False):
        if self.path.is_symlink() or not self.path.is_file() or self.path.stat().st_mode & 0o077:
            raise ValueError("账号库须为权限 0600 的私有文件")
        uri = self.path.resolve().as_uri() + ("?mode=rw" if write else "?mode=ro")
        with closing(sqlite3.connect(uri, uri=True)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys = ON")
            if write:
                db.execute("BEGIN IMMEDIATE")
            if db.execute("PRAGMA user_version").fetchone()[0] != 1:
                raise ValueError("账号数据库版本不受支持")
            yield db

    def set_account(self, username, password, *, may_create=False):
        if not isinstance(username, str) or not ID.fullmatch(username):
            raise ValueError("人员编号格式不正确")
        if not 12 <= len(password) <= 128:
            raise ValueError("密码长度须为 12 至 128 个字符")
        hashed = generate_password_hash(password)
        with self.connect(write=True) as db:
            existing = db.execute("SELECT username FROM accounts WHERE username=?", (username,)).fetchone()
            if existing and existing["username"] != username:
                raise ValueError("请使用该人员编号原有的大小写")
            db.execute(
                """INSERT INTO accounts(username, password_hash, enabled, may_create) VALUES (?,?,1,?)
                   ON CONFLICT(username) DO UPDATE SET
                     password_hash=excluded.password_hash, enabled=1, may_create=excluded.may_create""",
                (username, hashed, may_create),
            )
            db.execute("DELETE FROM sessions WHERE username=?", (username,))

    def disable(self, username):
        with self.connect(write=True) as db:
            if not db.execute("UPDATE accounts SET enabled=0 WHERE username=?", (username,)).rowcount:
                raise ValueError("人员账号不存在")
            db.execute("DELETE FROM sessions WHERE username=?", (username,))

    def enabled_people(self):
        with self.connect() as db:
            return [row[0] for row in db.execute("SELECT username FROM accounts WHERE enabled=1 ORDER BY username")]

    def _attempt(self, username, address, now):
        limits = (("ip:" + address, 50), ("user:" + username.casefold(), 8))
        with self.connect(write=True) as db:
            db.execute("DELETE FROM login_limits WHERE expires <= ?", (now,))
            for bucket, maximum in limits:
                previous = db.execute("SELECT attempts FROM login_limits WHERE bucket=?", (bucket,)).fetchone()
                if previous is not None and previous[0] >= maximum:
                    return False
                db.execute(
                    """INSERT INTO login_limits VALUES (?,?,1)
                       ON CONFLICT(bucket) DO UPDATE SET attempts=attempts+1""",
                    (bucket, now + WINDOW_SECONDS),
                )
        return True

    def login(self, username, password, address):
        now = int(time.time())
        valid = ID.fullmatch(username) is not None and 1 <= len(password) <= 128
        if not self._attempt(username if valid else "", address, now):
            return None, True
        with self.connect() as db:
            account = db.execute(
                "SELECT username, password_hash FROM accounts WHERE enabled=1 AND username=?", (username,),
            ).fetchone() if valid else None
        password_hash = account["password_hash"] if account else DUMMY_HASH
        checked = check_password_hash(password_hash, password[:128])
        if account is None or not checked:
            return None, False
        token = secrets.token_urlsafe(32)
        with self.connect(write=True) as db:
            db.execute("DELETE FROM sessions WHERE expires <= ?", (now,))
            created = db.execute(
                """INSERT INTO sessions(token_hash, username, expires)
                   SELECT ?, username, ? FROM accounts WHERE username=? AND password_hash=? AND enabled=1""",
                (_token_hash(token), now + SESSION_SECONDS, account["username"], password_hash),
            ).rowcount
        return (token if created else None), False

    def person(self, token):
        if not isinstance(token, str) or len(token) != 43 or not token.isascii():
            return None
        with self.connect() as db:
            result = db.execute(
                """SELECT accounts.username, accounts.may_create FROM sessions JOIN accounts USING(username)
                   WHERE sessions.token_hash=? AND expires>? AND enabled=1""",
                (_token_hash(token), int(time.time())),
            ).fetchone()
        return dict(result) if result else None

    def revoke(self, token):
        if token:
            with self.connect(write=True) as db:
                db.execute("DELETE FROM sessions WHERE token_hash=?", (_token_hash(token),))


def manage_accounts(args):
    accounts = AuthStore(args.db)
    if args.account_action == "init":
        if args.key.exists():
            raise ValueError("会话密钥文件已存在")
        accounts.initialize()
        _private_file(args.key, secrets.token_bytes(32))
        return
    if args.account_action == "disable":
        accounts.disable(args.username)
        return
    if not sys.stdin.isatty():
        raise ValueError("请在交互终端中设置密码")
    password = getpass("设置密码（12 至 128 字符）：")
    if password != getpass("再次输入密码："):
        raise ValueError("两次输入的密码不一致")
    accounts.set_account(args.username, password, may_create=args.may_create)
