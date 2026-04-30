"""
tests/test_engine.py
Unit and integration tests for all core modules.
Run with: pytest tests/ -v
"""
import sys, os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from datetime import datetime, timedelta
import pytest

from core.models import Bar, Signal, SignalType, OrderSide, OrderStatus
from core.signal_engine import sma, ema, rsi, bollinger_bands, SignalEngine
from core.data_handler import SyntheticDataSource, DataHandler
from core.execution_engine import SimulatedExecution
from core.portfolio import Portfolio
from core.engine import BacktestEngine


# ─── Fixtures ────────────────────────────────────────────────────────────────

def make_bars(n=100, symbol="TEST", start_price=100.0):
    import math, random
    rng = random.Random(42)
    bars, price = [], start_price
    for i in range(n):
        price *= math.exp(rng.gauss(0.0002, 0.015))
        ts = datetime(2023, 1, 1) + timedelta(days=i)
        bars.append(Bar(symbol, ts, price*0.99, price*1.01, price*0.98, price, 1_000_000))
    return bars


def minimal_cfg():
    return {
        "data":      {"source": "synthetic", "symbols": ["AAPL"], "lookback_days": 200},
        "strategy":  {"name": "dual_ma_crossover",
                      "params": {"fast_period": 5, "slow_period": 10}},
        "execution": {"slippage_bps": 5, "commission_per_trade": 1.0,
                      "max_position_pct": 0.25, "risk_per_trade_pct": 0.02},
        "portfolio": {"initial_capital": 10_000.0, "max_drawdown_pct": 0.30},
        "simulation": {"stream_delay_ms": 0},
    }


# ─── Indicator Tests ─────────────────────────────────────────────────────────

class TestIndicators:
    def test_sma_basic(self):
        prices = list(range(1, 11))   # [1..10]
        assert sma(prices, 5) == 8.0  # avg of [6,7,8,9,10]

    def test_sma_insufficient(self):
        assert sma([1, 2], 5) is None

    def test_ema_converges(self):
        prices = [100.0] * 20
        result = ema(prices, 10)
        assert result is not None
        assert abs(result - 100.0) < 0.01

    def test_rsi_neutral(self):
        # Alternating up/down should give ~50
        prices = [100 + (i % 2) for i in range(20)]
        r = rsi(prices)
        assert r is not None
        assert 30 < r < 70

    def test_rsi_overbought(self):
        # All-up prices → high RSI
        prices = list(range(100, 120))
        r = rsi(prices, 14)
        assert r is not None
        assert r > 70

    def test_bollinger_structure(self):
        prices = [100.0] * 25
        result = bollinger_bands(prices, 20, 2.0)
        assert result is not None
        upper, mid, lower = result
        assert upper >= mid >= lower

    def test_bollinger_insufficient(self):
        assert bollinger_bands([1, 2, 3], 20) is None


# ─── Signal Engine Tests ──────────────────────────────────────────────────────

class TestSignalEngine:
    def test_hold_before_warmup(self):
        engine = SignalEngine({"name": "dual_ma_crossover",
                               "params": {"fast_period": 10, "slow_period": 20}})
        bars = make_bars(5)
        for bar in bars:
            sig = engine.process_bar(bar)
        assert sig.signal == SignalType.HOLD  # not enough bars yet

    def test_generates_signals_eventually(self):
        engine = SignalEngine({"name": "dual_ma_crossover",
                               "params": {"fast_period": 5, "slow_period": 10}})
        bars = make_bars(60)
        signals = engine.process_bars(bars)
        non_hold = [s for s in signals if s.signal != SignalType.HOLD]
        assert len(non_hold) > 0

    def test_rsi_strategy(self):
        engine = SignalEngine({"name": "rsi_mean_reversion",
                               "params": {"rsi_period": 14}})
        bars = make_bars(60)
        signals = engine.process_bars(bars)
        assert all(s.signal in list(SignalType) for s in signals)

    def test_bollinger_strategy(self):
        engine = SignalEngine({"name": "bollinger_mean_reversion",
                               "params": {"bb_period": 20}})
        bars = make_bars(60)
        signals = engine.process_bars(bars)
        assert len(signals) == 60


