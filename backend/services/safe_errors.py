"""
Error text that candidates and admins may see.

The real error (paths, host names, provider replies) goes to the server log
only. Anything else found in a stored evaluation is replaced on the way out.
"""
SCORING_FAILED = "This interview could not be scored. Please try again."
ANSWER_FAILED = "The recording for this answer could not be read."
NOT_FINISHED = "Evaluation did not finish. Please contact support."
_SAFE = {SCORING_FAILED, ANSWER_FAILED, NOT_FINISHED}


def without_raw_errors(value, _top=True):
    """A copy of a stored evaluation with every raw error text replaced."""
    if isinstance(value, list):
        return [without_raw_errors(v, False) for v in value]
    if not isinstance(value, dict):
        return value
    clean = {}
    for key, item in value.items():
        raw = key in ("error", "failed_reason") or (key == "reason" and value.get("status") == "failed")
        if raw and item and item not in _SAFE:
            clean[key] = SCORING_FAILED if _top else ANSWER_FAILED
        else:
            clean[key] = without_raw_errors(item, False)
    return clean


def clean_stored_errors() -> int:
    """Removes raw error texts saved by earlier versions."""
    from database import interviews_collection
    cleaned = 0
    for doc in interviews_collection.find({"evaluation": {"$type": "object"}}, {"evaluation": 1}):
        clean = without_raw_errors(doc["evaluation"])
        if clean != doc["evaluation"]:
            interviews_collection.update_one(
                {"_id": doc["_id"], "evaluation": doc["evaluation"]}, {"$set": {"evaluation": clean}})
            cleaned += 1
    return cleaned
