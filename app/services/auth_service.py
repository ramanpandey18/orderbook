import hashlib
import logging
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from functools import lru_cache

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError
from sqlalchemy import select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import settings
from app.domain.models import Market, RefreshToken, User, UserAccount
from app.domain.schemas import EMAIL_PATTERN

logger = logging.getLogger(__name__)

_hasher = PasswordHasher(
    time_cost=3,
    memory_cost=65536,
    parallelism=2,
    hash_len=32,
    salt_len=16,
)


class AuthError(Exception):
    def __init__(self, message: str, status_code: int = 401):
        self.message = message
        self.status_code = status_code
        super().__init__(message)


def normalize_email(email: str) -> str:
    return email.strip().lower()


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def verify_password(password: str, password_hash: str | None) -> bool:
    if not password_hash:
        return False
    try:
        return bool(_hasher.verify(password_hash, password))
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


@lru_cache(maxsize=1)
def _dummy_password_hash() -> str:
    return hash_password("not-a-real-password")


def _now() -> datetime:
    return datetime.now(UTC)


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _encode(claims: dict) -> str:
    return jwt.encode(
        claims,
        settings.jwt_secret,
        algorithm=settings.jwt_algorithm,
    )


def decode_token(token: str, expected_type: str) -> dict:
    try:
        payload = jwt.decode(
            token,
            settings.jwt_secret,
            algorithms=[settings.jwt_algorithm],
            audience=settings.jwt_audience,
            issuer=settings.jwt_issuer,
            options={"require": ["exp", "iat", "sub", "jti", "type"]},
        )
    except jwt.InvalidTokenError as exc:
        raise AuthError("Invalid or expired token") from exc
    if payload.get("type") != expected_type:
        raise AuthError("Invalid token type")
    return payload


def _build_tokens(
    user: User, family_id: str, now: datetime
) -> tuple[str, str, str, datetime]:
    access_jti = str(uuid.uuid4())
    refresh_jti = str(uuid.uuid4())
    access_exp = now + timedelta(minutes=settings.access_token_minutes)
    refresh_exp = now + timedelta(days=settings.refresh_token_days)

    common = {
        "sub": str(user.id),
        "iss": settings.jwt_issuer,
        "aud": settings.jwt_audience,
        "iat": int(now.timestamp()),
        "token_version": user.token_version,
        "role": user.role,
    }
    access = _encode(
        {
            **common,
            "type": "access",
            "jti": access_jti,
            "exp": int(access_exp.timestamp()),
        }
    )
    refresh = _encode(
        {
            **common,
            "type": "refresh",
            "jti": refresh_jti,
            "fam": family_id,
            "exp": int(refresh_exp.timestamp()),
        }
    )
    return access, refresh, refresh_jti, refresh_exp


def _token_response(access: str, refresh: str) -> dict:
    return {
        "access_token": access,
        "refresh_token": refresh,
        "token_type": "bearer",
        "expires_in": settings.access_token_minutes * 60,
    }


def issue_tokens(db: Session, user: User) -> dict:
    now = _now()
    family_id = str(uuid.uuid4())
    access, refresh, refresh_jti, refresh_exp = _build_tokens(user, family_id, now)
    db.add(
        RefreshToken(
            user_id=user.id,
            jti=refresh_jti,
            family_id=family_id,
            token_hash=_token_hash(refresh),
            expires_at=refresh_exp,
        )
    )
    db.commit()
    logger.info("tokens_issued", extra={"user_id": user.id})
    return _token_response(access, refresh)


