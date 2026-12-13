
import os
from datetime import datetime, timedelta, timezone
from uuid import UUID

import jwt
from jwt import InvalidTokenError


JWT_ALGORITHM = "HS256"
ACCESS_TOKEN_EXPIRE_MINUTES = 60


def _get_jwt_secret() -> str:
    secret = os.getenv("PAYLINK_JWT_SECRET")

    if not secret or len(secret) < 32:
        raise RuntimeError(
            "PAYLINK_JWT_SECRET must be configured "
            "with at least 32 characters."
        )

    return secret


def create_access_token(user_id: UUID) -> str:
    now = datetime.now(timezone.utc)

    payload = {
        "sub": str(user_id),
        "iat": now,
        "exp": now + timedelta(
            minutes=ACCESS_TOKEN_EXPIRE_MINUTES
        ),
    }

    return jwt.encode(
        payload,
        _get_jwt_secret(),
        algorithm=JWT_ALGORITHM,
    )


def decode_access_token(token: str) -> UUID:
    try:
        payload = jwt.decode(
            token,
            _get_jwt_secret(),
            algorithms=[JWT_ALGORITHM],
            options={"require": ["sub", "iat", "exp"]},
        )

        subject = payload.get("sub")

        if not isinstance(subject, str):
            raise InvalidTokenError("Invalid token subject.")

        return UUID(subject)

    except (InvalidTokenError, ValueError) as exc:
        raise InvalidTokenError("Invalid or expired access token.") from exc
