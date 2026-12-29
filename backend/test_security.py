"""
Security tests: each check repeats an attack that must fail.
Runs against the isolated test database only (see database.py IS_TEST_RUN).

Run with: ../.venv311/Scripts/python.exe test_security.py
"""
import os
import time

os.environ["TESTING"] = "1"

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta

from bson import ObjectId
from fastapi.testclient import TestClient

import routes.admin as admin_routes
import routes.candidate as candidate_routes
from database import (IS_TEST_RUN, admins_collection, categories_collection, interviews_collection,
                      otps_collection, users_collection)
from main import app
from utils import rate_limit
from utils.auth import create_access_token, hash_password

assert IS_TEST_RUN
client = TestClient(app)
stamp = int(time.time())
sent = []


def _capture(to_email, subject, html_content, **_):
    sent.append((to_email, html_content))
    return True


admin_routes.send_email = _capture
candidate_routes.send_email = _capture


def expect(condition, message):
    if not condition:
        raise AssertionError(message)
    print(f"[PASS] {message}")


def bearer(user_id, role):
    return {"Authorization": f"Bearer {create_access_token({'user_id': str(user_id), 'role': role})}"}


def make(collection, role, name):
    email = f"{name}.{stamp}@example.com"
    _id = collection.insert_one({"name": name, "email": email, "password": hash_password("Original-Pass-1"),
                                 "role": role, "created_at": datetime.utcnow()}).inserted_id
    return _id, email


