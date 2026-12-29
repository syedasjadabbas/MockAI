import calendar
import hashlib
import os
import threading
import time
import unicodedata
import uuid
from datetime import datetime, timedelta
from jose import JWTError, jwt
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
    """Create a new JWT access token with a 24-hour expiration."""
    to_encode = data.copy()
    expire = datetime.utcnow() + timedelta(hours=24)
    to_encode.update({"exp": expire, "iat": int(time.time()), "jti": uuid.uuid4().hex})
    
    encoded_jwt = jwt.encode(to_encode, SECRET_KEY, algorithm=ALGORITHM)
    return encoded_jwt

def finish_failed_login(started: float) -> None:
    """Every refused login takes the same time, so it does not reveal which
    e-mails are registered. `started` is time.monotonic() at the beginning."""
    time.sleep(max(0.0, FAILED_LOGIN_SECONDS - (time.monotonic() - started)))

def _token_id(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()

def revoke_token(token: str, payload: dict) -> None:
    """Sign out: this token stops working at once (kept until it would expire)."""
    from database import revoked_tokens_collection
    revoked_tokens_collection.update_one(
        {"_id": _token_id(token)},
        {"$set": {"expires_at": datetime.utcfromtimestamp(payload["exp"])}}, upsert=True)

def token_is_revoked(token: str) -> bool:
    from database import revoked_tokens_collection
    return revoked_tokens_collection.find_one({"_id": _token_id(token)}, {"_id": 1}) is not None

def token_is_outdated(payload: dict, account: dict) -> bool:
    """True if the password was changed after this token was issued."""
    changed = account.get("password_changed_at")
    return bool(changed) and (payload.get("iat") or 0) < calendar.timegm(changed.utctimetuple())

def verify_token(token: str) -> dict:
    """
    Decode and verify a JWT token's signature/expiry and return its raw payload.

    This is role-agnostic by design: it only guarantees the token is validly
    signed, unexpired, and carries a user_id. Callers that require a specific
    role (e.g. middleware/admin_auth.py's verify_admin, or
    middleware/candidate_auth.py's verify_candidate) must check
    payload.get("role") themselves after calling this. This lets a single
    shared JWT utility serve multiple roles without one role's dependency
    silently accepting another role's token.
    """
    credentials_exception = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Could not validate credentials",
        headers={"WWW-Authenticate": "Bearer"},
    )

    try:
        payload = jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])
        user_id = payload.get("user_id")

        if not user_id or token_is_revoked(token):
            raise credentials_exception

        return payload
    except JWTError:
        raise credentials_exception
