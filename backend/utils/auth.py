import calendar
import hashlib
import hmac
import os
import threading
import time
import unicodedata
import uuid
from datetime import datetime, timedelta
import jwt
from fastapi import HTTPException, status
from dotenv import load_dotenv

# Load environment variables
load_dotenv()

SECRET_KEY = os.getenv("SECRET_KEY")
if not SECRET_KEY:
    # No well-known fallback: without a configured key, tokens are signed
    # with a random per-process key (users must sign in again after a restart).
    import secrets
    SECRET_KEY = secrets.token_urlsafe(48)
    print("[SECURITY WARNING] SECRET_KEY is not set; using a temporary random signing key.")
ALGORITHM = "HS256"

# What each kind of token is for. Every purpose has its own signing key and
# audience, so one kind can never pass as another.
CANDIDATE, ADMIN, PASSWORD_RESET = "candidate", "admin", "password-reset"
_AUDIENCE_OF_ROLE = {"user": CANDIDATE, "admin": ADMIN}


def _signing_key(audience: str) -> bytes:
    return hmac.new(SECRET_KEY.encode("utf-8"), f"mockai-token:{audience}".encode("utf-8"), hashlib.sha256).digest()


def sign_token(audience: str, claims: dict, lifetime: timedelta) -> str:
    now = int(time.time())
    return jwt.encode({**claims, "aud": audience, "iat": now, "exp": now + int(lifetime.total_seconds()),
                       "jti": uuid.uuid4().hex}, _signing_key(audience), algorithm=ALGORITHM)


def read_token(audience: str, token: str) -> dict:
    """The token's contents. Raises jwt.PyJWTError unless it is genuine,
    unexpired and meant for this purpose."""
    return jwt.decode(token, _signing_key(audience), algorithms=[ALGORITHM], audience=audience,
                      options={"require": ["exp", "iat", "aud", "jti"]})

import bcrypt as _bcrypt_lib
from cryptography.exceptions import InvalidKey
from cryptography.hazmat.primitives.kdf.argon2 import Argon2id

# Argon2id with OWASP's minimum cost. Unlike bcrypt it uses the whole password.
_ARGON2 = {"length": 32, "iterations": 2, "lanes": 1, "memory_cost": 19 * 1024}
# Each check needs 19 MB, so only a few run at the same time.
_hash_slots = threading.BoundedSemaphore(4)
FAILED_LOGIN_SECONDS = 0.5


def _password_bytes(password: str) -> bytes:
    # The same password can be typed as different Unicode sequences.
    return unicodedata.normalize("NFC", password).encode("utf-8")

def hash_password(password: str) -> str:
    """Return the hashed version of a plain password."""
    with _hash_slots:
        return Argon2id(salt=os.urandom(16), **_ARGON2).derive_phc_encoded(_password_bytes(password))

def verify_password(plain_password: str, hashed_password: str) -> bool:
    """Return True if the plain password matches the hashed password."""
    try:
        with _hash_slots:
            if hashed_password.startswith("$argon2id$"):
                Argon2id.verify_phc_encoded(_password_bytes(plain_password), hashed_password)
                return True
            # Accounts created before Argon2id: bcrypt read only the first 72 bytes.
            return _bcrypt_lib.checkpw(plain_password.encode("utf-8")[:72], hashed_password.encode("utf-8"))
    except (InvalidKey, ValueError, TypeError, AttributeError):
        return False

def upgrade_password_hash(collection, account: dict, plain_password: str) -> None:
    """After a successful login, replaces an old bcrypt hash with Argon2id."""
    old = account.get("password")
    if old and not old.startswith("$argon2id$"):
        collection.update_one({"_id": account["_id"], "password": old},
                              {"$set": {"password": hash_password(plain_password)}})

def create_access_token(data: dict) -> str:
    """A 24-hour session for the account in `data` (user_id and role)."""
    return sign_token(_AUDIENCE_OF_ROLE[data["role"]], data, timedelta(hours=24))

def finish_failed_login(started: float) -> None:
    """Every refused login takes the same time, so it does not reveal which
    e-mails are registered. `started` is time.monotonic() at the beginning."""
    time.sleep(max(0.0, FAILED_LOGIN_SECONDS - (time.monotonic() - started)))

def revoke_token(payload: dict) -> None:
    """Sign out: this session stops working at once (kept until it would
    expire). It is blocked by its ID, because one session can be written as
    slightly different token texts."""
    from database import revoked_tokens_collection
    revoked_tokens_collection.update_one(
        {"_id": payload["jti"]}, {"$set": {"expires_at": datetime.utcfromtimestamp(payload["exp"])}}, upsert=True)

def token_is_revoked(payload: dict) -> bool:
    from database import revoked_tokens_collection
    return revoked_tokens_collection.find_one({"_id": payload["jti"]}, {"_id": 1}) is not None

def token_is_outdated(payload: dict, account: dict) -> bool:
    """True if the password was changed after this token was issued."""
    changed = account.get("password_changed_at")
    return bool(changed) and (payload.get("iat") or 0) < calendar.timegm(changed.utctimetuple())

def verify_token(token: str, audience: str) -> dict:
    """The contents of a valid session of this kind, or HTTP 401."""
    credentials_exception = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Could not validate credentials",
        headers={"WWW-Authenticate": "Bearer"},
    )
    try:
        payload = read_token(audience, token)
    except jwt.PyJWTError:
        raise credentials_exception
    if not payload.get("user_id") or token_is_revoked(payload):
        raise credentials_exception
    return payload
