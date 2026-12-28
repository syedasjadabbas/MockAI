"""
Candidate Interview Session API.

Scope for this phase: category/question retrieval (read-only, candidate-safe
subset of the existing Question Bank), starting an interview, saving
per-question response metadata, completing an interview, and listing a
candidate's own interview history. Evaluation/AI (scoring, confidence,
stress, transcripts, feedback generation) is explicitly NOT implemented
here - those fields exist on the schema as reserved/nullable so this phase
never has to be revisited to "make room" for them, but nothing in this file
ever computes or fabricates a value for them.

Reuses existing infrastructure rather than duplicating it:
- database.py's categories_collection / questions_collection - the SAME
  Question Bank the Admin Panel manages. No second copy of this data
  exists; candidates only ever get a read-only, active-only, answer-key-
  stripped view of it.
- database.py's interviews_collection - already defined and already read
  by routes/admin.py (dashboard stats, /admin/interviews, /admin/results),
  which expects exactly {user_id, role, status, score, confidence, stress,
  created_at, transcript}. This module is the first real writer to that
  collection; every document it creates conforms to that existing shape
  (plus additional candidate/interview-flow fields Admin simply doesn't
  project) so nothing already built on the Admin side needs to change.
  Status values are the exact strings the Admin frontend already filters
  on ("In Progress" / "Completed" - see frontend/src/pages/Interviews.jsx),
  not new casing invented here.
- middleware/candidate_auth.py's verify_candidate for auth, identical
  pattern to routes/candidate.py.

Mounted at prefix /candidate in main.py, alongside routes/candidate.py's
router - same namespace, separate file for readability.
"""
import os
from datetime import datetime, timedelta
from typing import Optional

from bson import ObjectId
from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile, status
from pydantic import BaseModel, Field

from database import categories_collection, questions_collection, interviews_collection
from middleware.candidate_auth import verify_candidate
from services.media_storage import get_media_storage

router = APIRouter()

# How many active questions make up one interview session. Three short,
# easy questions keep a practice session to a few minutes (pre-evaluation
# feedback, Nov 2026).
QUESTIONS_PER_INTERVIEW = 3

# Stops one account from filling the server with recordings.
MAX_INTERVIEWS_PER_DAY = int(os.getenv("MAX_INTERVIEWS_PER_DAY", "30"))


def _object_id_or_400(id_str: str, label: str = "ID") -> ObjectId:
    try:
        return ObjectId(id_str)
    except Exception:
        raise HTTPException(status_code=400, detail=f"Invalid {label}")


# ---------------------------------------------------------------------------
# Categories - FR07/FR08 (candidate-safe read of the existing Question Bank)
# ---------------------------------------------------------------------------

def _public_category(cat: dict) -> dict:
    return {
        "id": str(cat["_id"]),
        "name": cat.get("name"),
        "description": cat.get("description", ""),
        "icon": cat.get("icon", "Folder"),
    }


@router.get("/categories")
def list_candidate_categories(token_payload: dict = Depends(verify_candidate)):
    """
    Only active categories, and only the fields a candidate needs to pick
    one - no question_count/active_question_count admin bookkeeping, no
    archived categories, no admin CRUD surface.
    """
    categories = categories_collection.find({"status": "active"}).sort("created_at", 1)
    return [_public_category(c) for c in categories]


# ---------------------------------------------------------------------------
# Questions - FR08 (load predefined, consistent question sets)
# ---------------------------------------------------------------------------

def _public_question(q: dict) -> dict:
    """
    Deliberately excludes expected_answer (the admin-only answer key) and
    admin bookkeeping fields (created_at/updated_at/status) - a candidate
    taking the interview should never see the grading criteria.
    """
    return {
        "id": str(q["_id"]),
        "question_text": q.get("question_text"),
        "difficulty": q.get("difficulty", "Medium"),
        "type": q.get("type", "Technical"),
        "tags": q.get("tags", []),
    }


# Objective 2 / FR 8-01 - the interview type chosen in the goal chatbot
# decides which kind of question is asked.
INTERVIEW_TYPE_QUESTION_TYPES = {
    "technical": ("Technical", "Conceptual", "System Design"),
    "behavioral": ("Behavioral",),
    "situational": ("Situational",),
}
# HR and situational questions that apply to any profession; they are also
# asked in a domain's HR or situational interview.
GENERAL_HR_CATEGORY_NAME = "Behavioral & Leadership"
DEFAULT_QUESTION_PRIORITY = 50
# Easy questions are asked first, then medium, then hard.
DIFFICULTY_RANK = {"easy": 0, "medium": 1, "hard": 2}


def _difficulty_rank(q: dict) -> int:
    return DIFFICULTY_RANK.get(str(q.get("difficulty", "Medium")).strip().lower(), 1)


def _question_order(q: dict):
    # Easiest first; within a difficulty the administrator's priority from
    # the Question Bank decides (lower = asked first); ties keep creation order.
    return (_difficulty_rank(q), q.get("priority", DEFAULT_QUESTION_PRIORITY), q["_id"])


