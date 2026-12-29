from fastapi import APIRouter, HTTPException, status, Depends, Request
from pydantic import BaseModel
from bson import ObjectId
from database import (
    users_collection,
    interviews_collection,
    serialize_mongo,
    admin_logs_collection,
    admins_collection,
    otps_collection,
    categories_collection,
    questions_collection,
    surveys_collection,
    get_cached,
    set_cached,
    invalidate_cache
)
from utils.auth import (create_access_token, finish_failed_login, hash_password, revoke_token, token_is_outdated,
                        upgrade_password_hash, verify_password)
from utils.otp import check_otp, hash_otp
from utils.rate_limit import client_ip, limit
from utils.validators import validate_email, validate_password_strength
from middleware.admin_auth import verify_admin
from utils.admin_log import log_action, log_view
from services.safe_errors import without_raw_errors
from utils.startup_checks import is_production
from utils.account_lockout import (MAX_FAILED_ATTEMPTS, clear_failed_attempts, count_login_attempt, count_unknown_email,
                                   ensure_not_locked)
from datetime import datetime, timedelta
from html import escape
import calendar
import hashlib
import os
import secrets
import string
import time

router = APIRouter()

# mockai.com belongs to someone else: a reset e-mail to an address there would
# hand them the admin panel.
NO_RESET_DOMAINS = ("mockai.com",)
TEMP_PASSWORD_MINUTES = 15

def _temp_password_matches(user: dict, password: str) -> bool:
    expires = user.get("temp_password_expires_at")
    return bool(expires and expires > datetime.utcnow()
                and verify_password(password, user.get("temp_password") or ""))

class LoginRequest(BaseModel):
    email: str
    password: str

class ChangePasswordRequest(BaseModel):
    old_password: str
    new_password: str

LOGIN_CODE_MINUTES = 10


def login_code_required() -> bool:
    """Second step of an admin login: a code sent by e-mail. On in production
    unless ADMIN_LOGIN_CODE=off, which is only for when e-mail is broken."""
    choice = (os.getenv("ADMIN_LOGIN_CODE") or "").strip().lower()
    return choice == "on" or (choice != "off" and is_production())


def _login_id_hash(login_id: str) -> str:
    return hashlib.sha256(login_id.encode("utf-8")).hexdigest()


def _start_login_code(user: dict) -> dict:
    email = user["email"]
    if email.endswith(tuple("@" + d for d in NO_RESET_DOMAINS)):
        # Nobody here can read that mailbox, and its owner must not get codes.
        log_action("LOGIN_REFUSED", email, email, severity="warning")
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN,
                            detail="This account cannot receive a sign-in code. Please use another admin account.")
    limit("admin-login-code", email, 10, 3600)
    code = "".join(secrets.choice(string.digits) for _ in range(6))
    login_id = secrets.token_urlsafe(32)
    now = datetime.utcnow()
    otps_collection.insert_one({
        "type": "admin_login", "email": email, "admin_id": user["_id"], "login_hash": _login_id_hash(login_id),
        "otp_hash": hash_otp(code), "attempts": 0, "created_at": now,
        "expires_at": now + timedelta(minutes=LOGIN_CODE_MINUTES),
    })
    send_email(to_email=email, subject="MockAI Admin - Your sign-in code", sender_display_name="MockAI Admin", html_content=f"""
    <html>
      <body style="font-family: Arial, sans-serif; background-color: #080a10; padding: 40px 20px; margin: 0;">
        <div style="max-width: 500px; margin: 0 auto; background-color: #0f1624; padding: 30px; border-radius: 16px;">
          <h2 style="color: #ffffff; margin-top: 0;">MockAI Admin sign-in</h2>
          <p style="color: #94a3b8; font-size: 15px;">Enter this code to finish signing in. It works for {LOGIN_CODE_MINUTES} minutes.</p>
          <p style="color: #ffffff; font-family: monospace; font-size: 28px; font-weight: bold; letter-spacing: 4px; text-align: center;">{code}</p>
          <p style="color: #94a3b8; font-size: 14px;">If you did not try to sign in, someone knows your password. Change it now.</p>
        </div>
      </body>
    </html>
    """)
    return {"code_required": True, "login_id": login_id}


def _finish_login(user: dict) -> dict:
    log_action("LOGIN", user["email"], user["email"])
    return {"access_token": create_access_token({"user_id": str(user["_id"]), "role": "admin"}), "token_type": "bearer"}


class LoginCodeRequest(BaseModel):
    login_id: str
    code: str


@router.post("/login/verify-code")
def verify_admin_login_code(data: LoginCodeRequest, request: Request):
    limit("admin-login", client_ip(request), 10, 60)
    expired = HTTPException(status_code=400, detail="This code has expired. Please sign in again.")
    record = otps_collection.find_one({"type": "admin_login", "login_hash": _login_id_hash(data.login_id)})
    if not record or record["expires_at"] < datetime.utcnow():
        raise expired
    try:
        check_otp(record, data.code.strip())
    except HTTPException:
        log_action("LOGIN_CODE_FAILED", record["email"], "Admin login", severity="warning")
        raise
    if otps_collection.delete_one({"_id": record["_id"]}).deleted_count != 1:
        raise expired  # already used
    user = admins_collection.find_one({"_id": record["admin_id"], "role": "admin"})
    started = calendar.timegm(record["created_at"].utctimetuple())
    if not user or token_is_outdated({"iat": started}, user):
        raise expired  # removed, or the password was changed meanwhile
    return _finish_login(user)


@router.post("/logout")
def admin_logout(token_payload: dict = Depends(verify_admin)):
    revoke_token(token_payload)
    return {"message": "Signed out."}


@router.post("/login")
def admin_login(login_data: LoginRequest, request: Request):
    limit("admin-login", client_ip(request), 10, 60)
    started = time.monotonic()
    normalized_email = login_data.email.strip().lower()

    # 1. Find user in admins_collection using email
    user = admins_collection.find_one({"email": normalized_email})
    
    # 2. If user not found -> return 401
    if not user or user.get("role") != "admin":
        counted = count_unknown_email("admin", normalized_email)
        finish_failed_login(started)
        # The typed text is not kept: it can be a mistyped password.
        log_action("LOGIN_FAILED", "Unknown email", "Admin login", severity="warning")
        ensure_not_locked(counted)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, 
            detail="Invalid email or password"
        )
        
    # 4. Verify password
    # FR 2-03 / FR 33-03: per-account lockout after repeated failures
    stored_password = user.get("password") or user.get("password_hash", "")
    if _temp_password_matches(user, login_data.password):
        # The e-mailed password was used: it now replaces the old one.
        admins_collection.update_one({"_id": user["_id"]}, {
            "$set": {"password": user["temp_password"], "password_changed_at": datetime.utcnow(),
                     "failed_login_attempts": 0, "locked_until": None},
            "$unset": {"temp_password": "", "temp_password_expires_at": ""},
        })
    else:
        counted = count_login_attempt(admins_collection, user)
        if not verify_password(login_data.password, stored_password):
            finish_failed_login(started)
            log_action("LOGIN_FAILED", normalized_email, "Admin login", severity="warning")
            if counted["failed_login_attempts"] >= MAX_FAILED_ATTEMPTS:
                log_action("ACCOUNT_LOCKED", normalized_email, normalized_email, severity="warning")
            ensure_not_locked(counted)
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid email or password"
            )
        upgrade_password_hash(admins_collection, user, login_data.password)
    clear_failed_attempts(admins_collection, user)
        
    # 5. Second step, or the session itself
    if login_code_required():
        return _start_login_code(user)
    return _finish_login(user)

