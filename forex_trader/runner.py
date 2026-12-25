"""One-cycle orchestration for the forex day trader."""
from __future__ import annotations

import importlib.util
import json
import os
import time
from datetime import datetime, timezone

from . import broker as broker_mod
from . import config as cfg
from . import data as data_mod
from . import risk
from . import strategy


def _now_utc(now=None):
    if now is None:
        return datetime.now(timezone.utc)
    if isinstance(now, (int, float)):
        return datetime.fromtimestamp(now, timezone.utc)
    if now.tzinfo is None:
        return now.replace(tzinfo=timezone.utc)
    return now.astimezone(timezone.utc)


def _iso(dt):
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _atomic_write(path, payload):
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def try_connect_mt5(retries=2, delay=2.0):
    if importlib.util.find_spec("MetaTrader5") is None:
        return None, "MetaTrader5_not_installed"
    b = broker_mod.MT5Broker()
    ok, why = b.connect(retries=retries, delay=delay)
    if ok:
        return b, "connected"
    return None, why


def _get_daily_bars(symbol, now_utc, mt5_broker=None):
    return data_mod.fetch_forex_bars(
        symbol, interval="1d", range_="6mo", now=now_utc, mt5_broker=mt5_broker
    )


def _get_intraday_bars(symbol, now_utc, mt5_broker=None):
    return data_mod.fetch_forex_bars(
        symbol,
        interval=cfg.INTRADAY_INTERVAL,
        range_="5d",
        now=now_utc,
        mt5_broker=mt5_broker,
    )


def _friday_close_window(now_utc):
    # FX closes around Friday 21:00-22:00 UTC; avoid new entries late Friday.
    return now_utc.weekday() == 4 and now_utc.hour >= 20


def _rollover_window(now_utc):
    return now_utc.hour == 21 and now_utc.minute >= 45 or now_utc.hour == 22 and now_utc.minute < 5


