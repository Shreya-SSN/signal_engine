"""
core/data_handler.py

Data Ingestion Layer
--------------------
Provides an abstract BaseDataSource and concrete implementations:
  - YahooDataSource   – pulls historical OHLCV via yfinance
  - CSVDataSource     – reads local CSV files
  - StreamingSimulator – wraps a historical source and replays bar-by-bar
                         (simulates a live feed with configurable delay)

Design notes
------------
* The abstract base uses the Template Method pattern so new sources only
  need to implement `_fetch_raw()`.
* DataHandler is the public facade; callers never touch sources directly.
* Extensibility: add AlpacaDataSource, PolygonDataSource, etc. by
  subclassing BaseDataSource and registering in SOURCE_REGISTRY.
"""
from __future__ import annotations

import asyncio
import csv
import time
from abc import ABC, abstractmethod
from datetime import datetime, timedelta
from typing import AsyncIterator, Callable, Dict, List, Optional

from .logger import get_logger
from .models import Bar

logger = get_logger("data_handler")


# ---------------------------------------------------------------------------
# Abstract base
# ---------------------------------------------------------------------------

class BaseDataSource(ABC):
    """All data sources implement this contract."""

    @abstractmethod
    def fetch(
        self,
        symbol: str,
        start: datetime,
        end: datetime,
        interval: str = "1d",
    ) -> List[Bar]:
        """Return a list of OHLCV bars sorted ascending by timestamp."""

    def fetch_multiple(
        self,
        symbols: List[str],
        start: datetime,
        end: datetime,
        interval: str = "1d",
    ) -> Dict[str, List[Bar]]:
        """Convenience: fetch several symbols. Override for batch APIs."""
        return {sym: self.fetch(sym, start, end, interval) for sym in symbols}


# ---------------------------------------------------------------------------
# Yahoo Finance source
# ---------------------------------------------------------------------------

class YahooDataSource(BaseDataSource):
    """Fetches OHLCV data from Yahoo Finance via yfinance."""

    def fetch(self, symbol: str, start: datetime, end: datetime,
              interval: str = "1d") -> List[Bar]:
        try:
            import yfinance as yf
        except ImportError:
            raise RuntimeError("Install yfinance: pip install yfinance")

        logger.info(f"Fetching {symbol} from Yahoo [{start.date()}–{end.date()}]")
        ticker = yf.Ticker(symbol)
        df = ticker.history(start=start, end=end, interval=interval)

        if df.empty:
            logger.warning(f"No data returned for {symbol}")
            return []

        bars: List[Bar] = []
        for ts, row in df.iterrows():
            bars.append(Bar(
                symbol=symbol,
                timestamp=ts.to_pydatetime().replace(tzinfo=None),
                open=float(row["Open"]),
                high=float(row["High"]),
                low=float(row["Low"]),
                close=float(row["Close"]),
                volume=float(row["Volume"]),
            ))

        logger.info(f"Loaded {len(bars)} bars for {symbol}")
        return bars


# ---------------------------------------------------------------------------
# CSV source
# ---------------------------------------------------------------------------

class CSVDataSource(BaseDataSource):
    """
    Reads OHLCV data from CSV files.
    Expected columns: timestamp,open,high,low,close,volume
    File naming convention: {csv_dir}/{symbol}.csv
    """

    def __init__(self, csv_dir: str = "data/") -> None:
        self.csv_dir = csv_dir

    def fetch(self, symbol: str, start: datetime, end: datetime,
              interval: str = "1d") -> List[Bar]:
        path = f"{self.csv_dir}/{symbol}.csv"
        logger.info(f"Loading {symbol} from CSV: {path}")
        bars: List[Bar] = []

        try:
            with open(path, newline="") as f:
                reader = csv.DictReader(f)
                for row in reader:
                    ts = datetime.fromisoformat(row["timestamp"])
                    if not (start <= ts <= end):
                        continue
                    bars.append(Bar(
                        symbol=symbol,
                        timestamp=ts,
                        open=float(row["open"]),
                        high=float(row["high"]),
                        low=float(row["low"]),
                        close=float(row["close"]),
                        volume=float(row["volume"]),
                    ))
        except FileNotFoundError:
            logger.error(f"CSV not found: {path}")

        logger.info(f"Loaded {len(bars)} bars for {symbol}")
        return bars


# ---------------------------------------------------------------------------
# Mock / synthetic data source (for testing without network)
# ---------------------------------------------------------------------------

