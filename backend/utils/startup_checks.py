"""Settings that would make the live server unsafe stop it from starting."""
import os


def is_production() -> bool:
    return (os.getenv("ENVIRONMENT") or "").strip().lower() == "production"


def refuse_unsafe_production() -> None:
    if not is_production():
        return
    if (os.getenv("TESTING") or "").strip():
        raise RuntimeError("TESTING must not be set in production: it turns on test sign-ins and skips limits.")
    if len((os.getenv("SECRET_KEY") or "").strip()) < 32:
        raise RuntimeError("Set SECRET_KEY to a random value of at least 32 characters in production.")
