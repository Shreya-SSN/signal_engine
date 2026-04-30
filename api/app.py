"""
api/app.py

FastAPI REST API
----------------
Endpoints
  GET  /                          – Health check
  POST /backtest                  – Run a backtest for a user
  GET  /portfolio/{user_id}       – Get portfolio summary
  GET  /portfolio/{user_id}/trades – Trade log
  GET  /portfolio/{user_id}/positions – Open positions
  GET  /signals/{user_id}         – Signal history
  POST /stream/{user_id}          – Start a streaming sim (async background)
  GET  /users                     – List all user sessions

Design
  * Each user_id maps to an independent BacktestEngine instance.
  * Results are cached in-memory (replace with Redis for production scale).
  * BackgroundTasks used for streaming simulation without blocking.
"""
from __future__ import annotations

import asyncio
from datetime import datetime
from typing import Any, Dict, List, Optional

try:
    from fastapi import BackgroundTasks, FastAPI, HTTPException
    from fastapi.middleware.cors import CORSMiddleware
    from pydantic import BaseModel
except ImportError:
    raise RuntimeError("Install fastapi & uvicorn: pip install fastapi uvicorn")

import sys, os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from config import load_config
from core import BacktestEngine, PortfolioManager, StreamingEngine
from core.logger import get_logger

logger = get_logger("api")
app    = FastAPI(title="SignalEngine API", version="1.0.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"], allow_methods=["*"], allow_headers=["*"],
)

# In-memory session store (swap with Redis for production)
_engines:  Dict[str, BacktestEngine]  = {}
_port_mgr: PortfolioManager           = PortfolioManager()
_cfg_cache: Dict[str, dict]           = {}


# ---------------------------------------------------------------------------
# Request/Response models
# ---------------------------------------------------------------------------

class BacktestRequest(BaseModel):
    user_id:        str = "default"
    symbols:        List[str] = ["AAPL", "MSFT"]
    initial_capital: float = 100_000.0
    strategy:       str = "dual_ma_crossover"
    fast_period:    int = 20
    slow_period:    int = 50
    lookback_days:  int = 365
    data_source:    str = "synthetic"


class StreamRequest(BaseModel):
    user_id:      str   = "default"
    symbols:      List[str] = ["AAPL"]
    delay_ms:     int   = 50
    data_source:  str   = "synthetic"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _build_cfg(req: BacktestRequest) -> dict:
    base = load_config()
    base["data"]["symbols"]      = req.symbols
    base["data"]["source"]       = req.data_source
    base["data"]["lookback_days"] = req.lookback_days
    base["portfolio"]["initial_capital"] = req.initial_capital
    base["strategy"]["name"]             = req.strategy
    base["strategy"]["params"]["fast_period"] = req.fast_period
    base["strategy"]["params"]["slow_period"]  = req.slow_period
    return base


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------

@app.get("/")
def health():
    return {"status": "ok", "service": "SignalEngine", "time": datetime.utcnow().isoformat()}


@app.post("/backtest")
def run_backtest(req: BacktestRequest):
    logger.info(f"Backtest request: user={req.user_id} symbols={req.symbols}")
    cfg     = _build_cfg(req)
    engine  = BacktestEngine(cfg, user_id=req.user_id)
    summary = engine.run(req.symbols)

    _engines[req.user_id]   = engine
    _cfg_cache[req.user_id] = cfg
    return {"status": "completed", "summary": summary}


@app.get("/portfolio/{user_id}")
def get_portfolio(user_id: str):
    engine = _engines.get(user_id)
    if not engine:
        raise HTTPException(404, f"No session for user '{user_id}'")
    prices = engine._current_prices
    return engine.portfolio.summary(prices)


@app.get("/portfolio/{user_id}/trades")
def get_trades(user_id: str):
    engine = _engines.get(user_id)
    if not engine:
        raise HTTPException(404, f"No session for user '{user_id}'")
    return engine.portfolio.trade_log()


@app.get("/portfolio/{user_id}/positions")
def get_positions(user_id: str):
    engine = _engines.get(user_id)
    if not engine:
        raise HTTPException(404, f"No session for user '{user_id}'")
    prices = engine._current_prices
    return engine.portfolio.positions_summary(prices)


@app.get("/signals/{user_id}")
def get_signals(user_id: str, limit: int = 50):
    engine = _engines.get(user_id)
    if not engine:
        raise HTTPException(404, f"No session for user '{user_id}'")
    signals = engine.signal_engine.all_signals[-limit:]
    return [
        {
            "symbol":    s.symbol,
            "timestamp": s.timestamp.isoformat(),
            "signal":    s.signal.value,
            "strength":  round(s.strength, 4),
            "strategy":  s.strategy,
            "metadata":  s.metadata,
        }
        for s in signals
    ]


async def _run_stream(user_id: str, symbols: List[str], cfg: dict):
    engine = StreamingEngine(cfg, user_id=user_id)
    result = await engine.run(symbols)
    logger.info(f"Streaming done for {user_id}: return={result['return_pct']}%")


@app.post("/stream/{user_id}")
async def start_stream(user_id: str, req: StreamRequest,
                       background_tasks: BackgroundTasks):
    cfg = load_config()
    cfg["data"]["symbols"]     = req.symbols
    cfg["data"]["source"]      = req.data_source
    cfg["simulation"]["stream_delay_ms"] = req.delay_ms

    background_tasks.add_task(_run_stream, user_id, req.symbols, cfg)
    return {"status": "streaming_started", "user_id": user_id, "symbols": req.symbols}


@app.get("/users")
def list_users():
    return {"users": list(_engines.keys())}
