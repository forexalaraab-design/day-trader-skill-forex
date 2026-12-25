"""Forex strategy primitives: daily setups, London ORB entry, exits, Monte Carlo."""
from __future__ import annotations

import math
import random
import statistics
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from . import config as cfg

LONDON = ZoneInfo("Europe/London")


class StrategyError(Exception):
    pass


def sma(values, period):
    out = [None] * len(values)
    if period <= 0:
        return out
    running = 0.0
    for i, value in enumerate(values):
        running += float(value)
        if i >= period:
            running -= float(values[i - period])
        if i >= period - 1:
            out[i] = running / period
    return out


def rsi(closes, period=14):
    out = [None] * len(closes)
    if len(closes) <= period:
        return out
    gains = []
    losses = []
    for i in range(1, period + 1):
        change = closes[i] - closes[i - 1]
        gains.append(max(change, 0.0))
        losses.append(max(-change, 0.0))
    avg_gain = sum(gains) / period
    avg_loss = sum(losses) / period
    out[period] = _rsi_value(avg_gain, avg_loss)
    for i in range(period + 1, len(closes)):
        change = closes[i] - closes[i - 1]
        avg_gain = (avg_gain * (period - 1) + max(change, 0.0)) / period
        avg_loss = (avg_loss * (period - 1) + max(-change, 0.0)) / period
        out[i] = _rsi_value(avg_gain, avg_loss)
    return out


def _rsi_value(avg_gain, avg_loss):
    if avg_loss == 0:
        return 100.0 if avg_gain > 0 else 50.0
    rs = avg_gain / avg_loss
    return 100.0 - 100.0 / (1.0 + rs)


def atr_series(bars, period=14):
    out = [None] * len(bars)
    if len(bars) <= period:
        return out
    trs = [None]
    for i in range(1, len(bars)):
        high = bars[i]["high"]
        low = bars[i]["low"]
        prev_close = bars[i - 1]["close"]
        trs.append(max(high - low, abs(high - prev_close), abs(low - prev_close)))
    running = sum(trs[1 : period + 1]) / period
    out[period] = running
    for i in range(period + 1, len(bars)):
        running = (running * (period - 1) + trs[i]) / period
        out[i] = running
    return out


def _pct_change(a, b):
    if not a or a == 0:
        return 0.0
    return (b - a) / abs(a)


