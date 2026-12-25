import math
import unittest
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest import mock
from zoneinfo import ZoneInfo

from forex_trader import broker as broker_mod
from forex_trader import config, data, risk, runner, strategy

LONDON = ZoneInfo("Europe/London")


def _ts(y, m, d, hh, mm):
    return int(datetime(y, m, d, hh, mm, tzinfo=timezone.utc).timestamp())


class Indicators(unittest.TestCase):
    def test_sma_rsi_atr_smoke(self):
        closes = [1.0 + i * 0.01 for i in range(30)]
        self.assertEqual(strategy.sma(closes, 5)[-1], sum(closes[-5:]) / 5)
        r = strategy.rsi(closes, 14)
        self.assertIsNotNone(r[-1])
        self.assertGreater(r[-1], 70)
        bars = [
            {"time": i * 900, "open": c, "high": c + 0.002, "low": c - 0.002, "close": c, "volume": 0}
            for i, c in enumerate(closes)
        ]
        a = strategy.atr_series(bars, 14)
        self.assertIsNotNone(a[-1])
        self.assertGreater(a[-1], 0)


class DailyScanner(unittest.TestCase):
    def _bars(self, start, step, n=80):
        return [
            {
                "time": i * 86400,
                "open": start + i * step,
                "high": start + i * step + abs(step) * 0.5 + 0.002,
                "low": start + i * step - abs(step) * 0.5 - 0.002,
                "close": start + i * step,
                "volume": 1000,
            }
            for i in range(n)
        ]

    def test_uptrend_breakout_is_buy(self):
        setups = strategy.scan_daily_setups("EURUSD", self._bars(1.05, 0.001))
        self.assertTrue(setups)
        self.assertEqual(setups[0]["side"], "BUY")
        self.assertEqual(setups[0]["setup"], "breakout_20d")

    def test_downtrend_breakout_is_sell(self):
        setups = strategy.scan_daily_setups("EURUSD", self._bars(1.20, -0.001))
        self.assertTrue(setups)
        self.assertEqual(setups[0]["side"], "SELL")
        self.assertEqual(setups[0]["setup"], "breakout_20d")


class EntryAndExit(unittest.TestCase):
    def _intraday(self, breakout=True):
        # 2026-10-19 is Monday; London is BST (UTC+1) until 2026-10-25.
        rows = [
            (8, 0, 1.0990, 1.1000, 1.0980, 1.0995),
            (8, 15, 1.0995, 1.1005, 1.0985, 1.0998),
            (8, 30, 1.0998, 1.1003, 1.0988, 1.1000),
            (8, 45, 1.1000, 1.1012, 1.0995, 1.1010 if breakout else 1.0990),
        ]
        out = []
        for h, m, o, hh, ll, c in rows:
            local = datetime(2026, 10, 19, h, m, tzinfo=LONDON)
            out.append(
                {
                    "time": int(local.timestamp()),
                    "open": o,
                    "high": hh,
                    "low": ll,
                    "close": c,
                    "volume": 100,
                }
            )
        return out

    def test_london_orb_buy_trigger(self):
        now = datetime(2026, 10, 19, 9, 1, tzinfo=LONDON)
        res = strategy.entry_trigger("EURUSD", "BUY", self._intraday(True), now=now)
        self.assertTrue(res["triggered"], res)
        self.assertAlmostEqual(res["or_high"], 1.1005)
        self.assertAlmostEqual(res["or_low"], 1.0980)
        self.assertFalse(
            strategy.entry_trigger("EURUSD", "BUY", self._intraday(False), now=now)["triggered"]
        )

    def test_weekend_and_window_closed(self):
        sat = datetime(2026, 10, 17, 9, 0, tzinfo=timezone.utc)
        self.assertFalse(strategy.entry_trigger("EURUSD", "BUY", self._intraday(True), now=sat)["triggered"])
        late = datetime(2026, 10, 19, 18, 0, tzinfo=LONDON)
        res = strategy.entry_trigger("EURUSD", "BUY", self._intraday(True), now=late)
        self.assertFalse(res["triggered"])
        self.assertIn(res["reason"], ("entry_window_closed", "trigger_bar_stale"))

    def test_exit_plan_long_and_short(self):
        plan = strategy.exit_plan("EURUSD", "BUY", 1.10000, 0.0008)
        self.assertLess(plan["sl"], plan["entry"])
        self.assertGreater(plan["tp"], plan["entry"])
        self.assertAlmostEqual(plan["rr"], 1.5, places=2)
        plan = strategy.exit_plan("USDJPY", "SELL", 150.000, 0.10)
        self.assertGreater(plan["sl"], plan["entry"])
        self.assertLess(plan["tp"], plan["entry"])
        self.assertAlmostEqual(plan["rr"], 1.5, places=2)

    def test_monte_carlo_deterministic(self):
        bars = self._intraday(True) + [
            {"time": 1000 + i * 900, "open": 1.1 + i * 0.0001, "high": 1.1 + i * 0.0001 + 0.0005,
             "low": 1.1 + i * 0.0001 - 0.0005, "close": 1.1 + i * 0.0001 + 0.0002, "volume": 10}
            for i in range(25)
        ]
        a = strategy.monte_carlo("BUY", 1.1, 1.098, 1.103, bars, replays=200, seed=7)
        b = strategy.monte_carlo("BUY", 1.1, 1.098, 1.103, bars, replays=200, seed=7)
        self.assertEqual(a, b)
        self.assertTrue(a["ok"])
        self.assertAlmostEqual(a["p_target"] + a["p_stop"] + a["p_timeout"], 1.0, places=3)


