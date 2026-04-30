"""
core/engine.py

BacktestEngine – the orchestrator
----------------------------------
Wires DataHandler → SignalEngine → ExecutionEngine → Portfolio
into a single coherent pipeline.

Supports both:
  * run()        – synchronous batch backtest
  * run_async()  – async bar-by-bar streaming simulation
"""
from __future__ import annotations

import asyncio
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional

from .data_handler import DataHandler
from .execution_engine import SimulatedExecution
from .logger import get_logger
from .models import Bar, OrderSide, Signal, SignalType
from .portfolio import Portfolio
from .signal_engine import SignalEngine

logger = get_logger("engine")


class BacktestEngine:
    """Synchronous backtest pipeline."""

    def __init__(self, cfg: dict, user_id: str = "default") -> None:
        self.user_id   = user_id
        self._cfg      = cfg
        self._data     = DataHandler(cfg["data"])
        self._signals  = SignalEngine(cfg["strategy"])
        self._exec     = SimulatedExecution(cfg["execution"])
        self._port     = Portfolio(
            cfg["portfolio"]["initial_capital"], user_id
        )
        self._max_dd   = cfg["portfolio"].get("max_drawdown_pct", 0.20)

        self._exec.set_fill_callback(self._on_trade)
        self._current_prices: Dict[str, float] = {}

        logger.info(f"BacktestEngine ready | user={user_id}")

    # ------------------------------------------------------------------

    def _on_trade(self, trade) -> None:
        self._port.apply_trade(trade, self._current_prices)

    # ------------------------------------------------------------------

    def run(self, symbols: Optional[List[str]] = None) -> dict:
        """Run full backtest. Returns result summary."""
        symbols = symbols or self._cfg["data"].get("symbols", [])
        logger.info(f"=== BACKTEST START | symbols={symbols} ===")

        all_signals: List[Signal] = []

        for symbol in symbols:
            bars = self._data.load(symbol)
            if not bars:
                logger.warning(f"No data for {symbol}, skipping.")
                continue

            logger.info(f"Processing {len(bars)} bars for {symbol}")

            for i, bar in enumerate(bars):
                self._current_prices[bar.symbol] = bar.close

                signal = self._signals.process_bar(bar)
                all_signals.append(signal)

                if signal.signal != SignalType.HOLD:
                    order = self._exec.submit_order(
                        signal, bar,
                        self._port.cash,
                        self._port.positions,
                    )
                    if order:
                        self._exec.fill_order(order, bar)

                # Periodic snapshot (every 20 bars)
                if i % 20 == 0:
                    halted = self._port.check_drawdown_halt(
                        self._max_dd, self._current_prices
                    )
                    if halted:
                        logger.warning(f"Portfolio halted at bar {i}")
                        break

        summary = self._port.summary(self._current_prices)
        logger.info("=== BACKTEST COMPLETE ===")
        self._log_summary(summary)
        return summary

    # ------------------------------------------------------------------

    def _log_summary(self, s: dict) -> None:
        logger.info("─" * 60)
        logger.info(f"  User            : {s['user_id']}")
        logger.info(f"  Initial Capital : ${s['initial_capital']:>12,.2f}")
        logger.info(f"  Final Equity    : ${s['total_equity']:>12,.2f}")
        logger.info(f"  Return          : {s['return_pct']:>+8.2f}%")
        logger.info(f"  Realized PnL    : ${s['realized_pnl']:>12,.2f}")
        logger.info(f"  Unrealized PnL  : ${s['unrealized_pnl']:>12,.2f}")
        logger.info(f"  Max Drawdown    : {s['max_drawdown_pct']:>8.2f}%")
        logger.info(f"  Total Trades    : {s['total_trades']:>8}")
        logger.info(f"  Win Rate        : {s['win_rate_pct']:>8.2f}%")
        logger.info("─" * 60)

    # ------------------------------------------------------------------

    @property
    def portfolio(self) -> Portfolio:
        return self._port

    @property
    def signal_engine(self) -> SignalEngine:
        return self._signals


# ---------------------------------------------------------------------------
# Async streaming engine
# ---------------------------------------------------------------------------

class StreamingEngine:
    """
    Async streaming simulation – processes bars one at a time with
    configurable inter-bar delay (mimics a live market feed).

    on_signal and on_trade callbacks let callers react in real time
    (e.g., push WebSocket events).
    """

    def __init__(
        self,
        cfg: dict,
        user_id: str = "default",
        on_signal: Optional[Callable[[Signal], None]] = None,
        on_trade:  Optional[Callable[[Any], None]] = None,
    ) -> None:
        self._engine    = BacktestEngine(cfg, user_id)
        self._data      = self._engine._data
        self._delay_ms  = cfg.get("simulation", {}).get("stream_delay_ms", 100)
        self._on_signal = on_signal
        self._on_trade  = on_trade

        # Wire trade callback
        original_on_trade = self._engine._on_trade
        def combined(trade):
            original_on_trade(trade)
            if self._on_trade:
                self._on_trade(trade)
        self._engine._exec.set_fill_callback(combined)

    async def run(self, symbols: Optional[List[str]] = None) -> dict:
        symbols = symbols or self._engine._cfg["data"].get("symbols", [])
        logger.info(f"=== STREAMING SIM START | delay={self._delay_ms}ms ===")

        for symbol in symbols:
            bars = self._data.load(symbol)
            for bar in bars:
                self._engine._current_prices[bar.symbol] = bar.close
                signal = self._engine._signals.process_bar(bar)

                if self._on_signal:
                    self._on_signal(signal)

                if signal.signal != SignalType.HOLD:
                    order = self._engine._exec.submit_order(
                        signal, bar,
                        self._engine._port.cash,
                        self._engine._port.positions,
                    )
                    if order:
                        self._engine._exec.fill_order(order, bar)

                await asyncio.sleep(self._delay_ms / 1000.0)

        summary = self._engine._port.summary(self._engine._current_prices)
        logger.info("=== STREAMING SIM COMPLETE ===")
        return summary

    @property
    def portfolio(self) -> Portfolio:
        return self._engine._port
