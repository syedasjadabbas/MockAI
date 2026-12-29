"""
Candidate Authentication API.

Scope for this phase: registration, login, session identity (/me), password
recovery, and change-password. Interview persistence, evaluation, and any
AI-backed endpoints are explicitly out of scope here and are not touched.

Reuses the same infrastructure the Admin Panel already relies on:
- utils/auth.py for bcrypt hashing and JWT creation (hash_password,
  verify_password, create_access_token, verify_token)
- database.py's existing users_collection, with the same document shape
  admin-created candidates already use ({name, email, password, role,
  created_at}) - see routes/admin.py's create_user for the precedent.
- utils/validators.py, a new shared module that mirrors routes/admin.py's
  inline validators exactly, so registration enforces the same rules
  admin-created users implicitly do, without touching admin.py at all.

Mounted at prefix /candidate in main.py, parallel to how admin_router is
mounted at /admin - a fully separate route namespace so nothing here can
collide with or affect the Admin Panel.
"""
import re
import hashlib
import os
import secrets
import string
import time
from datetime import datetime, timedelta
from html import escape

from bson import ObjectId
from fastapi import APIRouter, Depends, HTTPException, Request, status
import jwt
from pydantic import BaseModel, Field

from database import users_collection, admins_collection, otps_collection, invalidate_cache
from middleware.candidate_auth import verify_candidate
from utils.admin_log import log_action
from utils.email import send_email
from utils.auth import (
    PASSWORD_RESET, create_access_token, finish_failed_login, hash_password, read_token, revoke_token,
    sign_token, upgrade_password_hash, verify_password,
)
from utils.otp import check_otp, hash_otp
from utils.rate_limit import client_ip, limit
from utils.validators import (
    check_duplicate_email,
    validate_email,
    validate_password_strength,
    validate_required,
)
from utils.google_auth import verify_google_id_token
from utils.account_lockout import MAX_FAILED_ATTEMPTS, clear_failed_attempts, count_login_attempt, count_unknown_email, ensure_not_locked

router = APIRouter()

def _public_user(user: dict) -> dict:
    """Serializes a user document for API responses - never includes the
    password hash, regardless of caller."""
    return {
        "id": str(user["_id"]),
        "name": user.get("name"),
        "email": user.get("email"),
        "role": user.get("role", "user"),
        "avatar": user.get("avatar"),
        "created_at": user.get("created_at"),
    }


# ---------------------------------------------------------------------------
# Registration - FR01 (Production Email OTP Verification Flow)
# ---------------------------------------------------------------------------

class RegisterRequest(BaseModel):
    name: str = Field(..., max_length=100)
    email: str
    password: str
    confirm_password: str

class VerifyRegisterOtpRequest(BaseModel):
    email: str
    signup_id: str = ""
    otp: str

class ResendRegisterOtpRequest(BaseModel):
    email: str
    signup_id: str = ""


def _signup_query(email: str, signup_id: str) -> dict:
    """The sign-up started by this browser. Someone else who signs up with
    the same address gets a separate one, so the code sent to the owner can
    never confirm a password that a stranger chose."""
    return {"email": email, "type": "candidate_registration",
            "signup_hash": hashlib.sha256(signup_id.encode("utf-8")).hexdigest()}


