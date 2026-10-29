import logging
from collections.abc import Generator

from fastapi import Depends, Header, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session

from app.core.config import settings
from app.db.session import SessionLocal
from app.domain.models import User
from app.services import auth_service
from app.services.rate_limit import RateLimitExceeded, enforce

logger = logging.getLogger(__name__)


def get_db() -> Generator[Session, None, None]:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


bearer_scheme = HTTPBearer(auto_error=False)


def _unauthorized(message: str = "Not authenticated") -> HTTPException:
    return HTTPException(
        401,
        message,
        headers={"WWW-Authenticate": "Bearer"},
    )


def get_current_user_model(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    x_user_id: str | None = Header(default=None, alias="X-User-ID"),
    db: Session = Depends(get_db),
) -> User:
    if credentials is not None:
        try:
            payload = auth_service.decode_token(credentials.credentials, "access")
            user_id = int(payload["sub"])
        except (auth_service.AuthError, KeyError, TypeError, ValueError) as exc:
            message = getattr(exc, "message", "Invalid or expired token")
            logger.warning("access_token_invalid", extra={"detail": message})
            raise _unauthorized(message) from exc

        user = db.get(User, user_id)
        if (
            user is None
            or not user.is_active
            or user.token_version != payload.get("token_version")
        ):
            logger.warning("access_token_rejected", extra={"user_id": user_id})
            raise _unauthorized("Invalid or expired token")
        request.state.user_id = user.id
        logger.debug("request_authenticated", extra={"user_id": user.id})
        return user

    if request.headers.get("authorization") is not None:
        raise _unauthorized()

    if settings.allow_demo_identity and x_user_id is not None:
        try:
            user_id = int(x_user_id)
        except ValueError as exc:
            raise _unauthorized("X-User-ID must be an integer") from exc
        if user_id <= 0:
            raise _unauthorized("X-User-ID must be a positive integer")
        user = db.get(User, user_id)
        if user is None or not user.is_active:
            raise _unauthorized("Unknown or inactive user")
        request.state.user_id = user.id
        logger.debug(
            "request_authenticated_demo", extra={"user_id": user.id}
        )
        return user

    raise _unauthorized()


def current_user(user: User = Depends(get_current_user_model)) -> int:
    return user.id


def _enforce_or_429(key: str, rate: float, burst: int, cost: int = 1) -> None:
    try:
        enforce(key, rate, burst, cost)
    except RateLimitExceeded as exc:
        logger.warning(
            "rate_limit_exceeded",
            extra={"key": key, "retry_after": exc.decision.retry_after},
        )
        raise HTTPException(
            429,
            "Rate limit exceeded",
            headers=exc.decision.headers(),
        ) from exc


def user_rate_limit(scope: str, rate: float, burst: int, cost: int = 1):
    def dependency(user_id: int = Depends(current_user)) -> None:
        _enforce_or_429(f"{scope}:user:{user_id}", rate, burst, cost)

    return dependency


def ip_rate_limit(scope: str, rate: float, burst: int, cost: int = 1):
    def dependency(request: Request) -> None:
        client = request.client.host if request.client else "unknown"
        _enforce_or_429(f"{scope}:ip:{client}", rate, burst, cost)

    return dependency


def enforce_auth_rate_limit(request: Request, email: str | None = None) -> None:
    client = request.client.host if request.client else "unknown"
    rate = settings.auth_rate_per_minute / 60.0
    _enforce_or_429(f"auth:ip:{client}", rate, settings.auth_rate_burst)
    if email is not None:
        _enforce_or_429(
            f"auth:email:{email.strip().lower()}", rate, settings.auth_rate_burst
        )
