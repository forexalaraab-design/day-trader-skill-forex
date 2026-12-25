"""MetaTrader 5 adapter for the forex day-trader.

The module imports MetaTrader5 lazily so the scanner and tests can run on
Linux without the Windows-only package. Every execution path is guarded by
explicit configuration, a direct broker position check, risk limits and
order_check before order_send.
"""
from __future__ import annotations

import importlib
import math
import os
import time
from datetime import datetime, timezone

from . import config as cfg
from . import risk

MAGIC = 20261102
TF_MAP = {"1m": "TIMEFRAME_M1", "5m": "TIMEFRAME_M5", "15m": "TIMEFRAME_M15", "30m": "TIMEFRAME_M30", "1h": "TIMEFRAME_H1", "1d": "TIMEFRAME_D1"}
COUNT_MAP = {"1d": 220, "1h": 300, "15m": 400, "30m": 400, "5m": 300, "1m": 300}


def _now_ts():
    return int(time.time())


class MT5Broker:
    def __init__(self):
        self.mt5 = None
        self.account_cache = None

    # ---------------------------------------------------------- connection
    def connect(self, retries=2, delay=2.0):
        try:
            mt5 = importlib.import_module("MetaTrader5")
        except Exception as exc:
            return False, "MetaTrader5_unavailable:%s" % type(exc).__name__
        self.mt5 = mt5
        path = os.environ.get("MT5_TERMINAL_PATH") or os.environ.get("MT5_PATH") or ""
        login_raw = os.environ.get("MT5_LOGIN", "0").strip() or "0"
        try:
            login = int(login_raw)
        except ValueError:
            login = 0
        password = os.environ.get("MT5_PASSWORD", "")
        server = os.environ.get("MT5_SERVER", "")
        last = "no attempt"
        for _ in range(max(1, int(retries))):
            try:
                if mt5.terminal_info() is None:
                    kwargs = {}
                    if login:
                        kwargs.update(login=login, password=password, server=server)
                    if path and os.path.exists(path):
                        ok = mt5.initialize(path, **kwargs)
                    else:
                        ok = mt5.initialize(**kwargs)
                    if not ok:
                        last = "initialize_failed:%s" % (mt5.last_error(),)
                        time.sleep(delay)
                        continue
                acc = mt5.account_info()
                if acc is None or (login and int(getattr(acc, "login", 0)) != login):
                    if login:
                        ok = mt5.login(login, password, server)
                        if not ok:
                            last = "login_failed:%s" % (mt5.last_error(),)
                            time.sleep(delay)
                            continue
                        acc = mt5.account_info()
                if acc is None:
                    last = "account_info_none"
                    time.sleep(delay)
                    continue
                self.account_cache = acc
                return True, "connected"
            except Exception as exc:
                last = "%s:%s" % (type(exc).__name__, exc)
                time.sleep(delay)
        return False, last

    def shutdown(self):
        if self.mt5 is not None:
            try:
                self.mt5.shutdown()
            except Exception:
                pass

    def account(self):
        if self.mt5 is None:
            return None
        try:
            acc = self.mt5.account_info()
            if acc is None:
                return None
            return {
                "login": int(getattr(acc, "login", 0) or 0),
                "trade_mode": int(getattr(acc, "trade_mode", -1)),
                "equity": float(getattr(acc, "equity", 0.0) or 0.0),
                "balance": float(getattr(acc, "balance", 0.0) or 0.0),
                "currency": str(getattr(acc, "currency", "") or ""),
                "server": str(getattr(acc, "server", "") or ""),
                "trade_allowed": bool(getattr(acc, "trade_allowed", False)),
            }
        except Exception:
            return None

    def is_demo(self):
        acc = self.account()
        return bool(acc and acc["trade_mode"] == 0)

    # ---------------------------------------------------------- data
    def _tf(self, interval):
        name = TF_MAP.get(interval)
        if not name:
            raise ValueError("unsupported MT5 interval: %s" % interval)
        return getattr(self.mt5, name)

    def symbol_info(self, symbol, raw=False):
        sym = symbol.upper() if raw else cfg.mt5_symbol(symbol)
        try:
            self.mt5.symbol_select(sym, True)
            info = self.mt5.symbol_info(sym)
            if info is None:
                return None
            tick = self.mt5.symbol_info_tick(sym)
            return {"info": info, "tick": tick, "symbol": sym}
        except Exception:
            return None

    def rates(self, symbol, interval="15m", count=None):
        if self.mt5 is None:
            return []
        sym = cfg.mt5_symbol(symbol)
        try:
            self.mt5.symbol_select(sym, True)
            tf = self._tf(interval)
            n = int(count or COUNT_MAP.get(interval, 300))
            rates = self.mt5.copy_rates_from_pos(sym, tf, 0, n)
            if rates is None or len(rates) == 0:
                return []
            now_ts = _now_ts()
            step = {"1m": 60, "5m": 300, "15m": 900, "30m": 1800, "1h": 3600, "1d": 86400}.get(interval, 900)
            out = []
            for row in rates:
                ts = int(row["time"])
                if interval == "1d":
                    if datetime.fromtimestamp(ts, timezone.utc).date() >= datetime.fromtimestamp(now_ts, timezone.utc).date():
                        continue
                elif ts + step > now_ts:
                    continue
                out.append(
                    {
                        "time": ts,
                        "open": float(row["open"]),
                        "high": float(row["high"]),
                        "low": float(row["low"]),
                        "close": float(row["close"]),
                        "volume": float(row["tick_volume"]) if "tick_volume" in row.dtype.names else 0.0,
                    }
                )
            out.sort(key=lambda b: b["time"])
            return out
        except Exception:
            return []

    # ---------------------------------------------------------- positions
    def positions(self):
        """Return list of live positions, or None when the broker state is unknown."""
        if self.mt5 is None:
            return None
        try:
            raw = self.mt5.positions_get()
            if raw is None:
                return None
            out = []
            for p in raw:
                out.append(
                    {
                        "ticket": int(getattr(p, "ticket", 0) or 0),
                        "symbol": str(getattr(p, "symbol", "") or "").upper(),
                        "type": int(getattr(p, "type", -1)),
                        "volume": float(getattr(p, "volume", 0.0) or 0.0),
                        "price_open": float(getattr(p, "price_open", 0.0) or 0.0),
                        "sl": float(getattr(p, "sl", 0.0) or 0.0),
                        "tp": float(getattr(p, "tp", 0.0) or 0.0),
                        "time": int(getattr(p, "time", 0) or 0),
                        "profit": float(getattr(p, "profit", 0.0) or 0.0),
                        "swap": float(getattr(p, "swap", 0.0) or 0.0),
                        "magic": int(getattr(p, "magic", 0) or 0),
                    }
                )
            return out
        except Exception:
            return None

    def _per_price(self, symbol, raw=False):
        if self.mt5 is None:
            return None
        info = self.symbol_info(symbol, raw=raw)
        if not info or info["info"] is None:
            return None
        si = info["info"]
        try:
            tick_size = float(getattr(si, "trade_tick_size", 0.0) or 0.0)
            tick_value = float(getattr(si, "trade_tick_value", 0.0) or 0.0)
            if tick_size > 0 and tick_value > 0:
                return tick_value / tick_size
        except Exception:
            pass
        try:
            plan_symbol = symbol if not raw else symbol.upper()
            return risk.pip_value_per_lot(plan_symbol, float(getattr(si, "bid", 1.0) or 1.0)) / cfg.spec(plan_symbol)["pip"]
        except Exception:
            return None

    def open_risk_usd(self, positions=None):
        pos = self.positions() if positions is None else positions
        if pos is None:
            return None
        total = 0.0
        for p in pos:
            if p.get("sl", 0.0) <= 0:
                return None
            per_price = self._per_price(p["symbol"], raw=True)
            if per_price is None:
                return None
            total += abs(p["price_open"] - p["sl"]) * per_price * p["volume"]
        return round(total, 4)

    def today_realized_pnl(self):
        if self.mt5 is None:
            return None
        now = datetime.now(timezone.utc)
        start = datetime(now.year, now.month, now.day, tzinfo=timezone.utc)
        try:
            deals = self.mt5.history_deals_get(start, now)
            if deals is None:
                return None
            total = 0.0
            for d in deals:
                entry = int(getattr(d, "entry", 0) or 0)
                if entry in (1, 2, 3):
                    total += float(getattr(d, "profit", 0.0) or 0.0)
                    total += float(getattr(d, "swap", 0.0) or 0.0)
                    total += float(getattr(d, "commission", 0.0) or 0.0)
            return round(total, 2)
        except Exception:
            return None

    # ---------------------------------------------------------- execution
    def _accepted_codes(self):
        return {
            0,
            int(getattr(self.mt5, "TRADE_RETCODE_DONE", 10009)),
            int(getattr(self.mt5, "TRADE_RETCODE_PLACED", 10008)),
        }

    def open_position(self, symbol, side, lots, sl, tp):
        """Open a market position with mandatory SL/TP and order_check. Fail closed."""
        if self.mt5 is None:
            return None, "no_mt5"
        if not cfg.LIVE_ENABLED:
            return None, "live_disabled"
        acc = self.account()
        if acc is None:
            return None, "account_unknown"
        if str(acc.get("currency", "")).upper() != "USD":
            return None, "unsupported_account_currency"
        if cfg.DEMO_ONLY and int(acc.get("trade_mode", -1)) != 0:
            return None, "live_account_blocked_demo_only"
        if not acc.get("trade_allowed", False):
            return None, "trade_not_allowed"
        side = side.upper()
        if side not in ("BUY", "SELL"):
            return None, "invalid_side"
        lots = float(lots)
        if lots <= 0 or lots > cfg.MAX_LOT + 1e-9:
            return None, "lot_limit"
        data = self.symbol_info(symbol)
        if not data or data["info"] is None or data["tick"] is None:
            return None, "symbol_or_tick_missing"
        si, tick, mt5_sym = data["info"], data["tick"], data["symbol"]
        positions = self.positions()
        if positions is None:
            return None, "positions_unknown"
        def _same_symbol(a, b):
            a, b = str(a).upper(), str(b).upper()
            return a == b or a.startswith(b + ".") or a.startswith(b + "_") or b.startswith(a + ".") or b.startswith(a + "_")
        if any(_same_symbol(p["symbol"], mt5_sym) for p in positions):
            return None, "same_symbol_position_open"
        if len(positions) >= cfg.MAX_POSITIONS:
            return None, "max_positions"
        price = float(tick.ask if side == "BUY" else tick.bid)
        sl, tp = float(sl), float(tp)
        spread_pips = (float(tick.ask) - float(tick.bid)) / cfg.spec(symbol)["pip"]
        if spread_pips > cfg.MAX_SPREAD_PIPS:
            return None, "spread_too_wide:%.2f" % spread_pips
        digits = int(getattr(si, "digits", 0) or cfg.spec(symbol)["digits"])
        point = float(getattr(si, "point", 0.0) or 0.0)
        stops = max(float(getattr(si, "trade_stops_level", 0) or 0), float(getattr(si, "trade_freeze_level", 0) or 0)) * point
        if not all(math.isfinite(v) and v > 0 for v in (price, sl, tp)):
            return None, "non_finite_price_or_stops"
        if side == "BUY" and not (sl < price < tp):
            return None, "bad_stops_buy"
        if side == "SELL" and not (sl > price > tp):
            return None, "bad_stops_sell"
        if stops > 0 and (abs(price - sl) < stops or abs(tp - price) < stops):
            return None, "stops_too_close"
        volume_min = float(getattr(si, "volume_min", cfg.MIN_LOT) or cfg.MIN_LOT)
        if lots + 1e-12 < volume_min:
            return None, "below_volume_min"
        per_price = self._per_price(symbol)
        if per_price is None:
            return None, "tick_value_unknown"
        loss = abs(price - sl) * per_price * lots
        budget = cfg.RISK_PER_TRADE * float(acc["equity"])
        if loss > budget + 1e-6:
            return None, "risk_over_budget:%.2f>%.2f" % (loss, budget)
        open_risk = self.open_risk_usd(positions)
        if open_risk is None or open_risk + loss > cfg.MAX_TOTAL_RISK * float(acc["equity"]) + 1e-6:
            return None, "total_risk_limit_or_unknown"
        day_pnl = self.today_realized_pnl()
        if day_pnl is None:
            return None, "daily_pnl_unknown"
        if day_pnl <= -cfg.MAX_DAILY_LOSS * float(acc["equity"]) + 1e-9:
            return None, "daily_loss_limit"
        order_type = self.mt5.ORDER_TYPE_BUY if side == "BUY" else self.mt5.ORDER_TYPE_SELL
        request = {
            "action": self.mt5.TRADE_ACTION_DEAL,
            "symbol": mt5_sym,
            "volume": lots,
            "type": order_type,
            "price": round(price, digits),
            "sl": round(sl, digits),
            "tp": round(tp, digits),
            "deviation": 10,
            "magic": MAGIC,
            "comment": "",
            "type_time": self.mt5.ORDER_TIME_GTC,
        }
        try:
            check = self.mt5.order_check(request)
        except Exception as exc:
            return None, "order_check_error:%s" % type(exc).__name__
        if check is None:
            return None, "order_check_none:%s" % (self.mt5.last_error(),)
        if int(getattr(check, "retcode", -1)) not in self._accepted_codes():
            return None, "order_check_rejected:%s:%s" % (getattr(check, "retcode", -1), getattr(check, "comment", ""))
        try:
            result = self.mt5.order_send(request)
        except Exception as exc:
            return None, "order_send_error:%s" % type(exc).__name__
        if result is None:
            return None, "order_send_none:%s" % (self.mt5.last_error(),)
        if int(getattr(result, "retcode", -1)) != int(getattr(self.mt5, "TRADE_RETCODE_DONE", 10009)):
            return None, "order_rejected:%s:%s" % (getattr(result, "retcode", -1), getattr(result, "comment", ""))
        return {
            "order": int(getattr(result, "order", 0) or 0),
            "deal": int(getattr(result, "deal", 0) or 0),
            "volume": float(getattr(result, "volume", lots) or lots),
            "price": float(getattr(result, "price", price) or price),
            "symbol": symbol.upper(),
            "side": side,
            "sl": round(sl, digits),
            "tp": round(tp, digits),
        }, "ok"

    def close_position(self, ticket, reason="time_exit"):
        if self.mt5 is None:
            return False, "no_mt5"
        positions = self.positions()
        if positions is None:
            return False, "positions_unknown"
        pos = next((p for p in positions if p["ticket"] == int(ticket)), None)
        if pos is None:
            return False, "position_not_found"
        data = self.symbol_info(pos["symbol"], raw=True)
        if not data or data["tick"] is None:
            return False, "tick_missing"
        tick = data["tick"]
        close_type = self.mt5.ORDER_TYPE_SELL if pos["type"] == int(getattr(self.mt5, "POSITION_TYPE_BUY", 0)) else self.mt5.ORDER_TYPE_BUY
        price = float(tick.bid if close_type == self.mt5.ORDER_TYPE_SELL else tick.ask)
        digits = int(getattr(data["info"], "digits", 5) or 5)
        request = {
            "action": self.mt5.TRADE_ACTION_DEAL,
            "symbol": pos["symbol"],
            "volume": pos["volume"],
            "type": close_type,
            "position": pos["ticket"],
            "price": round(price, digits),
            "deviation": 10,
            "magic": MAGIC,
            "comment": "",
            "type_time": self.mt5.ORDER_TIME_GTC,
        }
        try:
            result = self.mt5.order_send(request)
        except Exception as exc:
            return False, "close_error:%s" % type(exc).__name__
        if result is None:
            return False, "close_none"
        if int(getattr(result, "retcode", -1)) != int(getattr(self.mt5, "TRADE_RETCODE_DONE", 10009)):
            return False, "close_rejected:%s:%s" % (getattr(result, "retcode", -1), getattr(result, "comment", ""))
        return True, "closed:%s" % reason