def _send_candidate_registration_otp_email(to_email: str, name: str, otp: str) -> bool:
    # Escaped: the name is typed by a stranger and goes into an e-mail we send.
    first_name = escape(name.strip().split()[0]) if name and name.strip() else "there"

    html_body = f"""<!DOCTYPE html>
<html>
  <head>
    <meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>MockAI Email Verification</title>
  </head>
  <body style="font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif; background-color: #14100d; padding: 40px 15px; margin: 0; color: #f3ede3;">
    <div style="max-width: 500px; margin: 0 auto; background-color: #1e1814; border: 1px solid #332921; padding: 36px 32px; border-radius: 16px; box-shadow: 0 12px 32px -8px rgba(0, 0, 0, 0.6);">
      
      <!-- Brand Header -->
      <div style="text-align: center; margin-bottom: 28px;">
        <div style="font-size: 26px; font-weight: 700; color: #df9b85; letter-spacing: -0.5px;">
          Mock<span style="color: #f3ede3;">AI</span>
        </div>
        <div style="font-size: 11px; font-weight: 600; text-transform: uppercase; letter-spacing: 1.5px; color: #8e8070; margin-top: 4px;">
          Interview Practice Workspace
        </div>
      </div>

      <!-- Main Card Content -->
      <h2 style="color: #f3ede3; margin: 0 0 12px 0; font-size: 20px; font-weight: 600; text-align: center;">
        Verify your email
      </h2>
      <p style="color: #b6a999; font-size: 14px; line-height: 1.6; margin: 0 0 24px 0; text-align: center;">
        Hi {first_name}, welcome to MockAI! Please enter the 6-digit verification code below to complete your registration.
      </p>

      <!-- 6-Digit OTP Box -->
      <div style="background-color: #14100d; border: 1px solid #7a2333; padding: 20px; text-align: center; border-radius: 12px; margin: 24px 0;">
        <div style="font-family: 'Courier New', Courier, monospace; font-size: 36px; font-weight: 700; color: #df9b85; letter-spacing: 8px; margin-left: 8px;">
          {otp}
        </div>
      </div>

      <!-- Expiry Alert -->
      <div style="background-color: rgba(223, 155, 133, 0.08); border-left: 3px solid #df9b85; padding: 12px 16px; border-radius: 4px; margin-bottom: 24px;">
        <p style="margin: 0; color: #e5ab97; font-size: 13px; font-weight: 600;">
          ⏱ This code expires in 5 minutes.
        </p>
      </div>

      <!-- Security Notice -->
      <p style="color: #8e8070; font-size: 12px; line-height: 1.5; margin: 0; border-top: 1px solid #332921; padding-top: 20px;">
        <strong>Security Notice:</strong> If you did not create a MockAI account, you can safely ignore this email. Never share this code with anyone.
      </p>
    </div>

    <!-- Footer -->
    <div style="text-align: center; margin-top: 24px; color: #6b6055; font-size: 12px;">
      &copy; 2026 MockAI. AI-Powered Interview Practice.
    </div>
  </body>
</html>"""
    return send_email(to_email=to_email, subject="MockAI - Verify Your Email Address", html_content=html_body)


@router.post("/register/send-otp")
@router.post("/register")
def initiate_candidate_registration(data: RegisterRequest, request: Request):
    limit("send-code", client_ip(request), 30, 3600)
    normalized_email = data.email.strip().lower()

    validate_required({"name": data.name, "email": data.email, "password": data.password})
    validate_email(normalized_email)
    validate_password_strength(data.password)

    if data.password != data.confirm_password:
        raise HTTPException(status_code=400, detail="Passwords do not match")

    check_duplicate_email(normalized_email)

    # Check cooldown on resending (minimum 45s between attempts)
    existing = otps_collection.find_one({"email": normalized_email, "type": "candidate_registration"},
                                        sort=[("created_at", -1)])
    if existing and existing.get("created_at"):
        elapsed = (datetime.utcnow() - existing["created_at"]).total_seconds()
        if elapsed < 45:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail=f"Please wait {int(45 - elapsed)}s before requesting another verification code."
            )

    limit("send-code-email", normalized_email, 5, 3600)

    # Generate secure 6-digit OTP
    otp = "".join(secrets.choice(string.digits) for _ in range(6))
    otp_hash = hash_otp(otp)
    hashed_pwd = hash_password(data.password)

    # Store pending registration in otps_collection with 5-minute TTL
    signup_id = secrets.token_urlsafe(32)
    otps_collection.insert_one({
        **_signup_query(normalized_email, signup_id),
        "name": data.name.strip(),
        "password_hash": hashed_pwd,
        "otp_hash": otp_hash,
        "expires_at": datetime.utcnow() + timedelta(minutes=5),
        "created_at": datetime.utcnow(),
        "verified": False,
        "attempts": 0,
    })

    _send_candidate_registration_otp_email(normalized_email, data.name, otp)

    return {"message": "Verification code sent to your email address.", "signup_id": signup_id}


