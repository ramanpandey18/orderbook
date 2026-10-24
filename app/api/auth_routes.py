from fastapi import APIRouter, Depends, HTTPException, Request, Response
from sqlalchemy.orm import Session

from app.api.deps import (
    enforce_auth_rate_limit,
    get_current_user_model,
    get_db,
)
from app.core import metrics
from app.domain.models import User
from app.domain.schemas import (
    RefreshRequest,
    RegisterRequest,
    TokenRequest,
    TokenResponse,
    UserResponse,
)
from app.services import auth_service

router = APIRouter(prefix="/auth", tags=["auth"])


def _handle_auth_error(fn):
    try:
        return fn()
    except auth_service.AuthError as exc:
        headers = {"WWW-Authenticate": "Bearer"} if exc.status_code == 401 else None
        raise HTTPException(exc.status_code, exc.message, headers=headers) from exc


@router.post("/register", response_model=UserResponse, status_code=201)
def register(
    body: RegisterRequest,
    request: Request,
    db: Session = Depends(get_db),
):
    enforce_auth_rate_limit(request, body.email)
    try:
        user = _handle_auth_error(
            lambda: auth_service.register_user(
                db, body.name, body.email, body.password
            )
        )
    except HTTPException:
        metrics.AUTH_ATTEMPTS.labels(action="register", result="failure").inc()
        raise
    metrics.AUTH_ATTEMPTS.labels(action="register", result="success").inc()
    return user


@router.post("/token", response_model=TokenResponse)
def login(
    body: TokenRequest,
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
):
    enforce_auth_rate_limit(request, body.email)
    user = auth_service.authenticate_user(db, body.email, body.password)
    if user is None:
        metrics.AUTH_ATTEMPTS.labels(action="login", result="failure").inc()
        raise HTTPException(
            401,
            "Invalid email or password",
            headers={"WWW-Authenticate": "Bearer"},
        )
    metrics.AUTH_ATTEMPTS.labels(action="login", result="success").inc()
    response.headers["Cache-Control"] = "no-store"
    return auth_service.issue_tokens(db, user)


@router.post("/refresh", response_model=TokenResponse)
def refresh(
    body: RefreshRequest,
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
):
    enforce_auth_rate_limit(request)
    response.headers["Cache-Control"] = "no-store"
    try:
        tokens = _handle_auth_error(
            lambda: auth_service.rotate_refresh_token(db, body.refresh_token)
        )
    except HTTPException as exc:
        result = "reuse" if "reuse" in str(exc.detail).lower() else "failure"
        metrics.AUTH_ATTEMPTS.labels(action="refresh", result=result).inc()
        raise
    metrics.AUTH_ATTEMPTS.labels(action="refresh", result="success").inc()
    return tokens


@router.post("/logout", status_code=204)
def logout(
    body: RefreshRequest,
    user: User = Depends(get_current_user_model),
    db: Session = Depends(get_db),
):
    _handle_auth_error(
        lambda: auth_service.revoke_refresh_token(db, user.id, body.refresh_token)
    )
    metrics.AUTH_ATTEMPTS.labels(action="logout", result="success").inc()
    return Response(status_code=204)


@router.post("/logout-all", status_code=204)
def logout_all(
    user: User = Depends(get_current_user_model),
    db: Session = Depends(get_db),
):
    auth_service.logout_all(db, user)
    metrics.AUTH_ATTEMPTS.labels(action="logout_all", result="success").inc()
    return Response(status_code=204)


@router.get("/me", response_model=UserResponse)
def me(user: User = Depends(get_current_user_model)):
    return user
