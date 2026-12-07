# ZEROLOSS AI

Solana / pump.fun bot. Modes: research → paper → live (live needs owner authorization each time).

## Engines

| # | Engine | File |
|---|--------|------|
| – | Rule engine: rules 1–8, night block, stale-data SKIP | `rules.py` |
| 1 | Scanner (read-only) | `scanner.py` |
| 2 | Autopsy: score, red/green flags, shared funder, deployer history | `autopsy.py`, `chain.py` |
| 3 | Curve phases + graduation dump maths | `autopsy.py` |
| 4 | Narrative clock (08:00 daily, Claude + web search) | `narrative.py` |
| 5 | Telegram alerts + commands, status page | `telegram.py`, `status.py` |
| 6 | Paper trading with fees + slippage | `trader.py` |
| 7 | Journal (`trades` table) | `trader.py`, `db.py` |
| 8 | Weekly review (Sundays 20:00) | `review.py` |
| 9 | Tilt guard: 60 min pause after a loss | `trader.py` |
| 10 | Live execution: PumpPortal local API, signed here, kill switch | `trader.py` |

A/B test: accounts A (original), B (90 s wait), C (wait + time/trailing stop), D (C + score 9+)
and Copy all paper-trade the same signals with 1 SOL each. `/review` ranks them.

Live is OFF on every start. `/live CONFIRM` turns it on only after `LIVE_MIN_PAPER_DAYS` (default 2) of paper trading,
with `TELEGRAM_CHAT_ID` and `BOT_WALLET_KEY` set. `/kill` halts all trading.

## Run (Termux or any Linux)

```bash
pip install -r requirements.txt
cp .env.example .env        # add your free Helius key
python -m pytest -q         # rule tests
python -m zeroloss.scanner  # watch new launches, log to zeroloss.db
python -m zeroloss.scanner --export tokens.csv
```

Add rugger wallets to `known_ruggers.csv`, one per line.

The scanner gets new launches and trades from the PumpPortal websocket and checks holders with Helius only for tokens that pass the free checks. It logs each token whenever its result changes. It has no wallet and can't sign anything.

## Host on Render (free, phone only)

1. render.com → New → Web Service → this repo → Instance type **Free** (Docker is auto-detected).
2. Environment: `HELIUS_API_KEY`, `TELEGRAM_BOT_TOKEN` (optional `TELEGRAM_CHAT_ID`).
3. Free services sleep after 15 min with no visits: add a free cron-job.org job hitting the service URL every 10 min.

The service URL is the status page. Local data (the token log) resets on every restart.
