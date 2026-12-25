"""Forex position sizing and portfolio risk gates (USD account currency)."""
from __future__ import annotations

import math

from . import config as cfg

CONTRACT_UNITS = 100000.0


def _parts(symbol):
    sym = symbol.upper()
    if len(sym) != 6:
        raise ValueError("unsupported FX symbol: %s" % symbol)
    return sym[:3], sym[3:]


def pip_value_per_lot(symbol, price):
    """Value in USD of one pip for one standard lot (100,000 units)."""
    spec = cfg.spec(symbol)
    pip = float(spec["pip"])
    base, quote = _parts(symbol)
    price = float(price)
    if price <= 0:
        raise ValueError("price must be positive")
    if quote == "USD":
        return CONTRACT_UNITS * pip
    if base == "USD":
        quote_amount = CONTRACT_UNITS * pip
        return quote_amount / price
    raise ValueError("cross pair requires conversion rate: %s" % symbol)


def position_size(
    equity,
    symbol,
    entry,
    sl,
    *,
    risk_pct=None,
    max_lot=None,
    min_lot=None,
    lot_step=None,
):
    """Return lots that keep loss at SL within risk_pct of equity; 0 if min lot exceeds budget."""
    risk_pct = cfg.RISK_PER_TRADE if risk_pct is None else float(risk_pct)
    max_lot = cfg.MAX_LOT if max_lot is None else float(max_lot)
    min_lot = cfg.MIN_LOT if min_lot is None else float(min_lot)
    lot_step = cfg.LOT_STEP if lot_step is None else float(lot_step)
    equity = float(equity)
    if not math.isfinite(equity) or equity <= 0:
        return {"ok": False, "lots": 0.0, "reason": "invalid_equity"}
    spec = cfg.spec(symbol)
    pip = float(spec["pip"])
    stop_pips = abs(float(entry) - float(sl)) / pip
    if stop_pips <= 0:
        return {"ok": False, "lots": 0.0, "reason": "zero_stop_distance"}
    try:
        pip_value = pip_value_per_lot(symbol, entry)
    except Exception as exc:
        return {"ok": False, "lots": 0.0, "reason": "pip_value_unknown:%s" % exc}
    budget = equity * risk_pct
    if budget <= 0:
        return {"ok": False, "lots": 0.0, "reason": "zero_risk_budget"}
    raw = budget / (stop_pips * pip_value)
    if lot_step <= 0:
        lot_step = 0.01
    lots = math.floor((raw + 1e-12) / lot_step) * lot_step
    lots = min(round(lots, 8), max_lot)
    if lots + 1e-12 < min_lot:
        return {
            "ok": False,
            "lots": 0.0,
            "reason": "min_lot_exceeds_risk_budget",
            "required_min_risk_usd": round(min_lot * stop_pips * pip_value, 2),
            "budget_usd": round(budget, 2),
        }
    actual_risk = lots * stop_pips * pip_value
    if actual_risk > budget + 1e-6:
        return {
            "ok": False,
            "lots": 0.0,
            "reason": "rounded_lot_exceeds_budget",
            "risk_usd": round(actual_risk, 2),
            "budget_usd": round(budget, 2),
        }
    return {
        "ok": True,
        "lots": lots,
        "stop_pips": round(stop_pips, 2),
        "pip_value_per_lot_usd": round(pip_value, 4),
        "risk_usd": round(actual_risk, 2),
        "budget_usd": round(budget, 2),
        "reason": "ok",
    }


def risk_gate(
    *,
    equity,
    open_risk_usd,
    positions_count,
    symbol_open_count,
    daily_pnl_usd,
    new_risk_usd,
    rr,
    spread_pips,
    max_positions=None,
):
    """Return (allowed, reasons[]) for a proposed new trade."""
    reasons = []
    equity = float(equity or 0.0)
    if equity < cfg.MIN_EQUITY or equity <= 0:
        reasons.append("equity_below_minimum")
    if daily_pnl_usd <= -cfg.MAX_DAILY_LOSS * equity + 1e-9:
        reasons.append("daily_loss_limit")
    limit = cfg.MAX_POSITIONS if max_positions is None else int(max_positions)
    if int(positions_count) >= limit:
        reasons.append("max_positions")
    if int(symbol_open_count) > 0:
        reasons.append("same_symbol_position_open")
    if open_risk_usd + new_risk_usd > cfg.MAX_TOTAL_RISK * equity + 1e-9:
        reasons.append("total_risk_limit")
    if new_risk_usd > cfg.RISK_PER_TRADE * equity + 1e-6:
        reasons.append("per_trade_risk_limit")
    if rr < cfg.MIN_RR:
        reasons.append("reward_risk_below_minimum")
    if spread_pips is not None and spread_pips > cfg.MAX_SPREAD_PIPS:
        reasons.append("spread_too_wide")
    return (len(reasons) == 0), reasons