def _times_asked(user_id: Optional[str]) -> dict:
    """How often each question was already asked to this candidate, counted
    from the question snapshots of their earlier interviews."""
    counts: dict = {}
    if not user_id:
        return counts
    for iv in interviews_collection.find({"user_id": user_id}, {"questions.question_id": 1}):
        for q in iv.get("questions") or []:
            qid = q.get("question_id")
            if qid:
                counts[qid] = counts.get(qid, 0) + 1
    return counts


def _load_active_questions(category_id: str, limit: int = QUESTIONS_PER_INTERVIEW,
                           interview_type: Optional[str] = None, user_id: Optional[str] = None) -> list:
    """
    Picks the questions for a new interview. No randomness (FR 8-02 asks for
    consistent, predefined sets): the order depends only on the Question
    Bank and on the candidate's own history.

    1. Rotation: questions this candidate has been asked least often come
       first, so each new interview in the same domain brings new questions
       until all have been asked, and then the cycle starts again.
    2. Easy questions before medium and hard ones.
    3. The administrator's priority, then creation order.

    With an interview type (FR 8-01), only questions of that type are used
    first. For HR/behavioral and situational interviews the domain's
    questions of that type are pooled with the general ones. A set that is
    still short is filled with the domain's other questions, so it always has
    `limit` questions.
    """
    asked = _times_asked(user_id)

    def order(q: dict, source: int = 0):
        return (asked.get(str(q["_id"]), 0), _difficulty_rank(q), source) + _question_order(q)[1:]

    in_category = sorted(questions_collection.find({"category_id": category_id, "status": "active"}), key=order)
    wanted = INTERVIEW_TYPE_QUESTION_TYPES.get((interview_type or "").strip().lower())
    if not wanted:
        return in_category[:limit]

    pool = [(q, 0) for q in in_category if q.get("type") in wanted]
    if wanted != INTERVIEW_TYPE_QUESTION_TYPES["technical"]:
        general = categories_collection.find_one({"name": GENERAL_HR_CATEGORY_NAME, "status": "active"})
        if general and str(general["_id"]) != category_id:
            pool += [(q, 1) for q in questions_collection.find(
                {"category_id": str(general["_id"]), "status": "active", "type": {"$in": list(wanted)}})]
    pool.sort(key=lambda item: order(*item))
    picked = [q for q, _ in pool][:limit]
    if len(picked) < limit:
        chosen = {q["_id"] for q in picked}
        picked += [q for q in in_category if q["_id"] not in chosen][: limit - len(picked)]
    # Within the interview, easier questions come first.
    return sorted(picked[:limit], key=_difficulty_rank)


@router.get("/categories/{category_id}/questions")
def list_candidate_questions(category_id: str, token_payload: dict = Depends(verify_candidate)):
    cat_obj_id = _object_id_or_400(category_id, "category ID")
    category = categories_collection.find_one({"_id": cat_obj_id, "status": "active"})
    if not category:
        raise HTTPException(status_code=404, detail="Category not found")

    questions = _load_active_questions(category_id)
    return [_public_question(q) for q in questions]


# ---------------------------------------------------------------------------
# Interview record shaping
#
# Every document created here conforms to what routes/admin.py already
# expects to read from interviews_collection (user_id, role, status,
# score, confidence, stress, created_at, transcript), plus the fields the
# Candidate flow and the future Evaluation phase need. score/confidence/
# stress/transcript/evaluation start and remain null until a real
# evaluation backend exists - evaluation_status stays "pending_evaluation"
# the whole time this phase is active.
# ---------------------------------------------------------------------------

def _public_interview(doc: dict, include_questions: bool = True) -> dict:
    result = {
        "id": str(doc["_id"]),
        "role": doc.get("role"),
        "category_id": doc.get("category_id"),
        "type": doc.get("type"),
        "status": doc.get("status"),
        "evaluation_status": doc.get("evaluation_status", "pending_evaluation"),
        "score": doc.get("score"),
        "confidence": doc.get("confidence"),
        "stress": doc.get("stress"),
        "created_at": doc.get("created_at"),
        "completed_at": doc.get("completed_at"),
        "recording_consent": doc.get("recording_consent"),
        "recordings_deleted_at": doc.get("recordings_deleted_at"),
        "has_recordings": any((r or {}).get("media_url") for r in doc.get("responses") or []),
    }
    if include_questions:
        result["questions"] = doc.get("questions", [])
        result["responses"] = doc.get("responses", [])
    return result


# ---------------------------------------------------------------------------
# Start interview - FR06/FR08
# ---------------------------------------------------------------------------

class StartInterviewRequest(BaseModel):
    category_id: str
    type: Optional[str] = Field("technical", max_length=40)
    role: Optional[str] = Field(None, max_length=300)
    target_role: Optional[str] = Field(None, max_length=300)