class RiskRules(unittest.TestCase):
    def test_pip_value_and_sizing(self):
        self.assertAlmostEqual(risk.pip_value_per_lot("EURUSD", 1.1), 10.0)
        self.assertAlmostEqual(risk.pip_value_per_lot("USDJPY", 150.0), 1000.0 / 150.0, places=4)
        res = risk.position_size(300, "EURUSD", 1.1000, 1.0990)
        self.assertTrue(res["ok"], res)
        self.assertLessEqual(res["lots"], 0.01)
        self.assertLessEqual(res["risk_usd"], 3.0)

    def test_min_lot_does_not_force_over_budget(self):
        res = risk.position_size(50, "EURUSD", 1.1000, 1.0970)
        self.assertFalse(res["ok"])
        self.assertEqual(res["lots"], 0.0)
        self.assertEqual(res["reason"], "min_lot_exceeds_risk_budget")

    def test_one_position_per_symbol_and_loss_limit(self):
        ok, reasons = risk.risk_gate(
            equity=300, open_risk_usd=0, positions_count=0, symbol_open_count=1,
            daily_pnl_usd=0, new_risk_usd=1, rr=1.5, spread_pips=0.8,
        )
        self.assertFalse(ok)
        self.assertIn("same_symbol_position_open", reasons)
        ok, reasons = risk.risk_gate(
            equity=300, open_risk_usd=0, positions_count=0, symbol_open_count=0,
            daily_pnl_usd=-9.0, new_risk_usd=1, rr=1.5, spread_pips=0.8,
        )
        self.assertFalse(ok)
        self.assertIn("daily_loss_limit", reasons)


class RunnerPaper(unittest.TestCase):
    def test_paper_cycle_proposes_but_never_executes(self):
        daily = [
            {"time": i * 86400, "open": 1.05 + i * 0.001, "high": 1.05 + i * 0.001 + 0.002,
             "low": 1.05 + i * 0.001 - 0.002, "close": 1.05 + i * 0.001, "volume": 100}
            for i in range(70)
        ]
        rows = [
            (8, 0, 1.0990, 1.1000, 1.0980, 1.0995),
            (8, 15, 1.0995, 1.1005, 1.0985, 1.0998),
            (8, 30, 1.0998, 1.1003, 1.0988, 1.1000),
            (8, 45, 1.1000, 1.1012, 1.0995, 1.1010),
        ]
        intraday = []
        for h, m, o, hh, ll, c in rows:
            local = datetime(2026, 10, 19, h, m, tzinfo=LONDON)
            intraday.append({"time": int(local.timestamp()), "open": o, "high": hh, "low": ll, "close": c, "volume": 100})
        # Add enough history for the Monte Carlo pool.
        for i in range(30):
            intraday.append(
                {"time": int(datetime(2026, 10, 18, 0, 0, tzinfo=timezone.utc).timestamp()) + i * 900,
                 "open": 1.099 + i * 0.00005, "high": 1.1 + i * 0.00005,
                 "low": 1.098 + i * 0.00005, "close": 1.0995 + i * 0.00005, "volume": 50}
            )
        intraday.sort(key=lambda b: b["time"])
        now = datetime(2026, 10, 19, 9, 1, tzinfo=LONDON)
        with mock.patch.object(runner, "_get_daily_bars", lambda s, n, mt5_broker=None: (daily, "fake")), \
             mock.patch.object(runner, "_get_intraday_bars", lambda s, n, mt5_broker=None: (intraday, "fake")), \
             mock.patch.object(runner.cfg, "MC_GATE_ENABLED", False):
            report = runner.run_cycle(now=now, broker=None, write_output=False, connect=False)
        self.assertFalse(report["mt5_connected"])
        self.assertEqual(report["executed"], [])
        # At least one paper proposal should be generated for the synthetic breakout.
        self.assertTrue(any(c["stage"].startswith("paper") or c["stage"] == "dry_run_live_flag" for c in report["candidates"]), report["candidates"])