def scan_daily_setups(symbol, bars, min_confidence=None):
    """Return a ranked list of FX daily setups derived from the original scanner ideas."""
    threshold = cfg.MIN_CONFIDENCE if min_confidence is None else min_confidence
    if len(bars) < 30:
        return []
    closes = [b["close"] for b in bars]
    ma20 = sma(closes, 20)
    ma50 = sma(closes, 50)
    rsi14 = rsi(closes, 14)
    atrs = atr_series(bars, 14)
    last = bars[-1]
    prev = bars[-2]
    close = float(last["close"])
    prev_close = float(prev["close"])
    atr_val = atrs[-1] or (max(b["high"] - b["low"] for b in bars[-14:]) or 1e-9)
    setups = []

    def add(name, side, confidence, reason):
        if confidence >= threshold:
            setups.append(
                {
                    "symbol": symbol,
                    "setup": name,
                    "side": side,
                    "confidence": round(min(1.0, float(confidence)), 4),
                    "close": close,
                    "atr_daily": round(float(atr_val), 8),
                    "reason": reason,
                }
            )

    prior20 = closes[-21:-1]
    high20 = max(prior20)
    low20 = min(prior20)
    above_trend = ma50[-1] is None or close > ma50[-1]
    below_trend = ma50[-1] is None or close < ma50[-1]

    if prior20 and close > high20 and above_trend:
        strength = max(0.0, (close - high20) / max(atr_val, 1e-12))
        add(
            "breakout_20d",
            "BUY",
            min(0.95, 0.55 + strength * 0.12),
            "closed above prior 20-day high and above MA50",
        )
    elif prior20 and close < low20 and below_trend:
        strength = max(0.0, (low20 - close) / max(atr_val, 1e-12))
        add(
            "breakout_20d",
            "SELL",
            min(0.95, 0.55 + strength * 0.12),
            "closed below prior 20-day low and below MA50",
        )

    if ma20[-1] is not None and ma20[-2] is not None:
        if prev_close < ma20[-2] and close > ma20[-1] and ma20[-1] >= ma20[-2]:
            add(
                "reclaim_ma20",
                "BUY",
                min(0.85, 0.58 + abs(close - ma20[-1]) / max(atr_val, 1e-12) * 0.1),
                "reclaimed rising MA20 from below",
            )
        elif prev_close > ma20[-2] and close < ma20[-1] and ma20[-1] <= ma20[-2]:
            add(
                "reclaim_ma20",
                "SELL",
                min(0.85, 0.58 + abs(close - ma20[-1]) / max(atr_val, 1e-12) * 0.1),
                "lost falling MA20 from above",
            )

    if rsi14[-2] is not None and rsi14[-1] is not None:
        if rsi14[-2] < 30 and close > prev_close and close > last["open"]:
            add(
                "oversold_bounce",
                "BUY",
                min(0.82, 0.55 + (30 - rsi14[-2]) / 100.0),
                "RSI was below 30 and price closed higher",
            )
        elif rsi14[-2] > 70 and close < prev_close and close < last["open"]:
            add(
                "oversold_bounce",
                "SELL",
                min(0.82, 0.55 + (rsi14[-2] - 70) / 100.0),
                "RSI was above 70 and price closed lower",
            )

    if ma20[-1] is not None and ma50[-1] is not None:
        if (
            ma20[-1] > ma50[-1]
            and close > ma50[-1]
            and last["low"] <= ma20[-1] * 1.001
            and close > last["open"]
            and close >= ma20[-1]
        ):
            add(
                "trend_pullback",
                "BUY",
                min(0.80, 0.56 + max(0.0, (ma20[-1] - ma50[-1]) / max(atr_val, 1e-12)) * 0.08),
                "uptrend pullback to MA20 held",
            )
        elif (
            ma20[-1] < ma50[-1]
            and close < ma50[-1]
            and last["high"] >= ma20[-1] * 0.999
            and close < last["open"]
            and close <= ma20[-1]
        ):
            add(
                "trend_pullback",
                "SELL",
                min(0.80, 0.56 + max(0.0, (ma50[-1] - ma20[-1]) / max(atr_val, 1e-12)) * 0.08),
                "downtrend rally to MA20 rejected",
            )

    setups.sort(key=lambda item: item["confidence"], reverse=True)
    return setups


def _local_dt(ts, tz=LONDON):
    return datetime.fromtimestamp(int(ts), timezone.utc).astimezone(tz)


def _london_minute(dt):
    return dt.hour * 60 + dt.minute


def _now_utc(now):
    if now is None:
        return datetime.now(timezone.utc)
    if isinstance(now, (int, float)):
        return datetime.fromtimestamp(now, timezone.utc)
    if now.tzinfo is None:
        return now.replace(tzinfo=timezone.utc)
    return now.astimezone(timezone.utc)