@router.post("/interviews", status_code=status.HTTP_201_CREATED)
def start_interview(data: StartInterviewRequest, token_payload: dict = Depends(verify_candidate)):
    cat_obj_id = _object_id_or_400(data.category_id, "category ID")

    category = categories_collection.find_one({"_id": cat_obj_id})
    if not category:
        raise HTTPException(status_code=404, detail="Category not found")
    if category.get("status") != "active":
        raise HTTPException(status_code=400, detail="This category is not currently available for interviews")

    started_today = interviews_collection.count_documents({
        "user_id": token_payload.get("user_id"),
        "created_at": {"$gte": datetime.utcnow() - timedelta(days=1)},
    }, limit=MAX_INTERVIEWS_PER_DAY)
    if started_today >= MAX_INTERVIEWS_PER_DAY:
        raise HTTPException(status_code=429, detail="You have reached today's interview limit. Please try again tomorrow.")

    questions = _load_active_questions(data.category_id, interview_type=data.type,
                                       user_id=token_payload.get("user_id"))
    if not questions:
        raise HTTPException(status_code=400, detail="No active questions are available for this category yet")

    # Snapshotted into this interview document (not a second collection) so
    # a candidate's record stays stable even if the underlying question is
    # later edited/archived/deleted by an admin.
    question_snapshot = [
        {
            "question_id": str(q["_id"]),
            "question_text": q.get("question_text"),
            "difficulty": q.get("difficulty", "Medium"),
            "type": q.get("type", "Technical"),
            "order": idx,
        }
        for idx, q in enumerate(questions)
    ]

    now = datetime.utcnow()
    # Candidate identity always comes from the verified JWT, never from the
    # request body - there is no user_id field anywhere in this schema.
    target_role_name = (data.role or data.target_role or "").strip()
    role_name = target_role_name if target_role_name else category.get("name")

    new_interview = {
        "user_id": token_payload.get("user_id"),
        "role": role_name,
        "target_role": role_name,
        "category_id": data.category_id,
        "type": data.type or "technical",
        "status": "In Progress",
        "questions": question_snapshot,
        "responses": [],
        "created_at": now,
        "completed_at": None,
        # Reserved for the Evaluation phase - never populated here.
        "score": None,
        "confidence": None,
        "stress": None,
        "transcript": None,
        "evaluation": None,
        "evaluation_status": "pending_evaluation",
    }

    result = interviews_collection.insert_one(new_interview)
    created = interviews_collection.find_one({"_id": result.inserted_id})
    return _public_interview(created)


# ---------------------------------------------------------------------------
# Fetch one interview - used to resume an in-progress session and to load
# data for Results/Feedback. Ownership is structural: the query always
# filters by the caller's own user_id, so a candidate can never even prove
# another candidate's interview exists (404, not 403).
# ---------------------------------------------------------------------------

def _get_owned_interview_or_404(interview_id: str, user_id: str) -> dict:
    obj_id = _object_id_or_400(interview_id, "interview ID")
    interview = interviews_collection.find_one({"_id": obj_id, "user_id": user_id})
    if not interview:
        raise HTTPException(status_code=404, detail="Interview not found")
    return interview


@router.get("/interviews/{interview_id}")
def get_interview(interview_id: str, token_payload: dict = Depends(verify_candidate)):
    interview = _get_owned_interview_or_404(interview_id, token_payload.get("user_id"))
    return _public_interview(interview)


# ---------------------------------------------------------------------------
# Save a response - FR12/FR33 (metadata only, see module docstring)
#
# No raw audio/video is ever sent to or stored by this endpoint. The
# frontend's MediaRecorder output stays entirely local to the browser for
# this phase; only what the report and future multimodal analysis need to
# key off of - which question, which attempt, how long, roughly how large
# - is persisted. media_url is an explicit, documented integration point:
# whichever future storage system (e.g. S3, a media microservice) is added
# for the Evaluation phase writes its reference there; nothing here
# pretends a file was uploaded when it wasn't.
# ---------------------------------------------------------------------------

class SaveResponseRequest(BaseModel):
    question_id: str
    duration_seconds: Optional[float] = Field(None, ge=0, le=86400)
    size_bytes: Optional[int] = Field(None, ge=0, le=10**12)


