# SignalEngine

> A scalable, modular backend system for data ingestion, signal generation, simulated execution, and portfolio tracking.

```
21 tests · 3 strategies · async streaming · multi-user · REST API
```

---

## Quick Start

```bash
git clone <repo>
cd signal_engine
pip install -r requirements.txt

# Backtest (uses synthetic data by default)
python main.py --mode backtest

# With real Yahoo Finance data
SIGNAL_ENGINE__DATA__SOURCE=yahoo python main.py --mode backtest --symbols AAPL MSFT

# Streaming simulation
python main.py --mode stream --symbols AAPL

# Multi-user (runs 3 independent strategy instances)
python main.py --mode multi

# Start REST API
python main.py --mode api        # → http://localhost:8000/docs
```

---

## Architecture

```
signal_engine/
├── config/
│   ├── config.yaml          # All parameters – drives every module
│   └── loader.py            # YAML load + env var overrides
│
├── core/
│   ├── models.py            # Shared dataclasses (Bar, Signal, Order, Trade, Position)
│   ├── logger.py            # Structured logging to stdout + file
│   ├── data_handler.py      # Ingestion layer (Yahoo / CSV / Synthetic + Streaming)
│   ├── signal_engine.py     # Indicator library + pluggable strategy framework
│   ├── execution_engine.py  # Simulated order routing with slippage + commissions
│   ├── portfolio.py         # PnL, positions, drawdown, multi-user manager
│   └── engine.py            # BacktestEngine + StreamingEngine orchestrators
│
├── api/
│   └── app.py               # FastAPI REST endpoints
│
├── tests/
│   └── test_engine.py       # 21 unit + integration tests
│
├── main.py                  # CLI entry point
└── requirements.txt
```

---

## Module Design

### 1. Data Ingestion Layer (`core/data_handler.py`)

| Class | Purpose |
|---|---|
| `BaseDataSource` | Abstract contract for all data sources |
| `YahooDataSource` | Historical OHLCV via `yfinance` |
| `CSVDataSource` | Local CSV files (`{symbol}.csv`) |
| `SyntheticDataSource` | Deterministic random-walk (no network needed) |
| `StreamingSimulator` | Wraps any source, replays bar-by-bar via `asyncio` |
| `DataHandler` | Public facade; handles caching, source selection |

**Extensibility:** Add a new broker (e.g. Alpaca) by subclassing `BaseDataSource`, implementing `fetch()`, and registering in `SOURCE_REGISTRY`. Zero changes to any other module.

**Environment config override:**
```bash
SIGNAL_ENGINE__DATA__SOURCE=yahoo   # override without editing YAML
SIGNAL_ENGINE__DATA__LOOKBACK_DAYS=730
```

---

### 2. Processing & Signal Engine (`core/signal_engine.py`)

**Indicator library** – pure stateless functions, no side effects:
- `sma(prices, period)` – Simple Moving Average
- `ema(prices, period)` – Exponential Moving Average (Wilder)
- `rsi(prices, period)` – Relative Strength Index
- `atr(bars, period)` – Average True Range
- `bollinger_bands(prices, period, num_std)` – Bollinger Bands

**Strategies** – subclass `BaseStrategy`, implement `generate(symbol, bars) → Signal`:

| Strategy | Logic |
|---|---|
| `DualMACrossover` | Fast/slow SMA crossover + RSI confirmation filter |
| `RSIMeanReversion` | Buy at oversold cross, sell at overbought cross |
| `BollingerMeanReversion` | Price touches lower/upper band |

**Signal strength** is normalised [0–1] and scales position size – stronger signals get larger allocations.

**Add a new strategy in 3 steps:**
1. Subclass `BaseStrategy`, implement `generate()`
2. Register in `STRATEGY_REGISTRY`
3. Set `strategy.name` in `config.yaml`

---

### 3. Execution Engine (`core/execution_engine.py`)

**Fill model:**
- Market orders filled at `close × (1 ± slippage_bps / 10000)`
- Buys incur adverse slippage (up); sells incur adverse slippage (down)
- Fixed commission per trade
- Position-size limit: `max(risk_per_trade × equity × strength, max_position_pct × equity)`

**Safety checks:**
- Sell orders rejected if no position held
- Buy orders capped at available cash
- Zero-quantity orders rejected

**Async mode:** `AsyncExecutionEngine` wraps the synchronous engine in `run_in_executor` for non-blocking use in async contexts (paper trading, WebSocket feeds).

**Live broker integration:** Subclass `BaseExecutionEngine`, replace `fill_order()` with real broker API calls.

---

### 4. Portfolio Tracking (`core/portfolio.py`)

Tracks per-user state:

| Field | Description |
|---|---|
| `cash` | Available buying power |
| `positions` | `{symbol: Position}` – qty, avg cost, realized PnL |
| `equity_curve` | `List[PortfolioSnapshot]` – timestamped equity history |
| `trade_history` | Every fill with side, qty, price, PnL |

**Risk controls:**
- `check_drawdown_halt(max_dd)` – halts trading if peak-to-trough exceeds threshold
- Configurable `max_drawdown_pct` in config

**Multi-user:** `PortfolioManager` maps `user_id → Portfolio`. Each user is fully isolated – independent capital, positions, and PnL.

---

### 5. Orchestrators (`core/engine.py`)

