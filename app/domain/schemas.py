from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_serializer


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

class DepthLevel(BaseModel):
    price: Decimal
    qty: Decimal


class MarketDepthResponse(BaseModel):
    market: str
    bids: list[DepthLevel]
    asks: list[DepthLevel]