@router.put("/change-password")
def change_admin_password(
    data: ChangePasswordRequest, 
    token_payload: dict = Depends(verify_admin)
):
    user_id = token_payload.get("user_id")
    
    # Fetch user from db
    user = admins_collection.find_one({"_id": ObjectId(user_id)})
    if not user:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, 
            detail="User not found"
        )
        
    # Verify old password
    limit("admin-change-password", user_id, 10, 900)
    if not verify_password(data.old_password, user.get("password") or user.get("password_hash", "")):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, 
            detail="Incorrect old password"
        )
        
    validate_password_strength(data.new_password)

    # Hash new password and update
    hashed_new_pw = hash_password(data.new_password)
    admins_collection.update_one(
        {"_id": ObjectId(user_id)},
        {"$set": {"password": hashed_new_pw, "password_changed_at": datetime.utcnow()},
         "$unset": {"temp_password": "", "temp_password_expires_at": ""}}
    )
    
    log_action("UPDATE", user.get("email", "Unknown"), "Admin Password")
    # Every older session stops working, so this one gets a new token.
    return {
        "message": "Password updated successfully",
        "access_token": create_access_token({"user_id": user_id, "role": "admin"}),
    }

from fastapi import File, UploadFile
import uuid

@router.get("/me")
def get_admin_profile(token_payload: dict = Depends(verify_admin)):
    admin_user = admins_collection.find_one({"_id": ObjectId(token_payload.get("user_id"))})
    if not admin_user:
        raise HTTPException(status_code=404, detail="Admin not found")
    return {
        "name": admin_user.get("name", "Admin User"),
        "email": admin_user.get("email"),
        "role": admin_user.get("role", "admin"),
        "profile_picture": admin_user.get("profile_picture")
    }

class UpdateNameRequest(BaseModel):
    name: str

@router.patch("/update-name")
def update_admin_name(data: UpdateNameRequest, token_payload: dict = Depends(verify_admin)):
    if not data.name or not data.name.strip():
        raise HTTPException(status_code=400, detail="Name cannot be empty")
    admin_id = token_payload.get("user_id")
    admins_collection.update_one(
        {"_id": ObjectId(admin_id)},
        {"$set": {"name": data.name.strip()}}
    )
    admin = admins_collection.find_one({"_id": ObjectId(admin_id)})
    log_action("UPDATE", admin.get("email", "Unknown"), "Admin Name", severity="info")
    return {"message": "Name updated successfully", "name": data.name.strip()}

@router.post("/profile-picture")
async def upload_profile_picture(file: UploadFile = File(...), token_payload: dict = Depends(verify_admin)):
    content = await file.read(2 * 1024 * 1024 + 1)
    if len(content) > 2 * 1024 * 1024:
        raise HTTPException(status_code=400, detail="File size exceeds 2MB limit")
        
    # The type comes from the file itself, never from its name: a web page
    # named .html must not be stored where browsers would run it.
    if content.startswith(b"\xff\xd8\xff"):
        ext = "jpg"
    elif content.startswith(b"\x89PNG\r\n\x1a\n"):
        ext = "png"
    else:
        raise HTTPException(status_code=400, detail="Only JPG and PNG files are allowed")
    filename = f"{uuid.uuid4()}.{ext}"
    filepath = f"uploads/{filename}"
    
    with open(filepath, "wb") as f:
        f.write(content)
        
    admin_id = token_payload.get("user_id")
    file_url = f"/uploads/{filename}"
    admins_collection.update_one(
        {"_id": ObjectId(admin_id)},
        {"$set": {"profile_picture": file_url}}
    )
    
    admin_email = admins_collection.find_one({"_id": ObjectId(admin_id)}).get("email")
    log_action("UPDATE", admin_email, "Profile Picture")
    return {"message": "Profile picture updated", "url": file_url}

class ForgotPasswordRequest(BaseModel):
    email: str

from utils.email import send_email

@router.post("/forgot-password")
def forgot_password(data: ForgotPasswordRequest, request: Request):
    email = data.email.strip().lower()
    limit("admin-forgot", client_ip(request), 5, 3600)
    # Same reply for every address, so it does not reveal who is an admin.
    reply = {"message": "If this is an admin email, a temporary password has been sent."}
    user = admins_collection.find_one({"email": email})
    if not user or email.endswith(tuple("@" + d for d in NO_RESET_DOMAINS)):
        return reply
    limit("admin-forgot-email", email, 3, 3600)

    # The current password keeps working until the temporary one is used, so
    # a stranger who submits this form cannot lock the admin out.
    temp_password = ''.join(secrets.choice(string.ascii_letters + string.digits) for _ in range(14))
    admins_collection.update_one({"_id": user["_id"]}, {"$set": {
        "temp_password": hash_password(temp_password),
        "temp_password_expires_at": datetime.utcnow() + timedelta(minutes=TEMP_PASSWORD_MINUTES),
    }})
    
    html_body = f"""
    <html>
      <body style="font-family: 'Inter', Arial, sans-serif; background-color: #080a10; padding: 40px 20px; margin: 0;">
        <div style="max-width: 500px; margin: 0 auto; background-color: #0f1624; border: 1px solid rgba(255, 255, 255, 0.05); padding: 30px; border-radius: 16px; box-shadow: 0 10px 30px -10px rgba(0, 0, 0, 0.5);">
          <h2 style="color: #ffffff; margin-top: 0; font-size: 24px; font-weight: 700;">MockAI Password Reset</h2>
          <p style="color: #94a3b8; font-size: 15px; line-height: 1.5;">Hello Admin,</p>
          <p style="color: #94a3b8; font-size: 15px; line-height: 1.5;">Your temporary password for the MockAI Admin Portal is:</p>
          
          <div style="background: rgba(99, 102, 241, 0.1); border: 1px solid rgba(99, 102, 241, 0.2); padding: 16px; text-align: center; border-radius: 8px; margin: 24px 0;">
            <span style="font-family: monospace; font-size: 22px; font-weight: bold; color: #818cf8; letter-spacing: 2px;">
              {temp_password}
            </span>
          </div>
          
          <p style="color: #ef4444; font-size: 14px; margin-bottom: 0;">
            <strong>It works for {TEMP_PASSWORD_MINUTES} minutes.</strong> Change it right after signing in. If you did not ask for this, ignore this email: your current password still works.
          </p>
        </div>
        <div style="text-align: center; margin-top: 20px; color: #475569; font-size: 12px;">
          &copy; 2026 MockAI System. All rights reserved.
        </div>
      </body>
    </html>
    """
    send_email(to_email=email, subject="MockAI Admin - Password Reset", html_content=html_body, sender_display_name="MockAI Admin")
    
    log_action("UPDATE", user.get("email"), "Forgot Password Reset")
    return reply

