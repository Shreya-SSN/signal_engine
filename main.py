"""
main.py – CLI entry point

Usage
-----
# Backtest (default)
python main.py

# Streaming simulation
python main.py --mode stream

# Start API server
python main.py --mode api

# Custom symbols & strategy
python main.py --symbols AAPL TSLA --strategy rsi_mean_reversion

# Multi-user demo
python main.py --mode multi
"""
from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from config import load_config
from core import BacktestEngine, StreamingEngine
from core.logger import get_logger
from core.portfolio import PortfolioManager

logger = get_logger("main")


# ---------------------------------------------------------------------------

def run_backtest(cfg: dict, symbols: list) -> None:
    engine  = BacktestEngine(cfg)
    summary = engine.run(symbols)

    print("\n" + "═" * 60)
    print("  BACKTEST RESULTS")
    print("═" * 60)
    for k, v in summary.items():
        print(f"  {k:<22}: {v}")
    print("═" * 60)

    # Trade log
    trades = engine.portfolio.trade_log()
    if trades:
        print(f"\n  Last 5 trades:")
        for t in trades[-5:]:
            print(f"    {t['timestamp'][:10]} {t['side']:4s} "
                  f"{t['quantity']:.2f}x{t['symbol']:5s} "
                  f"@{t['price']:.2f}  pnl=${t['pnl']:.2f}")


async def run_stream(cfg: dict, symbols: list) -> None:
    print("Starting streaming simulation...")

    received = {"signals": 0, "trades": 0}

    def on_signal(s):
        if s.signal.value != "HOLD":
            received["signals"] += 1
            print(f"  SIGNAL | {s.timestamp.date()} | {s.symbol} | "
                  f"{s.signal.value:4s} | str={s.strength:.2f}")

    def on_trade(t):
        received["trades"] += 1
        print(f"  TRADE  | {t.timestamp.date()} | {t.side.value:4s} "
              f"{t.quantity:.2f}x{t.symbol} @{t.price:.2f}")

    engine = StreamingEngine(cfg, on_signal=on_signal, on_trade=on_trade)
    result = await engine.run(symbols)

    print(f"\n  Signals received : {received['signals']}")
    print(f"  Trades executed  : {received['trades']}")
    print(f"  Final return     : {result['return_pct']:+.2f}%")
    print(f"  Final equity     : ${result['total_equity']:,.2f}")


def run_multi_user(cfg: dict, symbols: list) -> None:
    """Simulate multiple users running independent strategies."""
    strategies = [
        ("alice", "dual_ma_crossover",       {"fast_period": 10, "slow_period": 30}),
        ("bob",   "rsi_mean_reversion",       {"rsi_period": 14, "rsi_oversold": 30}),
        ("carol", "bollinger_mean_reversion", {"bb_period": 20, "bb_std": 2.0}),
    ]

    print("\n═" * 60)
    print("  MULTI-USER SIMULATION")
    print("═" * 60)

    for user_id, strategy, params in strategies:
        user_cfg = {**cfg}
        user_cfg["strategy"] = {"name": strategy, "params": params}

        engine  = BacktestEngine(user_cfg, user_id=user_id)
        summary = engine.run(symbols)

        print(f"\n  User: {user_id} | Strategy: {strategy}")
        print(f"    Return     : {summary['return_pct']:+.2f}%")
        print(f"    Trades     : {summary['total_trades']}")
        print(f"    Win Rate   : {summary['win_rate_pct']:.1f}%")
        print(f"    Max DD     : {summary['max_drawdown_pct']:.2f}%")


def run_api(cfg: dict) -> None:
    try:
        import uvicorn
    except ImportError:
        print("Install uvicorn: pip install uvicorn")
        return
    from api.app import app
    api_cfg = cfg.get("api", {})
    uvicorn.run(
        app,
        host=api_cfg.get("host", "0.0.0.0"),
        port=api_cfg.get("port", 8000),
        reload=api_cfg.get("reload", False),
    )


# ---------------------------------------------------------------------------

def main() -> None:
    parser = argparse.ArgumentParser(description="SignalEngine")
    parser.add_argument("--mode", choices=["backtest", "stream", "api", "multi"],
                        default="backtest")
    parser.add_argument("--symbols", nargs="+", default=None)
    parser.add_argument("--strategy", default=None)
    parser.add_argument("--config",   default=None)
    args = parser.parse_args()

    cfg     = load_config(args.config) if args.config else load_config()
    symbols = args.symbols or cfg["data"].get("symbols", ["AAPL"])

    if args.strategy:
        cfg["strategy"]["name"] = args.strategy

    if args.mode == "backtest":
        run_backtest(cfg, symbols)
    elif args.mode == "stream":
        asyncio.run(run_stream(cfg, symbols))
    elif args.mode == "multi":
        run_multi_user(cfg, symbols)
    elif args.mode == "api":
        run_api(cfg)


if __name__ == "__main__":
    main()