@router.post("/interviews/{interview_id}/responses")
def save_response(interview_id: str, data: SaveResponseRequest, token_payload: dict = Depends(verify_candidate)):
    interview = _get_owned_interview_or_404(interview_id, token_payload.get("user_id"))

    if interview.get("status") == "Completed":
        raise HTTPException(status_code=400, detail="This interview has already been completed")

    question_ids = {q["question_id"] for q in interview.get("questions", [])}
    if data.question_id not in question_ids:
        raise HTTPException(status_code=400, detail="This question does not belong to this interview")

    existing_responses = interview.get("responses", [])
    sequence = next(
        (r["sequence"] for r in existing_responses if r["question_id"] == data.question_id),
        len(existing_responses),
    )

    new_response = {
        "question_id": data.question_id,
        "sequence": sequence,
        "status": "recorded",
        "duration_seconds": data.duration_seconds,
        "size_bytes": data.size_bytes,
        "recorded_at": datetime.utcnow(),
        # Deferred to the future media-storage integration - see the
        # module docstring. Deliberately null, not fabricated.
        "media_url": None,
    }

    # Re-recording the same question replaces its prior response rather
    # than appending a duplicate, matching the Simulator's "Re-record
    # Answer" UX.
    remaining = [r for r in existing_responses if r["question_id"] != data.question_id]
    updated_responses = remaining + [new_response]

    interviews_collection.update_one(
        {"_id": interview["_id"]},
        {"$set": {"responses": updated_responses}},
    )

    updated = interviews_collection.find_one({"_id": interview["_id"]})
    return _public_interview(updated)


# ---------------------------------------------------------------------------
# Recording consent - NFR 10 (Consent-Based Recording) / NFR 11
#
# The Preparation screen asks for explicit, informed consent before it ever
# calls getUserMedia(). This endpoint stores that decision on the interview
# as an auditable record (what was consented to, when, which policy text
# version), so consent is provable after the fact, not just a UI checkbox.
# Declining is also recorded: the candidate can then continue in typed-
# answer mode with no camera or microphone (see save_text_response below).
# ---------------------------------------------------------------------------

CONSENT_POLICY_VERSION = "2026-11-v2"


class RecordingConsentRequest(BaseModel):
    microphone: bool
    camera: bool
    # NFR 11 - separate, optional permission to reuse the recordings to
    # improve MockAI's accuracy. Default False: assessment only.
    research_use: bool = False


@router.post("/interviews/{interview_id}/consent")
def record_consent(interview_id: str, data: RecordingConsentRequest, token_payload: dict = Depends(verify_candidate)):
    interview = _get_owned_interview_or_404(interview_id, token_payload.get("user_id"))

    if interview.get("status") == "Completed":
        raise HTTPException(status_code=400, detail="This interview has already been completed")

    consent = {
        "microphone": data.microphone,
        "camera": data.camera,
        "policy_version": CONSENT_POLICY_VERSION,
        "research_use": data.research_use,
        "purpose": (
            "Interview performance assessment, and anonymised accuracy improvement"
            if data.research_use else "Interview performance assessment only (NFR 11)"
        ),
        "recorded_at": datetime.utcnow(),
    }
    interviews_collection.update_one({"_id": interview["_id"]}, {"$set": {"recording_consent": consent}})

    updated = interviews_collection.find_one({"_id": interview["_id"]})
    return _public_interview(updated)


# ---------------------------------------------------------------------------
# Typed (text) response - Objective 1 / Section 1.1: candidates can answer
# "via text, voice or video". A typed answer is evaluated on content and
# language only: there is no audio, so speech delivery is not assessed, and
# no video, so facial analysis is not assessed. The fusion engine's existing
# text-only weighting (services/multimodal_fusion.py, 100% NLP) applies -
# nothing about delivery or composure is inferred from typing.
# ---------------------------------------------------------------------------

MIN_TEXT_RESPONSE_CHARS = 2
MAX_TEXT_RESPONSE_CHARS = 5000


class TextResponseRequest(BaseModel):
    text: str
    duration_seconds: Optional[float] = Field(None, ge=0, le=86400)


@router.post("/interviews/{interview_id}/responses/{question_id}/text")
def save_text_response(
    interview_id: str,
    question_id: str,
    data: TextResponseRequest,
    token_payload: dict = Depends(verify_candidate),
):
    interview = _get_owned_interview_or_404(interview_id, token_payload.get("user_id"))

    if interview.get("status") == "Completed":
        raise HTTPException(status_code=400, detail="This interview has already been completed")

    question_ids = {q["question_id"] for q in interview.get("questions", [])}
    if question_id not in question_ids:
        raise HTTPException(status_code=400, detail="This question does not belong to this interview")

    text = (data.text or "").strip()
    if len(text) < MIN_TEXT_RESPONSE_CHARS:
        raise HTTPException(status_code=400, detail="Please type an answer before saving.")
    if len(text) > MAX_TEXT_RESPONSE_CHARS:
        raise HTTPException(status_code=400, detail=f"Typed answers are limited to {MAX_TEXT_RESPONSE_CHARS} characters.")

    existing_responses = interview.get("responses", [])
    sequence = next(
        (r["sequence"] for r in existing_responses if r["question_id"] == question_id),
        len(existing_responses),
    )
    new_response = {
        "question_id": question_id,
        "sequence": sequence,
        "status": "recorded",
        "response_mode": "text",
        "text_response": text,
        "duration_seconds": data.duration_seconds,
        "size_bytes": len(text.encode("utf-8")),
        "recorded_at": datetime.utcnow(),
        "media_url": None,
    }
    updated_responses = [r for r in existing_responses if r["question_id"] != question_id] + [new_response]
    set_doc = {"responses": updated_responses}

    # A typed answer replaces any earlier spoken take for this question, so
    # drop that take's stale ASR transcript - the worker must score the text.
    evaluation = interview.get("evaluation")
    if isinstance(evaluation, dict) and evaluation.get("per_question"):
        set_doc["evaluation.per_question"] = [
            q for q in evaluation["per_question"] if q.get("question_id") != question_id
        ]

    interviews_collection.update_one({"_id": interview["_id"]}, {"$set": set_doc})

    updated = interviews_collection.find_one({"_id": interview["_id"]})
    return _public_interview(updated)


