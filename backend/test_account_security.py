"""
Security tests for sign-up, sessions, the login lock, admin login codes,
password storage, mail encryption, error texts and recording retention.
Each check repeats an attack that must fail. Test database only.

Run with: ../.venv311/Scripts/python.exe test_account_security.py [part ...]
"""
import contextlib
import io
import logging
import os
import socket
import ssl
import subprocess
import sys
import tempfile
import threading

import test_security as base  # sets TESTING=1 and captures e-mails
from test_security import bearer, client, expect, make, sent, stamp

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta

import bcrypt
import jwt
from bson import ObjectId
from fastapi import HTTPException

import services.evaluation_worker as worker
from database import (admin_logs_collection, admins_collection, interviews_collection, otps_collection,
                      revoked_tokens_collection, unknown_logins_collection, users_collection)
from services import media_retention
from services.safe_errors import SCORING_FAILED, clean_stored_errors
from utils import email as mail
from utils.auth import ADMIN, CANDIDATE, PASSWORD_RESET, hash_password, sign_token, verify_password

BACKEND = os.path.dirname(os.path.abspath(__file__))


def login(email, password, role="candidate"):
    return client.post(f"/{role}/login", json={"email": email, "password": password})


def code_in(message):
    return message.split("letter-spacing: ")[-1].split(">", 1)[1].split("<")[0].strip()


def sign_up():
    email = f"acc-signup.{stamp}@example.com"
    form = lambda pw: {"name": "P", "email": email, "password": pw, "confirm_password": pw}
    victim = client.post("/candidate/register", json=form("Victim-Pass-77")).json()["signup_id"]
    victim_code = code_in(sent[-1][1])
    otps_collection.update_many({"email": email}, {"$set": {"created_at": datetime.utcnow() - timedelta(minutes=1)}})
    client.post("/candidate/register", json=form("Attacker-Pass-88"))
    attacker_code = code_in(sent[-1][1])
    check = lambda **k: client.post("/candidate/register/verify-otp", json={"email": email, **k}).status_code
    if attacker_code != victim_code:
        expect(check(otp=attacker_code, signup_id=victim) == 400, "A code from a stranger's sign-up does not confirm mine")
    expect(check(otp=victim_code) == 400, "A code without its sign-up is refused")
    expect(client.post("/candidate/register/resend-otp", json={"email": email}).status_code == 400, "Nobody else can resend my code")
    expect(check(otp=victim_code, signup_id=victim) == 201, "My own code confirms my sign-up")
    expect(login(email, "Victim-Pass-77").status_code == 200 and login(email, "Attacker-Pass-88").status_code == 401,
           "The account has my password, not the stranger's")
    expect(otps_collection.count_documents({"email": email}) == 0, "The stranger's pending sign-up is gone")


def sessions():
    for role, collection, who in (("candidate", users_collection, "user"), ("admin", admins_collection, "admin")):
        _id, email = make(collection, who, f"acc-session-{who}")
        first, second = [{"Authorization": "Bearer " + login(email, "Original-Pass-1", role).json()["access_token"]} for _ in range(2)]
        expect(client.post(f"/{role}/logout", headers=first).status_code == 200, f"{role}: sign out works")
        expect(client.get(f"/{role}/me", headers=first).status_code == 401, f"{role}: a copied token fails after sign out")
        expect(client.get(f"/{role}/me", headers=second).status_code == 200, f"{role}: another device stays signed in")
        # The last character of a signature has unused bits: another spelling of the same token
        raw, letters = first["Authorization"][7:], "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"
        spellings = [raw[:-1] + c for c in letters] + [raw + "="]
        codes = {client.get(f"/{role}/me", headers={"Authorization": f"Bearer {t}"}).status_code for t in spellings}
        expect(codes == {401}, f"{role}: no other spelling of the token works after sign out")
        expect(revoked_tokens_collection.find_one({"_id": raw}) is None, f"{role}: the token itself is not stored")
        expect(client.post(f"/{role}/logout").status_code == 401, f"{role}: sign out needs a session")