@router.post("/register/verify-otp", status_code=status.HTTP_201_CREATED)
def verify_candidate_registration_otp(data: VerifyRegisterOtpRequest, request: Request):
    limit("verify-code", client_ip(request), 60, 600)
    normalized_email = data.email.strip().lower()
    otp_input = data.otp.strip()

    if len(otp_input) != 6 or not otp_input.isdigit():
        raise HTTPException(status_code=400, detail="Please enter a valid 6-digit verification code.")

    record = otps_collection.find_one(_signup_query(normalized_email, data.signup_id))

    if not record or not record.get("expires_at"):
        raise HTTPException(status_code=400, detail="Verification code has expired or is invalid. Please sign up again.")

    if datetime.utcnow() > record["expires_at"]:
        otps_collection.delete_one({"_id": record["_id"]})
        raise HTTPException(status_code=400, detail="Verification code has expired. Please request a new code.")

    check_otp(record, otp_input)  # at most 5 guesses per code

    # Re-verify duplicate email before activating account
    check_duplicate_email(normalized_email)

    # Create fully activated candidate account
    new_user = {
        "name": record["name"],
        "email": normalized_email,
        "password": record["password_hash"],
        "role": "user",
        "is_verified": True,
        "created_at": datetime.utcnow(),
    }
    result = users_collection.insert_one(new_user)
    invalidate_cache("dashboard_stats")

    # Invalidate every pending sign-up for this address immediately
    otps_collection.delete_many({"email": normalized_email, "type": "candidate_registration"})

    return {
        "message": "Email verified successfully. Account created.",
        "user_id": str(result.inserted_id),
    }


@router.post("/register/resend-otp")
def resend_candidate_registration_otp(data: ResendRegisterOtpRequest, request: Request):
    limit("send-code", client_ip(request), 30, 3600)
    normalized_email = data.email.strip().lower()

    record = otps_collection.find_one(_signup_query(normalized_email, data.signup_id))

    if not record:
        raise HTTPException(status_code=400, detail="No pending registration found. Please sign up again.")

    # Check cooldown (minimum 45s between requests)
    if record.get("created_at"):
        elapsed = (datetime.utcnow() - record["created_at"]).total_seconds()
        if elapsed < 45:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail=f"Please wait {int(45 - elapsed)}s before requesting another verification code."
            )
    limit("send-code-email", normalized_email, 5, 3600)

    otp = "".join(secrets.choice(string.digits) for _ in range(6))
    otp_hash = hash_otp(otp)

    otps_collection.update_one(
        {"_id": record["_id"]},
        {
            "$set": {
                "otp_hash": otp_hash,
                "expires_at": datetime.utcnow() + timedelta(minutes=5),
                "created_at": datetime.utcnow(),
                "attempts": 0,
            }
        }
    )

    _send_candidate_registration_otp_email(normalized_email, record.get("name", ""), otp)

    return {"message": "A new verification code has been sent."}


# ---------------------------------------------------------------------------
# Login - FR02
# ---------------------------------------------------------------------------

class LoginRequest(BaseModel):
    email: str
    password: str


@router.post("/login")
def login_candidate(data: LoginRequest, request: Request):
    limit("candidate-login", client_ip(request), 10, 60)
    started = time.monotonic()
    normalized_email = data.email.strip().lower()

    user = users_collection.find_one({"email": normalized_email})

    # An Admin account can never authenticate here: admins live in a
    # separate collection entirely, so this lookup structurally can't match
    # one. The explicit role check below is defense-in-depth in case a non
    # "user" role ever ends up in users_collection.
    if not user or user.get("role") != "user":
        counted = count_unknown_email("candidate", normalized_email)
        finish_failed_login(started)
        ensure_not_locked(counted)
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid email or password")

    # FR 2-03: per-account lockout after repeated failures (see utils/account_lockout.py)
    counted = count_login_attempt(users_collection, user)
    if not verify_password(data.password, user.get("password") or ""):
        finish_failed_login(started)
        print(f"[SECURITY] Wrong password for candidate {user['_id']}")
        if counted["failed_login_attempts"] >= MAX_FAILED_ATTEMPTS:
            log_action("CANDIDATE_LOCKED", "System", f"Candidate {user['_id']}", severity="warning")
        ensure_not_locked(counted)
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid email or password")
    clear_failed_attempts(users_collection, user)
    upgrade_password_hash(users_collection, user, data.password)
    if user.get("status") == "suspended":
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="This account has been suspended. Please contact support.")

    token_payload = {"user_id": str(user["_id"]), "role": "user"}
    access_token = create_access_token(token_payload)

    return {"access_token": access_token, "token_type": "bearer"}


