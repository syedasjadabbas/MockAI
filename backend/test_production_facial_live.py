"""
End-to-end check of the face analysis: sign up, start an interview, upload a real
video answer, wait for the results and check what the face analysis found.

How to run (from the backend folder):
    python test_production_facial_live.py           private copy on this computer, test database
    python test_production_facial_live.py --live    the real site; you type the e-mailed codes
"""
import time

import requests

import live_site
from live_site import API, BACKEND_DIR

SAMPLE_WEBM = BACKEND_DIR / "media/interviews/6a96c6df4fe22d4bad7fc5a7/6a884ae95deeec968f07461a/response.webm"


def run_live_production_check():
    print("=" * 80)
    print("END-TO-END FACE ANALYSIS CHECK")
    print(f"Target: {API}")
    print("=" * 80)

    # 1. Health check
    print("\n[Step 1] Checking health...")
    resp = requests.get(f"{API}/health", timeout=15)
    assert resp.status_code == 200, f"Health check failed: {resp.text}"
    print(f"  PASS: Backend answers (HTTP 200: {resp.json()})")

    # 2-4. Sign up, confirm the e-mailed code and log in
    print("\n[Step 2-4] Signing up a test candidate...")
    headers, _ = live_site.sign_up("Live Vision Test Candidate", "face")
    print("  PASS: Signed up, code confirmed, logged in.")

    # 5. Get categories and select one
    print("\n[Step 5] Fetching interview categories...")
    cat_res = requests.get(f"{API}/candidate/categories", headers=headers, timeout=15)
    assert cat_res.status_code == 200 and len(cat_res.json()) > 0, "No categories returned"
    category = cat_res.json()[0]
    cat_id = category.get("id") or str(category.get("_id"))
    role_name = category.get("name")
    print(f"  PASS: Category selected: '{role_name}' ({cat_id})")

    # 6. Start an interview
    print("\n[Step 6] Starting a new interview session...")
    start_res = requests.post(f"{API}/candidate/interviews", json={
        "category_id": cat_id,
        "role": role_name,
        "type": "standard",
    }, headers=headers, timeout=15)
    assert start_res.status_code == 201, f"Failed to create interview: {start_res.text}"
    interview = start_res.json()
    interview_id = interview["id"]
    questions = interview["questions"]
    print(f"  PASS: Interview started: {interview_id} with {len(questions)} questions.")
    # NFR 10: recordings are only accepted after consent is stored
    requests.post(f"{API}/candidate/interviews/{interview_id}/consent",
                  json={"microphone": True, "camera": True}, headers=headers, timeout=15)

    # 7. Upload real WebM video for Question 1
    q1 = questions[0]
    q1_id = q1["question_id"]
    print(f"\n[Step 7] Uploading real WebM video to Question 1 ({q1_id})...")
    assert SAMPLE_WEBM.is_file(), f"Sample WebM file not found: {SAMPLE_WEBM}"

    with open(SAMPLE_WEBM, "rb") as f:
        files = {"file": ("response.webm", f, "video/webm")}
        data = {"duration_seconds": 15.0}
        upload_res = requests.post(
            f"{API}/candidate/interviews/{interview_id}/responses/{q1_id}/media",
            headers=headers,
            files=files,
            data=data,
            timeout=45,
        )
    assert upload_res.status_code == 200, f"Failed to upload media: {upload_res.text}"
    print("  PASS: WebM response uploaded.")

    # 8. Complete the interview
    print("\n[Step 8] Completing the interview...")
    comp_res = requests.post(
        f"{API}/candidate/interviews/{interview_id}/complete",
        headers=headers,
        timeout=15,
    )
    assert comp_res.status_code == 200, f"Complete failed: {comp_res.text}"
    print("  PASS: Interview completed.")

    # 9. Trigger evaluation
    print("\n[Step 9] Triggering evaluation job...")
    eval_res = requests.post(
        f"{API}/candidate/interviews/{interview_id}/evaluation/start",
        headers=headers,
        timeout=15,
    )
    assert eval_res.status_code == 200, f"Trigger evaluation failed: {eval_res.text}"
    print("  PASS: Evaluation job triggered (status: processing).")

    # 10. Poll for completion
    print("\n[Step 10] Polling evaluation status...")
    max_wait_seconds = 180
    interval = 5
    elapsed = 0
    eval_payload = None

    while elapsed < max_wait_seconds:
        time.sleep(interval)
        elapsed += interval
        status_res = requests.get(
            f"{API}/candidate/interviews/{interview_id}/evaluation",
            headers=headers,
            timeout=15,
        )
        assert status_res.status_code == 200, f"Poll failed: {status_res.text}"
        data = status_res.json()
        current_status = data.get("evaluation_status")
        print(f"  [Wait {elapsed}s] Current status: {current_status}")

        if current_status == "completed":
            eval_payload = data.get("evaluation")
            break
        elif current_status == "failed":
            raise RuntimeError(f"Evaluation failed: {data.get('evaluation', {}).get('failed_reason')}")

    assert eval_payload is not None, f"Evaluation timed out after {max_wait_seconds}s"
    print("  PASS: Background worker finished evaluation successfully!")

    # 11. Inspect Live Production Facial Analysis Evidence
    print("\n[Step 11] CHECKING THE FACE ANALYSIS:")
    print("-" * 60)
    per_q = eval_payload.get("per_question", [])
    assert len(per_q) > 0, "No per_question evaluations found"
    q1_eval = per_q[0]

    facial_analysis = q1_eval.get("facial_analysis")
    print(f"Facial Analysis Object: {facial_analysis}")
    assert facial_analysis is not None, "facial_analysis is None!"
    assert facial_analysis.get("status") == "completed", f"Expected completed status, got: {facial_analysis.get('status')}"
    assert facial_analysis.get("face_detected") is True, f"Expected face_detected True, got: {facial_analysis.get('face_detected')}"
    assert facial_analysis.get("total_frames_sampled", 0) > 0, "No frames sampled!"
    assert facial_analysis.get("frames_with_face", 0) > 0, "No frames with face!"
    assert facial_analysis.get("dominant_expression") in ["Neutral", "Happiness", "Surprise", "Sadness", "Anger", "Disgust", "Fear", "Contempt"]
    print(f"  Dominant Expression: {facial_analysis.get('dominant_expression')}")
    print(f"  Face Presence Ratio: {facial_analysis.get('face_presence_ratio')}")
    print(f"  Behavioral Indicators: {facial_analysis.get('behavioral_indicators')}")

    multimodal = q1_eval.get("multimodal", {})
    modality_status = multimodal.get("modality_status", {})
    print(f"Multimodal Modality Status: {modality_status}")
    assert modality_status.get("vision") == "available", f"Vision is not available: {modality_status}"
    print(f"  Vision Modality Status: {modality_status.get('vision')}")
    print(f"  Vision Contribution: {multimodal.get('vision_contribution')}")

    conf_stress = q1_eval.get("confidence_and_stress", {})
    print(f"Confidence & Stress Modality Status: {conf_stress.get('modality_status')}")
    assert conf_stress.get("modality_status", {}).get("vision") == "available", "Vision not available in confidence/stress"
    assert conf_stress.get("facial_evidence") is not None, "Facial evidence missing in confidence/stress"
    print(f"  Facial Evidence in Confidence/Stress: {conf_stress.get('facial_evidence')}")

    facial_summary = eval_payload.get("facial_summary")
    print(f"Overall Facial Summary: {facial_summary}")
    assert facial_summary is not None and facial_summary.get("status") == "completed"

    print("\n" + "=" * 80)
    print("FACE ANALYSIS CHECK PASSED")
    print(f"Interview ID: {interview_id}")
    print("=" * 80)


if __name__ == "__main__":
    try:
        live_site.start()
        run_live_production_check()
    finally:
        live_site.finish()
