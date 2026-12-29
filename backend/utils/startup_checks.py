"""Settings that would make the live server unsafe stop it from starting."""
import logging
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
    keys = [(os.getenv(name) or "").strip() for name in ("SECRET_KEY", "MEDIA_ENCRYPTION_KEY", "INTERNAL_SERVICE_KEY")]
    if not all(keys) or len(set(keys)) != len(keys):
        raise RuntimeError("SECRET_KEY, MEDIA_ENCRYPTION_KEY and INTERNAL_SERVICE_KEY must all be set and all differ.")


def hide_query_strings() -> None:
    """Search words and e-mails in web addresses stay out of the request log."""
    def _clean(record: logging.LogRecord) -> bool:
        if isinstance(record.args, tuple) and len(record.args) == 5:
            client, method, path, version, code = record.args
            record.args = (client, method, str(path).split("?", 1)[0], version, code)
        return True
    logging.getLogger("uvicorn.access").addFilter(_clean)
