"""Accounts, passwords and login tokens.

Everything is stored in one JSON file.  Passwords are hashed with PBKDF2
(standard library only, no extra dependency) and login tokens are signed
with HMAC so they cannot be forged.
"""

import base64
import hashlib
import hmac
import json
import os
import secrets
import threading
import time

from . import config, db

USERS_FILE = os.path.join(config.DATA_DIR, "users.json")
_lock = threading.RLock()   # re-entrant: _write is called while _lock is held

ROLES = {
    "admin": "管理员（可以生成分镜表 / 分镜脚本 / 分镜图）",
    "client": "前台账号（只看九宫格分镜表，可以编辑）",
}

TOKEN_TTL = 60 * 60 * 24 * 14   # 14 days


# --------------------------------------------------------------------------
# Password hashing
# --------------------------------------------------------------------------

def hash_password(password, salt=None):
    """Return "pbkdf2$<iterations>$<salt>$<hash>" for the given password."""
    salt = salt or secrets.token_hex(16)
    iterations = 120000
    digest = hashlib.pbkdf2_hmac(
        "sha256", (password or "").encode("utf-8"), salt.encode("utf-8"),
        iterations,
    ).hex()
    return f"pbkdf2${iterations}${salt}${digest}"


def verify_password(password, stored):
    """Check a password against a stored hash."""
    try:
        _algo, iterations, salt, digest = (stored or "").split("$", 3)
    except ValueError:
        return False
    if _algo != "pbkdf2":
        return False
    calc = hashlib.pbkdf2_hmac(
        "sha256", (password or "").encode("utf-8"), salt.encode("utf-8"),
        int(iterations),
    ).hex()
    return hmac.compare_digest(calc, digest)


# --------------------------------------------------------------------------
# Tokens
# --------------------------------------------------------------------------

def _secret():
    """A stable secret, kept in the users file."""
    data = _read()
    secret = data.get("secret")
    if not secret:
        with _lock:
            data = _read()
            secret = data.get("secret")
            if not secret:
                secret = secrets.token_hex(32)
                data["secret"] = secret
                _write(data)
    return secret


def make_token(user_id, ttl=TOKEN_TTL):
    """Create a signed login token."""
    payload = {"uid": user_id, "exp": int(time.time()) + ttl}
    raw = base64.urlsafe_b64encode(
        json.dumps(payload, separators=(",", ":")).encode("utf-8")
    ).decode("ascii").rstrip("=")
    sig = hmac.new(_secret().encode("utf-8"), raw.encode("ascii"),
                   hashlib.sha256).hexdigest()[:40]
    return f"{raw}.{sig}"


def read_token(token):
    """Return the payload of a valid token, or None."""
    if not token or "." not in token:
        return None
    raw, _, sig = token.rpartition(".")
    expect = hmac.new(_secret().encode("utf-8"), raw.encode("ascii"),
                      hashlib.sha256).hexdigest()[:40]
    if not hmac.compare_digest(sig, expect):
        return None
    try:
        padded = raw + "=" * (-len(raw) % 4)
        payload = json.loads(base64.urlsafe_b64decode(padded).decode("utf-8"))
    except Exception:
        return None
    if int(payload.get("exp", 0)) < time.time():
        return None
    return payload


# --------------------------------------------------------------------------
# Storage
# --------------------------------------------------------------------------

def _read():
    """The accounts and the signing secret."""
    return {
        "users": db.get(db.NS_USERS, "users", []) or [],
        "secret": db.get(db.NS_SECRET, "secret", "") or "",
    }


def _write(data):
    with _lock:
        db.put(db.NS_USERS, "users", data.get("users") or [])
        db.put(db.NS_SECRET, "secret", data.get("secret") or "")
    return data


def _public(user):
    """A user without the password hash."""
    return {
        "id": user.get("id"),
        "username": user.get("username"),
        "role": user.get("role", "client"),
        "created_at": user.get("created_at", ""),
    }


def list_users():
    return [_public(u) for u in _read()["users"]]


def get_user(user_id):
    for u in _read()["users"]:
        if u.get("id") == user_id:
            return u
    return None


def get_user_by_name(username):
    name = (username or "").strip().lower()
    for u in _read()["users"]:
        if (u.get("username") or "").strip().lower() == name:
            return u
    return None


def create_user(username, password, role="client"):
    """Create an account.  Returns (user, error)."""
    username = (username or "").strip()
    if not username:
        return None, "用户名不能为空"
    if len(username) > 40:
        return None, "用户名太长了"
    if not password or len(password) < 4:
        return None, "密码至少 4 位"
    if role not in ROLES:
        role = "client"
    if get_user_by_name(username):
        return None, "这个用户名已经存在了"

    user = {
        "id": f"u_{secrets.token_hex(8)}",
        "username": username,
        "password_hash": hash_password(password),
        "role": role,
        "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    with _lock:
        data = _read()
        data.setdefault("users", []).append(user)
        _write(data)
    return _public(user), None


def set_password(user_id, password):
    if not password or len(password) < 4:
        return False, "密码至少 4 位"
    with _lock:
        data = _read()
        for u in data.get("users", []):
            if u.get("id") == user_id:
                u["password_hash"] = hash_password(password)
                _write(data)
                return True, None
    return False, "找不到这个账号"


def set_role(user_id, role):
    if role not in ROLES:
        return False, "未知权限"
    with _lock:
        data = _read()
        for u in data.get("users", []):
            if u.get("id") == user_id:
                u["role"] = role
                _write(data)
                return True, None
    return False, "找不到这个账号"


def delete_user(user_id):
    with _lock:
        data = _read()
        before = len(data.get("users", []))
        data["users"] = [u for u in data.get("users", []) if u.get("id") != user_id]
        _write(data)
        return len(data["users"]) < before


def login(username, password):
    """Check the credentials.  Returns (user, error)."""
    user = get_user_by_name(username)
    if not user or not verify_password(password, user.get("password_hash")):
        return None, "用户名或密码不对"
    return _public(user), None


def ensure_admin():
    """Make sure there is at least one admin account.

    On the very first run a default account is created so the platform is
    not locked out; the password can be changed in the sidebar.
    """
    users = _read()["users"]
    if any(u.get("role") == "admin" for u in users):
        return None
    user, _ = create_user("admin", "admin123", "admin")
    return user