def login_lock():
    for role, collection, who in (("candidate", users_collection, "user"), ("admin", admins_collection, "admin")):
        _id, email = make(collection, who, f"acc-lock-{who}")
        with ThreadPoolExecutor(20) as pool:
            codes = list(pool.map(lambda _: login(email, "wrong-pass-1", role).status_code, range(20)))
        expect(codes.count(401) == 4 and codes.count(423) == 16, f"{role}: 20 wrong passwords at once still lock after 5")
        expect(login(email, "Original-Pass-1", role).status_code == 423, f"{role}: the right password waits for the lock too")
        collection.update_one({"_id": _id}, {"$set": {"locked_until": datetime.utcnow() - timedelta(seconds=1)}})
        expect(login(email, "wrong-pass-1", role).status_code == 401, f"{role}: counting starts again after the lock")
        for _ in range(3):
            login(email, "wrong-pass-1", role)
        expect(login(email, "Original-Pass-1", role).status_code == 200, f"{role}: the right password on the fifth try works")
        expect(login(email, "wrong-pass-1", role).status_code == 401, f"{role}: a good login clears the count")


def account_hints():
    """A real and an unknown e-mail must behave the same at login."""
    for role, collection, who in (("candidate", users_collection, "user"), ("admin", admins_collection, "admin")):
        _, real = make(collection, who, f"acc-hint-{who}")
        ghost = f"acc-hint-ghost-{who}.{stamp}@example.com"
        seen = {}
        for email in (real, ghost):
            replies = [login(email, "wrong-pass-1", role) for _ in range(7)]
            seen[email] = [(r.status_code, r.json()["detail"]) for r in replies]
        expect(seen[real] == seen[ghost] and [c for c, _ in seen[real]] == [401] * 4 + [423] * 3,
               f"{role}: an unknown e-mail locks exactly like a real account")
        expect(not unknown_logins_collection.find_one({"$expr": {"$regexMatch": {"input": {"$toString": "$_id"}, "regex": "@"}}}),
               f"{role}: unknown e-mails are only kept as hashes")


def token_kinds():
    user_id, email = make(users_collection, "user", "acc-kind")
    admin_id, _ = make(admins_collection, "admin", "acc-kind-admin")
    hour = timedelta(hours=1)
    ids = {CANDIDATE: (user_id, "user"), ADMIN: (admin_id, "admin"), PASSWORD_RESET: (user_id, "user")}
    works = set()
    for kind in ids:
        for subject, role in ids.values():
            token = sign_token(kind, {"user_id": str(subject), "role": role, "email": email}, hour)
            for path in ("/candidate/me", "/admin/me"):
                if client.get(path, headers={"Authorization": f"Bearer {token}"}).status_code == 200:
                    works.add((kind, role, path))
            if kind != PASSWORD_RESET:
                r = client.post("/candidate/forgot-password/reset", json={"email": email, "reset_token": token,
                                "new_password": "Stolen-Pass-11", "confirm_password": "Stolen-Pass-11"})
                expect(r.status_code == 400 and "Invalid or expired" in r.json()["detail"], f"A {kind} token ({role}) cannot reset a password")
    expect(works == {(CANDIDATE, "user", "/candidate/me"), (ADMIN, "admin", "/admin/me")}, "Each kind of token opens only its own door")
    claims = {"user_id": str(admin_id), "role": "admin", "aud": ADMIN, "iat": 1, "jti": "x", "exp": 4102444800}
    for key, algorithm in ((os.environ.get("SECRET_KEY") or "k" * 40, "HS256"), (None, "none")):
        forged = jwt.encode(claims, key, algorithm=algorithm)
        expect(client.get("/admin/me", headers={"Authorization": f"Bearer {forged}"}).status_code == 401, f"A token signed the wrong way ({algorithm}) is refused")