def rotate_refresh_token(db: Session, token: str) -> dict:
    payload = decode_token(token, "refresh")
    row = db.scalar(
        select(RefreshToken)
        .where(RefreshToken.jti == payload["jti"])
        .with_for_update()
    )
    if row is None or row.token_hash != _token_hash(token):
        logger.warning("refresh_token_invalid", extra={"jti": payload.get("jti")})
        raise AuthError("Invalid refresh token")

    if row.revoked_at is not None:
        _revoke_family(db, row.family_id)
        db.commit()
        logger.error(
            "refresh_token_reuse_detected",
            extra={"user_id": row.user_id, "family_id": row.family_id},
        )
        raise AuthError("Refresh token reuse detected")

    now = _now()
    if row.expires_at <= now:
        raise AuthError("Refresh token expired")

    user = db.get(User, row.user_id)
    if (
        user is None
        or not user.is_active
        or user.token_version != payload.get("token_version")
    ):
        raise AuthError("Invalid refresh token")

    access, refresh, refresh_jti, refresh_exp = _build_tokens(
        user, row.family_id, now
    )
    row.revoked_at = now
    row.replaced_by_jti = refresh_jti
    db.add(
        RefreshToken(
            user_id=user.id,
            jti=refresh_jti,
            family_id=row.family_id,
            token_hash=_token_hash(refresh),
            expires_at=refresh_exp,
        )
    )
    db.commit()
    logger.info(
        "refresh_token_rotated",
        extra={"user_id": user.id, "family_id": row.family_id},
    )
    return _token_response(access, refresh)


def _revoke_family(db: Session, family_id: str) -> None:
    db.execute(
        update(RefreshToken)
        .where(
            RefreshToken.family_id == family_id,
            RefreshToken.revoked_at.is_(None),
        )
        .values(revoked_at=_now())
    )
    logger.debug("refresh_token_family_revoked", extra={"family_id": family_id})


def revoke_refresh_token(db: Session, user_id: int, token: str) -> None:
    payload = decode_token(token, "refresh")
    row = db.scalar(
        select(RefreshToken)
        .where(RefreshToken.jti == payload["jti"])
        .with_for_update()
    )
    if (
        row is None
        or row.user_id != user_id
        or row.token_hash != _token_hash(token)
    ):
        logger.warning("logout_token_invalid", extra={"user_id": user_id})
        raise AuthError("Invalid refresh token")
    _revoke_family(db, row.family_id)
    db.commit()
    logger.info("logout_token_revoked", extra={"user_id": user_id})


def logout_all(db: Session, user: User) -> None:
    user.token_version += 1
    db.execute(
        update(RefreshToken)
        .where(
            RefreshToken.user_id == user.id,
            RefreshToken.revoked_at.is_(None),
        )
        .values(revoked_at=_now())
    )
    db.commit()
    logger.info("logout_all_users", extra={"user_id": user.id})


def register_user(db: Session, name: str, email: str, password: str) -> User:
    email = normalize_email(email)
    if not EMAIL_PATTERN.match(email):
        logger.warning("registration_invalid_email")
        raise AuthError("Invalid email address", 422)
    if db.scalar(select(User.id).where(User.email == email)) is not None:
        logger.warning("registration_duplicate_email")
        raise AuthError("Email already registered", 409)

    user = User(
        name=name.strip(),
        email=email,
        password_hash=hash_password(password),
        is_active=True,
        role="USER",
        token_version=1,
    )
    db.add(user)
    try:
        db.flush()
    except IntegrityError as exc:
        db.rollback()
        raise AuthError("Email already registered", 409) from exc

    assets: set[str] = set()
    for market in db.scalars(select(Market).where(Market.active.is_(True))):
        assets.add(market.base_asset)
        assets.add(market.quote_asset)
    db.add_all(
        [
            UserAccount(
                user_id=user.id,
                asset=asset,
                balance=Decimal(0),
                locked=Decimal(0),
            )
            for asset in sorted(assets)
        ]
    )
    db.commit()
    db.refresh(user)
    logger.info("user_created", extra={"user_id": user.id, "email": user.email})
    return user


def authenticate_user(db: Session, email: str, password: str) -> User | None:
    user = db.scalar(select(User).where(User.email == normalize_email(email)))
    if user is None or not user.password_hash:
        verify_password(password, _dummy_password_hash())
        logger.debug("authenticate_user_unknown_email")
        return None
    if not verify_password(password, user.password_hash):
        logger.debug("authenticate_user_bad_password", extra={"user_id": user.id})
        return None
    if not user.is_active:
        logger.warning("authenticate_user_inactive", extra={"user_id": user.id})
        return None
    return user


def sync_user_id_sequence(db: Session) -> None:
    """Advance the users id sequence past explicitly seeded ids."""
    db.execute(
        text(
            "SELECT setval("
            "pg_get_serial_sequence('users', 'id'), "
            "COALESCE((SELECT MAX(id) FROM users), 1), "
            "(SELECT COUNT(*) > 0 FROM users)"
            ")"
        )
    )
    db.commit()
