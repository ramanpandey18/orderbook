import re
from datetime import datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_serializer, field_validator

EMAIL_PATTERN = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


class PlaceOrderRequest(BaseModel):
    side: Literal["BUY", "SELL"]
    qty: Decimal = Field(gt=0, max_digits=24, decimal_places=8)
    price: Decimal = Field(gt=0, max_digits=24, decimal_places=8)


class OrderResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    user_id: int
    market_id: int
    side: str
    quantity: Decimal
    remaining_qty: Decimal
    price: Decimal
    status: str


class TradeResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    market_id: int
    buy_order_id: int
    sell_order_id: int
    buyer_user_id: int
    seller_user_id: int
    quantity: Decimal
    price: Decimal


class AccountResponse(BaseModel):
    user_id: int
    asset: str
    balance: Decimal
    locked: Decimal
    available: Decimal

    @field_serializer("balance", "locked", "available")
    def serialize_amount(self, value: Decimal) -> str:
        return format(value, ".8f")

class DepositRequest(BaseModel):
    amount: Decimal = Field(gt=0, max_digits=24, decimal_places=8)


class DepositResponse(BaseModel):
    id: int
    user_id: int
    asset: str
    amount: Decimal
    balance: Decimal
    created_at: datetime

    @field_serializer("amount", "balance")
    def serialize_amount(self, value: Decimal) -> str:
        return format(value, ".8f")


class DepthLevel(BaseModel):
    price: Decimal
    qty: Decimal


class MarketDepthResponse(BaseModel):
    market: str
    bids: list[DepthLevel]
    asks: list[DepthLevel]


class RegisterRequest(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    email: str = Field(min_length=3, max_length=255)
    password: str = Field(min_length=8, max_length=128)

    @field_validator("email")
    @classmethod
    def validate_email(cls, value: str) -> str:
        value = value.strip().lower()
        if not EMAIL_PATTERN.match(value):
            raise ValueError("invalid email address")
        return value


class TokenRequest(BaseModel):
    email: str = Field(min_length=3, max_length=255)
    password: str = Field(min_length=1, max_length=128)

    @field_validator("email")
    @classmethod
    def normalize_email(cls, value: str) -> str:
        return value.strip().lower()


class RefreshRequest(BaseModel):
    refresh_token: str = Field(min_length=1, max_length=4096)


class TokenResponse(BaseModel):
    access_token: str
    refresh_token: str
    token_type: str = "bearer"
    expires_in: int


class UserResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    name: str
    email: str | None
    role: str
    is_active: bool