# ---------------------------------------------------------------------------
# Upload response media - FR12 (record & store audio), FR13 (capture &
# store visual data), FR14 (controlled capture), FR15 (speech to text).
#
# This is the real counterpart to save_response() above: that endpoint
# only ever recorded metadata a client claimed about a recording; this one
# receives the actual recording, stores it via the storage abstraction
# (services/media_storage.py - local filesystem today, S3-shaped interface
# for later), and updates the SAME response entry with the real,
# server-derived size and a genuine media_url. save_response() is left
# entirely as-is for any caller that only has metadata (e.g. tests, or a
# future retry-metadata-only path) - this is additive, not a replacement.
#
# Ownership/validation, all enforced before a single byte is written:
#   - Candidate JWT required; interview looked up by (id, caller's own
#     user_id) exactly like every other interview endpoint - a candidate
#     can structurally never write into another candidate's interview.
#   - The interview must still be "In Progress" (not yet Completed) -
#     matches save_response()'s existing rule, and FR14's "collect data
#     only during active interview sessions."
#   - question_id must already exist in this interview's own question
#     snapshot - never trusted blindly.
#   - Content-type is checked against an allow-list (webm variants only -
#     see the empirically-confirmed MediaRecorder output format in the
#     accompanying report); actual byte size is checked against
#     MAX_RESPONSE_MEDIA_MB after reading, not trusted from headers.
#   - The stored filename is never derived from the browser-supplied
#     filename - see media_storage.py's module docstring for the full
#     path-traversal argument.
#
# After storing, this synchronously calls the real ASR service (FR15).
# There is no background worker in this phase, so "synchronous in the
# upload request" is the simplest honest choice available - documented as
# a known scalability limitation in the accompanying report, not hidden.
# The result (a real transcript, or a real "failed: not configured"/
# "failed: <reason>" outcome - NEVER a fabricated transcript) is written
# into interview.evaluation.per_question, without ever marking the whole
# evaluation "completed" - ASR is stage one of many; see
# routes/candidate_evaluation.py for why evaluation_status is left alone
# here entirely.
# ---------------------------------------------------------------------------

# WebM is what Chrome, Edge and Firefox record; MP4 is what Safari records
# (NFR 14). FFmpeg reads both, so the analysis pipeline is the same.
ALLOWED_MEDIA_CONTENT_TYPES = ("video/webm", "audio/webm", "video/mp4", "audio/mp4")


def _is_recording(data: bytes) -> bool:
    """Real WebM or MP4 data. The declared type alone is not enough: FFmpeg
    would also follow playlist files, which can point at other addresses."""
    return data.startswith(b"\x1aE\xdf\xa3") or data[4:8] == b"ftyp"


def _require_recording_consent(interview: dict, needs_camera: bool) -> None:
    consent = interview.get("recording_consent") or {}
    missing = []
    if not consent.get("microphone"):
        missing.append("microphone")
    if needs_camera and not consent.get("camera"):
        missing.append("camera")
    if missing:
        raise HTTPException(
            status_code=403,
            detail=(
                f"Recording consent for the {' and '.join(missing)} has not been given for this interview. "
                "Please confirm consent on the preparation screen, or answer by typing instead."
            ),
        )