def logs():
    user_id, user_email = make(users_collection, "user", "acc-log-user")
    admin_id, email = make(admins_collection, "admin", "acc-log")
    entries = lambda action, who=email: admin_logs_collection.count_documents({"action": action, "admin_email": who})
    login(email, "wrong-pass-1", "admin")
    expect(entries("LOGIN_FAILED") == 1, "A failed admin login is recorded")
    typed = f"Typed-Secret-{stamp}"
    login(typed, "wrong-pass-1", "admin")
    expect(admin_logs_collection.find_one({"$or": [{"admin_email": {"$regex": typed, "$options": "i"}}, {"target": {"$regex": typed, "$options": "i"}}]}) is None,
           "Text typed in the e-mail field is not recorded")
    interview = str(interviews_collection.insert_one({"user_id": str(user_id), "role": "acc-test", "status": "Completed", "created_at": datetime.utcnow()}).inserted_id)
    for _ in range(3):
        client.get(f"/admin/interviews/{interview}", headers=bearer(admin_id, "admin"))
        client.get("/admin/users", headers=bearer(admin_id, "admin"))
    expect(entries("VIEW_INTERVIEW") == 1 and entries("VIEW_USERS") == 1, "An admin looking at candidates is recorded, repeats once an hour")
    client.delete(f"/admin/users/{user_id}", headers=bearer(admin_id, "admin"))
    expect(entries("DELETE_USER") == 1 and admin_logs_collection.find_one({"target": {"$regex": user_email}}) is None, "A deleted candidate's e-mail does not stay in the log")
    _, locked = make(users_collection, "user", "acc-log-lock")
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        for _ in range(5):
            login(locked, "wrong-pass-1")
    expect("[SECURITY] Wrong password" in out.getvalue() and locked not in out.getvalue(), "Failed candidate logins are logged without the e-mail")
    expect(admin_logs_collection.find_one({"action": "CANDIDATE_LOCKED", "created_at": {"$gt": datetime.utcnow() - timedelta(minutes=1)}}), "A locked candidate shows in the admin log")
    expect(any(i.get("expireAfterSeconds") == 365 * 24 * 3600 for i in admin_logs_collection.index_information().values()), "Admin log entries expire after a year")
    line = logging.LogRecord("uvicorn.access", 20, "", 0, '%s - "%s %s HTTP/%s" %d', ("1.2.3.4:5", "GET", "/admin/users?search=a@b.co", "1.1", 200), None)
    for f in logging.getLogger("uvicorn.access").filters:
        f(line) if callable(f) else f.filter(line)
    expect("a@b.co" not in line.getMessage() and "/admin/users" in line.getMessage(), "Search words stay out of the request log")
    expect(mail.masked("someone@example.com") == "so***@example.com", "E-mails in the server log are masked")
    from utils.admin_bootstrap import STANDARD_ADMINS, ensure_default_admins
    lines = []
    ensure_default_admins(log=lines.append)
    expect(lines and not any(a["email"].lower() in line for a in STANDARD_ADMINS for line in lines), "Admin e-mails are masked at start-up")


def passwords():
    long = "a" * 72
    expect(not verify_password(long + "END-ONE", hash_password(long + "END-TWO")), "The end of a long password counts")
    expect(verify_password("Cafe\u0301-Pass-1", hash_password("Caf\u00e9-Pass-1")), "The same accented password works on every keyboard")
    expect(not verify_password("x", "") and not verify_password("x", None) and not verify_password("x", "junk"), "A missing or broken hash never matches")
    for role, collection, who in (("candidate", users_collection, "user"), ("admin", admins_collection, "admin")):
        _id, email = make(collection, who, f"acc-old-{who}")
        old = bcrypt.hashpw(b"Old-Pass-66", bcrypt.gensalt(4)).decode()
        collection.update_one({"_id": _id}, {"$set": {"password": old}})
        expect(login(email, "wrong-pass-1", role).status_code == 401 and collection.find_one({"_id": _id})["password"] == old,
               f"{role}: a wrong password does not change an old account")
        expect(login(email, "Old-Pass-66", role).status_code == 200, f"{role}: an old account still signs in")
        expect(collection.find_one({"_id": _id})["password"].startswith("$argon2id$"), f"{role}: its password is then stored with Argon2id")
        expect(login(email, "Old-Pass-66", role).status_code == 200, f"{role}: it signs in again afterwards")


