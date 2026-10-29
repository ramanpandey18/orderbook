import logging

from fastapi import APIRouter, Depends, Header, HTTPException, Path
from sqlalchemy.orm import Session

from app.api.deps import current_user, get_db, user_rate_limit
from app.core.config import settings
from app.domain.schemas import DepositRequest, DepositResponse
from app.services import deposit_service

router = APIRouter(prefix="/accounts", tags=["deposits"])
logger = logging.getLogger(__name__)

DEPOSIT_USER_LIMIT = [
    Depends(
        user_rate_limit(
            "deposits:write",
            settings.order_rate_per_second,
            settings.order_rate_burst,
        )
    )
]


def _handle_deposit_error(fn):
    try:
        return fn()
    except deposit_service.DepositError as exc:
        logger.warning(
            "deposit_error",
            extra={"status_code": exc.status_code, "detail": exc.message},
        )
        raise HTTPException(exc.status_code, exc.message) from exc


@router.post(
    "/{asset}/deposits",
    response_model=DepositResponse,
    status_code=201,
    dependencies=DEPOSIT_USER_LIMIT,
)
def create_deposit(
    body: DepositRequest,
    asset: str = Path(min_length=1, max_length=12),
    user_id: int = Depends(current_user),
    db: Session = Depends(get_db),
    idempotency_key: str = Header(
        ...,
        alias="Idempotency-Key",
        min_length=1,
        max_length=100,
    ),
):
    logger.info(
        "deposit_requested",
        extra={
            "user_id": user_id,
            "asset": asset,
            "amount": str(body.amount),
            "idempotency_key": idempotency_key,
        },
    )
    return _handle_deposit_error(
        lambda: deposit_service.deposit(
            db, user_id, asset, body.amount, idempotency_key
        )
    )