@router.post("/interviews/{interview_id}/responses/{question_id}/media")
async def upload_response_media(
    interview_id: str,
    question_id: str,
    file: UploadFile = File(...),
    duration_seconds: Optional[float] = Form(None, ge=0, le=86400),
    token_payload: dict = Depends(verify_candidate),
):
    interview = _get_owned_interview_or_404(interview_id, token_payload.get("user_id"))

    if interview.get("status") == "Completed":
        raise HTTPException(status_code=400, detail="This interview has already been completed")

    question_ids = {q["question_id"] for q in interview.get("questions", [])}
    if question_id not in question_ids:
        raise HTTPException(status_code=400, detail="This question does not belong to this interview")

    content_type = (file.content_type or "").split(";")[0].strip().lower()
    if content_type not in ALLOWED_MEDIA_CONTENT_TYPES:
        raise HTTPException(status_code=400, detail=f"Unsupported media type: {file.content_type!r}. Expected WebM or MP4 audio/video.")

    # NFR 10 - server-side consent enforcement: no recording is stored unless
    # this interview carries an explicit consent record covering the devices
    # the recording came from (microphone always; camera for video).
    _require_recording_consent(interview, needs_camera=content_type.startswith("video/"))

    data = await file.read()
    max_bytes = int(os.getenv("MAX_RESPONSE_MEDIA_MB", "25")) * 1024 * 1024
    if len(data) == 0:
        raise HTTPException(status_code=400, detail="Uploaded file is empty")
    if len(data) > max_bytes:
        raise HTTPException(status_code=413, detail=f"Recording exceeds the {max_bytes // (1024 * 1024)}MB limit for a single response")

    if not _is_recording(data):
        raise HTTPException(status_code=400, detail="This file is not a WebM or MP4 recording.")

    extension = "mp4" if content_type.endswith("/mp4") else "webm"
    media_ref = get_media_storage().save(interview_id, question_id, extension, data)

    existing_responses = interview.get("responses", [])
    sequence = next(
        (r["sequence"] for r in existing_responses if r["question_id"] == question_id),
        len(existing_responses),
    )
    new_response = {
        "question_id": question_id,
        "sequence": sequence,
        "status": "recorded",
        "duration_seconds": duration_seconds,
        "size_bytes": len(data),  # server-measured, never trusted from the client
        "recorded_at": datetime.utcnow(),
        "media_url": media_ref,
        "response_mode": "spoken",
    }
    updated_responses = [r for r in existing_responses if r["question_id"] != question_id] + [new_response]
    interviews_collection.update_one({"_id": interview["_id"]}, {"$set": {"responses": updated_responses}})

    # Transcription and scoring run in the background while the candidate
    # moves on, so saving the answer returns as soon as the file is stored.
    from services.evaluation_worker import schedule_answer_analysis
    schedule_answer_analysis(interview_id, question_id, media_ref)

    updated = interviews_collection.find_one({"_id": interview["_id"]})
    return _public_interview(updated)


# ---------------------------------------------------------------------------
# Live camera presence check - warns the candidate during the interview when
# their face leaves the frame. One small still frame per call; it is analysed
# in memory and never stored.
# ---------------------------------------------------------------------------

MAX_PRESENCE_FRAME_BYTES = 300 * 1024
MAX_PRESENCE_FRAME_SIDE = 4096


@router.post("/interviews/{interview_id}/presence-check")
async def presence_check(
    interview_id: str,
    frame: UploadFile = File(...),
    token_payload: dict = Depends(verify_candidate),
):
    interview = _get_owned_interview_or_404(interview_id, token_payload.get("user_id"))
    if interview.get("status") == "Completed":
        raise HTTPException(status_code=400, detail="This interview has already been completed")
    _require_recording_consent(interview, needs_camera=True)

    content_type = (frame.content_type or "").split(";")[0].strip().lower()
    if content_type not in ("image/jpeg", "image/webp", "image/png"):
        raise HTTPException(status_code=400, detail="Expected a JPEG, WebP or PNG frame")
    data = await frame.read()
    if not data or len(data) > MAX_PRESENCE_FRAME_BYTES:
        raise HTTPException(status_code=400, detail="Frame is empty or too large")

    # Checked before decoding: a tiny file can unpack into gigabytes.
    import io
    from PIL import Image
    try:
        width, height = Image.open(io.BytesIO(data)).size
    except Exception:
        raise HTTPException(status_code=400, detail="Frame is not a valid image")
    if width > MAX_PRESENCE_FRAME_SIDE or height > MAX_PRESENCE_FRAME_SIDE:
        raise HTTPException(status_code=400, detail="Frame is empty or too large")

    from services.facial_analyzer import FacialAnalyzer
    result = FacialAnalyzer().check_presence(data)
    return {"face_detected": result["face_detected"], "face_count": result["face_count"]}


# ---------------------------------------------------------------------------
# Delete my recordings - NFR 11 (Controlled Data Usage)
# Once the evaluation has finished, the candidate can delete the audio/video
# of an interview at any time. Scores, transcripts and feedback are kept.
# ---------------------------------------------------------------------------

@router.delete("/interviews/{interview_id}/recordings")
def delete_recordings(interview_id: str, token_payload: dict = Depends(verify_candidate)):
    from services.media_retention import FINISHED_EVALUATION_STATES, delete_interview_recordings

    interview = _get_owned_interview_or_404(interview_id, token_payload.get("user_id"))
    if interview.get("status") != "Completed" or interview.get("evaluation_status") not in FINISHED_EVALUATION_STATES:
        raise HTTPException(
            status_code=409,
            detail="Recordings can be deleted once the interview has been evaluated.",
        )
    removed = delete_interview_recordings(interview, "candidate request")
    updated = interviews_collection.find_one({"_id": interview["_id"]})
    return {"deleted_files": removed, "interview": _public_interview(updated, include_questions=False)}


# ---------------------------------------------------------------------------
# Complete interview - FR10
# ---------------------------------------------------------------------------

