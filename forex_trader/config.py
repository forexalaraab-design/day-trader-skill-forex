"""Configuration for the forex adaptation.

All values can be overridden with environment variables so GitHub Actions can
change behaviour without editing source code.
"""
from __future__ import annotations

import os


def _f(name, default):
    try:
        return float(os.environ.get(name, default))
    except (TypeError, ValueError):
        return float(default)


def _i(name, default):
    try:
        return int(os.environ.get(name, default))
    except (TypeError, ValueError):
        return int(default)


def _b(name, default):
    return str(os.environ.get(name, "1" if default else "0")).strip().lower() in ("1", "true", "yes", "on")


SYMBOLS = [
    s.strip().upper()
    for s in os.environ.get(
        "FOREX_SYMBOLS", "EURUSD,GBPUSD,USDJPY,AUDUSD,USDCAD,USDCHF,NZDUSD"
    ).split(",")
    if s.strip()
]

YAHOO_MAP = {
    "EURUSD": "EURUSD=X",
    "GBPUSD": "GBPUSD=X",
    "USDJPY": "USDJPY=X",
    "AUDUSD": "AUDUSD=X",
    "USDCAD": "USDCAD=X",
    "USDCHF": "USDCHF=X",
    "NZDUSD": "NZDUSD=X",
    "EURGBP": "EURGBP=X",
    "EURJPY": "EURJPY=X",
    "GBPJPY": "GBPJPY=X",
    "AUDJPY": "AUDJPY=X",
    "USDMXN": "USDMXN=X",
    "XAUUSD": "GC=F",
}

# Broker execution control. Safe defaults: analysis only until explicitly enabled.
LIVE_ENABLED = _b("FOREX_LIVE", False)
DEMO_ONLY = _b("FOREX_DEMO_ONLY", True)
SYMBOL_SUFFIX = os.environ.get("MT5_SYMBOL_SUFFIX", "")

# Risk limits (fractions of account equity).
RISK_PER_TRADE = _f("FOREX_RISK_PER_TRADE", 0.01)
MAX_TOTAL_RISK = _f("FOREX_MAX_TOTAL_RISK", 0.05)
MAX_DAILY_LOSS = _f("FOREX_MAX_DAILY_LOSS", 0.03)
MIN_EQUITY = _f("FOREX_MIN_EQUITY", 0.0)
MAX_LOT = _f("FOREX_MAX_LOT", 0.01)
MIN_LOT = _f("FOREX_MIN_LOT", 0.01)
LOT_STEP = _f("FOREX_LOT_STEP", 0.01)
MAX_POSITIONS = _i("FOREX_MAX_POSITIONS", 3)

# Strategy parameters.
MIN_CONFIDENCE = _f("FOREX_MIN_CONFIDENCE", 0.50)
ATR_PERIOD = _i("FOREX_ATR_PERIOD", 14)
SL_ATR_MULT = _f("FOREX_SL_ATR_MULT", 1.5)
TP_R_MULT = _f("FOREX_TP_R_MULT", 1.5)
MIN_RR = _f("FOREX_MIN_RR", 1.2)
MAX_SPREAD_PIPS = _f("FOREX_MAX_SPREAD_PIPS", 2.5)
MAX_HOLD_HOURS = _f("FOREX_MAX_HOLD_HOURS", 24.0)

# London opening range: first 30 minutes after 08:00 Europe/London.
OR_MINUTES = _i("FOREX_OR_MINUTES", 30)
ENTRY_START_HOUR = _f("FOREX_ENTRY_START_HOUR", 8.0)
ENTRY_END_HOUR = _f("FOREX_ENTRY_END_HOUR", 17.0)
INTRADAY_INTERVAL = os.environ.get("FOREX_INTRADAY_INTERVAL", "15m")

# Monte Carlo time machine.
MC_GATE_ENABLED = _b("FOREX_MC_GATE", True)
MC_REPLAYS = _i("FOREX_MC_REPLAYS", 2000)
MC_HORIZON_BARS = _i("FOREX_MC_HORIZON_BARS", 16)
MC_MIN_PTARGET = _f("FOREX_MC_MIN_PTARGET", 0.25)
MC_SEED = _i("FOREX_MC_SEED", 19)

# Estimated transaction costs for paper calculations, in pips.
DEFAULT_SPREAD_PIPS = _f("FOREX_DEFAULT_SPREAD_PIPS", 0.8)

# Symbol metadata: pip size, minimum stop pips, estimated spread pips.
SPECS = {
    "EURUSD": {"pip": 0.0001, "min_stop_pips": 8, "spread_pips": 0.6, "digits": 5},
    "GBPUSD": {"pip": 0.0001, "min_stop_pips": 10, "spread_pips": 0.9, "digits": 5},
    "USDJPY": {"pip": 0.01, "min_stop_pips": 10, "spread_pips": 0.8, "digits": 3},
    "AUDUSD": {"pip": 0.0001, "min_stop_pips": 8, "spread_pips": 0.8, "digits": 5},
    "USDCAD": {"pip": 0.0001, "min_stop_pips": 9, "spread_pips": 0.9, "digits": 5},
    "USDCHF": {"pip": 0.0001, "min_stop_pips": 9, "spread_pips": 0.9, "digits": 5},
    "NZDUSD": {"pip": 0.0001, "min_stop_pips": 9, "spread_pips": 1.0, "digits": 5},
    "EURGBP": {"pip": 0.0001, "min_stop_pips": 8, "spread_pips": 0.9, "digits": 5},
    "EURJPY": {"pip": 0.01, "min_stop_pips": 10, "spread_pips": 1.0, "digits": 3},
    "GBPJPY": {"pip": 0.01, "min_stop_pips": 14, "spread_pips": 1.5, "digits": 3},
    "AUDJPY": {"pip": 0.01, "min_stop_pips": 10, "spread_pips": 1.1, "digits": 3},
}

_DEFAULT_SPEC = {"pip": 0.0001, "min_stop_pips": 10, "spread_pips": 1.0, "digits": 5}


def spec(symbol):
    sym = symbol.upper()
    out = dict(_DEFAULT_SPEC)
    out.update(SPECS.get(sym, {}))
    return out


def mt5_symbol(symbol):
    return (SYMBOL_SUFFIX + symbol).upper()


def yahoo_symbol(symbol):
    sym = symbol.upper()
    return YAHOO_MAP.get(sym, sym + "=X")
