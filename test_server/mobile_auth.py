"""Station-local accounts. Secrets and sessions never appear in connection URLs."""
import getpass
import hashlib
import hmac
import os
import re
import secrets
import sqlite3
import subprocess
import sys
import threading
import time
from contextlib import closing
from pathlib import Path

PRIVATE = Path(__file__).resolve().parents[1] / "backend" / "storage" / "mobile-private"
COOKIE = "__Host-Station"
LIFETIME = 8 * 3600
NAME = re.compile(r"[a-z0-9._-]{3,40}")
ROLES = {"admin": "Chủ quản", "manager": "Quản lý", "viewer": "Nhân viên", "disabled": "Đã khóa"}
TEAM = (("admin", "chuquan", 3), ("manager", "quanly", 2), ("viewer", "nhanvien", 6))


def write_handoff(path, issued):
    # Create an empty, exclusive file and restrict access before writing secrets.
    with path.open("x", encoding="utf-8-sig") as stream:
        if os.name == "nt":
            system32 = Path(os.environ["SystemRoot"]) / "System32"
            identity = subprocess.check_output([system32 / "whoami.exe", "/user", "/fo", "csv", "/nh"],
                                               stdin=subprocess.DEVNULL, stderr=subprocess.PIPE)
            sid = re.search(rb"S-1-[0-9-]+", identity).group().decode("ascii")
            subprocess.run([system32 / "icacls.exe", str(path), "/inheritance:r", "/grant:r", f"*{sid}:F"],
                           check=True, stdin=subprocess.DEVNULL, capture_output=True)
        else:
            os.fchmod(stream.fileno(), 0o600)
        print("Chỉ giao riêng từng dòng. Đổi mật khẩu trong mục Tài khoản rồi xóa tệp này.",
              "Tài khoản cũ giữ mật khẩu hiện tại.", "", sep="\n", file=stream)
        for name, role, password in issued:
            print(ROLES[role], name, password, sep="\t", file=stream)


def password_hash(password, salt):
    return hashlib.pbkdf2_hmac("sha256", password.encode(), salt, 600_000)


