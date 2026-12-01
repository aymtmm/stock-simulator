from dataclasses import dataclass
from enum import Enum


class OrderStatus(str, Enum):
    PENDING = "PENDING"
    REJECTED = "REJECTED"
    CANCELLED = "CANCELLED"
    FILLED = "FILLED"
    EXPIRED = "EXPIRED"


@dataclass(frozen=True)
class VirtualOrder:
    order_id: int
    account_id: int
    symbol: str
    side: str
    order_type: str
    quantity: int
    lot_size: int
    status: OrderStatus
    reference_price: str | None
    estimated_cash_yen: int | None
    reserved_cash_yen: int
    reserved_quantity: int
    rejection_reason: str | None
    decision_id: str | None
    client_order_key: str | None
    created_at_utc: str
    cancelled_at_utc: str | None
    run_id: int | None = None
