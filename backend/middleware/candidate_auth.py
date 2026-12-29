from fastapi import HTTPException, status, Depends
from fastapi.security import OAuth2PasswordBearer
from utils.auth import CANDIDATE, token_is_outdated, verify_token

oauth2_scheme_candidate = OAuth2PasswordBearer(tokenUrl="/candidate/login")


def verify_candidate(token: str = Depends(oauth2_scheme_candidate)):
    """
    Dependency to verify that the request is authorized as a candidate
    (role == "user"), mirroring middleware/admin_auth.py's verify_admin
    exactly except for the required role. Each role's tokens have their own
    signing key and audience, and the role is checked as well, so neither
    role can authenticate through the other's routes.
    """
    credentials_exception = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Could not validate credentials",
        headers={"WWW-Authenticate": "Bearer"},
    )

    if not token:
        raise credentials_exception

    payload = verify_token(token, CANDIDATE)

    if payload.get("role") != "user":
        raise credentials_exception

    # A deleted or suspended account loses access immediately, even with a
    # token that has not expired yet.
    from bson import ObjectId
    from database import users_collection
    user_id = payload.get("user_id")
    if user_id and ObjectId.is_valid(user_id):
        user = users_collection.find_one({"_id": ObjectId(user_id)}, {"status": 1, "password_changed_at": 1})
        if user is None or token_is_outdated(payload, user):
            raise credentials_exception
        if user.get("status") == "suspended":
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="This account has been suspended. Please contact support.")

    return payload
