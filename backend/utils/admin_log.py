"""
The admin activity log (Logs page). Entries are deleted after a year, see
database.py. Never put passwords, codes or candidates' e-mails in here.
"""
from datetime import datetime, timedelta

from database import admin_logs_collection


def log_action(action: str, admin_email: str, target: str = "System", severity: str = "info") -> None:
    admin_logs_collection.insert_one({
        "action": action,
        "admin_email": admin_email,
        "target": target,
        "severity": severity,
        "created_at": datetime.utcnow(),
    })


def log_view(action: str, admin_email: str, target: str) -> None:
    """An admin opened personal data. Repeats within an hour count as one."""
    same = {"action": action, "admin_email": admin_email, "target": target,
            "created_at": {"$gt": datetime.utcnow() - timedelta(hours=1)}}
    if not admin_logs_collection.find_one(same, {"_id": 1}):
        log_action(action, admin_email, target)