@router.get("/")
def get_admin_dashboard(token_payload: dict = Depends(verify_admin)):
    cached = get_cached("dashboard_stats")
    if cached:
        return cached

    total_users = users_collection.count_documents({"role": {"$ne": "admin"}})
    total_interviews = interviews_collection.count_documents({})
    
    # Single facet query to compute averages, score ranges, and status buckets in one pass
    pipeline = [
        {
            "$facet": {
                "total_responses": [
                    {
                        "$project": {
                            "resp_count": {
                                "$cond": [
                                    {"$isArray": "$responses"},
                                    {"$size": "$responses"},
                                    0
                                ]
                            }
                        }
                    },
                    {
                        "$group": {
                            "_id": None,
                            "total": {"$sum": "$resp_count"}
                        }
                    }
                ],
                "averages": [
                    {
                        "$match": {
                            "status": "Completed",
                            "score": {"$type": "number"}
                        }
                    },
                    {
                        "$group": {
                            "_id": None,
                            "avg_score": {"$avg": "$score"},
                            "avg_confidence": {
                                "$avg": {"$ifNull": ["$evaluation.confidence_score", "$confidence"]}
                            },
                            "avg_stress": {
                                "$avg": {"$ifNull": ["$evaluation.stress_score", "$stress_score"]}
                            }
                        }
                    }
                ],
                "score_groups": [
                    {
                        "$match": {
                            "status": "Completed"
                        }
                    },
                    {
                        "$group": {
                            "_id": {
                                "$cond": [
                                    {"$not": [{"$isNumber": "$score"}]}, "none",
                                    {"$cond": [
                                        {"$gte": ["$score", 80]}, "high",
                                        {"$cond": [{"$gte": ["$score", 60]}, "medium", "low"]}
                                    ]}
                                ]
                            },
                            "count": {"$sum": 1}
                        }
                    }
                ],
                "status_groups": [
                    {
                        "$group": {
                            "_id": "$status",
                            "count": {"$sum": 1}
                        }
                    }
                ],
                "high_stress_completed": [
                    {
                        "$match": {
                            "status": "Completed",
                            "$or": [
                                {"stress": "Elevated"},
                                {"evaluation.stress_level": "Elevated"},
                                {"evaluation.stress_score": {"$gte": 65.0}}
                            ]
                        }
                    },
                    {"$count": "count"}
                ],
                "total_completed": [
                    {
                        "$match": {
                            "status": "Completed"
                        }
                    },
                    {"$count": "count"}
                ]
            }
        }
    ]
    
    aggr_res = list(interviews_collection.aggregate(pipeline))
    res = aggr_res[0] if aggr_res else {}
    
    resp_list = res.get("total_responses", [{}])
    total_responses = resp_list[0].get("total", 0) if resp_list else 0

    averages = res.get("averages", [{}])
    avg_data = averages[0] if averages else {}
    average_score = round(avg_data.get("avg_score") or 0, 1)
    average_confidence = round(avg_data.get("avg_confidence") or 0, 1)
    average_stress = round(avg_data.get("avg_stress") or 0, 1)
    
    score_buckets = {"high": 0, "medium": 0, "low": 0, "none": 0}
    for item in res.get("score_groups", []):
        s_id = item.get("_id")
        if s_id in score_buckets:
            score_buckets[s_id] = item.get("count", 0)
            
    status_buckets = {"completed": 0, "progress": 0, "pending": 0}
    for item in res.get("status_groups", []):
        status_name = str(item.get("_id", "")).lower()
        if "completed" in status_name:
            status_buckets["completed"] = item.get("count", 0)
        elif "progress" in status_name or "in progress" in status_name:
            status_buckets["progress"] = item.get("count", 0)
        elif "pending" in status_name:
            status_buckets["pending"] = item.get("count", 0)
            
    high_stress_count = res.get("high_stress_completed", [{}])
    high_stress_val = high_stress_count[0].get("count", 0) if high_stress_count else 0
    
    completed_count = res.get("total_completed", [{}])
    completed_val = completed_count[0].get("count", 0) if completed_count else 0
    
    insights = []
    if completed_val == 0:
        insights.append("No completed interviews recorded yet.")
    else:
        if average_score < 60:
            insights.append("Average performance score is below 60%. Candidates require improvement.")
        if high_stress_val > completed_val * 0.4:
            insights.append("Elevated stress levels recorded across multiple interview sessions.")
            
    if status_buckets["pending"] > status_buckets["completed"]:
        insights.append("Pending interviews exceed completed evaluations.")
        
    if not insights:
        insights.append("Overall candidate evaluation metrics are stable.")
        
    insights = insights[:3]

    participation = _participation_trends(days=30)
    behavioral_summary = _behavioral_summary()
    if behavioral_summary["evaluated_interviews"]:
        common_stress = max(behavioral_summary["stress_levels"].items(), key=lambda kv: kv[1])
        if common_stress[1] and common_stress[0] != "Not Assessed":
            insights.append(f"Most assessed candidates show {common_stress[0].lower()} stress.")
        insights = insights[:4]

    result = {
        "participation": participation,
        "total_users": total_users,
        "total_interviews": total_interviews,
        "total_responses": total_responses,
        "average_score": average_score,
        "average_confidence": average_confidence,
        "average_stress": average_stress,
        "score_buckets": score_buckets,
        "status_buckets": status_buckets,
        "insights": insights,
        "behavioral_summary": behavioral_summary,
    }
    set_cached("dashboard_stats", result, ttl_seconds=15)
    return result


def _behavioral_summary() -> dict:
    """FR 36-02 - behavioural insights across all candidates: average score
    per area, how confidence and stress are distributed, speaking habits and
    the most common facial expression. Only assessed values are counted."""
    projection = {
        "evaluation.dimension_scores": 1, "evaluation.confidence_level": 1, "evaluation.stress_level": 1,
        "evaluation.facial_summary.status": 1, "evaluation.facial_summary.dominant_expression": 1,
        "evaluation.aggregate_analysis.compiled_metrics.communication": 1,
    }
    dims = {"technical_content": [], "communication_fluency": [], "behavioral_composure": []}
    confidence = {"High": 0, "Moderate": 0, "Developing": 0, "Low": 0, "Not Assessed": 0}
    stress = {"Low": 0, "Moderate": 0, "Elevated": 0, "Not Assessed": 0}
    expressions: dict = {}
    wpm, hesitation = [], []
    count = 0
    for doc in interviews_collection.find({"evaluation_status": "completed"}, projection):
        ev = doc.get("evaluation") or {}
        count += 1
        ds = ev.get("dimension_scores") or {}
        comm = ((ev.get("aggregate_analysis") or {}).get("compiled_metrics") or {}).get("communication") or {}
        facial = ev.get("facial_summary") or {}
        if ds.get("technical_content") is not None:
            dims["technical_content"].append(float(ds["technical_content"]))
        if comm.get("avg_wpm"):
            dims["communication_fluency"].append(float(ds.get("communication_fluency") or 0))
            wpm.append(float(comm["avg_wpm"]))
            if comm.get("avg_hesitation_rate") is not None:
                hesitation.append(float(comm["avg_hesitation_rate"]))
        if facial.get("status") == "completed":
            dims["behavioral_composure"].append(float(ds.get("behavioral_composure") or 0))
            exp = facial.get("dominant_expression")
            if exp and exp != "Not Observed":
                expressions[exp] = expressions.get(exp, 0) + 1
        c = ev.get("confidence_level") or "Not Assessed"
        confidence[c if c in confidence else "Not Assessed"] += 1
        s = ev.get("stress_level") or "Not Assessed"
        stress[s if s in stress else "Not Assessed"] += 1
    avg = lambda xs: round(sum(xs) / len(xs), 1) if xs else None
    return {
        "evaluated_interviews": count,
        "dimension_averages": {k: avg(v) for k, v in dims.items()},
        "dimension_counts": {k: len(v) for k, v in dims.items()},
        "confidence_levels": confidence,
        "stress_levels": stress,
        "average_wpm": avg(wpm),
        "average_hesitation_rate": avg(hesitation),
        "common_expressions": sorted(expressions.items(), key=lambda kv: -kv[1])[:3],
    }