def admin_codes():
    admin_id, email = make(admins_collection, "admin", "acc-code")
    os.environ["ADMIN_LOGIN_CODE"] = "on"
    try:
        verify = lambda login_id, code: client.post("/admin/login/verify-code", json={"login_id": login_id, "code": code})
        before = len(sent)
        expect(login(email, "wrong-pass-1", "admin").status_code == 401 and len(sent) == before, "A wrong password sends no code")
        first = login(email, "Original-Pass-1", "admin").json()
        expect("access_token" not in first and first["code_required"] and sent[-1][0] == email, "The password alone does not sign an admin in")
        code = code_in(sent[-1][1])
        wrong = f"{(int(code) + 1) % 1000000:06d}"
        expect(verify("other", code).status_code == 400, "A code only works for the login it was sent for")
        expect(verify(first["login_id"], wrong).status_code == 400, "A wrong code is refused")
        r = verify(first["login_id"], code)
        expect(r.status_code == 200 and client.get("/admin/me", headers={"Authorization": "Bearer " + r.json()["access_token"]}).status_code == 200,
               "Password and code together sign in")
        expect(verify(first["login_id"], code).status_code == 400, "A code works once")
        second = login(email, "Original-Pass-1", "admin").json()["login_id"]
        code = code_in(sent[-1][1])
        wrong = f"{(int(code) + 1) % 1000000:06d}"
        with ThreadPoolExecutor(12) as pool:
            replies = list(pool.map(lambda _: verify(second, wrong).json()["detail"], range(12)))
        expect(sum("Invalid verification" in d for d in replies) == 5 and verify(second, code).status_code == 400, "Five wrong codes end that login")
        third = login(email, "Original-Pass-1", "admin").json()["login_id"]
        code = code_in(sent[-1][1])
        otps_collection.update_many({"email": email}, {"$set": {"expires_at": datetime.utcnow() - timedelta(seconds=1)}})
        expect(verify(third, code).status_code == 400, "An expired code is refused")
        fourth = login(email, "Original-Pass-1", "admin").json()["login_id"]
        code = code_in(sent[-1][1])
        admins_collection.update_one({"_id": admin_id}, {"$set": {"password_changed_at": datetime.utcnow() + timedelta(seconds=2)}})
        expect(verify(fourth, code).status_code == 400, "A code sent before a password change is refused")
        client.post("/admin/forgot-password", json={"email": email})
        temporary = sent[-1][1].split('letter-spacing: 2px;">')[1].split("<")[0].strip()
        fifth = login(email, temporary, "admin").json()
        expect("access_token" not in fifth and verify(fifth["login_id"], code_in(sent[-1][1])).status_code == 200,
               "A temporary password needs a code too, and then works")
        before = len(sent)
        r = login("admin@mockai.com", "admin123", "admin")
        expect(r.status_code == 403 and len(sent) == before, "No code goes to the mockai.com domain, which is not ours")
        saved = base.admin_routes.is_production
        base.admin_routes.is_production = lambda: True
        os.environ["ADMIN_LOGIN_CODE"] = ""
        expect(base.admin_routes.login_code_required(), "Codes are on by default in production")
        base.admin_routes.is_production = saved
    finally:
        os.environ.pop("ADMIN_LOGIN_CODE", None)


def production_settings():
    def start(**settings):
        env = {**os.environ, "ENVIRONMENT": "production", "TESTING": "", "SECRET_KEY": "k" * 40,
               "MEDIA_ENCRYPTION_KEY": "m" * 40, "INTERNAL_SERVICE_KEY": "i" * 40, **settings}
        return subprocess.run([sys.executable, "-c", "from utils.startup_checks import refuse_unsafe_production as r; r()"],
                              cwd=BACKEND, env=env, capture_output=True, text=True)
    expect(start().returncode == 0, "Normal production settings start")
    expect("TESTING" in start(TESTING="1").stderr, "Production refuses to start in test mode")
    expect("SECRET_KEY" in start(SECRET_KEY="").stderr and "SECRET_KEY" in start(SECRET_KEY="short").stderr,
           "Production refuses to start without a strong SECRET_KEY")
    expect("all differ" in start(MEDIA_ENCRYPTION_KEY="k" * 40).stderr and "all be set" in start(INTERNAL_SERVICE_KEY="").stderr,
           "Production refuses to start when one key does several jobs")
    source = open(os.path.join(BACKEND, "main.py"), encoding="utf-8").read()
    expect(source.index("\nrefuse_unsafe_production()") < source.index("from routes."), "The app runs this check before anything else")
    os.environ["ENVIRONMENT"] = "production"
    try:
        r = client.post("/candidate/google-auth", json={"id_token": f"mock-google-token:1:acc-fake.{stamp}@example.com:X"})
    finally:
        del os.environ["ENVIRONMENT"]
    expect(r.status_code != 200, "The test Google sign-in is refused in production")