@router.post("/interviews/{interview_id}/complete")
def complete_interview(interview_id: str, token_payload: dict = Depends(verify_candidate)):
    interview = _get_owned_interview_or_404(interview_id, token_payload.get("user_id"))

    if interview.get("status") == "Completed":
        raise HTTPException(status_code=400, detail="This interview has already been completed")

    now = datetime.utcnow()
    interviews_collection.update_one(
        {"_id": interview["_id"]},
        {"$set": {"status": "Completed", "completed_at": now, "evaluation_status": "pending_evaluation"}},
    )

    updated = interviews_collection.find_one({"_id": interview["_id"]})
    # Honest about what has and hasn't happened: status reflects that the
    # candidate is done, evaluation_status makes clear no real scoring has
    # run - never "score": <fabricated number> here.
    return _public_interview(updated)


# ---------------------------------------------------------------------------
# History - FR27/FR31
# ---------------------------------------------------------------------------

@router.get("/interviews")
def list_my_interviews(token_payload: dict = Depends(verify_candidate)):
    interviews = interviews_collection.find(
        {"user_id": token_payload.get("user_id")}
    ).sort("created_at", -1)
    return [_public_interview(doc, include_questions=False) for doc in interviews]


# ---------------------------------------------------------------------------
# Statistics - Phase 2C
# ---------------------------------------------------------------------------