**`BacktestEngine`** – synchronous batch pipeline:
```
DataHandler.load() → bar loop → SignalEngine.process_bar()
  → ExecutionEngine.submit_order() → ExecutionEngine.fill_order()
  → Portfolio.apply_trade()
```

**`StreamingEngine`** – async variant with callbacks:
```python
engine = StreamingEngine(cfg, on_signal=my_fn, on_trade=my_fn)
await engine.run(["AAPL"])
```

---

### 6. REST API (`api/app.py`)

Built with FastAPI. Auto-docs at `/docs`.

| Method | Endpoint | Description |
|---|---|---|
| GET | `/` | Health check |
| POST | `/backtest` | Run a backtest for a user |
| GET | `/portfolio/{user_id}` | Portfolio summary |
| GET | `/portfolio/{user_id}/trades` | Trade log |
| GET | `/portfolio/{user_id}/positions` | Open positions |
| GET | `/signals/{user_id}` | Signal history |
| POST | `/stream/{user_id}` | Start streaming sim (background task) |
| GET | `/users` | List active sessions |

Example:
```bash
curl -X POST http://localhost:8000/backtest \
  -H "Content-Type: application/json" \
  -d '{"user_id":"alice","symbols":["AAPL","MSFT"],"strategy":"dual_ma_crossover"}'
```

---

## Configuration

All behaviour is driven by `config/config.yaml`. No hardcoded values in any module.

```yaml
strategy:
  name: "dual_ma_crossover"   # swap strategy here
  params:
    fast_period: 20
    slow_period: 50

portfolio:
  initial_capital: 100000.0
  max_drawdown_pct: 0.20      # halt at 20% drawdown

execution:
  slippage_bps: 5             # 0.05% slippage
  commission_per_trade: 1.0
  risk_per_trade_pct: 0.02    # risk 2% per signal
```

Override any value with env vars:
```bash
SIGNAL_ENGINE__PORTFOLIO__INITIAL_CAPITAL=500000
SIGNAL_ENGINE__STRATEGY__PARAMS__FAST_PERIOD=10
```

---

## Running Tests

```bash
pytest tests/ -v
```

**21 tests** covering:
- Indicator correctness (SMA, EMA, RSI, Bollinger)
- Signal generation (warmup period, crossover detection, all 3 strategies)
- Execution (order creation, sell-without-position rejection, slippage)
- Portfolio (cash flow, drawdown halt, PnL accounting)
- Integration (full backtest pipeline, multi-symbol, equity curve)

---

## Scaling Approach

### Current (single-process)
- In-memory state, synchronous backtest, async streaming

### Horizontal scaling (production path)

```
Load Balancer
    │
    ├── API Pod 1 (FastAPI + Uvicorn)
    ├── API Pod 2
    └── API Pod N

    │  (publish signals to message bus)
    ▼
Kafka / Redis Streams
    │
    ├── Signal Worker Pool (stateless, pull from queue)
    │     └── SignalEngine per message (no shared state)
    │
    └── Execution Worker (one per user or per symbol shard)
          └── Writes to Portfolio DB

Portfolio DB: PostgreSQL (one row per user, JSONB for positions)
Time-series: TimescaleDB or InfluxDB for equity curves + signals
Cache: Redis for hot portfolio reads
```

**Key design properties that enable this:**
1. **Stateless strategies** – `BaseStrategy.generate()` is a pure function; workers can process any bar independently.
2. **Per-user isolation** – `Portfolio` and `SignalEngine` hold no shared state; trivially sharded by `user_id`.
3. **Config-driven** – strategy selection, parameters, and risk limits are data; no code deploys needed to change behaviour.
4. **Message-bus ready** – `StreamingEngine` already uses async callbacks; swap the in-process callback for a Kafka producer.
5. **Pluggable sources** – add `AlpacaDataSource` or `WebSocketDataSource` without touching the rest of the system.

### Multi-user scaling (current)
`PortfolioManager` already supports unlimited isolated users in a single process. For production, shard users across processes by `hash(user_id) % N`.

---

## Bonus Features Implemented

- **Async / streaming** – `StreamingEngine` + `AsyncExecutionEngine` with configurable inter-bar delay
- **Config-driven strategy** – full YAML configuration, env var overrides, no hardcoded params
- **Multi-user design** – `PortfolioManager` with per-user isolated state
- **REST API** – FastAPI with Pydantic validation, background streaming tasks, auto-docs
- **3 strategy types** – Dual MA Crossover, RSI Mean Reversion, Bollinger Band Mean Reversion
- **Signal strength scaling** – position size proportional to signal confidence
- **Drawdown halt** – configurable circuit breaker that stops all trading

---

## Design Decisions

**Why no ORM for portfolio state?** In-memory dataclasses are sufficient for backtesting and keep the code simple. Adding SQLAlchemy models is a one-layer addition above `Portfolio` for production.

**Why synchronous backtest + async streaming?** Most backtests don't need concurrency – sequential processing is faster and simpler to debug. Async is reserved for the streaming path where I/O waits between bars are real.

**Why pure-function indicators?** Testability and composability. Each indicator can be tested in isolation with a list of floats. No hidden state means strategies are deterministic and safe to run in parallel.

**Why callbacks over return values in execution?** The `on_fill` callback decouples the execution engine from the portfolio. A live broker adapter can call the same callback when a real fill notification arrives, making the portfolio update path identical for backtests and live trading.
