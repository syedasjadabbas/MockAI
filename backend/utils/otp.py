"""Checks a 6-digit e-mail code. Each guess is counted in the database before
it is compared, so sending many guesses at once cannot get past the limit."""
import hashlib
import hmac

from fastapi import HTTPException
from pymongo import ReturnDocument

from database import otps_collection

MAX_OTP_ATTEMPTS = 5


def hash_otp(otp: str) -> str:
    return hashlib.sha256(otp.encode("utf-8")).hexdigest()


def check_otp(record: dict, otp: str) -> None:
    """Raises HTTP 400 unless `otp` is the right code for `record`."""
    counted = otps_collection.find_one_and_update(
        {"_id": record["_id"], "attempts": {"$lt": MAX_OTP_ATTEMPTS}},
        {"$inc": {"attempts": 1}},
        return_document=ReturnDocument.AFTER,
    )
    if counted is None:
        otps_collection.delete_one({"_id": record["_id"]})
        raise HTTPException(status_code=400, detail="Too many failed attempts. Please request a new code.")
    if not hmac.compare_digest(hash_otp(otp), counted.get("otp_hash") or ""):
        remaining = MAX_OTP_ATTEMPTS - counted["attempts"]
        raise HTTPException(
            status_code=400,
            detail=f"Invalid verification code. {remaining} attempt{'s' if remaining != 1 else ''} remaining.",
        )