def _participation_trends(days: int = 30) -> dict:
    """
    FR 35-01..03 - usage tracking, interview participation trends over time
    and engagement insights for the Admin dashboard.

    Returns one point per calendar day (UTC) for the last `days` days, with
    zero-filled gaps so the chart has a continuous x-axis.
    """
    from datetime import timedelta

    today = datetime.utcnow().replace(hour=0, minute=0, second=0, microsecond=0)
    start = today - timedelta(days=days - 1)
    day_fmt = {"$dateToString": {"format": "%Y-%m-%d", "date": "$created_at"}}

    interview_rows = list(interviews_collection.aggregate([
        {"$match": {"created_at": {"$gte": start}}},
        {"$group": {
            "_id": day_fmt,
            "started": {"$sum": 1},
            "completed": {"$sum": {"$cond": [{"$eq": ["$status", "Completed"]}, 1, 0]}},
            "users": {"$addToSet": "$user_id"},
        }},
    ]))
    user_rows = list(users_collection.aggregate([
        {"$match": {"role": {"$ne": "admin"}, "created_at": {"$gte": start}}},
        {"$group": {"_id": day_fmt, "count": {"$sum": 1}}},
    ]))
    by_day = {r["_id"]: r for r in interview_rows}
    signups = {r["_id"]: r["count"] for r in user_rows}

    series = []
    for i in range(days):
        key = (start + timedelta(days=i)).strftime("%Y-%m-%d")
        row = by_day.get(key, {})
        series.append({
            "date": key,
            "interviews_started": row.get("started", 0),
            "interviews_completed": row.get("completed", 0),
            "active_candidates": len(row.get("users", [])),
            "new_candidates": signups.get(key, 0),
        })

    week_ago = today - timedelta(days=6)
    active_7d = len(interviews_collection.distinct("user_id", {"created_at": {"$gte": week_ago}}))
    active_30d = len(interviews_collection.distinct("user_id", {"created_at": {"$gte": start}}))
    per_user = list(interviews_collection.aggregate([
        {"$group": {"_id": "$user_id", "n": {"$sum": 1}}},
        {"$group": {"_id": None, "users": {"$sum": 1}, "repeat": {"$sum": {"$cond": [{"$gte": ["$n", 2]}, 1, 0]}}, "total": {"$sum": "$n"}}},
    ]))
    pu = per_user[0] if per_user else {"users": 0, "repeat": 0, "total": 0}
    started_30d = sum(p["interviews_started"] for p in series)
    completed_30d = sum(p["interviews_completed"] for p in series)
    first_half = sum(p["interviews_started"] for p in series[: days // 2])
    second_half = sum(p["interviews_started"] for p in series[days // 2:])

    engagement = {
        "active_candidates_7d": active_7d,
        "active_candidates_30d": active_30d,
        "interviews_30d": started_30d,
        "completion_rate_30d": round(completed_30d / started_30d * 100, 1) if started_30d else 0.0,
        "avg_interviews_per_candidate": round(pu["total"] / pu["users"], 2) if pu["users"] else 0.0,
        "repeat_candidate_rate": round(pu["repeat"] / pu["users"] * 100, 1) if pu["users"] else 0.0,
        "trend_direction": "up" if second_half > first_half else ("down" if second_half < first_half else "flat"),
    }
    return {"days": days, "series": series, "engagement": engagement}


@router.get("/users")
def get_users(token_payload: dict = Depends(verify_admin)):
    log_view("VIEW_USERS", _acting_admin_email(token_payload), "Candidate list")
    cached = get_cached("users_list")
    if cached:
        return cached

    users = list(users_collection.find({"role": {"$ne": "admin"}}, {"password": 0, "failed_login_attempts": 0, "locked_until": 0, "google_id": 0}).sort("created_at", -1))
    
    # 1 single aggregation to get interview counts for all users simultaneously
    pipeline = [
        {"$group": {"_id": "$user_id", "count": {"$sum": 1}}}
    ]
    counts_map = {str(item["_id"]): item["count"] for item in interviews_collection.aggregate(pipeline) if item.get("_id")}
    
    # Attach precomputed counts in memory
    for user in users:
        user["interview_count"] = counts_map.get(str(user["_id"]), 0)
        
    result = [serialize_mongo(user) for user in users]
    set_cached("users_list", result, ttl_seconds=10)
    return result

class CreateUserRequest(BaseModel):
    name: str
    email: str

def validate_required(fields: dict):
    for key, value in fields.items():
        if not value or (isinstance(value, str) and not value.strip()):
            raise HTTPException(status_code=400, detail=f"{key} is required")

def check_duplicate_email(email: str, exclude_user_id: str = None):
    user_query = {"email": email}
    if exclude_user_id:
        user_query["_id"] = {"$ne": ObjectId(exclude_user_id)}
    if users_collection.find_one(user_query) or admins_collection.find_one({"email": email}):
        raise HTTPException(status_code=400, detail="Email already exists")

@router.post("/users")
def create_user(user_data: CreateUserRequest, token_payload: dict = Depends(verify_admin)):
    validate_required({"name": user_data.name, "email": user_data.email})
    email = user_data.email.strip().lower()
    validate_email(email)
    check_duplicate_email(email)

    new_user = {
        "name": user_data.name,
        "email": email,
        # Nobody knows this password. The candidate signs in with Google or
        # sets their own one through "Forgot password".
        "password": hash_password(secrets.token_urlsafe(32)),
        "role": "user",
        "created_at": datetime.utcnow()
    }
    result = users_collection.insert_one(new_user)
    invalidate_cache("dashboard_stats")
    invalidate_cache("users_list")
    
    admin_user = admins_collection.find_one({"_id": ObjectId(token_payload.get("user_id"))})
    admin_email = admin_user.get("email") if admin_user else "Unknown Admin"
    log_action("CREATE_USER", admin_email, "New candidate")
    
    created_user = users_collection.find_one({"_id": result.inserted_id})
    created_user.pop("password", None)
    created_user["interview_count"] = 0
    return serialize_mongo(created_user)

class UpdateUserRequest(BaseModel):
    name: str
    email: str


class UserStatusRequest(BaseModel):
    status: str  # "active" | "suspended"


def _candidate_or_404(id: str) -> dict:
    try:
        obj_id = ObjectId(id)
    except Exception:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid user ID")
    user = users_collection.find_one({"_id": obj_id})
    if not user or user.get("role") != "user":
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Candidate not found")
    return user


def _acting_admin_email(token_payload: dict) -> str:
    admin_user = admins_collection.find_one({"_id": ObjectId(token_payload.get("user_id"))})
    return admin_user.get("email") if admin_user else "Unknown Admin"


@router.put("/users/{id}")
def update_user(id: str, user_data: UpdateUserRequest, token_payload: dict = Depends(verify_admin)):
    """Admin correction of a candidate's name or e-mail (audit logged)."""
    from utils.validators import check_duplicate_email
    user = _candidate_or_404(id)
    name = (user_data.name or "").strip()
    email = (user_data.email or "").strip().lower()
    if len(name) < 2:
        raise HTTPException(status_code=400, detail="Name must be at least 2 characters")
    if not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", email):
        raise HTTPException(status_code=400, detail="Invalid email address")
    if email != user.get("email"):
        check_duplicate_email(email, exclude_user_id=id)
    users_collection.update_one({"_id": user["_id"]}, {"$set": {"name": name, "email": email, "updated_at": datetime.utcnow()}})
    log_action("UPDATE_USER", _acting_admin_email(token_payload), f"Candidate {id}")
    invalidate_cache("dashboard_stats")
    updated = users_collection.find_one({"_id": user["_id"]}, {"password": 0})
    updated["interview_count"] = interviews_collection.count_documents({"user_id": id})
    return serialize_mongo(updated)


@router.patch("/users/{id}/status")
def set_user_status(id: str, data: UserStatusRequest, token_payload: dict = Depends(verify_admin)):
    """Suspends or re-activates a candidate. A suspended candidate cannot sign
    in and their existing sessions stop working (middleware/candidate_auth.py)."""
    if data.status not in ("active", "suspended"):
        raise HTTPException(status_code=400, detail="Status must be 'active' or 'suspended'")
    user = _candidate_or_404(id)
    users_collection.update_one({"_id": user["_id"]}, {"$set": {"status": data.status, "updated_at": datetime.utcnow()}})
    action = "SUSPEND_USER" if data.status == "suspended" else "REACTIVATE_USER"
    log_action(action, _acting_admin_email(token_payload), f"Candidate {id}", severity="warning" if data.status == "suspended" else "info")
    updated = users_collection.find_one({"_id": user["_id"]}, {"password": 0})
    updated["interview_count"] = interviews_collection.count_documents({"user_id": id})
    return serialize_mongo(updated)


@router.delete("/users/{id}")
def delete_user(id: str, token_payload: dict = Depends(verify_admin)):
    """Deletes a candidate account and everything that belongs to it:
    interviews, their recordings, survey answers and mentor bookings."""
    from database import appointments_collection
    from services.media_storage import get_media_storage
    user = _candidate_or_404(id)
    storage = get_media_storage()
    interview_ids = [str(i["_id"]) for i in interviews_collection.find({"user_id": id}, {"_id": 1})]
    for iid in interview_ids:
        try:
            storage.delete_interview(iid)
        except Exception:
            pass
    interviews_collection.delete_many({"user_id": id})
    surveys_collection.delete_many({"user_id": id})
    appointments_collection.delete_many({"candidate_id": id})
    users_collection.delete_one({"_id": user["_id"]})
    log_action("DELETE_USER", _acting_admin_email(token_payload), f"Candidate {id}, {len(interview_ids)} interview(s)", severity="warning")
    invalidate_cache("dashboard_stats")
    return {"deleted": True, "interviews_deleted": len(interview_ids)}

# Lightweight projection for list views (omits heavy transcript)
INTERVIEW_LIST_PROJECTION = {
    "user_id": 1,
    "role": 1,
    "status": 1,
    "score": 1,
    "confidence": 1,
    "stress": 1,
    "created_at": 1
}

# Full projection for single interview detail modal
INTERVIEW_DETAIL_PROJECTION = {
    "user_id": 1,
    "role": 1,
    "category_id": 1,
    "type": 1,
    "status": 1,
    "evaluation_status": 1,
    "score": 1,
    "confidence": 1,
    "stress": 1,
    "transcript": 1,
    "questions": 1,
    "responses": 1,
    "evaluation": 1,
    "created_at": 1,
    "completed_at": 1,
}

def attach_candidate_names(interviews: list) -> list:
    """
    Batch fetch user candidate names in a single $in query
    to eliminate N+1 sequential database roundtrips.
    """
    if not interviews:
        return interviews

    user_ids = []
    for item in interviews:
        uid = item.get("user_id")
        if uid and ObjectId.is_valid(str(uid)):
            user_ids.append(ObjectId(str(uid)))

    users_map = {}
    if user_ids:
        for u in users_collection.find({"_id": {"$in": user_ids}}, {"name": 1}):
            users_map[str(u["_id"])] = u.get("name", "Deleted User")

    for item in interviews:
        uid = str(item.get("user_id", ""))
        item["candidate_name"] = users_map.get(uid, "Deleted User")

    return interviews

from typing import Optional

@router.get("/results")
def get_completed_results(token_payload: dict = Depends(verify_admin)):
    cached = get_cached("admin_results_completed")
    if cached is not None:
        return cached

    query = {"status": "Completed"}
    interviews = list(interviews_collection.find(query, INTERVIEW_LIST_PROJECTION).sort("created_at", -1))
    attach_candidate_names(interviews)
    res = [serialize_mongo(interview) for interview in interviews]
    set_cached("admin_results_completed", res, ttl_seconds=20)
    return res

@router.get("/interviews")
def get_interviews(
    role: Optional[str] = None, 
    status_filter: Optional[str] = None, 
    date: Optional[str] = None, 
    limit: Optional[int] = None,
    token_payload: dict = Depends(verify_admin)
):
    cache_key = f"admin_interviews_{role}_{status_filter}_{date}_{limit}"
    cached = get_cached(cache_key)
    if cached is not None:
        return cached

    query = {}
    if role and role != 'All':
        query["role"] = role
    if status_filter and status_filter != 'All':
        query["status"] = status_filter
        
    if limit:
        interviews = list(interviews_collection.find(query, INTERVIEW_LIST_PROJECTION).sort("created_at", -1).limit(limit))
    else:
        interviews = list(interviews_collection.find(query, INTERVIEW_LIST_PROJECTION).sort("created_at", -1))
        
    attach_candidate_names(interviews)
            
    # Filter by date exactly if provided (matching YYYY-MM-DD prefix)
    if date:
        interviews = [i for i in interviews if i.get("created_at") and i["created_at"].strftime('%Y-%m-%d') == date]
            
    res = [serialize_mongo(interview) for interview in interviews]
    set_cached(cache_key, res, ttl_seconds=20)
    return res

@router.get("/interviews/{id}")
def get_interview(id: str, token_payload: dict = Depends(verify_admin)):
    try:
        obj_id = ObjectId(id)
    except Exception:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid interview ID")
        
    interview = interviews_collection.find_one({"_id": obj_id}, INTERVIEW_DETAIL_PROJECTION)
    if not interview:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Interview not found")
        
    log_view("VIEW_INTERVIEW", _acting_admin_email(token_payload), f"Interview {id}")
    attach_candidate_names([interview])
    interview["evaluation"] = without_raw_errors(interview.get("evaluation"))
    return serialize_mongo(interview)

class UpdateInterviewRequest(BaseModel):
    status: str
    role: str


@router.patch("/interviews/{id}")
def update_interview(id: str, data: UpdateInterviewRequest, token_payload: dict = Depends(verify_admin)):
    # NFR 17-02 - evaluation results cannot be modified by anyone, including
    # administrators; a record can only be deleted as a whole.
    raise HTTPException(status_code=403, detail="Interview results cannot be modified (NFR 17-02). An interview can only be deleted.")

@router.delete("/interviews/{id}")
def delete_interview(id: str, token_payload: dict = Depends(verify_admin)):
    """Deletes one interview record and its recordings (audit logged)."""
    from services.media_storage import get_media_storage
    try:
        obj_id = ObjectId(id)
    except Exception:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid interview ID")
    interview = interviews_collection.find_one({"_id": obj_id}, {"role": 1, "evaluation_status": 1, "user_id": 1})
    if not interview:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Interview not found")
    if interview.get("evaluation_status") == "processing":
        raise HTTPException(status_code=409, detail="This interview is being evaluated. Try again in a minute.")
    try:
        get_media_storage().delete_interview(id)
    except Exception:
        pass
    interviews_collection.delete_one({"_id": obj_id})
    surveys_collection.delete_many({"interview_id": id})
    log_action("DELETE_INTERVIEW", _acting_admin_email(token_payload), f"Interview {id} ({interview.get('role')})", severity="warning")
    invalidate_cache("dashboard_stats")
    return {"deleted": True}

@router.get("/logs")
def get_logs(token_payload: dict = Depends(verify_admin)):
    cached = get_cached("admin_logs_recent")
    if cached is not None:
        return cached

    # An empty audit trail is reported as empty - never padded with sample rows.
    logs = list(admin_logs_collection.find({}).sort("created_at", -1).limit(50))
    res = [serialize_mongo(log) for log in logs]
        
    set_cached("admin_logs_recent", res, ttl_seconds=20)
    return res

import re

class SendOtpRequest(BaseModel):
    name: str
    email: str

@router.post("/create/send-otp")
def send_create_admin_otp(data: SendOtpRequest, token_payload: dict = Depends(verify_admin)):
    validate_required({"name": data.name, "email": data.email})
    email = data.email.strip().lower()
    validate_email(email)
    check_duplicate_email(email)
    limit("admin-create-otp", email, 5, 3600)

    otp = ''.join(secrets.choice(string.digits) for _ in range(6))
    otps_collection.update_one(
        {"email": email, "type": "admin_creation"},
        {"$set": {"otp_hash": hash_otp(otp), "attempts": 0, "created_at": datetime.utcnow(),
                  "expires_at": datetime.utcnow() + timedelta(minutes=10)}},
        upsert=True
    )
    
    html_body = f"""
    <html>
      <body style="font-family: 'Inter', Arial, sans-serif; background-color: #080a10; padding: 40px 20px; margin: 0;">
        <div style="max-width: 500px; margin: 0 auto; background-color: #0f1624; border: 1px solid rgba(255, 255, 255, 0.05); padding: 30px; border-radius: 16px; box-shadow: 0 10px 30px -10px rgba(0, 0, 0, 0.5);">
          <h2 style="color: #ffffff; margin-top: 0; font-size: 24px; font-weight: 700;">Admin Verification</h2>
          <p style="color: #94a3b8; font-size: 15px; line-height: 1.5;">Hello {escape(data.name)},</p>
          <p style="color: #94a3b8; font-size: 15px; line-height: 1.5;">You are being added as an Admin to MockAI. Your verification code is:</p>
          
          <div style="background: rgba(99, 102, 241, 0.1); border: 1px solid rgba(99, 102, 241, 0.2); padding: 16px; text-align: center; border-radius: 8px; margin: 24px 0;">
            <span style="font-family: monospace; font-size: 28px; font-weight: bold; color: #818cf8; letter-spacing: 4px;">
              {otp}
            </span>
          </div>
        </div>
      </body>
    </html>
    """
    send_email(to_email=email, subject="MockAI Admin - Verify Email", html_content=html_body, sender_display_name="MockAI Admin")
        
    return {"message": "OTP sent successfully"}

class CreateAdminRequest(BaseModel):
    name: str
    email: str
    password: str
    otp: str

@router.post("/create")
def create_admin(data: CreateAdminRequest, token_payload: dict = Depends(verify_admin)):
    validate_required({"name": data.name, "email": data.email, "password": data.password, "otp": data.otp})
    email = data.email.strip().lower()
    validate_email(email)
    validate_password_strength(data.password)
    check_duplicate_email(email)

    otp_record = otps_collection.find_one({"email": email, "type": "admin_creation"})
    if not otp_record or otp_record["expires_at"] < datetime.utcnow():
        raise HTTPException(status_code=400, detail="Invalid or expired OTP")
    check_otp(otp_record, data.otp.strip())
        
    new_admin = {
        "name": data.name,
        "email": email,
        "password": hash_password(data.password),
        "role": "admin",
        "created_at": datetime.utcnow(),
        "is_verified": True
    }
    
    admins_collection.insert_one(new_admin)
    otps_collection.delete_one({"_id": otp_record["_id"]})
    
    admin_user = admins_collection.find_one({"_id": ObjectId(token_payload.get("user_id"))})
    admin_email = admin_user.get("email") if admin_user else "Unknown Admin"
    log_action("CREATE_ADMIN", admin_email, email)
    
    return {"message": "Admin created successfully"}

@router.get("/all-admins")
def get_all_admins(token_payload: dict = Depends(verify_admin)):
    admins = list(admins_collection.find({}, {"password": 0}))
    return [
        {
            "id": str(admin.get("_id", "")),
            "name": admin.get("name", "Unknown Admin"),
            "email": admin.get("email"),
            "role": admin.get("role", "admin"),
            "profile_picture": admin.get("profile_picture")
        }
        for admin in admins
    ]

# ----------------------------------------------------
# QUESTION BANK & INTERVIEW CATEGORY MANAGEMENT
# ----------------------------------------------------

class CreateCategoryRequest(BaseModel):
    name: str
    description: Optional[str] = ""
    icon: Optional[str] = "Folder"
    status: Optional[str] = "active"

class UpdateCategoryRequest(BaseModel):
    name: Optional[str] = None
    description: Optional[str] = None
    icon: Optional[str] = None
    status: Optional[str] = None

class CreateQuestionRequest(BaseModel):
    category_id: str
    question_text: str
    difficulty: Optional[str] = "Medium"
    type: Optional[str] = "Technical"
    expected_answer: Optional[str] = ""
    tags: Optional[list[str]] = []
    status: Optional[str] = "active"
    # Lower is asked first within its category and type (3.3.8: the
    # administrator decides which questions an interview uses).
    priority: Optional[int] = 50

class UpdateQuestionRequest(BaseModel):
    category_id: Optional[str] = None
    question_text: Optional[str] = None
    difficulty: Optional[str] = None
    type: Optional[str] = None
    expected_answer: Optional[str] = None
    tags: Optional[list[str]] = None
    status: Optional[str] = None
    priority: Optional[int] = None

class StatusToggleRequest(BaseModel):
    status: str

# ----------------- Category Endpoints -----------------

@router.get("/categories")
def get_categories(
    search: Optional[str] = None,
    status_filter: Optional[str] = None,
    token_payload: dict = Depends(verify_admin)
):
    cache_key = f"admin_categories_{search}_{status_filter}"
    cached = get_cached(cache_key)
    if cached is not None:
        return cached

    query = {}
    if status_filter and status_filter.lower() != "all":
        query["status"] = status_filter.lower()
    if search and search.strip():
        term = re.escape(search.strip())
        query["$or"] = [
            {"name": {"$regex": term, "$options": "i"}},
            {"description": {"$regex": term, "$options": "i"}}
        ]
    
    categories = list(categories_collection.find(query).sort("created_at", -1))
    
    # 1 single aggregation to get total and active question counts for all categories
    pipeline = [
        {
            "$group": {
                "_id": "$category_id",
                "total": {"$sum": 1},
                "active": {
                    "$sum": {"$cond": [{"$eq": ["$status", "active"]}, 1, 0]}
                }
            }
        }
    ]
    counts_map = {item["_id"]: item for item in questions_collection.aggregate(pipeline) if item.get("_id")}
    
    result = []
    for cat in categories:
        cat_id_str = str(cat["_id"])
        counts = counts_map.get(cat_id_str, {})
        cat_data = serialize_mongo(cat)
        cat_data["question_count"] = counts.get("total", 0)
        cat_data["active_question_count"] = counts.get("active", 0)
        result.append(cat_data)
        
    set_cached(cache_key, result, ttl_seconds=30)
    return result

@router.get("/categories/{id}")
def get_category(id: str, token_payload: dict = Depends(verify_admin)):
    try:
        obj_id = ObjectId(id)
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid category ID")
        
    cat = categories_collection.find_one({"_id": obj_id})
    if not cat:
        raise HTTPException(status_code=404, detail="Category not found")
        
    cat_data = serialize_mongo(cat)
    cat_data["question_count"] = questions_collection.count_documents({"category_id": id})
    cat_data["active_question_count"] = questions_collection.count_documents({"category_id": id, "status": "active"})
    return cat_data

@router.post("/categories")
def create_category(data: CreateCategoryRequest, token_payload: dict = Depends(verify_admin)):
    name = (data.name or "").strip()
    if not name:
        raise HTTPException(status_code=400, detail="Category name is required")
        
    # Check duplicate name case-insensitively
    existing = categories_collection.find_one({"name": {"$regex": f"^{re.escape(name)}$", "$options": "i"}})
    if existing:
        raise HTTPException(status_code=400, detail="A category with this name already exists")
        
    status_val = data.status.lower() if data.status and data.status.lower() in ["active", "archived"] else "active"
    
    new_cat = {
        "name": name,
        "description": (data.description or "").strip(),
        "icon": data.icon or "Folder",
        "status": status_val,
        "created_at": datetime.utcnow(),
        "updated_at": datetime.utcnow()
    }
    
    res = categories_collection.insert_one(new_cat)
    created = categories_collection.find_one({"_id": res.inserted_id})
    invalidate_cache("qb_stats")
    invalidate_cache("admin_categories")
    
    admin_user = admins_collection.find_one({"_id": ObjectId(token_payload.get("user_id"))})
    admin_email = admin_user.get("email") if admin_user else "Admin"
    log_action("CREATE_CATEGORY", admin_email, f"Category: {name}")
    
    result = serialize_mongo(created)
    result["question_count"] = 0
    result["active_question_count"] = 0
    return result

@router.put("/categories/{id}")
@router.patch("/categories/{id}")
def update_category(id: str, data: UpdateCategoryRequest, token_payload: dict = Depends(verify_admin)):
    try:
        obj_id = ObjectId(id)
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid category ID")
        
    existing = categories_collection.find_one({"_id": obj_id})
    if not existing:
        raise HTTPException(status_code=404, detail="Category not found")
        
    update_fields = {}
    if data.name is not None:
        name = data.name.strip()
        if not name:
            raise HTTPException(status_code=400, detail="Category name cannot be empty")
        # Check duplicate if name is different
        dup = categories_collection.find_one({
            "_id": {"$ne": obj_id},
            "name": {"$regex": f"^{re.escape(name)}$", "$options": "i"}
        })
        if dup:
            raise HTTPException(status_code=400, detail="A category with this name already exists")
        update_fields["name"] = name
        
    if data.description is not None:
        update_fields["description"] = data.description.strip()
    if data.icon is not None:
        update_fields["icon"] = data.icon.strip()
    if data.status is not None and data.status.lower() in ["active", "archived"]:
        update_fields["status"] = data.status.lower()
        
    update_fields["updated_at"] = datetime.utcnow()
    
    categories_collection.update_one({"_id": obj_id}, {"$set": update_fields})
    invalidate_cache("qb_stats")
    invalidate_cache("admin_categories")
    invalidate_cache("admin_questions")
    
    # If category name changed, update denormalized category_name in questions
    if "name" in update_fields:
        questions_collection.update_many({"category_id": id}, {"$set": {"category_name": update_fields["name"]}})
        
    updated = categories_collection.find_one({"_id": obj_id})
    
    admin_user = admins_collection.find_one({"_id": ObjectId(token_payload.get("user_id"))})
    admin_email = admin_user.get("email") if admin_user else "Admin"
    log_action("UPDATE_CATEGORY", admin_email, f"Category: {updated.get('name')}")
    
    res = serialize_mongo(updated)
    res["question_count"] = questions_collection.count_documents({"category_id": id})
    res["active_question_count"] = questions_collection.count_documents({"category_id": id, "status": "active"})
    return res

@router.patch("/categories/{id}/status")
def toggle_category_status(id: str, data: StatusToggleRequest, token_payload: dict = Depends(verify_admin)):
    try:
        obj_id = ObjectId(id)
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid category ID")
        
    status_val = data.status.lower()
    if status_val not in ["active", "archived"]:
        raise HTTPException(status_code=400, detail="Status must be 'active' or 'archived'")
        
    cat = categories_collection.find_one({"_id": obj_id})
    if not cat:
        raise HTTPException(status_code=404, detail="Category not found")
        
    categories_collection.update_one(
        {"_id": obj_id},
        {"$set": {"status": status_val, "updated_at": datetime.utcnow()}}
    )
    invalidate_cache("qb_stats")
    invalidate_cache("admin_categories")
    
    admin_user = admins_collection.find_one({"_id": ObjectId(token_payload.get("user_id"))})
    admin_email = admin_user.get("email") if admin_user else "Admin"
    log_action("UPDATE_CATEGORY_STATUS", admin_email, f"Category '{cat.get('name')}' -> {status_val}")
    
    updated = categories_collection.find_one({"_id": obj_id})
    res = serialize_mongo(updated)
    res["question_count"] = questions_collection.count_documents({"category_id": id})
    res["active_question_count"] = questions_collection.count_documents({"category_id": id, "status": "active"})
    return res

@router.delete("/categories/{id}")
def delete_category(id: str, token_payload: dict = Depends(verify_admin)):
    try:
        obj_id = ObjectId(id)
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid category ID")
        
    cat = categories_collection.find_one({"_id": obj_id})
    if not cat:
        raise HTTPException(status_code=404, detail="Category not found")
        
    cat_name = cat.get("name", id)
    # Delete category and cascade delete its questions
    q_del_result = questions_collection.delete_many({"category_id": id})
    categories_collection.delete_one({"_id": obj_id})
    invalidate_cache("qb_stats")
    invalidate_cache("admin_categories")
    invalidate_cache("admin_questions")
    
    admin_user = admins_collection.find_one({"_id": ObjectId(token_payload.get("user_id"))})
    admin_email = admin_user.get("email") if admin_user else "Admin"
    log_action("DELETE_CATEGORY", admin_email, f"Category: {cat_name} (and {q_del_result.deleted_count} questions)")
    
    return {
        "message": f"Category '{cat_name}' and {q_del_result.deleted_count} questions deleted successfully",
        "deleted_questions_count": q_del_result.deleted_count
    }

# ----------------- Questions Endpoints -----------------

@router.get("/questions")
def get_questions(
    search: Optional[str] = None,
    category_id: Optional[str] = None,
    difficulty: Optional[str] = None,
    status_filter: Optional[str] = None,
    type: Optional[str] = None,
    token_payload: dict = Depends(verify_admin)
):
    cache_key = f"admin_questions_{search}_{category_id}_{difficulty}_{status_filter}_{type}"
    cached = get_cached(cache_key)
    if cached is not None:
        return cached

    query = {}
    if category_id and category_id.lower() != "all":
        query["category_id"] = category_id
    if difficulty and difficulty.lower() != "all":
        query["difficulty"] = difficulty.capitalize() if difficulty.lower() in ["easy", "medium", "hard"] else difficulty
    if status_filter and status_filter.lower() != "all":
        query["status"] = status_filter.lower()
    if type and type.lower() != "all":
        query["type"] = type
        
    if search and search.strip():
        term = re.escape(search.strip())
        query["$or"] = [
            {"question_text": {"$regex": term, "$options": "i"}},
            {"expected_answer": {"$regex": term, "$options": "i"}},
            {"category_name": {"$regex": term, "$options": "i"}},
            {"tags": {"$elemMatch": {"$regex": term, "$options": "i"}}}
        ]
        
    questions = list(questions_collection.find(query).sort("created_at", -1))
    res = [serialize_mongo(q) for q in questions]
    set_cached(cache_key, res, ttl_seconds=30)
    return res

@router.get("/questions/{id}")
def get_question(id: str, token_payload: dict = Depends(verify_admin)):
    try:
        obj_id = ObjectId(id)
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid question ID")
        
    q = questions_collection.find_one({"_id": obj_id})
    if not q:
        raise HTTPException(status_code=404, detail="Question not found")
        
    return serialize_mongo(q)

@router.post("/questions")
def create_question(data: CreateQuestionRequest, token_payload: dict = Depends(verify_admin)):
    q_text = (data.question_text or "").strip()
    if not q_text:
        raise HTTPException(status_code=400, detail="Question text is required")
        
    if not data.category_id or not data.category_id.strip():
        raise HTTPException(status_code=400, detail="Category is required")
        
    # Verify category exists
    try:
        cat_obj_id = ObjectId(data.category_id)
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid Category ID")
        
    cat = categories_collection.find_one({"_id": cat_obj_id})
    if not cat:
        raise HTTPException(status_code=404, detail="Selected category not found")
        
    difficulty = data.difficulty if data.difficulty in ["Easy", "Medium", "Hard"] else "Medium"
    status_val = data.status.lower() if data.status and data.status.lower() in ["active", "archived"] else "active"
    
    # Process tags
    clean_tags = [t.strip() for t in data.tags if isinstance(t, str) and t.strip()] if data.tags else []
    
    new_q = {
        "category_id": data.category_id,
        "category_name": cat.get("name", "Unknown Category"),
        "question_text": q_text,
        "difficulty": difficulty,
        "type": (data.type or "Technical").strip(),
        "expected_answer": (data.expected_answer or "").strip(),
        "tags": clean_tags,
        "priority": max(1, min(100, int(data.priority if data.priority is not None else 50))),
        "status": status_val,
        "created_at": datetime.utcnow(),
        "updated_at": datetime.utcnow()
    }
    
    res = questions_collection.insert_one(new_q)
    created = questions_collection.find_one({"_id": res.inserted_id})
    invalidate_cache("qb_stats")
    invalidate_cache("admin_questions")
    invalidate_cache("admin_categories")
    
    admin_user = admins_collection.find_one({"_id": ObjectId(token_payload.get("user_id"))})
    admin_email = admin_user.get("email") if admin_user else "Admin"
    log_action("CREATE_QUESTION", admin_email, f"Question: {q_text[:35]}... ({cat.get('name')})")
    
    return serialize_mongo(created)

@router.put("/questions/{id}")
@router.patch("/questions/{id}")
def update_question(id: str, data: UpdateQuestionRequest, token_payload: dict = Depends(verify_admin)):
    try:
        obj_id = ObjectId(id)
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid question ID")
        
    existing = questions_collection.find_one({"_id": obj_id})
    if not existing:
        raise HTTPException(status_code=404, detail="Question not found")
        
    update_fields = {}
    if data.question_text is not None:
        q_text = data.question_text.strip()
        if not q_text:
            raise HTTPException(status_code=400, detail="Question text cannot be empty")
        update_fields["question_text"] = q_text
        
    if data.category_id is not None:
        cat_id = data.category_id.strip()
        try:
            cat_obj_id = ObjectId(cat_id)
        except Exception:
            raise HTTPException(status_code=400, detail="Invalid Category ID")
        cat = categories_collection.find_one({"_id": cat_obj_id})
        if not cat:
            raise HTTPException(status_code=404, detail="Selected category not found")
        update_fields["category_id"] = cat_id
        update_fields["category_name"] = cat.get("name", "Unknown Category")
        
    if data.difficulty is not None and data.difficulty in ["Easy", "Medium", "Hard"]:
        update_fields["difficulty"] = data.difficulty
    if data.type is not None:
        update_fields["type"] = data.type.strip()
    if data.expected_answer is not None:
        update_fields["expected_answer"] = data.expected_answer.strip()
    if data.tags is not None:
        update_fields["tags"] = [t.strip() for t in data.tags if isinstance(t, str) and t.strip()]
    if data.priority is not None:
        update_fields["priority"] = max(1, min(100, int(data.priority)))
    if data.status is not None and data.status.lower() in ["active", "archived"]:
        update_fields["status"] = data.status.lower()
        
    update_fields["updated_at"] = datetime.utcnow()
    
    questions_collection.update_one({"_id": obj_id}, {"$set": update_fields})
    invalidate_cache("qb_stats")
    invalidate_cache("admin_questions")
    invalidate_cache("admin_categories")
    updated = questions_collection.find_one({"_id": obj_id})
    
    admin_user = admins_collection.find_one({"_id": ObjectId(token_payload.get("user_id"))})
    admin_email = admin_user.get("email") if admin_user else "Admin"
    log_action("UPDATE_QUESTION", admin_email, f"Question: {updated.get('question_text', '')[:35]}...")
    
    return serialize_mongo(updated)

@router.patch("/questions/{id}/status")
def toggle_question_status(id: str, data: StatusToggleRequest, token_payload: dict = Depends(verify_admin)):
    try:
        obj_id = ObjectId(id)
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid question ID")
        
    status_val = data.status.lower()
    if status_val not in ["active", "archived"]:
        raise HTTPException(status_code=400, detail="Status must be 'active' or 'archived'")
        
    q = questions_collection.find_one({"_id": obj_id})
    if not q:
        raise HTTPException(status_code=404, detail="Question not found")
        
    questions_collection.update_one(
        {"_id": obj_id},
        {"$set": {"status": status_val, "updated_at": datetime.utcnow()}}
    )
    invalidate_cache("qb_stats")
    invalidate_cache("admin_questions")
    invalidate_cache("admin_categories")
    
    admin_user = admins_collection.find_one({"_id": ObjectId(token_payload.get("user_id"))})
    admin_email = admin_user.get("email") if admin_user else "Admin"
    log_action("UPDATE_QUESTION_STATUS", admin_email, f"Question status -> {status_val}")
    
    updated = questions_collection.find_one({"_id": obj_id})
    return serialize_mongo(updated)

@router.delete("/questions/{id}")
def delete_question(id: str, token_payload: dict = Depends(verify_admin)):
    try:
        obj_id = ObjectId(id)
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid question ID")
        
    q = questions_collection.find_one({"_id": obj_id})
    if not q:
        raise HTTPException(status_code=404, detail="Question not found")
        
    q_text = q.get("question_text", id)
    questions_collection.delete_one({"_id": obj_id})
    invalidate_cache("qb_stats")
    invalidate_cache("admin_questions")
    invalidate_cache("admin_categories")
    
    admin_user = admins_collection.find_one({"_id": ObjectId(token_payload.get("user_id"))})
    admin_email = admin_user.get("email") if admin_user else "Admin"
    log_action("DELETE_QUESTION", admin_email, f"Question: {q_text[:35]}...")
    
    return {"message": "Question deleted successfully"}

# ----------------- Question Bank Stats & Seed -----------------

@router.get("/question-bank/stats")
def get_question_bank_stats(token_payload: dict = Depends(verify_admin)):
    cached = get_cached("qb_stats")
    if cached:
        return cached

    q_pipeline = [
        {
            "$facet": {
                "status_counts": [
                    {"$group": {"_id": "$status", "count": {"$sum": 1}}}
                ],
                "difficulty_counts": [
                    {"$group": {"_id": "$difficulty", "count": {"$sum": 1}}}
                ],
                "total": [
                    {"$count": "count"}
                ]
            }
        }
    ]
    
    cat_pipeline = [
        {
            "$facet": {
                "status_counts": [
                    {"$group": {"_id": "$status", "count": {"$sum": 1}}}
                ],
                "total": [
                    {"$count": "count"}
                ]
            }
        }
    ]
    
    q_aggr = list(questions_collection.aggregate(q_pipeline))
    cat_aggr = list(categories_collection.aggregate(cat_pipeline))
    
    q_res = q_aggr[0] if q_aggr else {}
    cat_res = cat_aggr[0] if cat_aggr else {}
    
    q_total = q_res.get("total", [{}])[0].get("count", 0) if q_res.get("total") else 0
    q_status_map = {item["_id"]: item["count"] for item in q_res.get("status_counts", []) if item.get("_id")}
    q_diff_map = {item["_id"]: item["count"] for item in q_res.get("difficulty_counts", []) if item.get("_id")}
    
    cat_total = cat_res.get("total", [{}])[0].get("count", 0) if cat_res.get("total") else 0
    cat_status_map = {item["_id"]: item["count"] for item in cat_res.get("status_counts", []) if item.get("_id")}
    
    result = {
        "total_questions": q_total,
        "active_questions": q_status_map.get("active", 0),
        "archived_questions": q_status_map.get("archived", 0),
        "total_categories": cat_total,
        "active_categories": cat_status_map.get("active", 0),
        "archived_categories": cat_status_map.get("archived", 0),
        "difficulty_breakdown": {
            "Easy": q_diff_map.get("Easy", 0),
            "Medium": q_diff_map.get("Medium", 0),
            "Hard": q_diff_map.get("Hard", 0)
        }
    }
    set_cached("qb_stats", result, ttl_seconds=15)
    return result

@router.post("/question-bank/seed")
def trigger_seed_question_bank(token_payload: dict = Depends(verify_admin)):
    from seed_question_bank import seed_question_bank
    res = seed_question_bank(force=True)
    invalidate_cache("qb_stats")
    invalidate_cache("admin_questions")
    invalidate_cache("admin_categories")
    
    admin_user = admins_collection.find_one({"_id": ObjectId(token_payload.get("user_id"))})
    admin_email = admin_user.get("email") if admin_user else "Admin"
    log_action("SEED_QUESTION_BANK", admin_email, "Question Bank Data", severity="info")
    
    return res


# ---------------------------------------------------------------------------
# Candidate survey summary - Objective 7 (user survey + accuracy testing)
# ---------------------------------------------------------------------------

@router.get("/surveys/summary")
def get_survey_summary(token_payload: dict = Depends(verify_admin)):
    from services.accuracy_metrics import agreement_report

    surveys = list(surveys_collection.find({}).sort("created_at", -1))
    completed_interviews = interviews_collection.count_documents({"evaluation_status": "completed"})
    n = len(surveys)

    def avg(field):
        vals = [s[field] for s in surveys if isinstance(s.get(field), (int, float))]
        return round(sum(vals) / len(vals), 2) if vals else None

    rating_fields = ["usefulness", "accuracy", "ease_of_use", "confidence_gain"]
    distribution = {
        f: {str(k): sum(1 for s in surveys if s.get(f) == k) for k in range(1, 6)}
        for f in rating_fields
    }
    paired = [(s.get("system_score"), s.get("self_rated_score")) for s in surveys]
    paired = [(a, b) for a, b in paired if isinstance(a, (int, float)) and isinstance(b, (int, float))]

    return {
        "total_responses": n,
        "completed_interviews": completed_interviews,
        "response_rate": round(n / completed_interviews * 100, 1) if completed_interviews else 0.0,
        "averages": {f: avg(f) for f in rating_fields},
        "distribution": distribution,
        "recommend_rate": round(sum(1 for s in surveys if s.get("would_recommend")) / n * 100, 1) if n else None,
        # Accuracy testing: system score vs the candidate's own estimate
        "score_agreement": agreement_report([a for a, _ in paired], [b for _, b in paired]),
        "recent_comments": [
            {
                "comment": s.get("comments"),
                "role": s.get("interview_role"),
                "accuracy": s.get("accuracy"),
                "created_at": s.get("created_at"),
            }
            for s in surveys if s.get("comments")
        ][:8],
    }
