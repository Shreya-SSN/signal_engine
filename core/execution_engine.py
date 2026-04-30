"""
core/execution_engine.py

Execution Engine
----------------
Simulates realistic order routing with:
  * Configurable slippage (basis-point model)
  * Per-trade commissions
  * Market & limit order types
  * Position-size limit enforcement
  * Reject logic (insufficient cash, position limits)

Architecture
  * BaseExecutionEngine  – abstract contract
  * SimulatedExecution   – synchronous backtest fill engine
  * AsyncExecutionEngine – wraps SimulatedExecution for async callers
  * ExecutionEngine      – public alias with factory method

Extensibility: swap SimulatedExecution for a live broker adapter
(Alpaca, IBKR) by subclassing BaseExecutionEngine.
"""
from __future__ import annotations

import asyncio
import uuid
from abc import ABC, abstractmethod
from datetime import datetime
from typing import Callable, Dict, List, Optional

from .logger import get_logger
from .models import (
    Bar, Order, OrderSide, OrderStatus, Position, Signal, SignalType, Trade
)

logger = get_logger("execution_engine")


# ---------------------------------------------------------------------------
# Abstract base
# ---------------------------------------------------------------------------

class BaseExecutionEngine(ABC):

    @abstractmethod
    def submit_order(
        self,
        signal: Signal,
        current_bar: Bar,
        cash: float,
        positions: Dict[str, Position],
    ) -> Optional[Order]:
        """Convert a signal into an order. Returns None if rejected."""

    @abstractmethod
    def fill_order(self, order: Order, bar: Bar) -> Optional[Trade]:
        """Simulate fill. Returns a Trade on success, None on rejection."""


# ---------------------------------------------------------------------------
# Simulated execution
# ---------------------------------------------------------------------------

class SimulatedExecution(BaseExecutionEngine):
    """
    Synchronous fill engine for backtesting.

    Fill model
    ----------
    * Market orders: filled at next-bar open (or current close in bar-by-bar).
    * Slippage: applied as bps away from the fill price.
    * Adverse fill for buys (price up), favourable fill never assumed.
    """

    def __init__(self, cfg: dict) -> None:
        self._slippage_bps   = cfg.get("slippage_bps", 5)
        self._commission     = cfg.get("commission_per_trade", 1.0)
        self._max_pos_pct    = cfg.get("max_position_pct", 0.25)
        self._risk_per_trade = cfg.get("risk_per_trade_pct", 0.02)
        self._order_type     = cfg.get("order_type", "market")

        self._pending: Dict[str, Order] = {}
        self._on_fill: Optional[Callable[[Trade], None]] = None

    def set_fill_callback(self, cb: Callable[[Trade], None]) -> None:
        self._on_fill = cb

    # ------------------------------------------------------------------

    def submit_order(
        self,
        signal: Signal,
        current_bar: Bar,
        cash: float,
        positions: Dict[str, Position],
    ) -> Optional[Order]:

        if signal.signal == SignalType.HOLD:
            return None

        side = OrderSide.BUY if signal.signal == SignalType.BUY else OrderSide.SELL
        price = current_bar.close

        # --- Size calculation ---
        total_equity = cash + sum(
            p.market_value(price) for p in positions.values()
        )
        target_notional = total_equity * self._risk_per_trade * signal.strength
        max_notional    = total_equity * self._max_pos_pct
        notional        = min(target_notional, max_notional)
        qty             = notional / price if price > 0 else 0.0

        if qty <= 0:
            logger.warning(f"[{signal.symbol}] Order rejected: zero quantity")
            return None

        # --- Sell: can't sell more than held ---
        if side == OrderSide.SELL:
            held = positions.get(signal.symbol)
            if not held or held.quantity <= 0:
                logger.info(f"[{signal.symbol}] SELL skipped: no position held")
                return None
            qty = min(qty, held.quantity)

        # --- Buy: check cash ---
        if side == OrderSide.BUY:
            required = qty * price + self._commission
            if cash < required:
                qty = (cash - self._commission) / price
                if qty <= 0:
                    logger.warning(f"[{signal.symbol}] Insufficient cash to buy")
                    return None

        order = Order(
            order_id=str(uuid.uuid4())[:8],
            symbol=signal.symbol,
            side=side,
            quantity=round(qty, 6),
            price=price,
            timestamp=signal.timestamp,
        )

        self._pending[order.order_id] = order
        logger.info(f"Order submitted: {order}")
        return order

    # ------------------------------------------------------------------

    def fill_order(self, order: Order, bar: Bar) -> Optional[Trade]:
        if order.status != OrderStatus.PENDING:
            return None

        slip_factor = (self._slippage_bps / 10_000)
        if order.side == OrderSide.BUY:
            filled_price = order.price * (1 + slip_factor)
        else:
            filled_price = order.price * (1 - slip_factor)

        order.filled_price = round(filled_price, 4)
        order.commission   = self._commission
        order.status       = OrderStatus.FILLED

        trade = Trade(
            trade_id=str(uuid.uuid4())[:8],
            order_id=order.order_id,
            symbol=order.symbol,
            side=order.side,
            quantity=order.quantity,
            price=order.filled_price,
            timestamp=bar.timestamp,
            commission=order.commission,
        )

        logger.info(f"Trade executed: {trade}")

        if self._on_fill:
            self._on_fill(trade)

        self._pending.pop(order.order_id, None)
        return trade

    def flush_pending(self, bar: Bar) -> List[Trade]:
        """Fill all pending orders against a given bar."""
        trades = []
        for order in list(self._pending.values()):
            t = self.fill_order(order, bar)
            if t:
                trades.append(t)
        return trades


# ---------------------------------------------------------------------------
# Async wrapper
# ---------------------------------------------------------------------------

class AsyncExecutionEngine:
    """
    Wraps SimulatedExecution for use in async contexts (paper trading,
    FastAPI endpoints, real-time streaming).
    """

    def __init__(self, cfg: dict) -> None:
        self._engine = SimulatedExecution(cfg)

    async def submit_order(self, signal, bar, cash, positions):
        return await asyncio.get_event_loop().run_in_executor(
            None, self._engine.submit_order, signal, bar, cash, positions
        )

    async def fill_order(self, order, bar):
        return await asyncio.get_event_loop().run_in_executor(
            None, self._engine.fill_order, order, bar
        )

    def set_fill_callback(self, cb):
        self._engine.set_fill_callback(cb)


# ---------------------------------------------------------------------------
# Public factory
# ---------------------------------------------------------------------------

class ExecutionEngine:
    """Public facade. Returns appropriate engine based on config."""

    @staticmethod
    def create(cfg: dict, async_mode: bool = False):
        if async_mode:
            return AsyncExecutionEngine(cfg)
        return SimulatedExecution(cfg)