# ---------------------------------------------------------------------------
# Google OAuth2 Authentication - FR01/FR02 Social Sign-In
# ---------------------------------------------------------------------------

class GoogleAuthRequest(BaseModel):
    id_token: str


@router.post("/google-auth")
@router.post("/auth/google")
def google_candidate_auth(data: GoogleAuthRequest, request: Request):
    req_start = time.time()
    limit("candidate-login", client_ip(request), 10, 60)

    # Step 5: Verify Google ID token (handled in verify_google_id_token with timeout & timing)
    google_user = verify_google_id_token(data.id_token)
    email = google_user["email"]
    sub = google_user["sub"]
    name = google_user["name"]
    avatar = google_user.get("avatar")

    print(f"[GoogleAuth Flow] Step 6: Querying MongoDB collections")

    # Cross-collection check: admin accounts must not authenticate as candidate
    admin = admins_collection.find_one({"email": email})
    if admin:
        print(f"[GoogleAuth Warning] The email is registered as an Admin. Rejecting candidate sign-in.")
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="This email is registered as an administrator. Please sign in via the Admin portal."
        )

    user = users_collection.find_one({"email": email})
    if user:
        print(f"[GoogleAuth Flow] Step 6b: Found existing candidate account (ID: {user['_id']})")
        if user.get("role") != "user":
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Account does not have candidate permissions."
            )
        if user.get("status") == "suspended":
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="This account has been suspended. Please contact support.")
        update_fields = {"is_verified": True}
        if not user.get("google_id"):
            update_fields["google_id"] = sub
        if avatar:
            update_fields["avatar"] = avatar
        if name and not user.get("name"):
            update_fields["name"] = name
        if update_fields:
            users_collection.update_one({"_id": user["_id"]}, {"$set": update_fields})
        user_id = str(user["_id"])
        final_user = users_collection.find_one({"_id": user["_id"]})
    else:
        print(f"[GoogleAuth Flow] Step 6c: Creating new candidate account in MongoDB")
        new_user = {
            "name": name,
            "email": email,
            "google_id": sub,
            "role": "user",
            "is_verified": True,
            "avatar": avatar,
            "created_at": datetime.utcnow(),
        }
        result = users_collection.insert_one(new_user)
        user_id = str(result.inserted_id)
        final_user = users_collection.find_one({"_id": result.inserted_id})
        invalidate_cache("dashboard_stats")

    # Step 7: Issue Candidate JWT Access Token
    print(f"[GoogleAuth Flow] Step 7: Generating Candidate JWT for user_id={user_id}")
    token_payload = {"user_id": user_id, "role": "user"}
    access_token = create_access_token(token_payload)

    total_elapsed = round((time.time() - req_start) * 1000, 2)
    print(f"[GoogleAuth Flow] Step 7b: Auth successful in {total_elapsed}ms! Returning token & profile to frontend")
    return {
        "access_token": access_token,
        "token_type": "bearer",
        "user": _public_user(final_user),
    }


# ---------------------------------------------------------------------------
# Session identity - FR04
# ---------------------------------------------------------------------------

@router.get("/me")
def get_candidate_profile(token_payload: dict = Depends(verify_candidate)):
    user = users_collection.find_one({"_id": ObjectId(token_payload.get("user_id"))})
    if not user:
        raise HTTPException(status_code=404, detail="Account not found")
    return _public_user(user)


# ---------------------------------------------------------------------------
# Update profile - FR05
#
# Scoped to the fields the system's own data model and Profile.jsx actually
# support today (name only) - matches the FYP report's "edit personal
# profile information" without inventing new profile fields the report,
# users_collection schema, and UI don't already define. Deliberately does
# NOT accept email or role in the request body at all (not just "ignores
# them"): the Pydantic model below has no such fields, so there is nothing
# for a crafted payload to smuggle through, and the $set only ever touches
# "name". Ownership is enforced structurally, not by trusting the caller -
# the target _id comes from the verified JWT's user_id, never from the
# request body, so a candidate can only ever update their own document.
# ---------------------------------------------------------------------------

