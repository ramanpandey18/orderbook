"""Self-service demo deposits.

Deposits are idempotent, update the account and ledger in one transaction, and
emit an outbox event for downstream consumers.
"""
import logging
from decimal import Decimal

from sqlalchemy import or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core import metrics
from app.core.config import settings
from app.domain.models import Deposit, LedgerEntry, Market, UserAccount
from app.services import outbox

logger = logging.getLogger(__name__)


class DepositError(Exception):
    def __init__(self, message: str, status_code: int = 400):
        self.message = message
        self.status_code = status_code
        super().__init__(message)


def _response(db: Session, deposit: Deposit) -> dict:
    account = db.scalar(
        select(UserAccount).where(
            UserAccount.user_id == deposit.user_id,
            UserAccount.asset == deposit.asset,
        )
    )
    return {
        "id": deposit.id,
        "user_id": deposit.user_id,
        "asset": deposit.asset,
        "amount": deposit.amount,
        "balance": account.balance if account is not None else deposit.amount,
        "created_at": deposit.created_at,
    }


def _replay(existing: Deposit, asset: str, amount: Decimal) -> Deposit:
    if existing.asset != asset or Decimal(existing.amount) != amount:
        raise DepositError(
            "Idempotency key already used for a different deposit", 409
        )
    return existing


def _asset_is_supported(db: Session, asset: str) -> bool:
    return (
        db.scalar(
            select(Market.id)
            .where(
                Market.active.is_(True),
                or_(Market.base_asset == asset, Market.quote_asset == asset),
            )
            .limit(1)
        )
        is not None
    )


def deposit(
    db: Session,
    user_id: int,
    asset: str,
    amount: Decimal,
    idempotency_key: str,
) -> dict:
    asset = asset.strip().upper()
    amount = Decimal(amount)
    key = idempotency_key.strip()
    if not key:
        raise DepositError("Idempotency-Key is required", 422)
    if amount <= 0:
        raise DepositError("amount must be greater than zero", 422)
    if amount > settings.max_deposit_amount:
        raise DepositError(
            f"amount exceeds the maximum of {settings.max_deposit_amount}", 422
        )

    existing = db.scalar(
        select(Deposit).where(
            Deposit.user_id == user_id,
            Deposit.idempotency_key == key,
        )
    )
    if existing is not None:
        logger.info(
            "deposit_idempotent_replay",
            extra={"user_id": user_id, "deposit_id": existing.id},
        )
        return _response(db, _replay(existing, asset, amount))

    if not _asset_is_supported(db, asset):
        raise DepositError(f"Unsupported asset {asset}", 404)

    try:
        account = db.scalar(
            select(UserAccount)
            .where(
                UserAccount.user_id == user_id,
                UserAccount.asset == asset,
            )
            .with_for_update()
        )
        if account is None:
            account = UserAccount(
                user_id=user_id,
                asset=asset,
                balance=Decimal(0),
                locked=Decimal(0),
            )
            db.add(account)
            db.flush()

        deposit_row = Deposit(
            user_id=user_id,
            asset=asset,
            amount=amount,
            idempotency_key=key,
        )
        db.add(deposit_row)
        db.flush()

        account.balance = Decimal(account.balance) + amount
        account.version += 1
        db.add(
            LedgerEntry(
                user_id=user_id,
                asset=asset,
                dimension="BALANCE",
                entry_type="DEPOSIT",
                amount=amount,
                reference=f"deposit:{deposit_row.id}",
                note="Self-service demo deposit",
            )
        )
        outbox.enqueue(
            db,
            "DepositCompleted",
            "deposit",
            str(deposit_row.id),
            {
                "deposit_id": deposit_row.id,
                "user_id": user_id,
                "asset": asset,
                "amount": str(amount),
            },
        )
        db.commit()
        db.refresh(deposit_row)
        logger.info(
            "deposit_completed",
            extra={
                "deposit_id": deposit_row.id,
                "user_id": user_id,
                "asset": asset,
                "amount": str(amount),
            },
        )
        metrics.DEPOSITS.labels(asset=asset).inc()
        return _response(db, deposit_row)
    except IntegrityError as exc:
        db.rollback()
        logger.warning(
            "deposit_integrity_error",
            extra={"user_id": user_id, "asset": asset},
            exc_info=True,
        )
        existing = db.scalar(
            select(Deposit).where(
                Deposit.user_id == user_id,
                Deposit.idempotency_key == key,
            )
        )
        if existing is not None:
            logger.info(
                "deposit_idempotent_replay_after_conflict",
                extra={"user_id": user_id, "deposit_id": existing.id},
            )
            return _response(db, _replay(existing, asset, amount))
        raise DepositError(
            "Deposit could not be persisted due to a concurrent change", 409
        ) from exc
    except Exception:
        db.rollback()
        logger.exception(
            "deposit_failed", extra={"user_id": user_id, "asset": asset}
        )
        raise
