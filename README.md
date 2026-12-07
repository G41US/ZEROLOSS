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

## Host on Hugging Face (free, phone only)

1. huggingface.co → New Space → SDK **Docker** → Blank → Private.
2. In the Space, edit `Dockerfile` and paste `space/Dockerfile` from this repo.
3. Space Settings → Secrets: `HELIUS_API_KEY`, `TELEGRAM_BOT_TOKEN` (and optional `TELEGRAM_CHAT_ID`).
4. Send `/start` to your bot. The Space's App tab is the status page.

After pushing new code: Space Settings → Factory rebuild.
Free Spaces sleep after 48 h with no visits, and the log DB resets on restart.
