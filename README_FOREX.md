# Forex Day Trader (fork of day-trader-skill)

This repository is a Forex-focused fork of
[Jakeschincariol/day-trader-skill](https://github.com/Jakeschincariol/day-trader-skill).
The original skill folders are kept for reference. The new `forex_trader`
package turns the core trading pipeline into a scheduled FX bot for the seven
USD majors.

## What changed for Forex

| Stock-skill idea | Forex adaptation |
| --- | --- |
| US stock universe from Nasdaq Trader | Configurable FX majors: EURUSD, GBPUSD, USDJPY, AUDUSD, USDCAD, USDCHF, NZDUSD |
| NYSE 09:30-16:00 session | FX 24/5 calendar with a London opening-range session (08:00 Europe/London) |
| Daily breakout, MA20 reclaim, oversold bounce | Same daily setups, long and short, with MA50 trend filters |
| Opening-range breakout entry | First completed 15-minute bar that closes outside the 30-minute London opening range in the daily setup direction |
| Exit planner | ATR(14) stop with symbol minimum stop distance, take profit at 1.5R, minimum RR 1.2 |
| Time Machine | Seeded bootstrap Monte Carlo over recent 15-minute bars with spread cost included |
| Shares and Alpaca bracket orders | 0.01 micro-lot sizing, pip value per pair, MT5 market orders with SL/TP and `order_check` |
| US day-trade limits | 1% risk per trade, 5% total open risk, 3% daily loss cap, 3 open positions, 1 position per pair |

## Default settings

These values come from `forex_trader/config.py` and can be overridden through
environment variables.

| Parameter | Environment variable | Default |
| --- | --- | --- |
| Symbols | `FOREX_SYMBOLS` | 7 USD majors |
| Risk per trade | `FOREX_RISK_PER_TRADE` | 0.01 (1%) |
| Max total open risk | `FOREX_MAX_TOTAL_RISK` | 0.05 (5%) |
| Max daily loss | `FOREX_MAX_DAILY_LOSS` | 0.03 (3%) |
| Max lot per order | `FOREX_MAX_LOT` | 0.01 |
| ATR stop multiple | `FOREX_SL_ATR_MULT` | 1.5 |
| TP multiple | `FOREX_TP_R_MULT` | 1.5 |
| Minimum reward/risk | `FOREX_MIN_RR` | 1.2 |
| Max spread | `FOREX_MAX_SPREAD_PIPS` | 2.5 pips |
| Opening range | `FOREX_OR_MINUTES` | 30 minutes from 08:00 London |
| Max holding time | `FOREX_MAX_HOLD_HOURS` | 24 hours |
| Monte Carlo gate | `FOREX_MC_GATE` | 1 (minimum 25% target-first probability) |
| Live execution | `FOREX_LIVE` | 0 (paper by default) |
| Demo-only execution | `FOREX_DEMO_ONLY` | 1 |

The pip value and lot sizing account for the quote currency. For example USD
quotes use 10 USD per pip per standard lot, while USDJPY converts the JPY pip
value at the current USDJPY rate. If the broker minimum lot would risk more
than the configured per-trade budget, the order is refused rather than rounded
up.

## Running locally

The scanner and tests need Python 3.12 or newer and no third-party packages:

```bash
python -m unittest tests.test_forex_trader -v
python forex_bot.py --mode paper --output-dir data
```

Reports are written to `data/forex_run.json` and `data/forex_signals.jsonl`.
The `data/` folder is ignored by git.

To run against a local MetaTrader 5 terminal on Windows, set the MT5
environment variables and enable live mode only for a demo account:

```powershell
$env:MT5_LOGIN = "548821"
$env:MT5_PASSWORD = "your-password"
$env:MT5_SERVER = "FusionMarkets-Demo"
$env:FOREX_LIVE = "1"
$env:FOREX_DEMO_ONLY = "1"
$env:FOREX_USE_MT5 = "1"
python forex_bot.py --mode live --output-dir data
```

Never commit real credentials. The repository ignores `config_local.py`,
`token.json`, `.env`, and `data/`.

## GitHub Actions

Two workflows are included:

1. `.github/workflows/forex-scan.yml` runs the unit tests and paper scanner on
   Ubuntu every 15 minutes on weekdays and uploads the JSON reports.
2. `.github/workflows/forex-mt5-demo.yml` runs on Windows, installs Fusion
   Markets MT5, connects with GitHub repository secrets, and runs one live
   cycle on the demo account every 15 minutes on weekdays.

Add these repository secrets under Settings -> Secrets and variables ->
Actions before enabling the MT5 workflow:

- `MT5_LOGIN`
- `MT5_PASSWORD`
- `MT5_SERVER`

With `FOREX_DEMO_ONLY=1`, the bot refuses to send orders to a non-demo account.
Every order must pass:

- one position per symbol check from the broker;
- maximum open positions and total risk checks;
- daily loss limit from broker deals;
- live tick and spread validation;
- stop/take-profit direction and minimum distance validation;
- `order_check` before `order_send`;
- `FOREX_LIVE=1` explicit gate.

## Safety notes

This is a demo/paper trading system first. It is not financial advice and
cannot guarantee profitable trades. Forex is leveraged and losses can exceed
expected stop distance during gaps or fast markets. Free Yahoo Finance data
can be delayed or rate-limited, and GitHub scheduled workflows can start late.
Always verify the account type, open positions, and reports before using a
live account.