def error_texts():
    user_id, _ = make(users_collection, "user", "acc-errors")
    admin_id, _ = make(admins_collection, "admin", "acc-errors-admin")
    marker = "C:/app/secret host=db.internal MARKER"
    doc = {"user_id": str(user_id), "role": "acc-test", "status": "Completed", "evaluation_status": "failed", "questions": [], "responses": [],
           "created_at": datetime.utcnow(), "evaluation": {"failed_reason": marker, "per_question": [
               {"score": 41, "failed_reason": marker, "asr": {"error": marker, "transcript": "my own words"}, "text_analysis": {"error": marker},
                "facial_analysis": {"face_movement": {"status": "failed", "reason": marker}}}]}}
    _id = interviews_collection.insert_one(doc).inserted_id
    shown = client.get(f"/candidate/interviews/{_id}/evaluation", headers=bearer(user_id, "user"))
    admin = client.get(f"/admin/interviews/{_id}", headers=bearer(admin_id, "admin"))
    expect(shown.status_code == admin.status_code == 200 and "MARKER" not in shown.text + admin.text, "Raw error texts are never shown")
    expect("my own words" in shown.text and "41" in shown.text, "Answers and scores are still shown")
    clean_stored_errors()
    expect("MARKER" not in str(interviews_collection.find_one({"_id": _id})), "Raw error texts already saved are removed")
    interviews_collection.update_one({"_id": _id}, {"$set": {"evaluation_status": "processing"}})
    aggregate = worker.aggregate_interview_evaluation
    worker.aggregate_interview_evaluation = lambda results: {**aggregate(results), "facial_summary": {"error": marker}}
    try:
        worker.evaluate_interview_job(str(_id))
    finally:
        worker.aggregate_interview_evaluation = aggregate
    stored = interviews_collection.find_one({"_id": _id})
    expect(stored["evaluation_status"] == "completed" and "MARKER" not in str(stored), "New raw error texts are not saved")
    interviews_collection.update_one({"_id": _id}, {"$set": {"evaluation_status": "processing", "responses": [{"question_id": "q"}]}})
    real = worker.aggregate_interview_evaluation

    def broken(*_, **__):
        raise RuntimeError(marker)
    worker.aggregate_interview_evaluation = broken
    try:
        worker.evaluate_interview_job(str(_id))
    except Exception:
        pass
    finally:
        worker.aggregate_interview_evaluation = real
    stored = interviews_collection.find_one({"_id": _id})
    expect(stored["evaluation_status"] == "failed" and stored["evaluation"]["failed_reason"] == SCORING_FAILED, "A failed scoring saves a plain message")


def retention():
    old, new = datetime.utcnow() - timedelta(days=8), datetime.utcnow() - timedelta(days=6)
    def add(**k):
        return interviews_collection.insert_one({"user_id": "x", "role": "acc-test", "score": 70, "responses": [
            {"question_id": "q", "media_url": "interviews/x/q/response.webm"}], **k}).inserted_id
    done = dict(status="Completed", evaluation_status="completed")
    expired, recent = add(created_at=old, completed_at=old, **done), add(created_at=old, completed_at=new, **done)
    left, busy = add(created_at=old, status="In Progress"), add(created_at=old, completed_at=old, status="Completed", evaluation_status="processing")
    kept = lambda i: interviews_collection.find_one({"_id": i})["responses"][0]["media_url"] is not None

    class OnlyThisTest:  # the test database may hold recordings of other tests
        update_one = interviews_collection.update_one

        def find(self, query):
            return interviews_collection.find({"$and": [query, {"role": "acc-test"}]})
    media_retention.interviews_collection = OnlyThisTest()
    try:
        os.environ["MEDIA_RETENTION_DAYS"] = "7"  # as on the live server
        media_retention.purge_expired_recordings()
    finally:
        media_retention.interviews_collection = interviews_collection
        del os.environ["MEDIA_RETENTION_DAYS"]
    expect(not kept(expired) and interviews_collection.find_one({"_id": expired})["score"] == 70, "Recordings older than 7 days go, scores stay")
    expect(not kept(left), "Recordings of an abandoned interview go too")
    expect(kept(recent) and kept(busy), "Newer recordings, and ones being scored, stay")