def run():
    admin_id, admin_email = make(admins_collection, "admin", "sec-admin")
    user_id, user_email = make(users_collection, "user", "sec-user")
    other_id, _ = make(users_collection, "user", "sec-other")
    admin, user = bearer(admin_id, "admin"), bearer(user_id, "user")

    # --- admin password reset by a stranger ---
    r = client.post("/admin/forgot-password", json={"email": admin_email.upper()})
    unknown = client.post("/admin/forgot-password", json={"email": f"nobody.{stamp}@example.com"})
    expect(r.status_code == unknown.status_code == 200 and r.json() == unknown.json(),
           "Admin reset gives the same reply for known and unknown emails")
    expect(client.post("/admin/login", json={"email": admin_email, "password": "Original-Pass-1"}).status_code == 200,
           "A stranger's reset request does not lock the admin out")
    before = len(sent)
    client.post("/admin/forgot-password", json={"email": "admin@mockai.com"})
    expect(len(sent) == before, "No reset email goes to the mockai.com domain, which is not ours")
    temp = sent[-1][1].split("letter-spacing: 2px;\">")[1].split("<")[0].strip()
    expect(client.post("/admin/login", json={"email": admin_email, "password": temp}).status_code == 200,
           "The emailed temporary password works")
    expect(client.post("/admin/login", json={"email": admin_email, "password": "Original-Pass-1"}).status_code == 401,
           "After it is used, the old password stops working")

    # --- sessions end when the password changes ---
    time.sleep(1.1)
    old = bearer(admin_id, "admin")
    time.sleep(1.1)
    r = client.put("/admin/change-password", headers=old, json={"old_password": temp, "new_password": "Fresh-Pass-22"})
    expect(r.status_code == 200, "Admin can change the password")
    expect(client.get("/admin/me", headers=old).status_code == 401, "An older admin session stops working after the change")
    admin = {"Authorization": f"Bearer {r.json()['access_token']}"}
    expect(client.get("/admin/me", headers=admin).status_code == 200, "The admin who changed it stays signed in")
    r = client.put("/admin/change-password", headers=admin, json={"old_password": "Fresh-Pass-22", "new_password": "password123"})
    expect(r.status_code == 400, "A common password is refused")
    expect(client.get("/admin/me", headers=bearer(ObjectId(), "admin")).status_code == 401, "A deleted admin's token is refused")
    old_user = bearer(user_id, "user")
    time.sleep(1.1)
    client.put("/candidate/change-password", headers=old_user, json={"old_password": "Original-Pass-1", "new_password": "Fresh-Pass-33"})
    expect(client.get("/candidate/me", headers=old_user).status_code == 401, "An older candidate session stops working too")
    user = bearer(user_id, "user")

    # --- accounts created by an admin ---
    created = f"Sec.Created.{stamp}@Example.com"
    expect(client.post("/admin/users", headers=admin, json={"name": "New Person", "email": created}).status_code == 200, "Admin can add a candidate")
    expect(client.post("/candidate/login", json={"email": created, "password": "password123"}).status_code == 401,
           "A candidate added by an admin has no default password")

    # --- admin sign-up codes ---
    new_admin = f"sec-new-admin.{stamp}@example.com"
    client.post("/admin/create/send-otp", headers=admin, json={"name": "<b>x</b>", "email": new_admin})
    record = otps_collection.find_one({"email": new_admin})
    expect("otp" not in record and record["expires_at"] < datetime.utcnow() + timedelta(minutes=11), "Admin codes are stored hashed and expire")
    expect("<b>x</b>" not in sent[-1][1], "Names are escaped in the admin email")
    otps_collection.update_one({"_id": record["_id"]}, {"$set": {"expires_at": datetime.utcnow() - timedelta(minutes=1)}})
    code = sent[-1][1].split("letter-spacing: 4px;\">")[1].split("<")[0].strip()
    r = client.post("/admin/create", headers=admin, json={"name": "x", "email": new_admin, "password": "Fresh-Pass-44", "otp": code})
    expect(r.status_code == 400, "An expired admin code is refused")

    # --- profile picture ---
    page = b"<html><script>alert(1)</script></html>"
    r = client.post("/admin/profile-picture", headers=admin, files={"file": ("x.html", page, "image/png")})
    expect(r.status_code == 400, "A web page disguised as a picture is refused")
    png = b"\x89PNG\r\n\x1a\n" + b"0" * 64
    r = client.post("/admin/profile-picture", headers=admin, files={"file": ("x.html", png, "image/png")})
    expect(r.status_code == 200 and r.json()["url"].endswith(".png"), "The stored file type never comes from the file name")
    os.remove(r.json()["url"].lstrip("/"))

    # --- sign-up email ---
    reg = {"name": "<a/href=//evil.example>Click</a>", "email": f"sec-reg.{stamp}@example.com", "password": "Fresh-Pass-55", "confirm_password": "Fresh-Pass-55"}
    started = client.post("/candidate/register", json=reg)
    expect(started.status_code == 200, "Sign-up works")
    expect("<a/href" not in sent[-1][1], "A link typed as a name is not sent as a link")

    # --- guessing codes in parallel ---
    def guess(i):
        return client.post("/candidate/register/verify-otp", json={"email": reg["email"], "otp": f"{i:06d}", "signup_id": started.json()["signup_id"]}).json()["detail"]
    with ThreadPoolExecutor(16) as pool:
        replies = list(pool.map(guess, range(40)))
    expect(1 <= sum("Invalid verification" in d for d in replies) <= 5, "40 guesses at once still count as at most 5")

    # --- account discovery ---
    client.post("/candidate/forgot-password/send-otp", json={"email": user_email})
    again = client.post("/candidate/forgot-password/send-otp", json={"email": user_email})
    ghost = client.post("/candidate/forgot-password/send-otp", json={"email": f"ghost.{stamp}@example.com"})
    expect(again.status_code == ghost.status_code and again.json() == ghost.json(), "Repeated resets do not reveal that an account exists")
    def took(email):
        t = time.perf_counter()
        client.post("/candidate/login", json={"email": email, "password": "wrong-pass-1"})
        return time.perf_counter() - t
    known, missing = took(user_email), min(took(f"ghost{i}.{stamp}@example.com") for i in range(3))
    expect(missing > known * 0.4, f"Unknown emails take about as long as known ones ({missing:.2f}s / {known:.2f}s)")

    # --- recordings ---
    category = categories_collection.insert_one({"name": f"sec-{stamp}", "status": "archived"}).inserted_id
    question = str(ObjectId())
    def interview(owner):
        return str(interviews_collection.insert_one({
            "user_id": str(owner), "role": "x", "status": "In Progress", "category_id": str(category), "created_at": datetime.utcnow(),
            "questions": [{"question_id": question, "question_text": "q"}], "responses": [],
            "recording_consent": {"microphone": True, "camera": True}}).inserted_id)
    mine, theirs = interview(user_id), interview(other_id)
    playlist = b"#EXTM3U\n#EXTINF:1,\nhttp://169.254.169.254/latest/meta-data/\n"
    r = client.post(f"/candidate/interviews/{mine}/responses/{question}/media", headers=user, files={"file": ("a.webm", playlist, "video/webm")})
    expect(r.status_code == 400, "A playlist disguised as a recording is refused")
    for method, path in (("get", ""), ("post", "/complete"), ("delete", "/recordings"), ("get", "/evaluation"), ("get", "/survey")):
        code = getattr(client, method)(f"/candidate/interviews/{theirs}{path}", headers=user).status_code
        expect(code == 404, f"Another candidate's interview is hidden ({method.upper()} {path or '/'})")

    import io
    from PIL import Image
    bomb = io.BytesIO()
    Image.new("L", (12000, 12000)).save(bomb, "PNG")
    r = client.post(f"/candidate/interviews/{mine}/presence-check", headers=user, files={"frame": ("f.png", bomb.getvalue(), "image/png")})
    expect(len(bomb.getvalue()) < 300 * 1024 and r.status_code == 400, "A small image that unpacks to a huge one is refused")

    # --- roles, injection, request limits ---
    for path in ("/admin/users", "/admin/logs", "/admin/interviews", "/admin/all-admins", "/admin/mentors"):
        expect(client.get(path, headers=user).status_code == 401, f"A candidate cannot open {path}")
    expect(client.post("/candidate/login", json={"email": {"$ne": None}, "password": {"$ne": None}}).status_code == 422, "Database operators in the login form are refused")
    expect(client.get("/admin/questions", headers=admin, params={"search": "(((("}).status_code == 200, "Search text is not run as a pattern")
    os.environ["RATE_LIMIT_IN_TESTS"] = "1"
    rate_limit._hits.clear()
    codes = [client.post("/admin/forgot-password", json={"email": "a@b.co"}).status_code for _ in range(6)]
    expect(codes[-1] == 429 and codes[0] == 200, "Password reset requests are limited")
    rate_limit._hits.clear()
    codes = [client.post("/candidate/login", json={"email": "a@b.co", "password": "x"}).status_code for _ in range(11)]
    expect(codes[-1] == 429, "Login attempts are limited")
    print("\nAll security tests passed.")


def clean_up():
    mail = {"email": {"$regex": f"{stamp}@example"}}
    for c in (admins_collection, users_collection, otps_collection):
        c.delete_many(mail)
    interviews_collection.delete_many({"role": "x", "status": "In Progress", "questions.question_text": "q"})
    categories_collection.delete_many({"name": f"sec-{stamp}"})


if __name__ == "__main__":
    try:
        run()
    finally:
        clean_up()