class Accounts:
    def __init__(self, directory=PRIVATE):
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.file = directory / "accounts.db"
        self.lock = threading.Lock()
        self.failures = {}
        with closing(sqlite3.connect(self.file)) as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS users(
                    name TEXT PRIMARY KEY, role TEXT NOT NULL, salt BLOB, digest BLOB
                );
                CREATE TABLE IF NOT EXISTS sessions(
                    digest BLOB PRIMARY KEY, username TEXT NOT NULL, expires REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS session_expiry ON sessions(expires);
            """)

    def list_users(self):
        with closing(sqlite3.connect(self.file)) as db:
            return db.execute("SELECT name,role FROM users ORDER BY name").fetchall()

    def provision(self):
        """Fill the initial team once. Never re-enable locked users or reset passwords."""
        with closing(sqlite3.connect(self.file)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            existing = dict(db.execute("SELECT name,role FROM users"))
            if existing and "operator" not in existing.values():
                return None
            db.execute("DELETE FROM sessions WHERE username IN (SELECT name FROM users WHERE role='operator')")
            db.execute("UPDATE users SET role='manager' WHERE role='operator'")
            issued = []
            for role, prefix, size in TEAM:
                count = db.execute("SELECT COUNT(*) FROM users WHERE role=?", (role,)).fetchone()[0]
                number = 0
                while count < size:
                    number += 1
                    name = f"{prefix}{number:02d}"
                    if name in existing:
                        continue
                    password = secrets.token_urlsafe(16)
                    salt = secrets.token_bytes(16)
                    db.execute("INSERT INTO users VALUES(?,?,?,?)",
                               (name, role, salt, password_hash(password, salt)))
                    issued.append((name, role, password))
                    count += 1
            path = self.file.with_name("ban-giao.txt")
            write_handoff(path, issued)
            return path

    def save(self, name, role, password, *, current=None):
        name = name.strip().lower()
        if not NAME.fullmatch(name) or role not in ROLES:
            raise ValueError("Tên gồm 3–40 chữ cái không dấu, chữ số, dấu chấm, gạch ngang hoặc gạch dưới.")
        if role != "disabled" and not 12 <= len(password) <= 128:
            raise ValueError("Mật khẩu cần từ 12 đến 128 ký tự.")
        salt = secrets.token_bytes(16)
        digest = password_hash(password, salt) if role != "disabled" else None
        with closing(sqlite3.connect(self.file)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            old = db.execute("SELECT role,salt,digest FROM users WHERE name=?", (name,)).fetchone()
            if current is not None:
                if not old or role != old[0] or not hmac.compare_digest(password_hash(current, old[1]), old[2]):
                    raise ValueError("Mật khẩu hiện tại không đúng hoặc tài khoản đã thay đổi.")
            if old and old[0] == "admin" and role != "admin":
                if db.execute("SELECT COUNT(*) FROM users WHERE role='admin'").fetchone()[0] <= 1:
                    raise ValueError("Cần giữ ít nhất một chủ quản.")
            if role == "disabled" and not old:
                raise ValueError("Không tìm thấy tài khoản cần khóa.")
            db.execute("INSERT OR REPLACE INTO users VALUES(?,?,?,?)", (name, role, salt, digest))
            db.execute("DELETE FROM sessions WHERE username=?", (name,))

    def login(self, name, password, peer):
        now = time.time()
        with self.lock:
            self.failures = {k:v for k,v in self.failures.items() if v[0] > now}
            expiry, count = self.failures.get(peer, (now + 60, 0))
            if count >= 8:
                raise TimeoutError
            self.failures[peer] = (expiry, count+1)
        name = name.strip().lower()
        with closing(sqlite3.connect(self.file)) as db, db:
            row = db.execute("SELECT salt,digest FROM users WHERE name=? AND role!='disabled'", (name,)).fetchone()
            salt, expected = row or (bytes(16), bytes(32))
            if not hmac.compare_digest(password_hash(password, salt), expected):
                return None
            token = secrets.token_urlsafe(32)
            db.execute("DELETE FROM sessions WHERE expires<=?", (now,))
            added = db.execute("""INSERT INTO sessions SELECT ?,name,? FROM users
                        WHERE name=? AND digest=? AND role!='disabled'""",
                        (hashlib.sha256(token.encode()).digest(), now+LIFETIME, name, expected))
            if not added.rowcount:
                return None
        with self.lock:
            self.failures.pop(peer, None)
        return token

    def user(self, token):
        if not token:
            return None
        with closing(sqlite3.connect(self.file)) as db:
            row = db.execute("""SELECT u.name,u.role FROM sessions s JOIN users u ON u.name=s.username
                WHERE s.digest=? AND s.expires>? AND u.role!='disabled'""",
                (hashlib.sha256(token.encode()).digest(), time.time())).fetchone()
        return dict(name=row[0], role=row[1]) if row and row[1] in ROLES else None

    def logout(self, token):
        with closing(sqlite3.connect(self.file)) as db, db:
            db.execute("DELETE FROM sessions WHERE digest=?", (hashlib.sha256(token.encode()).digest(),))


def configure(accounts):
    print("Quản lý tài khoản tại máy trạm.")
    handoff = accounts.provision()
    if handoff:
        print("Tệp bàn giao mật khẩu cá nhân:", handoff)
        return
    if any(role == "admin" for _, role in accounts.list_users()):
        token = accounts.login(input("Tên chủ quản > "), getpass.getpass("Mật khẩu > "), "local")
        if not token or (accounts.user(token) or {}).get("role") != "admin":
            if token:
                accounts.logout(token)
            print("Cần đăng nhập bằng tài khoản chủ quản.")
            return
        accounts.logout(token)
    for user, role in accounts.list_users():
        print(user, ROLES.get(role, role))
    while True:
        name = input("Tên tài khoản mới hoặc cần thay đổi > ").strip().lower()
        role = {"1":"viewer","2":"manager","3":"admin","4":"disabled"}.get(
            input("1 Nhân viên, 2 Quản lý, 3 Chủ quản, 4 Khóa > ").strip())
        if not role:
            continue
        if name in dict(accounts.list_users()) and input("Thay đổi tài khoản này? (y/N) ").lower() != "y":
            continue
        secret = ""
        if role != "disabled":
            secret = getpass.getpass("Mật khẩu (ít nhất 12 ký tự) > ")
            if secret != getpass.getpass("Nhập lại mật khẩu > "):
                print("Mật khẩu không khớp.")
                continue
        try:
            accounts.save(name, role, secret)
            print("Đã lưu", name, role)
            return
        except ValueError as error:
            print(error)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    configure(Accounts())