MAX_AVATAR_BYTES = 2 * 1024 * 1024


def _validated_avatar(value: str) -> str:
    """FR 5-03 - only an empty value, an https image URL (e.g. a Google
    profile photo) or a PNG/JPEG/WebP data URL of at most 2 MB is stored."""
    import base64
    value = (value or "").strip()
    if not value:
        return ""
    if value.startswith("https://") and len(value) <= 2048:
        return value
    m = re.match(r"^data:image/(png|jpeg|jpg|webp);base64,([A-Za-z0-9+/=\s]+)$", value)
    if not m:
        raise HTTPException(status_code=400, detail="Profile picture must be a PNG, JPEG or WebP image.")
    try:
        raw = base64.b64decode(m.group(2), validate=False)
    except Exception:
        raise HTTPException(status_code=400, detail="Profile picture could not be read.")
    if len(raw) > MAX_AVATAR_BYTES:
        raise HTTPException(status_code=400, detail="Profile picture must be 2 MB or smaller.")
    signatures = (b"\x89PNG", b"\xff\xd8\xff", b"RIFF")
    if not raw.startswith(signatures):
        raise HTTPException(status_code=400, detail="Profile picture is not a valid image file.")
    return value


class UpdateProfileRequest(BaseModel):
    name: str = Field(None, min_length=1, max_length=100)
    avatar: str = Field(None)


@router.patch("/me")
def update_candidate_profile(data: UpdateProfileRequest, token_payload: dict = Depends(verify_candidate)):
    user_id = ObjectId(token_payload.get("user_id"))
    update_fields = {}
    
    if data.name is not None:
        clean_name = data.name.strip()
        if not clean_name:
            raise HTTPException(status_code=400, detail="name is required")
        update_fields["name"] = clean_name
        
    if data.avatar is not None:
        update_fields["avatar"] = _validated_avatar(data.avatar)
        
    if not update_fields:
        raise HTTPException(status_code=400, detail="No fields to update")
        
    result = users_collection.update_one({"_id": user_id}, {"$set": update_fields})
    if result.matched_count == 0:
        raise HTTPException(status_code=404, detail="Account not found")
        
    updated_user = users_collection.find_one({"_id": user_id})
    return _public_user(updated_user)


# ---------------------------------------------------------------------------
# Logout - the token is refused from now on, even if someone copied it.
# ---------------------------------------------------------------------------

@router.post("/logout")
def logout_candidate(token_payload: dict = Depends(verify_candidate)):
    revoke_token(token_payload)
    return {"message": "Signed out."}


# ---------------------------------------------------------------------------
# Password recovery - FR03
#
# SMTP is already configured for this project (see routes/admin.py's own
# forgot-password/send-otp flows), so this sends a real email using the same
# mechanism. Unlike the Admin forgot-password route, this one:
#   - never changes the password unless the email actually sends, so a
#     delivery failure can't strand an account with a temp password the
#     user never received
#   - never logs the temp password to the console under any circumstance
#   - always returns the same generic response regardless of whether the
#     email exists, to avoid leaking account existence
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# Password recovery - Production OTP Flow
# ---------------------------------------------------------------------------

class ForgotPasswordRequest(BaseModel):
    email: str

class VerifyOtpRequest(BaseModel):
    email: str
    otp: str

class ResetPasswordRequest(BaseModel):
    email: str
    reset_token: str
    new_password: str
    confirm_password: str

GENERIC_RESET_MESSAGE = "If an account exists for this email, a 6-digit verification code has been sent."