def mail_encryption():
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "localhost")])
    now = datetime.utcnow()
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key()).serial_number(1)
            .not_valid_before(now - timedelta(days=1)).not_valid_after(now + timedelta(days=1))
            .add_extension(x509.SubjectAlternativeName([x509.DNSName("localhost")]), False)
            .add_extension(x509.BasicConstraints(True, None), True).sign(key, hashes.SHA256()))
    with tempfile.TemporaryDirectory() as folder:
        cert_file, key_file = os.path.join(folder, "c.pem"), os.path.join(folder, "k.pem")
        open(cert_file, "wb").write(cert.public_bytes(serialization.Encoding.PEM))
        open(key_file, "wb").write(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
        server_tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        server_tls.load_cert_chain(cert_file, key_file)
        heard = []

        def serve(listener):
            conn, _ = listener.accept()
            try:
                conn.sendall(b"220 fake\r\n")
                while True:
                    line = conn.recv(4096)
                    if not line:
                        return
                    heard.append(line)
                    if line.upper().startswith(b"EHLO"):
                        conn.sendall(b"250-fake\r\n250-STARTTLS\r\n250 AUTH PLAIN LOGIN\r\n")
                    elif line.upper().startswith(b"STARTTLS"):
                        conn.sendall(b"220 go\r\n")
                        conn = server_tls.wrap_socket(conn, server_side=True)
                    else:
                        conn.sendall(b"535 no\r\n")
            except OSError:
                pass
            finally:
                conn.close()

        def attempt():
            heard.clear()
            listener = socket.create_server(("127.0.0.1", 0))
            listener.settimeout(10)
            thread = threading.Thread(target=serve, args=(listener,), daemon=True)
            thread.start()
            settings = {"TESTING": "", "SMTP_SERVER": "localhost", "SMTP_PORT": str(listener.getsockname()[1]),
                        "SMTP_EMAIL": "me@example.com", "SMTP_PASSWORD": "not-a-real-password"}
            before = {k: os.environ.get(k) for k in settings}
            os.environ.update(settings)
            try:
                mail.send_email("you@example.com", "s", "b")
            except HTTPException:
                pass
            finally:
                for k, v in before.items():
                    os.environ.pop(k) if v is None else os.environ.__setitem__(k, v)
                thread.join(10)
                listener.close()
            return any(b"AUTH" in line.upper()[:5] for line in heard), any(b"STARTTLS" in line.upper() for line in heard)

        asked, reached = attempt()
        expect(reached and not asked, "The mail password is never sent to a server with an untrusted certificate")
        real = ssl.create_default_context
        mail.ssl.create_default_context = lambda: real(cafile=cert_file)
        try:
            expect(attempt()[0], "With a trusted certificate the mail login goes ahead")
        finally:
            mail.ssl.create_default_context = real


def clean_up():
    base.clean_up()
    interviews_collection.delete_many({"role": "acc-test"})
    admin_logs_collection.delete_many({"admin_email": {"$regex": f"{stamp}@example"}})
    admin_logs_collection.delete_many({"action": {"$in": ["LOGIN_FAILED", "CANDIDATE_LOCKED"]}, "admin_email": {"$in": ["Unknown email", "System"]}})
    unknown_logins_collection.delete_many({})


if __name__ == "__main__":
    try:
        for part in (sign_up, sessions, login_lock, account_hints, token_kinds, logs, passwords, admin_codes, production_settings, error_texts, retention, mail_encryption):
            if sys.argv[1:] and part.__name__ not in sys.argv[1:]:
                continue
            print(f"\n--- {part.__name__} ---")
            part()
        print("\nAll account security tests passed.")
    finally:
        clean_up()