def run_cycle(now=None, broker=None, write_output=True, connect=True):
    now_utc = _now_utc(now)
    now_ts = int(now_utc.timestamp())
    notes = []
    mt5_broker = broker
    mt5_reason = "not_requested"
    if connect and mt5_broker is None:
        if os.environ.get("MT5_LOGIN") or os.environ.get("FOREX_USE_MT5") == "1":
            mt5_broker, mt5_reason = try_connect_mt5()
        else:
            mt5_reason = "not_configured"
    connected = mt5_broker is not None and getattr(mt5_broker, "mt5", None) is not None
    if not connected:
        mt5_broker = None
        notes.append("mt5:" + str(mt5_reason))

    account = mt5_broker.account() if mt5_broker else None
    positions = None
    if mt5_broker:
        positions = mt5_broker.positions()
        if positions is None:
            notes.append("broker_positions_unknown")
    equity = None
    if account:
        equity = float(account.get("equity") or 0.0)
    if equity is None or equity <= 0:
        try:
            equity = float(os.environ.get("FOREX_ACCOUNT_EQUITY", "300"))
        except ValueError:
            equity = 300.0
        notes.append("paper_equity")

    closed = []
    if mt5_broker and positions is not None:
        for p in list(positions):
            age_h = max(0.0, (now_ts - int(p.get("time", now_ts))) / 3600.0)
            reason = None
            if float(p.get("sl", 0.0) or 0.0) <= 0:
                reason = "missing_sl"
            elif age_h >= cfg.MAX_HOLD_HOURS:
                reason = "max_hold"
            elif _friday_close_window(now_utc):
                reason = "friday_close"
            if reason:
                ok, why = mt5_broker.close_position(p["ticket"], reason=reason)
                closed.append({"ticket": p["ticket"], "symbol": p["symbol"], "reason": reason, "ok": ok, "detail": why})
        if closed:
            positions = mt5_broker.positions()

    # Paper mode uses no live positions. Live/connected mode must know its positions.
    broker_state_ok = True
    if mt5_broker:
        broker_state_ok = positions is not None
        if not broker_state_ok:
            notes.append("execution_blocked_positions_unknown")
    else:
        positions = []

    daily_pnl = 0.0
    if mt5_broker and broker_state_ok:
        pnl = mt5_broker.today_realized_pnl()
        if pnl is None:
            broker_state_ok = False
            notes.append("execution_blocked_daily_pnl_unknown")
        else:
            daily_pnl = float(pnl)
    open_risk = 0.0
    if mt5_broker and broker_state_ok:
        orisk = mt5_broker.open_risk_usd(positions)
        if orisk is None:
            broker_state_ok = False
            notes.append("execution_blocked_open_risk_unknown")
        else:
            open_risk = float(orisk)

    # Keep counts for both live and paper proposals inside this run.
    paper_positions = list(positions or [])
    daily_setups_out = []
    candidates = []
    executed = []
    rejected = []
    daily_bars_cache = {}
    intraday_cache = {}

    for symbol in cfg.SYMBOLS:
        try:
            bars, source = _get_daily_bars(symbol, now_utc, mt5_broker=mt5_broker)
            daily_bars_cache[symbol] = bars
        except Exception as exc:
            rejected.append({"symbol": symbol, "stage": "daily_data", "reason": "%s:%s" % (type(exc).__name__, exc)})
            continue
        setups = strategy.scan_daily_setups(symbol, bars)
        for setup in setups:
            setup_out = dict(setup)
            setup_out["source"] = source
            daily_setups_out.append(setup_out)

    # If the market is in a weekend or rollover closure, still report the scan,
    # but never fabricate entries.
    market_window_open = not (now_utc.weekday() >= 5 or _friday_close_window(now_utc) or _rollover_window(now_utc))

    for setup in sorted(daily_setups_out, key=lambda item: item["confidence"], reverse=True):
        symbol = setup["symbol"]
        side = setup["side"]
        entry_meta = {"symbol": symbol, "setup": setup["setup"], "side": side}
        if not market_window_open:
            rejected.append(dict(entry_meta, stage="session", reason="market_closed_or_rollover"))
            continue
        if float(equity) <= 0:
            rejected.append(dict(entry_meta, stage="account", reason="invalid_equity"))
            continue
        try:
            if symbol not in intraday_cache:
                intraday_cache[symbol] = _get_intraday_bars(symbol, now_utc, mt5_broker=mt5_broker)
            intraday, intraday_source = intraday_cache[symbol]
        except Exception as exc:
            rejected.append(dict(entry_meta, stage="intraday_data", reason="%s:%s" % (type(exc).__name__, exc)))
            continue
        if len(intraday) < 20:
            rejected.append(dict(entry_meta, stage="intraday_data", reason="too_few_bars"))
            continue
        trig = strategy.entry_trigger(symbol, side, intraday, now=now_utc)
        if not trig.get("triggered"):
            rejected.append(dict(entry_meta, stage="entry", reason=trig.get("reason", "not_triggered")))
            continue
        atr_val = strategy.atr_series(intraday, cfg.ATR_PERIOD)[-1]
        if atr_val is None or atr_val <= 0:
            rejected.append(dict(entry_meta, stage="atr", reason="atr_unavailable"))
            continue
        entry_price = float(trig["entry"])
        digits = None
        spread_pips = cfg.spec(symbol)["spread_pips"]
        if mt5_broker:
            sinfo = mt5_broker.symbol_info(symbol)
            if sinfo and sinfo.get("info") is not None and sinfo.get("tick") is not None:
                tick = sinfo["tick"]
                digits = int(getattr(sinfo["info"], "digits", cfg.spec(symbol)["digits"]) or cfg.spec(symbol)["digits"])
                live_spread = (float(tick.ask) - float(tick.bid)) / cfg.spec(symbol)["pip"]
                if live_spread >= 0:
                    spread_pips = live_spread
                if getattr(tick, "bid", 0) > 0 and getattr(tick, "ask", 0) > 0:
                    entry_price = (float(tick.bid) + float(tick.ask)) / 2.0
        try:
            plan = strategy.exit_plan(symbol, side, entry_price, atr_val, digits=digits)
        except Exception as exc:
            rejected.append(dict(entry_meta, stage="exit_plan", reason="%s:%s" % (type(exc).__name__, exc)))
            continue
        mc = strategy.monte_carlo(
            side,
            plan["entry"],
            plan["sl"],
            plan["tp"],
            intraday,
            horizon_bars=cfg.MC_HORIZON_BARS,
            replays=cfg.MC_REPLAYS,
            seed=cfg.MC_SEED,
            spread_pips=spread_pips,
            pip=plan["pip"],
        )
        if cfg.MC_GATE_ENABLED and (not mc.get("ok") or float(mc.get("p_target", 0.0)) < cfg.MC_MIN_PTARGET):
            rejected.append(dict(entry_meta, stage="time_machine", reason="mc_probability_below_gate", mc=mc))
            continue
        sizing = risk.position_size(equity, symbol, plan["entry"], plan["sl"])
        if not sizing.get("ok"):
            rejected.append(dict(entry_meta, stage="sizing", reason=sizing.get("reason"), sizing=sizing))
            continue
        symbol_positions = sum(1 for p in paper_positions if str(p.get("symbol", "")).upper() == cfg.mt5_symbol(symbol))
        allowed, reasons = risk.risk_gate(
            equity=equity,
            open_risk_usd=open_risk,
            positions_count=len(paper_positions),
            symbol_open_count=symbol_positions,
            daily_pnl_usd=daily_pnl,
            new_risk_usd=sizing["risk_usd"],
            rr=plan["rr"],
            spread_pips=spread_pips,
        )
        candidate = {
            "symbol": symbol,
            "side": side,
            "setup": setup["setup"],
            "confidence": setup["confidence"],
            "entry": plan["entry"],
            "sl": plan["sl"],
            "tp": plan["tp"],
            "stop_pips": plan["stop_pips"],
            "target_pips": plan["target_pips"],
            "rr": plan["rr"],
            "lots": sizing["lots"],
            "risk_usd": sizing["risk_usd"],
            "spread_pips": round(spread_pips, 3),
            "time_machine": mc,
            "source_daily": setup.get("source"),
            "source_intraday": intraday_source,
            "allowed": bool(allowed),
        }
        if not allowed:
            candidate["stage"] = "risk"
            candidate["reasons"] = reasons
            candidates.append(candidate)
            rejected.append(dict(entry_meta, stage="risk", reason=",".join(reasons)))
            continue
        if mt5_broker and not broker_state_ok:
            candidate["stage"] = "risk"
            candidate["reasons"] = ["broker_state_unknown"]
            candidates.append(candidate)
            rejected.append(dict(entry_meta, stage="risk", reason="broker_state_unknown"))
            continue
        if cfg.LIVE_ENABLED and mt5_broker:
            trade, why = mt5_broker.open_position(symbol, side, sizing["lots"], plan["sl"], plan["tp"])
            candidate["stage"] = "executed" if trade else "execution"
            candidate["execution_detail"] = why
            candidates.append(candidate)
            if trade:
                executed.append(dict(candidate, trade=trade))
                paper_positions.append(
                    {
                        "ticket": trade.get("order", 0),
                        "symbol": cfg.mt5_symbol(symbol),
                        "volume": sizing["lots"],
                        "sl": plan["sl"],
                        "price_open": plan["entry"],
                        "time": now_ts,
                    }
                )
                open_risk += sizing["risk_usd"]
            else:
                rejected.append(dict(entry_meta, stage="execution", reason=why))
        else:
            candidate["stage"] = "paper_proposal" if not cfg.LIVE_ENABLED else "dry_run_live_flag"
            candidates.append(candidate)
            paper_positions.append(
                {
                    "ticket": 0,
                    "symbol": cfg.mt5_symbol(symbol),
                    "volume": sizing["lots"],
                    "sl": plan["sl"],
                    "price_open": plan["entry"],
                    "time": now_ts,
                }
            )
            open_risk += sizing["risk_usd"]

    report = {
        "ts": _iso(now_utc),
        "mode": "live" if cfg.LIVE_ENABLED else "paper",
        "mt5_connected": bool(connected),
        "live_enabled": bool(cfg.LIVE_ENABLED),
        "demo_only": bool(cfg.DEMO_ONLY),
        "account": account,
        "equity": round(float(equity), 2),
        "positions": positions or [],
        "positions_count": len(positions or []),
        "daily_realized_pnl": round(float(daily_pnl), 2),
        "open_risk_usd": round(float(open_risk), 4),
        "closed": closed,
        "daily_setups": daily_setups_out,
        "candidates": candidates,
        "executed": executed,
        "rejected": rejected,
        "notes": notes,
        "settings": {
            "symbols": cfg.SYMBOLS,
            "risk_per_trade": cfg.RISK_PER_TRADE,
            "max_total_risk": cfg.MAX_TOTAL_RISK,
            "max_daily_loss": cfg.MAX_DAILY_LOSS,
            "max_lot": cfg.MAX_LOT,
            "min_lot": cfg.MIN_LOT,
            "sl_atr_mult": cfg.SL_ATR_MULT,
            "tp_r_mult": cfg.TP_R_MULT,
            "min_rr": cfg.MIN_RR,
            "max_spread_pips": cfg.MAX_SPREAD_PIPS,
            "max_hold_hours": cfg.MAX_HOLD_HOURS,
            "or_minutes": cfg.OR_MINUTES,
            "entry_window_london": [cfg.ENTRY_START_HOUR, cfg.ENTRY_END_HOUR],
            "mc_gate": cfg.MC_GATE_ENABLED,
            "mc_min_ptarget": cfg.MC_MIN_PTARGET,
        },
    }
    if write_output:
        out_dir = os.environ.get("FOREX_OUTPUT_DIR", "data")
        _atomic_write(os.path.join(out_dir, "forex_run.json"), report)
        signals_path = os.path.join(out_dir, "forex_signals.jsonl")
        os.makedirs(out_dir, exist_ok=True)
        with open(signals_path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps({
                "ts": report["ts"], "mode": report["mode"], "connected": report["mt5_connected"],
                "candidates": report["candidates"], "executed": report["executed"],
                "rejected_count": len(report["rejected"]),
            }, ensure_ascii=False) + "\n")
    return report
