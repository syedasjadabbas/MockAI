"""
Per-account login lockout - FR 2-03 ("prevent unauthorized login attempts")
and NFR 8-02, test case TC-06 ("Multiple failed attempts -> Account
protection triggered").

The per-address limiter slows one client down, but an attacker with many
addresses could keep guessing one account's password. After
MAX_FAILED_ATTEMPTS wrong passwords in a row the account is locked for
LOCKOUT_MINUTES, wherever the attempts came from.

Every attempt is counted in the database BEFORE the password is checked, in
one step, so sending many guesses at once cannot get past the limit.

State lives on the account document itself (users or admins collection):
  failed_login_attempts: int
  locked_until: datetime | None
"""
import hashlib
import os
from datetime import datetime, timedelta

from fastapi import HTTPException, status
from pymongo import ReturnDocument

MAX_FAILED_ATTEMPTS = int(os.getenv("LOGIN_MAX_FAILED_ATTEMPTS", "5"))
LOCKOUT_MINUTES = int(os.getenv("LOGIN_LOCKOUT_MINUTES", "15"))


def _minutes_remaining(locked_until: datetime) -> int:
    seconds = (locked_until - datetime.utcnow()).total_seconds()
    return max(1, int(seconds // 60) + (1 if seconds % 60 else 0))


def ensure_not_locked(account: dict) -> None:
    """Raises HTTP 423 if the account is currently locked."""
    locked_until = account.get("locked_until")
    if isinstance(locked_until, datetime) and locked_until > datetime.utcnow():
        raise HTTPException(
            status_code=status.HTTP_423_LOCKED,
            detail=(
                "This account is temporarily locked after repeated failed sign-in attempts. "
                f"Try again in {_minutes_remaining(locked_until)} minute(s) or reset your password."
            ),
        )


def count_login_attempt(collection, account: dict) -> dict:
    """
    Counts one attempt and returns the updated account. Call it before
    checking the password. Raises HTTP 423 if the account is locked. The
    attempt that reaches the limit is still checked; it locks the account
    unless the password turns out to be right (clear_failed_attempts).
    """
    now = datetime.utcnow()
    lock_expired = {"$eq": [{"$type": "$locked_until"}, "date"]}  # the filter only lets past dates through
    counted = collection.find_one_and_update(
        {"_id": account["_id"], "$or": [{"locked_until": None}, {"locked_until": {"$lte": now}}]},
        [
            {"$set": {
                "failed_login_attempts": {"$add": [
                    {"$cond": [lock_expired, 0, {"$ifNull": ["$failed_login_attempts", 0]}]}, 1]},
                "last_login_attempt_at": now,
            }},
            {"$set": {"locked_until": {"$cond": [
                {"$gte": ["$failed_login_attempts", MAX_FAILED_ATTEMPTS]},
                now + timedelta(minutes=LOCKOUT_MINUTES), None]}}},
        ],
        return_document=ReturnDocument.AFTER,
    )
    if counted is None:
        ensure_not_locked(collection.find_one({"_id": account["_id"]}) or {})
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid email or password")
    return counted


def count_unknown_email(area: str, email: str) -> dict:
    """Counts and locks an unknown e-mail exactly like a real account, so the
    lock does not reveal which e-mails are registered. Only a hash is kept,
    for a day. Raises HTTP 423 when locked."""
    from database import unknown_logins_collection
    _id = hashlib.sha256(f"{area}:{email}".encode("utf-8")).hexdigest()
    unknown_logins_collection.update_one(
        {"_id": _id}, {"$set": {"expires_at": datetime.utcnow() + timedelta(days=1)}}, upsert=True)
    return count_login_attempt(unknown_logins_collection, {"_id": _id})


def clear_failed_attempts(collection, account: dict) -> None:
    """Resets the counter after a successful login or a password reset."""
    collection.update_one(
        {"_id": account["_id"]},
        {"$set": {"failed_login_attempts": 0, "locked_until": None}},
    )
