"""
core/models.py
Shared dataclasses used across all modules. Keeping them here avoids
circular imports and makes the domain model explicit.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import List, Optional


# ---------------------------------------------------------------------------
# Enums
# ---------------------------------------------------------------------------

class SignalType(str, Enum):
    BUY  = "BUY"
    SELL = "SELL"
    HOLD = "HOLD"


class OrderSide(str, Enum):
    BUY  = "BUY"
    SELL = "SELL"


class OrderStatus(str, Enum):
    PENDING   = "PENDING"
    FILLED    = "FILLED"
    REJECTED  = "REJECTED"
    CANCELLED = "CANCELLED"


# ---------------------------------------------------------------------------
# OHLCV bar
# ---------------------------------------------------------------------------

@dataclass
class Bar:
    symbol:    str
    timestamp: datetime
    open:      float
    high:      float
    low:       float
    close:     float
    volume:    float

    def __repr__(self) -> str:
        return (f"Bar({self.symbol} {self.timestamp.date()} "
                f"O={self.open:.2f} H={self.high:.2f} "
                f"L={self.low:.2f} C={self.close:.2f})")


# ---------------------------------------------------------------------------
# Signal
# ---------------------------------------------------------------------------

@dataclass
class Signal:
    symbol:     str
    timestamp:  datetime
    signal:     SignalType
    strength:   float = 1.0          # 0-1 confidence / size scaling
    strategy:   str   = "unknown"
    metadata:   dict  = field(default_factory=dict)

    def __repr__(self) -> str:
        return (f"Signal({self.symbol} {self.timestamp.date()} "
                f"{self.signal.value} str={self.strength:.2f})")


# ---------------------------------------------------------------------------
# Order
# ---------------------------------------------------------------------------

@dataclass
class Order:
    order_id:   str
    symbol:     str
    side:       OrderSide
    quantity:   float
    price:      float               # requested / limit price
    timestamp:  datetime
    status:     OrderStatus = OrderStatus.PENDING
    filled_price: Optional[float] = None
    commission:   float = 0.0

    @property
    def notional(self) -> float:
        p = self.filled_price or self.price
        return p * self.quantity

    def __repr__(self) -> str:
        return (f"Order({self.order_id} {self.side.value} "
                f"{self.quantity}x{self.symbol} @{self.price:.2f} "
                f"[{self.status.value}])")


# ---------------------------------------------------------------------------
# Position
# ---------------------------------------------------------------------------

@dataclass
class Position:
    symbol:        str
    quantity:      float = 0.0
    avg_cost:      float = 0.0
    realized_pnl:  float = 0.0

    def unrealized_pnl(self, current_price: float) -> float:
        return (current_price - self.avg_cost) * self.quantity

    def market_value(self, current_price: float) -> float:
        return current_price * self.quantity

    def update_on_fill(self, side: OrderSide, qty: float, price: float) -> None:
        if side == OrderSide.BUY:
            total_cost = self.avg_cost * self.quantity + price * qty
            self.quantity += qty
            self.avg_cost = total_cost / self.quantity if self.quantity else 0
        else:  # SELL
            self.realized_pnl += (price - self.avg_cost) * qty
            self.quantity -= qty
            if self.quantity <= 0:
                self.quantity = 0
                self.avg_cost = 0

    def __repr__(self) -> str:
        return (f"Position({self.symbol} qty={self.quantity:.2f} "
                f"avg={self.avg_cost:.2f} rpnl={self.realized_pnl:.2f})")


# ---------------------------------------------------------------------------
# Trade record (immutable snapshot after fill)
# ---------------------------------------------------------------------------

@dataclass
class Trade:
    trade_id:   str
    order_id:   str
    symbol:     str
    side:       OrderSide
    quantity:   float
    price:      float
    timestamp:  datetime
    commission: float
    pnl:        float = 0.0         # realized PnL if closing trade

    def __repr__(self) -> str:
        return (f"Trade({self.symbol} {self.side.value} "
                f"{self.quantity}@{self.price:.2f} pnl={self.pnl:.2f})")


# ---------------------------------------------------------------------------
# Portfolio snapshot
# ---------------------------------------------------------------------------

@dataclass
class PortfolioSnapshot:
    timestamp:      datetime
    cash:           float
    positions_value: float
    total_equity:   float
    realized_pnl:   float
    unrealized_pnl: float
    drawdown_pct:   float

    def to_dict(self) -> dict:
        return {
            "timestamp":       self.timestamp.isoformat(),
            "cash":            round(self.cash, 2),
            "positions_value": round(self.positions_value, 2),
            "total_equity":    round(self.total_equity, 2),
            "realized_pnl":    round(self.realized_pnl, 2),
            "unrealized_pnl":  round(self.unrealized_pnl, 2),
            "drawdown_pct":    round(self.drawdown_pct * 100, 4),
        }
