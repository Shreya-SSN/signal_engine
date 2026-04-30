"""
config/loader.py
Loads and validates YAML configuration. Supports env var overrides.
"""
import os
import yaml
from pathlib import Path
from typing import Any, Dict


_DEFAULT_CONFIG_PATH = Path(__file__).parent / "config.yaml"


def load_config(path: str | Path = _DEFAULT_CONFIG_PATH) -> Dict[str, Any]:
    """Load YAML config and apply environment variable overrides."""
    with open(path, "r") as f:
        cfg = yaml.safe_load(f)

    # Allow env overrides: SIGNAL_ENGINE__PORTFOLIO__INITIAL_CAPITAL=200000
    _apply_env_overrides(cfg)
    return cfg


def _apply_env_overrides(cfg: Dict, prefix: str = "SIGNAL_ENGINE") -> None:
    """Recursively apply env var overrides using __ as delimiter."""
    for key, value in os.environ.items():
        if not key.startswith(prefix + "__"):
            continue
        parts = key[len(prefix) + 2:].lower().split("__")
        node = cfg
        for part in parts[:-1]:
            node = node.setdefault(part, {})
        # Attempt type coercion
        leaf = parts[-1]
        existing = node.get(leaf)
        if isinstance(existing, bool):
            node[leaf] = value.lower() in ("true", "1", "yes")
        elif isinstance(existing, int):
            node[leaf] = int(value)
        elif isinstance(existing, float):
            node[leaf] = float(value)
        else:
            node[leaf] = value