def opening_range_state(intraday_bars, now=None, or_minutes=None, open_hour=None):
    """Compute the London opening range and the post-range bars for the current day."""
    now_utc = _now_utc(now)
    local_now = now_utc.astimezone(LONDON)
    or_minutes = cfg.OR_MINUTES if or_minutes is None else int(or_minutes)
    open_hour = cfg.ENTRY_START_HOUR if open_hour is None else float(open_hour)
    if local_now.weekday() >= 5:
        return {"ready": False, "reason": "weekend"}
    start_min = int(round(open_hour * 60))
    end_min = start_min + or_minutes
    today = local_now.date()
    rows = []
    for bar in intraday_bars:
        local = _local_dt(bar["time"], LONDON)
        if local.date() != today:
            continue
        rows.append((local, _london_minute(local), bar))
    rows.sort(key=lambda item: item[2]["time"])
    if _london_minute(local_now) < end_min:
        return {"ready": False, "reason": "opening_range_forming"}
    range_rows = [r for r in rows if start_min <= r[1] < end_min]
    expected_bars = max(1, or_minutes // 15) if or_minutes >= 15 else 1
    if len(range_rows) < min(expected_bars, max(1, or_minutes // 30)):
        return {"ready": False, "reason": "opening_range_incomplete"}
    or_high = max(r[2]["high"] for r in range_rows)
    or_low = min(r[2]["low"] for r in range_rows)
    post = [r for r in rows if r[1] >= end_min]
    return {
        "ready": True,
        "or_high": float(or_high),
        "or_low": float(or_low),
        "range_bars": len(range_rows),
        "post_bars": post,
        "local_now": local_now,
        "local_date": today,
        "range_end_min": end_min,
        "session_rows": rows,
    }


def entry_trigger(symbol, side, intraday_bars, now=None, max_stale_sec=None):
    """Return a fresh London opening-range breakout trigger in the daily setup direction."""
    now_utc = _now_utc(now)
    side = side.upper()
    if side not in ("BUY", "SELL"):
        return {"triggered": False, "reason": "invalid_side"}
    state = opening_range_state(intraday_bars, now=now_utc)
    if not state.get("ready"):
        return {"triggered": False, "reason": state.get("reason", "not_ready")}
    local_now = state["local_now"]
    end_hour = cfg.ENTRY_END_HOUR
    if _london_minute(local_now) >= int(round(end_hour * 60)):
        return {"triggered": False, "reason": "entry_window_closed", "or_high": state["or_high"], "or_low": state["or_low"]}
    post = state["post_bars"]
    if not post:
        return {"triggered": False, "reason": "no_post_range_bar", "or_high": state["or_high"], "or_low": state["or_low"]}
    last_local, last_min, last_bar = post[-1]
    step = 900
    if max_stale_sec is None:
        max_stale_sec = max(3 * step, 45 * 60)
    age = now_utc.timestamp() - float(last_bar["time"])
    if age < 0 or age > float(max_stale_sec):
        return {"triggered": False, "reason": "trigger_bar_stale", "bar_age_sec": round(age, 1)}
    if len(post) >= 2:
        prev_close = float(post[-2][2]["close"])
    else:
        # The last opening-range close is the reference for the first post-range bar.
        range_rows = [r for r in state["session_rows"] if r[1] < state["range_end_min"]]
        prev_close = float(range_rows[-1][2]["close"]) if range_rows else float(last_bar["open"])
    close = float(last_bar["close"])
    if side == "BUY":
        triggered = prev_close <= state["or_high"] and close > state["or_high"]
    else:
        triggered = prev_close >= state["or_low"] and close < state["or_low"]
    return {
        "triggered": bool(triggered),
        "reason": "orb_triggered" if triggered else "no_fresh_breakout",
        "side": side,
        "or_high": state["or_high"],
        "or_low": state["or_low"],
        "entry": close,
        "bar_time": int(last_bar["time"]),
        "bar_age_sec": round(age, 1),
    }


def exit_plan(symbol, side, entry, atr_value, digits=None, sl_atr_mult=None, tp_r_mult=None, min_stop_pips=None):
    side = side.upper()
    if side not in ("BUY", "SELL"):
        raise StrategyError("invalid side")
    spec = cfg.spec(symbol)
    digits = int(spec["digits"] if digits is None else digits)
    pip = float(spec["pip"])
    atr_value = float(atr_value or 0.0)
    sl_atr_mult = cfg.SL_ATR_MULT if sl_atr_mult is None else float(sl_atr_mult)
    tp_r_mult = cfg.TP_R_MULT if tp_r_mult is None else float(tp_r_mult)
    if tp_r_mult < cfg.MIN_RR:
        raise StrategyError("TP multiple %s below MIN_RR %s" % (tp_r_mult, cfg.MIN_RR))
    floor_pips = float(min_stop_pips if min_stop_pips is not None else spec["min_stop_pips"])
    stop_dist = max(atr_value * sl_atr_mult, floor_pips * pip)
    if not math.isfinite(stop_dist) or stop_dist <= 0:
        raise StrategyError("invalid stop distance")
    entry = float(entry)
    if side == "BUY":
        sl = round(entry - stop_dist, digits)
        tp = round(entry + stop_dist * tp_r_mult, digits)
        if not (sl < entry < tp):
            raise StrategyError("invalid BUY bracket")
    else:
        sl = round(entry + stop_dist, digits)
        tp = round(entry - stop_dist * tp_r_mult, digits)
        if not (sl > entry > tp):
            raise StrategyError("invalid SELL bracket")
    actual_risk = abs(entry - sl)
    actual_reward = abs(tp - entry)
    rr = actual_reward / actual_risk if actual_risk else 0.0
    return {
        "symbol": symbol,
        "side": side,
        "entry": entry,
        "sl": sl,
        "tp": tp,
        "stop_pips": round(actual_risk / pip, 2),
        "target_pips": round(actual_reward / pip, 2),
        "rr": round(rr, 3),
        "digits": digits,
        "pip": pip,
        "atr": atr_value,
    }


def monte_carlo(side, entry, sl, tp, intraday_bars, horizon_bars=None, replays=None, seed=None, spread_pips=0.0, pip=0.0001):
    """Bootstrap future 15-minute bars from recent completed bars (Time Machine style)."""
    side = side.upper()
    horizon = cfg.MC_HORIZON_BARS if horizon_bars is None else int(horizon_bars)
    n_replays = cfg.MC_REPLAYS if replays is None else int(replays)
    rng_seed = cfg.MC_SEED if seed is None else int(seed)
    if len(intraday_bars) < 20 or horizon <= 0 or n_replays <= 0:
        return {"ok": False, "reason": "insufficient_bars_or_params"}
    pool = []
    for i in range(1, len(intraday_bars)):
        pc = float(intraday_bars[i - 1]["close"])
        bar = intraday_bars[i]
        if pc <= 0:
            continue
        o = float(bar["open"]) / pc
        h = float(bar["high"]) / pc
        l = float(bar["low"]) / pc
        c = float(bar["close"]) / pc
        if min(o, h, l, c) <= 0 or h < l:
            continue
        pool.append((o, h, l, c))
    if not pool:
        return {"ok": False, "reason": "empty_pool"}
    entry, sl, tp = float(entry), float(sl), float(tp)
    risk = (entry - sl) if side == "BUY" else (sl - entry)
    if risk <= 0:
        return {"ok": False, "reason": "invalid_risk"}
    reward = (tp - entry) if side == "BUY" else (entry - tp)
    r_target = reward / risk
    rng = random.Random(rng_seed)
    outcomes = {"target": 0, "stop": 0, "timeout": 0}
    total_r = 0.0
    for _ in range(n_replays):
        price = entry
        outcome = None
        for _ in range(horizon):
            o, h, l, c = rng.choice(pool)
            hi, lo, close = price * h, price * l, price * c
            if side == "BUY":
                if lo <= sl:
                    outcome = "stop"
                elif hi >= tp:
                    outcome = "target"
            else:
                if hi >= sl:
                    outcome = "stop"
                elif lo <= tp:
                    outcome = "target"
            price = close
            if outcome:
                break
        if outcome is None:
            outcome = "timeout"
        outcomes[outcome] += 1
        if outcome == "target":
            total_r += r_target
        elif outcome == "stop":
            total_r -= 1.0
        else:
            total_r += ((price - entry) if side == "BUY" else (entry - price)) / risk
    cost_r = float(spread_pips) * float(pip) / risk if risk else 0.0
    p = {k: outcomes[k] / n_replays for k in outcomes}
    gross_expected_r = total_r / n_replays
    net_expected_r = gross_expected_r - cost_r
    return {
        "ok": True,
        "replays": n_replays,
        "seed": rng_seed,
        "horizon_bars": horizon,
        "p_target": round(p["target"], 4),
        "p_stop": round(p["stop"], 4),
        "p_timeout": round(p["timeout"], 4),
        "r_at_target": round(r_target, 3),
        "cost_r": round(cost_r, 4),
        "gross_expected_r": round(gross_expected_r, 4),
        "net_expected_r": round(net_expected_r, 4),
        "avg_r": round(statistics.mean([gross_expected_r]), 4),
    }