def _send_candidate_otp_email(to_email: str, otp: str) -> bool:
    html_body = f"""<!DOCTYPE html>
<html>
  <head>
    <meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>MockAI Password Reset</title>
  </head>
  <body style="font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif; background-color: #14100d; padding: 40px 15px; margin: 0; color: #f3ede3;">
    <div style="max-width: 500px; margin: 0 auto; background-color: #1e1814; border: 1px solid #332921; padding: 36px 32px; border-radius: 16px; box-shadow: 0 12px 32px -8px rgba(0, 0, 0, 0.6);">
      
      <!-- Brand Header -->
      <div style="text-align: center; margin-bottom: 28px;">
        <div style="font-size: 26px; font-weight: 700; color: #df9b85; letter-spacing: -0.5px;">
          Mock<span style="color: #f3ede3;">AI</span>
        </div>
        <div style="font-size: 11px; font-weight: 600; text-transform: uppercase; letter-spacing: 1.5px; color: #8e8070; margin-top: 4px;">
          Interview Practice Workspace
        </div>
      </div>

      <!-- Main Card Content -->
      <h2 style="color: #f3ede3; margin: 0 0 12px 0; font-size: 20px; font-weight: 600; text-align: center;">
        Password Reset Request
      </h2>
      <p style="color: #b6a999; font-size: 14px; line-height: 1.6; margin: 0 0 24px 0; text-align: center;">
        We received a request to reset the password for your MockAI account. Enter the verification code below to continue.
      </p>

      <!-- 6-Digit OTP Box -->
      <div style="background-color: #14100d; border: 1px solid #7a2333; padding: 20px; text-align: center; border-radius: 12px; margin: 24px 0;">
        <div style="font-family: 'Courier New', Courier, monospace; font-size: 36px; font-weight: 700; color: #df9b85; letter-spacing: 8px; margin-left: 8px;">
          {otp}
        </div>
      </div>

      <!-- Expiry Alert -->
      <div style="background-color: rgba(223, 155, 133, 0.08); border-left: 3px solid #df9b85; padding: 12px 16px; border-radius: 4px; margin-bottom: 24px;">
        <p style="margin: 0; color: #e5ab97; font-size: 13px; font-weight: 600;">
          ⏱ This code expires in 5 minutes.
        </p>
      </div>

      <!-- Security Notice -->
      <p style="color: #8e8070; font-size: 12px; line-height: 1.5; margin: 0; border-top: 1px solid #332921; padding-top: 20px;">
        <strong>Security Notice:</strong> If you did not request this password reset, you can safely ignore this email. Never share this code with anyone.
      </p>
    </div>

    <!-- Footer -->
    <div style="text-align: center; margin-top: 24px; color: #6b6055; font-size: 12px;">
      &copy; 2026 MockAI. AI-Powered Interview Practice.
    </div>
  </body>
</html>"""
    return send_email(to_email=to_email, subject="MockAI - Password Reset Verification Code", html_content=html_body)


def _create_password_reset_token(user_id: str, email: str) -> str:
    return sign_token(PASSWORD_RESET, {"user_id": user_id, "email": email}, timedelta(minutes=5))


@router.post("/forgot-password/send-otp")
@router.post("/forgot-password")
def send_candidate_password_reset_otp(data: ForgotPasswordRequest, request: Request):
    limit("send-code", client_ip(request), 30, 3600)
    normalized_email = data.email.strip().lower()
    validate_email(normalized_email)
    user = users_collection.find_one({"email": normalized_email, "role": "user"})

    if user:
        # Check resend rate limit (minimum 45 seconds between requests)
        existing = otps_collection.find_one({"email": normalized_email, "type": "candidate_password_reset"})
        if existing and existing.get("created_at"):
            elapsed = (datetime.utcnow() - existing["created_at"]).total_seconds()
            if elapsed < 45:
                # Same reply as for an unknown address: an error here would
                # reveal that the account exists.
                return {"message": GENERIC_RESET_MESSAGE}
        try:
            limit("reset-code-email", normalized_email, 5, 3600)
        except HTTPException:
            return {"message": GENERIC_RESET_MESSAGE}

        # Generate cryptographically secure 6-digit OTP
        otp = "".join(secrets.choice(string.digits) for _ in range(6))
        otp_hash = hash_otp(otp)

        otps_collection.update_one(
            {"email": normalized_email, "type": "candidate_password_reset"},
            {
                "$set": {
                    "email": normalized_email,
                    "type": "candidate_password_reset",
                    "user_id": str(user["_id"]),
                    "otp_hash": otp_hash,
                    "expires_at": datetime.utcnow() + timedelta(minutes=5),
                    "created_at": datetime.utcnow(),
                    "verified": False,
                    "attempts": 0,
                }
            },
            upsert=True,
        )

        _send_candidate_otp_email(normalized_email, otp)

    # Always return the same message to avoid leaking account existence
    return {"message": GENERIC_RESET_MESSAGE}