class SyntheticDataSource(BaseDataSource):
    """
    Generates deterministic synthetic OHLCV data using a random walk.
    Useful for unit tests and demos without network access.
    """

    def __init__(self, seed: float = 100.0, volatility: float = 0.015) -> None:
        self.seed = seed
        self.volatility = volatility

    def fetch(self, symbol: str, start: datetime, end: datetime,
              interval: str = "1d") -> List[Bar]:
        import random
        import math
        rng = random.Random(hash(symbol) % (2**32))

        bars: List[Bar] = []
        price = self.seed
        current = start

        delta = timedelta(days=1) if interval == "1d" else timedelta(hours=1)

        while current <= end:
            # Skip weekends for daily data
            if interval == "1d" and current.weekday() >= 5:
                current += delta
                continue

            ret = rng.gauss(0.0002, self.volatility)
            price *= math.exp(ret)

            high  = price * (1 + abs(rng.gauss(0, 0.005)))
            low   = price * (1 - abs(rng.gauss(0, 0.005)))
            open_ = price * (1 + rng.gauss(0, 0.003))
            vol   = abs(rng.gauss(1_000_000, 300_000))

            bars.append(Bar(
                symbol=symbol,
                timestamp=current,
                open=round(open_, 4),
                high=round(high, 4),
                low=round(low, 4),
                close=round(price, 4),
                volume=round(vol),
            ))
            current += delta

        logger.info(f"Generated {len(bars)} synthetic bars for {symbol}")
        return bars


# ---------------------------------------------------------------------------
# Source registry – add new sources here
# ---------------------------------------------------------------------------

SOURCE_REGISTRY: Dict[str, type] = {
    "yahoo":     YahooDataSource,
    "csv":       CSVDataSource,
    "synthetic": SyntheticDataSource,
}


# ---------------------------------------------------------------------------
# Streaming simulator
# ---------------------------------------------------------------------------

class StreamingSimulator:
    """
    Wraps a list of bars and asynchronously yields them one by one,
    simulating a real-time data feed.
    """

    def __init__(
        self,
        bars: List[Bar],
        delay_ms: int = 100,
        on_bar: Optional[Callable[[Bar], None]] = None,
    ) -> None:
        self._bars    = bars
        self._delay   = delay_ms / 1000.0
        self._on_bar  = on_bar

    async def stream(self) -> AsyncIterator[Bar]:
        for bar in self._bars:
            if self._on_bar:
                self._on_bar(bar)
            yield bar
            await asyncio.sleep(self._delay)


# ---------------------------------------------------------------------------
# Public facade
# ---------------------------------------------------------------------------

class DataHandler:
    """
    Facade that hides data-source complexity from callers.

    Usage
    -----
    handler = DataHandler(cfg["data"])
    bars = handler.load("AAPL")                      # historical
    async for bar in handler.stream("AAPL"): ...     # simulated live
    """

    def __init__(self, cfg: dict) -> None:
        source_name = cfg.get("source", "synthetic")
        SourceCls   = SOURCE_REGISTRY.get(source_name)
        if SourceCls is None:
            raise ValueError(f"Unknown data source '{source_name}'. "
                             f"Available: {list(SOURCE_REGISTRY)}")

        # Pass constructor args for sources that need them
        if source_name == "csv":
            self._source: BaseDataSource = SourceCls(cfg.get("csv_path", "data/"))
        else:
            self._source = SourceCls()

        self._lookback  = cfg.get("lookback_days", 365)
        self._interval  = cfg.get("interval", "1d")
        self._delay_ms  = cfg.get("stream_delay_ms", 100)
        self._cache: Dict[str, List[Bar]] = {}

    # ------------------------------------------------------------------

    def load(
        self,
        symbol: str,
        start: Optional[datetime] = None,
        end: Optional[datetime] = None,
    ) -> List[Bar]:
        if symbol in self._cache:
            return self._cache[symbol]

        end   = end   or datetime.utcnow()
        start = start or (end - timedelta(days=self._lookback))

        bars = self._source.fetch(symbol, start, end, self._interval)
        self._cache[symbol] = bars
        return bars

    def load_multiple(self, symbols: List[str]) -> Dict[str, List[Bar]]:
        return {sym: self.load(sym) for sym in symbols}

    def clear_cache(self) -> None:
        self._cache.clear()

    async def stream(
        self,
        symbol: str,
        on_bar: Optional[Callable[[Bar], None]] = None,
    ) -> AsyncIterator[Bar]:
        bars = self.load(symbol)
        sim  = StreamingSimulator(bars, self._delay_ms, on_bar)
        async for bar in sim.stream():
            yield bar
