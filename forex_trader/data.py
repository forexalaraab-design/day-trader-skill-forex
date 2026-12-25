"""Market-data readers for forex: Yahoo Finance charts and optional MT5 bars.

Bars are dicts: {"time": unix_seconds, "open": float, "high": float,
"low": float, "close": float, "volume": float}. Only completed bars are
returned; the currently forming bar is dropped.
"""
from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone

from . import config

USER_AGENT = "Mozilla/5.0 (compatible; forex-day-trader/0.1)"
YAHOO_HOSTS = (
    "https://query2.finance.yahoo.com",
    "https://query1.finance.yahoo.com",
)
INTERVAL_SECONDS = {
    "1m": 60,
    "2m": 120,
    "5m": 300,
    "15m": 900,
    "30m": 1800,
    "60m": 3600,
    "1h": 3600,
    "1d": 86400,
}


class DataError(Exception):
    pass


def interval_seconds(interval):
    if interval not in INTERVAL_SECONDS:
        raise DataError("unsupported interval: %s" % interval)
    return INTERVAL_SECONDS[interval]


def _get(url, timeout=20):
    req = urllib.request.Request(
        url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"}
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", "replace")


def fetch_yahoo_chart(
    symbol,
    interval="1d",
    range_="6mo",
    now=None,
    timeout=20,
    retries=2,
    pause=0.5,
):
    """Fetch chart JSON from Yahoo and return completed OHLC bars."""
    sym = config.yahoo_symbol(symbol)
    path = (
        "/v8/finance/chart/%s?interval=%s&range=%s&includePrePost=false"
        % (sym, interval, range_)
    )
    last_err = None
    for attempt in range(max(1, retries)):
        for host in YAHOO_HOSTS:
            try:
                text = _get(host + path, timeout=timeout)
                return parse_yahoo_chart(
                    json.loads(text), interval=interval, now=now, expected_symbol=sym
                )
            except urllib.error.HTTPError as exc:
                last_err = "HTTP %s" % exc.code
                try:
                    exc.close()
                except Exception:
                    pass
                if exc.code not in (429, 500, 502, 503, 504):
                    raise DataError("Yahoo %s for %s" % (last_err, sym))
            except Exception as exc:
                last_err = "%s: %s" % (type(exc).__name__, exc)
        if attempt + 1 < retries:
            time.sleep(pause)
    raise DataError("Yahoo unavailable for %s (%s)" % (sym, last_err))


def parse_yahoo_chart(payload, interval="1d", now=None, expected_symbol=None):
    chart = (payload or {}).get("chart") or {}
    if chart.get("error"):
        raise DataError(str(chart["error"].get("description") or chart["error"]))
    results = chart.get("result") or []
    if not results:
        raise DataError("Yahoo returned no chart result")
    res = results[0]
    meta = res.get("meta") or {}
    if expected_symbol and meta.get("symbol"):
        # Yahoo may return a different case or suffix; keep comparison lenient.
        if str(meta["symbol"]).upper() != str(expected_symbol).upper():
            raise DataError(
                "Yahoo symbol mismatch: %s != %s" % (meta.get("symbol"), expected_symbol)
            )
    timestamps = res.get("timestamp") or []
    quotes = ((res.get("indicators") or {}).get("quote") or [{}])[0]
    opens = quotes.get("open") or []
    highs = quotes.get("high") or []
    lows = quotes.get("low") or []
    closes = quotes.get("close") or []
    volumes = quotes.get("volume") or []
    now_ts = (
        int(now.timestamp()) if isinstance(now, datetime) else int(now or time.time())
    )
    step = interval_seconds(interval)
    bars = []
    for i, ts in enumerate(timestamps):
        try:
            o = opens[i] if i < len(opens) else None
            h = highs[i] if i < len(highs) else None
            l = lows[i] if i < len(lows) else None
            c = closes[i] if i < len(closes) else None
            if o is None or h is None or l is None or c is None:
                continue
            o, h, l, c = float(o), float(h), float(l), float(c)
            if min(o, h, l, c) <= 0 or h < l:
                continue
            ts_i = int(ts)
            if interval != "1d" and ts_i + step > now_ts:
                continue
            # Daily: drop today's forming daily bar when its date is today's UTC date.
            if interval == "1d":
                day = datetime.fromtimestamp(ts_i, timezone.utc).date()
                today = datetime.fromtimestamp(now_ts, timezone.utc).date()
                if day >= today:
                    continue
            vol = None
            if i < len(volumes):
                vol = volumes[i]
            bars.append(
                {
                    "time": ts_i,
                    "open": o,
                    "high": h,
                    "low": l,
                    "close": c,
                    "volume": float(vol) if vol is not None else 0.0,
                }
            )
        except (IndexError, TypeError, ValueError):
            continue
    # Deduplicate by timestamp, keeping the latest copy.
    by_ts = {b["time"]: b for b in bars}
    bars = [by_ts[t] for t in sorted(by_ts)]
    if not bars:
        raise DataError("Yahoo returned no usable completed bars")
    return bars


def fetch_forex_bars(
    symbol,
    interval="1d",
    range_="6mo",
    now=None,
    mt5_broker=None,
    yahoo_fallback=True,
):
    """Preferred data source: MT5 when connected, otherwise Yahoo."""
    if mt5_broker is not None:
        try:
            bars = mt5_broker.rates(symbol, interval)
            if bars:
                return bars, "mt5"
        except Exception:
            pass
    if yahoo_fallback:
        return fetch_yahoo_chart(symbol, interval=interval, range_=range_, now=now), "yahoo"
    raise DataError("no data source available for %s" % symbol)