# ─── Execution Engine Tests ───────────────────────────────────────────────────

class TestExecutionEngine:
    def _make_signal(self, stype):
        return Signal("TEST", datetime.utcnow(), stype, strength=1.0)

    def test_buy_order_created(self):
        exec_eng = SimulatedExecution({
            "slippage_bps": 5, "commission_per_trade": 1,
            "max_position_pct": 0.25, "risk_per_trade_pct": 0.05
        })
        bar = make_bars(1)[0]
        sig = self._make_signal(SignalType.BUY)
        order = exec_eng.submit_order(sig, bar, 10_000, {})
        assert order is not None
        assert order.side == OrderSide.BUY

    def test_sell_without_position_rejected(self):
        exec_eng = SimulatedExecution({
            "slippage_bps": 5, "commission_per_trade": 1,
            "max_position_pct": 0.25, "risk_per_trade_pct": 0.05
        })
        bar = make_bars(1)[0]
        sig = self._make_signal(SignalType.SELL)
        order = exec_eng.submit_order(sig, bar, 10_000, {})
        assert order is None

    def test_slippage_applied(self):
        exec_eng = SimulatedExecution({
            "slippage_bps": 100, "commission_per_trade": 0,
            "max_position_pct": 1.0, "risk_per_trade_pct": 1.0
        })
        bar = make_bars(1)[0]
        sig = self._make_signal(SignalType.BUY)
        order = exec_eng.submit_order(sig, bar, 50_000, {})
        trade = exec_eng.fill_order(order, bar)
        assert trade is not None
        assert trade.price > bar.close  # buy fills above close


# ─── Portfolio Tests ──────────────────────────────────────────────────────────

class TestPortfolio:
    def test_initial_state(self):
        port = Portfolio(10_000.0)
        assert port.cash == 10_000.0
        assert len(port.positions) == 0

    def test_trade_reduces_cash(self):
        from core.models import Trade, OrderSide
        import uuid
        port  = Portfolio(10_000.0)
        trade = Trade(str(uuid.uuid4())[:8], "t1", "AAPL", OrderSide.BUY,
                      10, 100.0, datetime.utcnow(), 1.0)
        port.apply_trade(trade, {"AAPL": 100.0})
        assert port.cash < 10_000.0
        assert "AAPL" in port.positions

    def test_sell_increases_cash(self):
        from core.models import Trade, OrderSide, Position
        import uuid
        port = Portfolio(10_000.0)
        port.positions["AAPL"] = Position("AAPL", 10, 90.0)
        trade = Trade(str(uuid.uuid4())[:8], "t2", "AAPL", OrderSide.SELL,
                      10, 100.0, datetime.utcnow(), 1.0)
        port.apply_trade(trade, {"AAPL": 100.0})
        assert port.cash > 10_000.0

    def test_drawdown_halt(self):
        port = Portfolio(10_000.0)
        port.cash = 7_000.0  # simulate 30% loss
        halted = port.check_drawdown_halt(0.25, {})
        assert halted is True
        assert port.is_halted


# ─── Integration Test ─────────────────────────────────────────────────────────

class TestBacktestIntegration:
    def test_full_backtest_runs(self):
        cfg = minimal_cfg()
        engine  = BacktestEngine(cfg)
        summary = engine.run(["SYNTH"])
        assert "total_equity" in summary
        assert "return_pct" in summary

    def test_multi_symbol(self):
        cfg = minimal_cfg()
        engine  = BacktestEngine(cfg)
        summary = engine.run(["A", "B", "C"])
        assert summary["total_equity"] > 0

    def test_equity_curve_recorded(self):
        cfg    = minimal_cfg()
        engine = BacktestEngine(cfg)
        engine.run(["SYNTH"])
        assert len(engine.portfolio.equity_curve) > 0


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