@router.get("/stats")
def get_candidate_statistics(token_payload: dict = Depends(verify_candidate)):
    """
    Computes rigorous candidate performance analytics directly from MongoDB.
    Strictly scoped to the authenticated candidate.
    Excludes pending, processing, failed, or incomplete evaluations.
    Deduplicates duplicate sessions to prevent statistical skew.
    Uses numeric evaluation.stress_score and genuine system stress levels (Low, Moderate, Elevated).
    """
    user_id = token_payload.get("user_id") or token_payload.get("sub")
    if not user_id:
        raise HTTPException(status_code=401, detail="Invalid user authentication")

    # Fetch all candidate interviews sorted by created_at ascending for trend analysis
    all_interviews = list(interviews_collection.find({"user_id": str(user_id)}).sort("created_at", 1))

    total_interviews = len(all_interviews)

    # Filter to completed evaluated sessions only, deduplicating if identical session IDs exist
    seen_ids = set()
    completed_scored = []

    for doc in all_interviews:
        doc_id = str(doc["_id"])
        if doc_id in seen_ids:
            continue
        seen_ids.add(doc_id)

        # Must be status == "Completed" and evaluation_status == "completed" and have real score
        if doc.get("status") != "Completed":
            continue
        if doc.get("evaluation_status") != "completed":
            continue
        if doc.get("score") is None:
            continue

        completed_scored.append(doc)

    completed_count = len(completed_scored)

    if completed_count == 0:
        return {
            "total_interviews": total_interviews,
            "completed_interviews": 0,
            "average_score": None,
            "best_score": None,
            "dimension_averages": {
                "content_score": None,
                "delivery_score": None,
                "facial_score": None,
                "technical_content": None,
                "communication_fluency": None,
                "behavioral_composure": None,
            },
            "average_confidence": None,
            "average_stress": None,
            "stress_distribution": {"Low": 0, "Moderate": 0, "Elevated": 0},
            "score_trend": [],
            "confidence_trend": [],
            "stress_trend": [],
            "by_category": [],
            "recent": [_public_interview(doc, include_questions=False) for doc in reversed(all_interviews[-5:])],
        }

    scores = [float(doc["score"]) for doc in completed_scored]
    avg_score = round(sum(scores) / completed_count, 1)
    best_score = round(max(scores), 1)

    # Dimension scores
    nlp_scores = []
    speech_scores = []
    vision_scores = []

    # Stress & confidence
    confidence_scores = []
    stress_scores = []
    stress_dist = {"Low": 0, "Moderate": 0, "Elevated": 0}

    # Trends
    score_trend = []
    confidence_trend = []
    stress_trend = []
    category_map = {}

    for doc in completed_scored:
        evaluation = doc.get("evaluation") or {}
        dim_scores = evaluation.get("dimension_scores") or {}

        # Content / Technical (prefer modern technical_content, fallback to legacy nlp_score, content_score)
        c_score = (
            dim_scores.get("technical_content")
            if dim_scores.get("technical_content") is not None
            else (dim_scores.get("nlp_score") if dim_scores.get("nlp_score") is not None else dim_scores.get("content_score"))
        )
        if c_score is not None:
            nlp_scores.append(float(c_score))

        # Delivery / Communication (prefer modern communication_fluency, fallback to legacy speech_score, delivery_score)
        d_score = (
            dim_scores.get("communication_fluency")
            if dim_scores.get("communication_fluency") is not None
            else (dim_scores.get("speech_score") if dim_scores.get("speech_score") is not None else dim_scores.get("delivery_score"))
        )
        if d_score is not None:
            speech_scores.append(float(d_score))

        # Facial / Behavioral
        facial_summary = evaluation.get("facial_summary")
        has_facial_data = False
        if isinstance(facial_summary, dict):
            if facial_summary.get("status") == "completed" and facial_summary.get("evaluated_takes", 0) > 0:
                has_facial_data = True
        elif "behavioral_composure" in dim_scores and dim_scores["behavioral_composure"] is not None:
            if float(dim_scores["behavioral_composure"]) > 0:
                has_facial_data = True
        elif any(k in dim_scores for k in ("vision_score", "facial_score")):
            has_facial_data = True

        if has_facial_data:
            f_score = (
                dim_scores.get("behavioral_composure")
                if dim_scores.get("behavioral_composure") is not None
                else (dim_scores.get("vision_score") if dim_scores.get("vision_score") is not None else dim_scores.get("facial_score"))
            )
            if f_score is not None:
                vision_scores.append(float(f_score))

        # Confidence
        conf_lvl = evaluation.get("confidence_level") or doc.get("confidence_level")
        conf = evaluation.get("confidence_score")
        if conf is None and isinstance(doc.get("confidence"), (int, float)):
            conf = float(doc.get("confidence"))
        if conf is not None and conf_lvl != "Not Assessed":
            confidence_scores.append(float(conf))

        # Stress score
        str_lvl = evaluation.get("stress_level") or doc.get("stress")
        str_val = evaluation.get("stress_score")
        if str_val is None and isinstance(doc.get("stress_score"), (int, float)):
            str_val = float(doc.get("stress_score"))
        if str_val is not None and str_lvl != "Not Assessed":
            stress_scores.append(float(str_val))

        # Discrete Stress Level (Low, Moderate, Elevated)
        if str_lvl and str_lvl != "Not Assessed":
            if str_lvl in stress_dist:
                stress_dist[str_lvl] += 1
            elif str_lvl == "Medium":
                stress_dist["Moderate"] += 1
            elif str_lvl == "High":
                stress_dist["Elevated"] += 1

        # Date formatting
        c_at = doc.get("created_at")
        date_str = c_at.isoformat() if hasattr(c_at, "isoformat") else str(c_at)
        role = doc.get("role") or doc.get("target_role") or "Technical"

        score_trend.append({
            "date": date_str,
            "score": round(float(doc["score"]), 1),
            "label": role,
            "confidence": round(float(conf), 1) if (conf is not None and conf_lvl != "Not Assessed") else None,
            "stress": round(float(str_val), 1) if (str_val is not None and str_lvl != "Not Assessed") else None,
        })

        if conf is not None and conf_lvl != "Not Assessed":
            confidence_trend.append({
                "date": date_str,
                "confidence": round(float(conf), 1),
                "label": role,
            })

        if str_val is not None and str_lvl != "Not Assessed":
            stress_trend.append({
                "date": date_str,
                "stress": round(float(str_val), 1),
                "stress_level": str_lvl,
                "label": role,
            })

        # By category aggregation
        if role not in category_map:
            category_map[role] = {"category": role, "count": 0, "totalScore": 0.0, "scores": []}
            category_map[role]["count"] += 1
            category_map[role]["totalScore"] += float(doc["score"])
            category_map[role]["scores"].append(float(doc["score"]))
        else:
            category_map[role]["count"] += 1
            category_map[role]["totalScore"] += float(doc["score"])
            category_map[role]["scores"].append(float(doc["score"]))

    by_category = []
    for cat_name, cat_data in category_map.items():
        by_category.append({
            "category": cat_name,
            "count": cat_data["count"],
            "avgScore": round(cat_data["totalScore"] / cat_data["count"], 1),
            "totalScore": round(cat_data["totalScore"], 1),
            "bestScore": round(max(cat_data["scores"]), 1),
        })

    avg_nlp = round(sum(nlp_scores) / len(nlp_scores), 1) if nlp_scores else None
    avg_speech = round(sum(speech_scores) / len(speech_scores), 1) if speech_scores else None
    avg_vision = round(sum(vision_scores) / len(vision_scores), 1) if vision_scores else None

    avg_conf = round(sum(confidence_scores) / len(confidence_scores), 1) if confidence_scores else None
    avg_str = round(sum(stress_scores) / len(stress_scores), 1) if stress_scores else None

    return {
        "total_interviews": total_interviews,
        "completed_interviews": completed_count,
        "average_score": avg_score,
        "best_score": best_score,
        "dimension_averages": {
            "content_score": avg_nlp,
            "delivery_score": avg_speech,
            "facial_score": avg_vision,
            "technical_content": avg_nlp,
            "communication_fluency": avg_speech,
            "behavioral_composure": avg_vision,
        },
        "average_confidence": avg_conf,
        "average_stress": avg_str,
        "stress_distribution": stress_dist,
        "score_trend": score_trend,
        "confidence_trend": confidence_trend,
        "stress_trend": stress_trend,
        "by_category": by_category,
        "recent": [_public_interview(doc, include_questions=False) for doc in reversed(all_interviews[-5:])],
    }
