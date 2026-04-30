"""
core/signal_engine.py

Processing & Signal Engine
--------------------------
Architecture
  * Indicator library  – pure functions on List[float]
  * BaseStrategy       – abstract; subclass to add new strategies
  * DualMACrossover    – SMA fast/slow crossover with RSI filter
  * RSIMeanReversion   – standalone RSI strategy
  * StrategyRegistry   – maps config names to classes
  * SignalEngine       – orchestrates indicator → signal pipeline

Design notes
  * Indicators are stateless pure functions – easy to test.
  * Strategies hold no mutable state; they receive a window of bars
    and return a Signal.  This makes parallel / multi-user execution safe.
  * Adding a new strategy: subclass BaseStrategy, implement generate(),
    register in STRATEGY_REGISTRY.
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from datetime import datetime
from typing import Dict, List, Optional, Tuple

from .logger import get_logger
from .models import Bar, Signal, SignalType

logger = get_logger("signal_engine")


# ===========================================================================
# Indicator Library
# ===========================================================================

def sma(prices: List[float], period: int) -> Optional[float]:
    """Simple moving average. Returns None if insufficient data."""
    if len(prices) < period:
        return None
    return sum(prices[-period:]) / period


def ema(prices: List[float], period: int) -> Optional[float]:
    """Exponential moving average (Wilder smoothing)."""
    if len(prices) < period:
        return None
    k = 2.0 / (period + 1)
    result = sum(prices[:period]) / period
    for price in prices[period:]:
        result = price * k + result * (1 - k)
    return result


def rsi(prices: List[float], period: int = 14) -> Optional[float]:
    """Relative Strength Index."""
    if len(prices) < period + 1:
        return None
    deltas = [prices[i] - prices[i - 1] for i in range(1, len(prices))]
    gains  = [d for d in deltas if d > 0]
    losses = [-d for d in deltas if d < 0]

    # Use only last `period` deltas
    recent = deltas[-period:]
    avg_gain = sum(d for d in recent if d > 0) / period
    avg_loss = sum(-d for d in recent if d < 0) / period

    if avg_loss == 0:
        return 100.0
    rs = avg_gain / avg_loss
    return 100 - (100 / (1 + rs))


def atr(bars: List[Bar], period: int = 14) -> Optional[float]:
    """Average True Range."""
    if len(bars) < period + 1:
        return None
    trs = []
    for i in range(1, len(bars)):
        prev_close = bars[i - 1].close
        tr = max(
            bars[i].high - bars[i].low,
            abs(bars[i].high - prev_close),
            abs(bars[i].low  - prev_close),
        )
        trs.append(tr)
    return sum(trs[-period:]) / period


def bollinger_bands(prices: List[float], period: int = 20,
                    num_std: float = 2.0) -> Optional[Tuple[float, float, float]]:
    """Returns (upper, middle, lower) bands."""
    if len(prices) < period:
        return None
    window = prices[-period:]
    mid = sum(window) / period
    variance = sum((p - mid) ** 2 for p in window) / period
    std = variance ** 0.5
    return mid + num_std * std, mid, mid - num_std * std


# ===========================================================================
# Abstract Strategy
# ===========================================================================

class BaseStrategy(ABC):
    """
    Contract every strategy must satisfy.
    generate() is called once per bar with the full history up to that bar.
    """

    name: str = "base"

    def __init__(self, params: dict) -> None:
        self.params = params

    @abstractmethod
    def generate(self, symbol: str, bars: List[Bar]) -> Signal:
        """Return a Signal for the current bar."""

    def _closes(self, bars: List[Bar]) -> List[float]:
        return [b.close for b in bars]


# ===========================================================================
# Concrete Strategies
# ===========================================================================

class DualMACrossover(BaseStrategy):
    """
    Dual Moving-Average Crossover with RSI confirmation.

    BUY  when fast SMA crosses above slow SMA and RSI < overbought threshold.
    SELL when fast SMA crosses below slow SMA and RSI > oversold threshold.
    Signal strength is proportional to the SMA gap (normalised).
    """

    name = "dual_ma_crossover"

    def generate(self, symbol: str, bars: List[Bar]) -> Signal:
        fast   = self.params.get("fast_period", 20)
        slow   = self.params.get("slow_period", 50)
        rsi_p  = self.params.get("rsi_period", 14)
        ob     = self.params.get("rsi_overbought", 70)
        os_    = self.params.get("rsi_oversold", 30)

        closes = self._closes(bars)
        ts     = bars[-1].timestamp

        fast_now  = sma(closes, fast)
        slow_now  = sma(closes, slow)
        fast_prev = sma(closes[:-1], fast)
        slow_prev = sma(closes[:-1], slow)
        rsi_val   = rsi(closes, rsi_p)

        if any(v is None for v in [fast_now, slow_now, fast_prev, slow_prev]):
            return Signal(symbol, ts, SignalType.HOLD, strategy=self.name)

        # Normalised gap as strength proxy
        gap_pct  = abs(fast_now - slow_now) / slow_now
        strength = min(gap_pct * 50, 1.0)   # scale: 2% gap → strength 1.0

        crossed_up   = fast_prev <= slow_prev and fast_now > slow_now
        crossed_down = fast_prev >= slow_prev and fast_now < slow_now

        rsi_str = f"{rsi_val:.1f}" if rsi_val is not None else "n/a"

        if crossed_up and (rsi_val is None or rsi_val < ob):
            logger.info(f"[{symbol}] BUY signal | "
                        f"SMA{fast}={fast_now:.2f} > SMA{slow}={slow_now:.2f} | "
                        f"RSI={rsi_str} | str={strength:.2f}")
            return Signal(symbol, ts, SignalType.BUY, strength=strength,
                          strategy=self.name,
                          metadata={"fast_sma": fast_now, "slow_sma": slow_now,
                                    "rsi": rsi_val})

        if crossed_down and (rsi_val is None or rsi_val > os_):
            logger.info(f"[{symbol}] SELL signal | "
                        f"SMA{fast}={fast_now:.2f} < SMA{slow}={slow_now:.2f} | "
                        f"RSI={rsi_str} | str={strength:.2f}")
            return Signal(symbol, ts, SignalType.SELL, strength=strength,
                          strategy=self.name,
                          metadata={"fast_sma": fast_now, "slow_sma": slow_now,
                                    "rsi": rsi_val})

        return Signal(symbol, ts, SignalType.HOLD, strength=0.0,
                      strategy=self.name)


class RSIMeanReversion(BaseStrategy):
    """
    Pure RSI mean-reversion strategy.
    BUY when RSI crosses below oversold; SELL when crosses above overbought.
    """

    name = "rsi_mean_reversion"

    def generate(self, symbol: str, bars: List[Bar]) -> Signal:
        period = self.params.get("rsi_period", 14)
        ob     = self.params.get("rsi_overbought", 70)
        os_    = self.params.get("rsi_oversold", 30)

        closes  = self._closes(bars)
        ts      = bars[-1].timestamp
        rsi_now = rsi(closes, period)
        rsi_prv = rsi(closes[:-1], period)

        if rsi_now is None or rsi_prv is None:
            return Signal(symbol, ts, SignalType.HOLD, strategy=self.name)

        strength = abs(rsi_now - 50) / 50   # distance from neutral

        if rsi_prv >= os_ and rsi_now < os_:
            logger.info(f"[{symbol}] RSI BUY | RSI={rsi_now:.1f}")
            return Signal(symbol, ts, SignalType.BUY, strength=strength,
                          strategy=self.name, metadata={"rsi": rsi_now})

        if rsi_prv <= ob and rsi_now > ob:
            logger.info(f"[{symbol}] RSI SELL | RSI={rsi_now:.1f}")
            return Signal(symbol, ts, SignalType.SELL, strength=strength,
                          strategy=self.name, metadata={"rsi": rsi_now})

        return Signal(symbol, ts, SignalType.HOLD, strength=0.0,
                      strategy=self.name)


class BollingerMeanReversion(BaseStrategy):
    """
    Bollinger Band mean-reversion strategy.
    BUY when price touches lower band; SELL when price touches upper band.
    """

    name = "bollinger_mean_reversion"

    def generate(self, symbol: str, bars: List[Bar]) -> Signal:
        period  = self.params.get("bb_period", 20)
        num_std = self.params.get("bb_std", 2.0)

        closes = self._closes(bars)
        ts     = bars[-1].timestamp
        bands  = bollinger_bands(closes, period, num_std)

        if bands is None:
            return Signal(symbol, ts, SignalType.HOLD, strategy=self.name)

        upper, mid, lower = bands
        price = closes[-1]
        band_width = upper - lower

        if price <= lower:
            strength = min((lower - price) / (band_width * 0.1 + 1e-9), 1.0)
            logger.info(f"[{symbol}] BB BUY | price={price:.2f} lower={lower:.2f}")
            return Signal(symbol, ts, SignalType.BUY, strength=strength,
                          strategy=self.name,
                          metadata={"upper": upper, "mid": mid, "lower": lower})

        if price >= upper:
            strength = min((price - upper) / (band_width * 0.1 + 1e-9), 1.0)
            logger.info(f"[{symbol}] BB SELL | price={price:.2f} upper={upper:.2f}")
            return Signal(symbol, ts, SignalType.SELL, strength=strength,
                          strategy=self.name,
                          metadata={"upper": upper, "mid": mid, "lower": lower})

        return Signal(symbol, ts, SignalType.HOLD, strength=0.0,
                      strategy=self.name)


# ===========================================================================
# Strategy Registry
# ===========================================================================

STRATEGY_REGISTRY: Dict[str, type] = {
    "dual_ma_crossover":       DualMACrossover,
    "rsi_mean_reversion":      RSIMeanReversion,
    "bollinger_mean_reversion": BollingerMeanReversion,
}


# ===========================================================================
# Signal Engine (orchestrator)
# ===========================================================================

class SignalEngine:
    """
    Manages one strategy per engine instance. Callers pass bars progressively;
    the engine generates signals after each new bar.

    Multi-strategy: instantiate multiple engines, one per strategy.
    Multi-user:     each user gets their own SignalEngine instance.
    """

    def __init__(self, cfg: dict) -> None:
        strategy_name = cfg.get("name", "dual_ma_crossover")
        params        = cfg.get("params", {})
        threshold     = params.get("signal_threshold", 0.0)

        StrategyCls = STRATEGY_REGISTRY.get(strategy_name)
        if StrategyCls is None:
            raise ValueError(f"Unknown strategy '{strategy_name}'. "
                             f"Available: {list(STRATEGY_REGISTRY)}")

        self._strategy  = StrategyCls(params)
        self._threshold = threshold
        self._history: Dict[str, List[Bar]] = {}
        self._signals:  List[Signal] = []

        logger.info(f"SignalEngine initialised | strategy={strategy_name} "
                    f"threshold={threshold}")

    # ------------------------------------------------------------------

    def process_bar(self, bar: Bar) -> Signal:
        """Feed one bar; returns the generated signal."""
        self._history.setdefault(bar.symbol, []).append(bar)
        bars   = self._history[bar.symbol]
        signal = self._strategy.generate(bar.symbol, bars)

        # Apply threshold gate
        if signal.signal != SignalType.HOLD and signal.strength < self._threshold:
            signal = Signal(bar.symbol, bar.timestamp, SignalType.HOLD,
                            strategy=signal.strategy)

        self._signals.append(signal)
        return signal

    def process_bars(self, bars: List[Bar]) -> List[Signal]:
        """Batch-process a list of bars in chronological order."""
        return [self.process_bar(bar) for bar in bars]

    def latest_signal(self, symbol: str) -> Optional[Signal]:
        for s in reversed(self._signals):
            if s.symbol == symbol:
                return s
        return None

    @property
    def all_signals(self) -> List[Signal]:
        return list(self._signals)

    def reset(self) -> None:
        self._history.clear()
        self._signals.clear()