class FakeMT5:
    TRADE_ACTION_DEAL = 1
    ORDER_TYPE_BUY = 0
    ORDER_TYPE_SELL = 1
    ORDER_TIME_GTC = 0
    TRADE_RETCODE_DONE = 10009
    TRADE_RETCODE_PLACED = 10008
    POSITION_TYPE_BUY = 0

    def __init__(self, trade_mode=0, existing=()):
        self.trade_mode = trade_mode
        self.existing = list(existing)
        self.calls = []
        self.check_result = SimpleNamespace(retcode=0, comment="Done")
        self.send_result = SimpleNamespace(retcode=10009, comment="Done", order=10, deal=11, volume=0.01, price=1.1001)

    def account_info(self):
        return SimpleNamespace(login=548821, trade_mode=self.trade_mode, equity=300.0, balance=300.0,
                               currency="USD", server="FusionMarkets-Demo", trade_allowed=True)

    def symbol_select(self, sym, flag):
        return True

    def symbol_info(self, sym):
        return SimpleNamespace(digits=5, point=0.0001, trade_stops_level=0, trade_freeze_level=0,
                               volume_min=0.01, volume_max=100.0, volume_step=0.01,
                               trade_tick_size=0.0001, trade_tick_value=1.0)

    def symbol_info_tick(self, sym):
        return SimpleNamespace(bid=1.1000, ask=1.1002)

    def positions_get(self):
        return tuple(self.existing)

    def history_deals_get(self, start, end):
        return ()

    def order_check(self, request):
        self.calls.append(("check", dict(request)))
        return self.check_result

    def order_send(self, request):
        self.calls.append(("send", dict(request)))
        return self.send_result

    def last_error(self):
        return (1, "Success")


class BrokerGuards(unittest.TestCase):
    def _broker(self, **kwargs):
        b = broker_mod.MT5Broker()
        b.mt5 = FakeMT5(**kwargs)
        return b

    def test_live_disabled_blocks_send(self):
        b = self._broker()
        with mock.patch.object(broker_mod.cfg, "LIVE_ENABLED", False):
            trade, why = b.open_position("EURUSD", "BUY", 0.01, 1.098, 1.104)
        self.assertIsNone(trade)
        self.assertEqual(why, "live_disabled")
        self.assertEqual(b.mt5.calls, [])

    def test_demo_only_blocks_non_demo(self):
        b = self._broker(trade_mode=2)
        with mock.patch.object(broker_mod.cfg, "LIVE_ENABLED", True), \
             mock.patch.object(broker_mod.cfg, "DEMO_ONLY", True):
            trade, why = b.open_position("EURUSD", "BUY", 0.01, 1.098, 1.104)
        self.assertIsNone(trade)
        self.assertEqual(why, "live_account_blocked_demo_only")

    def test_order_check_rejection_blocks_send(self):
        b = self._broker()
        b.mt5.check_result = SimpleNamespace(retcode=10016, comment="Invalid stops")
        with mock.patch.object(broker_mod.cfg, "LIVE_ENABLED", True), \
             mock.patch.object(broker_mod.cfg, "DEMO_ONLY", True):
            trade, why = b.open_position("EURUSD", "BUY", 0.01, 1.098, 1.104)
        self.assertIsNone(trade)
        self.assertIn("order_check_rejected", why)
        self.assertFalse(any(c[0] == "send" for c in b.mt5.calls))

    def test_accepted_order_checks_then_sends(self):
        b = self._broker()
        with mock.patch.object(broker_mod.cfg, "LIVE_ENABLED", True), \
             mock.patch.object(broker_mod.cfg, "DEMO_ONLY", True):
            trade, why = b.open_position("EURUSD", "BUY", 0.01, 1.098, 1.104)
        self.assertEqual(why, "ok")
        self.assertIsNotNone(trade)
        self.assertEqual([c[0] for c in b.mt5.calls], ["check", "send"])
        req = b.mt5.calls[-1][1]
        self.assertEqual(req["comment"], "")
        self.assertLess(req["sl"], req["tp"])

    def test_same_symbol_position_blocks(self):
        pos = SimpleNamespace(ticket=1, symbol="EURUSD", type=0, volume=0.01, price_open=1.1,
                              sl=1.098, tp=1.104, time=0, profit=0.0, swap=0.0, magic=20261102)
        b = self._broker(existing=[pos])
        with mock.patch.object(broker_mod.cfg, "LIVE_ENABLED", True), \
             mock.patch.object(broker_mod.cfg, "DEMO_ONLY", True):
            trade, why = b.open_position("EURUSD", "BUY", 0.01, 1.098, 1.104)
        self.assertIsNone(trade)
        self.assertEqual(why, "same_symbol_position_open")
        self.assertEqual(b.mt5.calls, [])


if __name__ == "__main__":
    unittest.main()
