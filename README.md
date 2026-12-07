# ZEROLOSS AI

Solana / pump.fun bot. Modes: research → paper → live (live needs owner authorization each time).

## Engines

| # | Engine | Status |
|---|--------|--------|
| – | Rule engine (`zeroloss/rules.py`) | ✅ rules 1–8, night block, stale-data SKIP, tested |
| 1 | Scanner (`zeroloss/scanner.py`) | ✅ read-only |
| 2 | Autopsy (score, flags, shared funder, deployer history) | next |
| 5 | Telegram alerts + status page (`telegram.py`, `status.py`) | ✅ |
| 3, 4, 6–10 | Curve phase, narrative, paper, journal, review, tilt, live | todo |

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
