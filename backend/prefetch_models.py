"""
Downloads and loads every model of the "report" AI profile. Used while building
Dockerfile.aws; exits with an error if any model is missing or a lighter
fallback was used.

    python prefetch_models.py
"""
import os
import sys

os.environ["AI_PROFILE"] = "report"


def main() -> int:
    from services.ai_profile import REPORT_GRAMMAR_MODEL, sentence_model_name

    failed = []

    def check(name, load):
        try:
            detail = load()
            print(f"OK      {name}: {detail}", flush=True)
        except Exception as e:
            failed.append(name)
            print(f"FAILED  {name}: {type(e).__name__}: {e}", flush=True)

    def sentence():
        from sentence_transformers import SentenceTransformer
        size = SentenceTransformer(sentence_model_name()).encode("test").shape[0]
        return f"{sentence_model_name()} ({size} dimensions)"

    def grammar():
        from transformers import AutoModelForSequenceClassification, AutoTokenizer
        AutoTokenizer.from_pretrained(REPORT_GRAMMAR_MODEL)
        AutoModelForSequenceClassification.from_pretrained(REPORT_GRAMMAR_MODEL)
        return REPORT_GRAMMAR_MODEL

    def expression():
        # DeepFace does not create its own weights folder on a fresh machine.
        home = os.getenv("DEEPFACE_HOME") or os.path.expanduser("~")
        os.makedirs(os.path.join(home, ".deepface", "weights"), exist_ok=True)
        from services.facial_analyzer import FacialAnalyzer
        analyzer = FacialAnalyzer()
        label = analyzer.pipeline_label
        if analyzer.ort_session is None or "deepface" not in label.lower():
            raise RuntimeError(f"incomplete pipeline: {label}")
        return label

    def movement():
        from services.face_movement import FaceMovementAnalyzer
        analyzer = FaceMovementAnalyzer()
        if not analyzer.available:
            raise RuntimeError(analyzer._error)
        return "MediaPipe Face Landmarker"

    check("Sentence model", sentence)
    check("Grammar model", grammar)
    check("Facial expression", expression)
    check("Face movement", movement)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
