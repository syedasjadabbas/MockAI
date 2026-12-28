"""
Tests for scoring an answer against the main points of the model answer.

    TESTING=1 MONGO_TARGET=local python test_answer_points.py
"""
from datetime import datetime

from bson import ObjectId
from fastapi.testclient import TestClient

from database import IS_TEST_RUN, interviews_collection, users_collection
from main import app
from services.asr_google import _best_alternative
from services.insights_service import _main_points
from services.nlp_analyzer import _split_points, _tidy_concepts, analyze_transcript
from utils.auth import create_access_token

assert IS_TEST_RUN, "Run with TESTING=1"
passed = 0


def expect(condition, label):
    global passed
    assert condition, f"[FAIL] {label}"
    passed += 1
    print(f"[PASS] {label}")


QUESTION = "What is a neural network, in simple terms?"
MODEL = ("A neural network is a model inspired by the brain, made of layers of connected neurons: an input layer, hidden "
         "layers and an output layer. Each connection has a weight. During training the weights are adjusted so the "
         "network's outputs get closer to the correct answers.")
TAGS = ["Neural Network", "Layers", "Weights"]


def score(answer):
    return analyze_transcript(QUESTION, MODEL, TAGS, "Easy", answer)


def test_scoring():
    print("\n--- Own words, wrong answers and echoes ---")
    own_words = score("it is a computer model loosely based on how the brain works there are many small units joined in "
                      "layers and each link has a number for how important it is while it practices it changes those "
                      "numbers until its guesses are close to the right answer")
    wrong = score("a neural network is the cable and router setup that connects computers in an office so they can share files")
    echo = score("a neural network in simple terms is a neural network")
    expect(own_words["content_score"] >= 60, f"A correct answer in other words scores well ({own_words['content_score']})")
    expect(wrong["content_score"] < 45, f"A wrong answer using the question's words scores low ({wrong['content_score']})")
    expect(echo["content_score"] < 20, f"Repeating the question earns almost nothing ({echo['content_score']})")
    expect(len(own_words["key_points"]) == 3, "Every main point of the model answer is listed")
    expect(any(p["status"] == "covered" for p in own_words["key_points"]), "Covered points are marked")
    expect(all(p["status"] == "missing" for p in echo["key_points"]), "An echo gets no point marked as covered")
    expect(score("")["content_score"] == 0.0, "No answer scores zero")
    expect(score("it learns from examples")["content_score"] <= 50, "A few words cannot get a high score")


def test_helpers():
    print("\n--- Points, concepts and speech recognition ---")
    expect(_split_points("First point is here now. Short. Second point is here too.") ==
           ["First point is here now. Short.", "Second point is here too."], "Very short sentences join the point before")
    shown = _tidy_concepts(["layer", "layers", "neural", "neural network", "weight", "weights"], TAGS, 8)
    expect(sorted(shown) == ["layers", "neural network", "weights"], "Near repeats are shown once")
    guesses = {"alternative": [{"transcript": "if the date is wrong"}, {"transcript": "if the data is wrong"}]}
    expect(_best_alternative(guesses, "Why is data cleaning important?") == "if the data is wrong", "The guess with the question's words is used")
    expect(_best_alternative(guesses, "What is a contract?") == "if the date is wrong", "Otherwise Google's first guess is kept")
    expect(_best_alternative([], "Anything?") == "", "Silence gives an empty transcript")
    expect(_main_points([{"text_analysis": {"status": "completed"}}]) == [], "Older results without points still work")


def test_points_hidden_until_finished():
    print("\n--- The model answer stays hidden during the interview ---")
    iid, user_oid = ObjectId(), ObjectId()
    uid = str(user_oid)
    secret = "SECRET POINT"
    users_collection.insert_one({"_id": user_oid, "name": "Point Test", "email": f"points.{uid}@example.com", "role": "user",
                                 "email_verified": True, "created_at": datetime.utcnow()})
    interviews_collection.insert_one({
        "_id": iid, "user_id": uid, "status": "In Progress", "evaluation_status": "pending_evaluation",
        "created_at": datetime.utcnow(), "questions": [], "responses": [], "evaluation": None,
        "answer_analysis": {"q1": {"result": {"text_analysis": {"key_points": [{"text": secret, "status": "missing"}]}}}}})
    try:
        client = TestClient(app)
        headers = {"Authorization": f"Bearer {create_access_token({'user_id': uid, 'role': 'user'})}"}
        for path in (f"/candidate/interviews/{iid}", f"/candidate/interviews/{iid}/evaluation", "/candidate/interviews"):
            r = client.get(path, headers=headers)
            shown = path.replace(str(iid), "<id>")
            expect(r.status_code == 200, f"{shown} replies ({r.status_code})")
            expect(secret not in r.text, f"{shown} does not contain the point")
    finally:
        interviews_collection.delete_one({"_id": iid})
        users_collection.delete_one({"_id": user_oid})


if __name__ == "__main__":
    test_scoring()
    test_helpers()
    test_points_hidden_until_finished()
    print(f"\nALL {passed} ANSWER POINT TESTS PASSED")
