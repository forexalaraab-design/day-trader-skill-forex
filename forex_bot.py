#!/usr/bin/env python3
"""Wrapper so GitHub Actions can run `python forex_bot.py --mode ...`."""
from forex_trader.__main__ import main

if __name__ == "__main__":
    raise SystemExit(main())