@router.post("/forgot-password/verify-otp")
def verify_candidate_password_reset_otp(data: VerifyOtpRequest, request: Request):
    limit("verify-code", client_ip(request), 60, 600)
    normalized_email = data.email.strip().lower()
    otp_input = data.otp.strip()

    if len(otp_input) != 6 or not otp_input.isdigit():
        raise HTTPException(status_code=400, detail="Please enter a valid 6-digit verification code.")

    record = otps_collection.find_one({
        "email": normalized_email,
        "type": "candidate_password_reset",
    })

    if not record or not record.get("expires_at"):
        raise HTTPException(status_code=400, detail="Verification code has expired or is invalid. Please request a new code.")

    if datetime.utcnow() > record["expires_at"]:
        otps_collection.delete_one({"_id": record["_id"]})
        raise HTTPException(status_code=400, detail="Verification code has expired. Please request a new code.")

    check_otp(record, otp_input)  # at most 5 guesses per code

    # Mark verified in database and generate bound reset token
    otps_collection.update_one({"_id": record["_id"]}, {"$set": {"verified": True}})
    reset_token = _create_password_reset_token(record["user_id"], normalized_email)

    return {
        "message": "Verification code confirmed.",
        "reset_token": reset_token,
    }


@router.post("/forgot-password/reset")
def reset_candidate_password(data: ResetPasswordRequest):
    normalized_email = data.email.strip().lower()

    if data.new_password != data.confirm_password:
        raise HTTPException(status_code=400, detail="Passwords do not match.")

    validate_password_strength(data.new_password)

    # Verify cryptographic reset token
    try:
        payload = read_token(PASSWORD_RESET, data.reset_token)
        if payload.get("email") != normalized_email:
            raise HTTPException(status_code=400, detail="Invalid or expired password reset session.")
        user_id = payload.get("user_id")
    except jwt.PyJWTError:
        raise HTTPException(status_code=400, detail="Invalid or expired password reset session. Please request a new code.")

    # Single use: the reset session is only valid while its verified code
    # record exists; it is deleted below, so the same token cannot reset twice.
    verified_record = otps_collection.find_one({
        "email": normalized_email, "type": "candidate_password_reset", "verified": True, "user_id": user_id,
    })
    if not verified_record:
        raise HTTPException(status_code=400, detail="This password reset session has already been used or has expired. Please request a new code.")

    # Check that user exists
    user = users_collection.find_one({"_id": ObjectId(user_id), "role": "user"})
    if not user:
        raise HTTPException(status_code=404, detail="Candidate account not found.")

    # Update password and invalidate the OTP record completely
    users_collection.update_one(
        {"_id": ObjectId(user_id)},
        {"$set": {"password": hash_password(data.new_password), "password_changed_at": datetime.utcnow(),
                  "failed_login_attempts": 0, "locked_until": None}},
    )
    otps_collection.delete_one({"email": normalized_email, "type": "candidate_password_reset"})

    return {"message": "Password reset successfully."}


# ---------------------------------------------------------------------------
# Change password (authenticated) - supports FR03's "set a new password"
# once signed in, e.g. after using a temp password from the flow above.
# Not yet wired to any frontend control (Profile.jsx's UI is explicitly
# out of scope this phase) - exercised here and via the test suite so it's
# ready when profile integration adds the control.
# ---------------------------------------------------------------------------

class ChangePasswordRequest(BaseModel):
    old_password: str
    new_password: str


@router.put("/change-password")
def change_candidate_password(data: ChangePasswordRequest, token_payload: dict = Depends(verify_candidate)):
    user = users_collection.find_one({"_id": ObjectId(token_payload.get("user_id"))})
    if not user:
        raise HTTPException(status_code=404, detail="Account not found")

    limit("change-password", str(user["_id"]), 10, 900)
    if not verify_password(data.old_password, user.get("password") or ""):
        raise HTTPException(status_code=400, detail="Current password is incorrect")

    validate_password_strength(data.new_password)

    users_collection.update_one(
        {"_id": user["_id"]},
        {"$set": {"password": hash_password(data.new_password), "password_changed_at": datetime.utcnow()}},
    )

    # Tokens issued before the change stop working (utils/auth.py
    # token_is_outdated); the frontend signs the candidate out as well.
    return {"message": "Password updated successfully"}
