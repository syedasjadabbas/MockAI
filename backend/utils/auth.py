import calendar
import os
import time
from datetime import datetime, timedelta
from jose import JWTError, jwt
from passlib.context import CryptContext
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

# Password hashing context setup with resilient fallback
try:
    pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")
except Exception:
    pwd_context = None

def hash_password(password: str) -> str:
    """Return the hashed version of a plain password."""
    if pwd_context is not None:
        try:
            return pwd_context.hash(password)
        except Exception:
            pass
    # Resilient direct bcrypt fallback
    pwd_bytes = password.encode("utf-8")[:72]
    salt = _bcrypt_lib.gensalt()
    return _bcrypt_lib.hashpw(pwd_bytes, salt).decode("utf-8")

def verify_password(plain_password: str, hashed_password: str) -> bool:
    """Return True if the plain password matches the hashed password."""
    if pwd_context is not None:
        try:
            return pwd_context.verify(plain_password, hashed_password)
        except Exception:
            pass
    # Resilient direct bcrypt fallback
    try:
        pwd_bytes = plain_password.encode("utf-8")[:72]
        return _bcrypt_lib.checkpw(pwd_bytes, hashed_password.encode("utf-8"))
    except Exception:
        return False

def create_access_token(data: dict) -> str:
    """Create a new JWT access token with a 24-hour expiration."""
    to_encode = data.copy()
    expire = datetime.utcnow() + timedelta(hours=24)
    to_encode.update({"exp": expire, "iat": int(time.time())})
    
    encoded_jwt = jwt.encode(to_encode, SECRET_KEY, algorithm=ALGORITHM)
    return encoded_jwt

# Compared when an e-mail is unknown, so the reply takes as long as for a real
# account and does not reveal which e-mails are registered.
_DUMMY_HASH = hash_password("no-account-has-this-password")

def spend_password_check_time(plain_password: str) -> None:
    verify_password(plain_password, _DUMMY_HASH)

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

        if not user_id:
            raise credentials_exception

        return payload
    except JWTError:
        raise credentials_exception
