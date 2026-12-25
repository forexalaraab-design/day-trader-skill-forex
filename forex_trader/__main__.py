"""CLI entry point: python -m forex_trader [--mode scan|paper|live] [--now ...]"""
from __future__ import annotations

import argparse
import os
import sys
from datetime import datetime, timezone


def _parse_now(text):
    if not text:
        return None
    t = text.strip().replace("Z", "+00:00")
    dt = datetime.fromisoformat(t)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Forex day-trader runner")
    ap.add_argument("--mode", choices=["scan", "paper", "live"], help="execution mode (env FOREX_LIVE when omitted)")
    ap.add_argument("--now", help="UTC ISO time override for tests/backfills")
    ap.add_argument("--output-dir", help="directory for forex_run.json and forex_signals.jsonl")
    ap.add_argument("--no-write", action="store_true", help="do not write output files")
    args = ap.parse_args(argv)
    if args.mode:
        os.environ["FOREX_LIVE"] = "1" if args.mode == "live" else "0"
        if args.mode == "live":
            os.environ.setdefault("FOREX_DEMO_ONLY", "1")
    if args.output_dir:
        os.environ["FOREX_OUTPUT_DIR"] = args.output_dir
    from . import runner
    report = runner.run_cycle(
        now=_parse_now(args.now),
        write_output=not args.no_write,
        connect=True,
    )
    print(
        "[forex] ts=%s mode=%s mt5=%s equity=%.2f positions=%d setups=%d candidates=%d executed=%d"
        % (
            report["ts"],
            report["mode"],
            report["mt5_connected"],
            report["equity"],
            report["positions_count"],
            len(report["daily_setups"]),
            len(report["candidates"]),
            len(report["executed"]),
        )
    )
    for note in report.get("notes", []):
        print("[forex] note: %s" % note)
    for cand in report.get("candidates", []):
        mc = cand.get("time_machine") or {}
        print(
            "[forex] %s %s %s conf=%.2f entry=%.5f sl=%.5f tp=%.5f lots=%s risk=$%.2f p_target=%s stage=%s"
            % (
                cand["symbol"],
                cand["side"],
                cand["setup"],
                cand["confidence"],
                cand["entry"],
                cand["sl"],
                cand["tp"],
                cand["lots"],
                cand["risk_usd"],
                mc.get("p_target"),
                cand.get("stage"),
            )
        )
    for item in report.get("executed", []):
        print("[forex] EXECUTED %s %s lots=%s" % (item["symbol"], item["side"], item["lots"]))
    if not report.get("daily_setups"):
        reasons = {}
        for item in report.get("rejected", []):
            key = item.get("reason", "unknown")
            reasons[key] = reasons.get(key, 0) + 1
        if reasons:
            print("[forex] rejections: %s" % reasons)
    return 0


if __name__ == "__main__":
    sys.exit(main())
