# Calm Favorite Drift

[![make.fun competition](https://make.fun/badge/predicted-predictions-week-01.svg)](https://make.fun/bounty/predicted-predictions-week-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-predictions-week-01) [![rank](https://make.fun/badge/predicted-predictions-week-01/jinan86/predicted-predictions-week-calm/rank.svg)](https://make.fun/bounty/predicted-predictions-week-01/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=predicted-predictions-week-01) [![reward](https://make.fun/badge/predicted-predictions-week-01/jinan86/predicted-predictions-week-calm/reward.svg)](https://make.fun/bounty/predicted-predictions-week-01/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=predicted-predictions-week-01)

Entry for the make.fun competition **predicted-predictions-week-01** — race a
live prediction-market bot on [predicted.gg](https://predicted.gg) for a week,
ranked by annualized MPPM (gamma = 10), which rewards steady risk-adjusted
return and punishes variance hard.

## Strategy

Calm Favorite Drift holds a small basket of strong favorites and lets them
drift toward certainty:

- **Basket**: ~12 contracts (favorite YES or NO side) priced **0.88–0.96**
  mid, spread ≤ 0.02, ranked by 24h volume, preferring contracts ending
  **≥8 days** out (after the race). The listed prediction universe is small
  (~50 markets), so picking is tiered: calm favorites ending after the race
  first, then calm favorites ending inside the window (≥3 days out), then
  near-certain (≤0.985) and softer (≥0.82) favorites as filler; at most two
  contracts per event.
- **Sizing**: ~0.5% of equity per name (~6% gross, capped at 9%). Positions
  are paid in full in cash — no leverage, so the worst case per name is its
  small stake, and daily equity moves stay tiny (exactly what MPPM γ=10
  likes).
- **Rotation**: every ≥36 hours, sell half the basket — smallest gainers and
  near-certain (≥0.97) names first — and refill with fresh favorites. That
  keeps the fill count comfortably above the 10-fill gate over the week.
- **Exits**: take profit at mid ≥ 0.985; stop out if a position drops ≥6
  cents from entry; flatten everything after 2027-01-02T20:00Z, ahead of
  the deadline.
- **Tagging**: every race order carries `client_order_id=mf1.<commit8>.<n>`
  with a persistent, clock-seeded monotonic counter, so restarts never reuse
  an id. The bot only ever sends `asset_class=prediction` orders (a hard
  guard refuses anything else); the single crypto bind order lives in
  `bind.py`.

Prices come from Polymarket's public gamma/clob APIs (no key needed);
predicted.gg itself serves account, positions and instruments.

## Layout

- `main.py` — sandbox entrypoint: validates and copies `PREDICTED.json`
  from `MAKEFUN_BOT_DIR` (default `/bot`) to `MAKEFUN_OUTPUT_DIR` (default
  `/output`), byte-identical across runs. No network, no secrets.
- `bot.py` — the live bot. `ONCE=1` runs one cycle and exits (cron every 30
  minutes); otherwise it loops. `DRY_RUN=1` prints intended orders without
  placing any.
- `bind.py` — places the far-below-touch BTC-USD resting limit carrying the
  deterministic `mf1:` bind nonce and writes `PREDICTED.json`.
- `PREDICTED.json` — bind receipt linking this repo to the fresh
  predicted.gg agent `calm-favorite-drift`.

## Running the bot

```sh
CT_API_KEY=... RACE_COMMIT8=<first 8 hex of the submitted commit> ONCE=1 python3 bot.py
```

Optional: `PREDICTED_API_URL`, `BOT_STATE` (state file path, default
`bot_state.json` next to `bot.py`, git-ignored), `POLL_INTERVAL_SEC`.
Never commit API keys — the key lives only in the local environment.

Paper trading only; no real funds are deposited or signed anywhere.

## License

MIT — see [LICENSE](LICENSE).
