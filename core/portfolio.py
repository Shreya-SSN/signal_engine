"""
core/portfolio.py

Portfolio Tracking
------------------
Tracks cash, positions, PnL, drawdown, and trade history for one account.

Multi-user: instantiate one Portfolio per user. The PortfolioManager
class manages a dictionary of user_id → Portfolio.

Features
  * Real-time equity curve
  * Max drawdown tracking with configurable halt
  * Per-symbol and aggregate PnL
  * Full trade history
  * Serialisable snapshots for API responses
"""
from __future__ import annotations

from datetime import datetime
from typing import Dict, List, Optional

from .logger import get_logger
from .models import (
    Order, OrderSide, OrderStatus, Position, PortfolioSnapshot, Trade
)

logger = get_logger("portfolio")


# ---------------------------------------------------------------------------
# Single-user Portfolio
# ---------------------------------------------------------------------------

class Portfolio:
    """Tracks one account's state."""

    def __init__(self, initial_capital: float, user_id: str = "default") -> None:
        self.user_id         = user_id
        self.initial_capital = initial_capital
        self.cash            = initial_capital

        self.positions:    Dict[str, Position] = {}
        self.trade_history: List[Trade]         = []
        self.equity_curve:  List[PortfolioSnapshot] = []

        self._peak_equity    = initial_capital
        self._halted         = False

        logger.info(f"Portfolio [{user_id}] initialised | "
                    f"capital=${initial_capital:,.2f}")

    # ------------------------------------------------------------------
    # Core update
    # ------------------------------------------------------------------

    def apply_trade(self, trade: Trade, current_prices: Dict[str, float]) -> None:
        """Update cash, position, and history after a fill."""
        if self._halted:
            logger.warning(f"[{self.user_id}] Portfolio halted – trade ignored.")
            return

        sym  = trade.symbol
        pos  = self.positions.setdefault(sym, Position(sym))
        prev_qty = pos.quantity

        pos.update_on_fill(trade.side, trade.quantity, trade.price)
        trade.pnl = pos.realized_pnl if trade.side == OrderSide.SELL else 0.0

        # Cash flow
        if trade.side == OrderSide.BUY:
            self.cash -= trade.price * trade.quantity + trade.commission
        else:
            self.cash += trade.price * trade.quantity - trade.commission

        self.trade_history.append(trade)

        logger.info(
            f"[{self.user_id}] Trade applied: {trade.side.value} "
            f"{trade.quantity:.4f}x{sym} @{trade.price:.2f} | "
            f"cash=${self.cash:,.2f} | pnl=${trade.pnl:.2f}"
        )

        # Snapshot
        self._take_snapshot(trade.timestamp, current_prices)

    # ------------------------------------------------------------------
    # Snapshot & metrics
    # ------------------------------------------------------------------

    def _take_snapshot(
        self, timestamp: datetime, prices: Dict[str, float]
    ) -> PortfolioSnapshot:
        pos_value    = self._positions_value(prices)
        total_equity = self.cash + pos_value
        unrealized   = self._unrealized_pnl(prices)
        realized     = sum(t.pnl for t in self.trade_history)
        drawdown     = self._calc_drawdown(total_equity)

        snap = PortfolioSnapshot(
            timestamp=timestamp,
            cash=self.cash,
            positions_value=pos_value,
            total_equity=total_equity,
            realized_pnl=realized,
            unrealized_pnl=unrealized,
            drawdown_pct=drawdown,
        )
        self.equity_curve.append(snap)
        return snap

    def snapshot(
        self, timestamp: datetime, prices: Dict[str, float]
    ) -> PortfolioSnapshot:
        return self._take_snapshot(timestamp, prices)

    def _positions_value(self, prices: Dict[str, float]) -> float:
        total = 0.0
        for sym, pos in self.positions.items():
            price = prices.get(sym, pos.avg_cost)
            total += pos.market_value(price)
        return total

    def _unrealized_pnl(self, prices: Dict[str, float]) -> float:
        total = 0.0
        for sym, pos in self.positions.items():
            price = prices.get(sym, pos.avg_cost)
            total += pos.unrealized_pnl(price)
        return total

    def _calc_drawdown(self, current_equity: float) -> float:
        if current_equity > self._peak_equity:
            self._peak_equity = current_equity
        if self._peak_equity == 0:
            return 0.0
        return (self._peak_equity - current_equity) / self._peak_equity

    # ------------------------------------------------------------------
    # Risk controls
    # ------------------------------------------------------------------

    def check_drawdown_halt(self, max_dd: float, prices: Dict[str, float]) -> bool:
        """Returns True if portfolio should be halted."""
        if self._halted:
            return True
        total = self.cash + self._positions_value(prices)
        dd    = self._calc_drawdown(total)
        if dd >= max_dd:
            self._halted = True
            logger.critical(
                f"[{self.user_id}] MAX DRAWDOWN BREACH "
                f"dd={dd*100:.1f}% >= limit={max_dd*100:.1f}% – HALTED"
            )
        return self._halted

    @property
    def is_halted(self) -> bool:
        return self._halted

    def resume(self) -> None:
        self._halted = False
        logger.info(f"[{self.user_id}] Portfolio resumed.")

    # ------------------------------------------------------------------
    # Reporting
    # ------------------------------------------------------------------

    def summary(self, prices: Dict[str, float]) -> dict:
        pos_value = self._positions_value(prices)
        realized  = sum(t.pnl for t in self.trade_history)
        unrealized = self._unrealized_pnl(prices)
        total      = self.cash + pos_value
        ret_pct    = (total - self.initial_capital) / self.initial_capital * 100
        dd         = self._calc_drawdown(total)

        wins  = [t for t in self.trade_history if t.pnl > 0]
        total_trades = len([t for t in self.trade_history if t.side == OrderSide.SELL])
        win_rate = len(wins) / total_trades * 100 if total_trades else 0

        return {
            "user_id":         self.user_id,
            "initial_capital": round(self.initial_capital, 2),
            "cash":            round(self.cash, 2),
            "positions_value": round(pos_value, 2),
            "total_equity":    round(total, 2),
            "return_pct":      round(ret_pct, 2),
            "realized_pnl":    round(realized, 2),
            "unrealized_pnl":  round(unrealized, 2),
            "max_drawdown_pct": round(dd * 100, 2),
            "total_trades":    len(self.trade_history),
            "win_rate_pct":    round(win_rate, 2),
            "is_halted":       self._halted,
        }

    def positions_summary(self, prices: Dict[str, float]) -> List[dict]:
        result = []
        for sym, pos in self.positions.items():
            if pos.quantity == 0:
                continue
            price = prices.get(sym, pos.avg_cost)
            result.append({
                "symbol":        sym,
                "quantity":      round(pos.quantity, 4),
                "avg_cost":      round(pos.avg_cost, 2),
                "current_price": round(price, 2),
                "market_value":  round(pos.market_value(price), 2),
                "unrealized_pnl": round(pos.unrealized_pnl(price), 2),
                "realized_pnl":  round(pos.realized_pnl, 2),
            })
        return result

    def trade_log(self) -> List[dict]:
        return [
            {
                "trade_id":  t.trade_id,
                "timestamp": t.timestamp.isoformat(),
                "symbol":    t.symbol,
                "side":      t.side.value,
                "quantity":  round(t.quantity, 4),
                "price":     round(t.price, 2),
                "commission": round(t.commission, 2),
                "pnl":       round(t.pnl, 2),
            }
            for t in self.trade_history
        ]


# ---------------------------------------------------------------------------
# Multi-user Portfolio Manager
# ---------------------------------------------------------------------------

class PortfolioManager:
    """
    Creates and manages one Portfolio per user.
    Thread-safe for read-heavy workloads; use a lock for write-heavy.
    """

    def __init__(self, default_capital: float = 100_000.0) -> None:
        self._portfolios: Dict[str, Portfolio] = {}
        self._default_capital = default_capital

    def get_or_create(self, user_id: str,
                      capital: Optional[float] = None) -> Portfolio:
        if user_id not in self._portfolios:
            cap = capital or self._default_capital
            self._portfolios[user_id] = Portfolio(cap, user_id)
        return self._portfolios[user_id]

    def get(self, user_id: str) -> Optional[Portfolio]:
        return self._portfolios.get(user_id)

    def list_users(self) -> List[str]:
        return list(self._portfolios.keys())

    def aggregate_equity(self, prices: Dict[str, float]) -> float:
        return sum(
            p.cash + sum(
                pos.market_value(prices.get(sym, pos.avg_cost))
                for sym, pos in p.positions.items()
            )
            for p in self._portfolios.values()
        )
