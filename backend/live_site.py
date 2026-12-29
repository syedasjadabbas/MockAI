"""
Shared steps for the end-to-end tests (test_production_facial_live.py and
test_final_production_acceptance.py).

By default they start a private copy of the backend on this computer with the
test database: no e-mail is sent and the real site is not touched.

With --live they use the real site instead. You then type the codes that
arrive by e-mail, and your admin password. Nothing is read from or written to
the real database directly. The test accounts are deleted at the end when an
admin has signed in.
"""
import getpass
import hashlib
import os
import secrets
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

import requests

BACKEND_DIR = Path(__file__).resolve().parent
LIVE = "--live" in sys.argv
LOCAL_PORT = 8011
API = "https://16-4-9-37.sslip.io" if LIVE else f"http://127.0.0.1:{LOCAL_PORT}"
FRONTEND = "https://mockai.zeploy.tech" if LIVE else "http://localhost:5173"

_server = None
_accounts = []       # candidate ids created by this run
_local_admin = None  # admin created by this run (test database only)
_admin_headers = None
_live_email = None


def _test_db():
    """The test database. Refuses anything else, because codes are set in it."""
    import database
    assert not LIVE and database.IS_TEST_RUN and database.MONGO_TARGET == "local" \
        and database.DATABASE_NAME.endswith("_test"), "Codes may only be set in the local test database"
    return database


def start():
    """Starts the private backend, unless the real site is being tested."""
    global _server
    print(f"Testing {API}" + (" (the real site)" if LIVE else " (private copy, test database)"))
    if LIVE:
        return
    os.environ.update(TESTING="1", MONGO_TARGET="local")
    _test_db()
    try:
        requests.get(f"{API}/health", timeout=2)
    except requests.RequestException:
        pass
    else:
        raise RuntimeError(f"Port {LOCAL_PORT} is already in use. Close that program first.")
    env = {**os.environ, "AI_PROFILE": "report", "ADMIN_LOGIN_CODE": "on", "PYTHONUTF8": "1", "TF_CPP_MIN_LOG_LEVEL": "2"}
    _server = subprocess.Popen(
        [sys.executable, "-W", "ignore", "-m", "uvicorn", "main:app", "--host", "127.0.0.1", "--port", str(LOCAL_PORT)],
        cwd=BACKEND_DIR, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(120):
        if _server.poll() is not None:
            raise RuntimeError("The private backend stopped while starting")
        try:
            if requests.get(f"{API}/health", timeout=2).status_code == 200:
                return
        except requests.RequestException:
            pass
        time.sleep(1)
    raise RuntimeError("The private backend did not start within two minutes")


def _code_for(query: dict, email: str) -> str:
    """The e-mailed code: typed in on the real site, set in the test database."""
    if LIVE:
        return input(f"  Type the code sent to {email}: ").strip()
    code = f"{secrets.randbelow(10**6):06d}"
    changed = _test_db().otps_collection.update_one(query, {"$set": {"otp_hash": hashlib.sha256(code.encode()).hexdigest()}})
    assert changed.matched_count == 1, "No code was created"
    return code


def _new_email(tag: str) -> str:
    global _live_email
    stamp = int(time.time() * 1000)
    if not LIVE:
        return f"e2e.{tag}.{stamp}@example.com"
    if _live_email is None:
        _live_email = (os.getenv("MOCKAI_TEST_EMAIL") or input("  Gmail address to receive the test codes: ")).strip()
    name, domain = _live_email.split("@")
    return f"{name}+mockai{tag}{stamp}@{domain}"  # Gmail delivers these to the same inbox


def sign_up(name: str, tag: str):
    """Signs up, confirms the code and logs in. Returns (headers, email)."""
    email, password = _new_email(tag), secrets.token_urlsafe(16) + "aA1!"
    r = requests.post(f"{API}/candidate/register", timeout=30, json={
        "name": name, "email": email, "password": password, "confirm_password": password})
    assert r.status_code == 200, f"Sign-up failed: {r.status_code} {r.text}"
    signup_id = r.json()["signup_id"]
    code = _code_for({"email": email, "type": "candidate_registration",
                      "signup_hash": hashlib.sha256(signup_id.encode()).hexdigest()}, email)

    # The code alone must not be enough: it belongs to the browser that signed up.
    r = requests.post(f"{API}/candidate/register/verify-otp", timeout=15, json={"email": email, "otp": code})
    assert r.status_code == 400, f"A code without its sign-up id was accepted: {r.status_code}"
    r = requests.post(f"{API}/candidate/register/verify-otp", timeout=15,
                      json={"email": email, "otp": code, "signup_id": signup_id})
    assert r.status_code == 201, f"Code refused: {r.status_code} {r.text}"

    r = requests.post(f"{API}/candidate/login", timeout=15, json={"email": email, "password": password})
    assert r.status_code == 200, f"Login failed: {r.status_code} {r.text}"
    headers = {"Authorization": f"Bearer {r.json()['access_token']}"}
    me = requests.get(f"{API}/candidate/me", headers=headers, timeout=15).json()
    _accounts.append(me.get("id") or me.get("_id"))
    return headers, email


def admin_sign_in() -> dict:
    """Password, then the e-mailed code. Returns the admin's headers."""
    global _local_admin, _admin_headers
    if _admin_headers:
        return _admin_headers
    if LIVE:
        email = input("  Admin e-mail: ").strip().lower()
        password = getpass.getpass("  Admin password (not shown): ")
    else:
        from utils.auth import hash_password
        email, password = f"e2e.admin.{int(time.time())}@example.com", secrets.token_urlsafe(16) + "aA1!"
        _local_admin = _test_db().admins_collection.insert_one({
            "name": "E2E Admin", "email": email, "password": hash_password(password),
            "role": "admin", "created_at": datetime.utcnow()}).inserted_id
    r = requests.post(f"{API}/admin/login", timeout=30, json={"email": email, "password": password})
    assert r.status_code == 200, f"Admin login failed: {r.status_code} {r.text}"
    body = r.json()
    assert body.get("code_required") and "access_token" not in body, "Admin login did not ask for the e-mailed code"
    code = _code_for({"type": "admin_login", "login_hash": hashlib.sha256(body["login_id"].encode()).hexdigest()}, email)
    r = requests.post(f"{API}/admin/login/verify-code", timeout=15, json={"login_id": body["login_id"], "code": code})
    assert r.status_code == 200, f"Admin code refused: {r.status_code} {r.text}"
    _admin_headers = {"Authorization": f"Bearer {r.json()['access_token']}"}
    return _admin_headers


def finish():
    """Deletes what this run created and stops the private backend."""
    global _server
    try:
        if _accounts and not LIVE:
            admin_sign_in()
        if _accounts and _admin_headers:
            left = [a for a in _accounts if requests.delete(
                f"{API}/admin/users/{a}", headers=_admin_headers, timeout=30).status_code != 200]
            print(f"Test accounts deleted: {len(_accounts) - len(left)} of {len(_accounts)}")
        elif _accounts:
            print("The test account is still on the site. Delete 'Live Vision Test Candidate' in Admin > Users.")
    finally:
        if _local_admin:
            _test_db().admins_collection.delete_one({"_id": _local_admin})
        if _server:
            _server.terminate()
            _server.wait(timeout=20)
            _server = None
