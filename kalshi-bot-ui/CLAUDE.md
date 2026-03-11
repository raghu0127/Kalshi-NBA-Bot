# Kalshi NBA Arbitrage Bot

## Project Overview
Momentum arbitrage bot for Kalshi prediction markets. Buys Yes on trailing team cheap, then No on opponent after momentum swing — combined cost <$1 = guaranteed profit regardless of winner.

## Architecture
- **Bot + FastAPI** run on Mac Mini (always-on, same asyncio event loop)
- **Next.js frontend** on Vercel, calls FastAPI over HTTPS
- **Cloudflare Tunnel** exposes Mac Mini to internet securely (no port forwarding)
- **SQLite** (`trades.db`) persists completed trades; `state.json` persists bot state

## Files
- `clients.py` — Kalshi HTTP + WebSocket clients (RSA-PSS auth, Trade API v2)
- `bot.py` — `NBAArbitrageBot` (state machine) + `NBABotWebSocketClient`
- `server.py` — FastAPI server: REST + WebSocket API wrapping the bot
- `db.py` — SQLite helpers: `init_db`, `log_trade`, `get_history`
- `main.py` — Legacy terminal UI (still works standalone)
- `.env` — `PROD_KEYID`, `PROD_KEYFILE`, `API_SECRET`

## Running
```bash
# Terminal bot (legacy)
python main.py

# FastAPI server (new)
pip install -r requirements.txt
uvicorn server:app --host 0.0.0.0 --port 8000 --reload
```

## FastAPI Endpoints
| Method | Path | Description |
|--------|------|-------------|
| GET | `/api/status` | Running flag + Kalshi balance |
| GET | `/api/markets` | Live NBA markets (kxnbagame series) |
| GET | `/api/positions` | Current positions + projected profit |
| POST | `/api/bot/start` | `{ wager, roi, tickers, leg1_max_price }` |
| POST | `/api/bot/stop` | Graceful stop + saves state |
| GET | `/api/history` | Completed trades from SQLite |
| WS | `/ws/live?token=...` | Real-time state push (1s interval, on change) |

All REST endpoints require `Authorization: Bearer <API_SECRET>` header.

## Kalshi API
- **REST**: `https://api.elections.kalshi.com/trade-api/v2/`
- **WebSocket**: `wss://api.elections.kalshi.com/trade-api/ws/v2`
- Auth: RSA-PSS signed headers (`KALSHI-ACCESS-KEY`, `KALSHI-ACCESS-SIGNATURE`, `KALSHI-ACCESS-TIMESTAMP`)
- Prices: integers in cents (1–99). $1 payout per contract.
- Taker fee: `0.07 × C × P × (1-P)`
- Live NBA markets: `GET /events?series_ticker=kxnbagame&status=open&with_nested_markets=true`

## Key Endpoints in clients.py
| Method | Endpoint |
|--------|----------|
| `get_series(category)` | `GET /trade-api/v2/series` |
| `get_events(series_ticker, status, with_nested_markets)` | `GET /trade-api/v2/events` |
| `get_markets(series_ticker, status)` | `GET /trade-api/v2/markets` |
| `create_order(ticker, side, action, count, yes_price, no_price)` | `POST /trade-api/v2/portfolio/orders` |
| `get_order(order_id)` | `GET /trade-api/v2/portfolio/orders/{id}` |
| `cancel_order(order_id)` | `DELETE /trade-api/v2/portfolio/orders/{id}` |

## Arbitrage Math
- `max_combined_cents = int(100 / (1 + target_roi))` — e.g. 80¢ at 25% ROI, 95¢ at 5% ROI
- Leg 1: Buy Yes ≤ 40¢ (leg1_max_price)
- Leg 2: Buy No ≤ `(max_combined - leg1_price)`¢
- Contracts: `int(wager / ((leg1 + leg2) / 100))`
- Both legs on SAME ticker (Yes + No) — one always pays $1

## Bot State Machine (per game)
`WATCHING → LEG1_PLACED → LEG1_FILLED → LEG2_PLACED → COMPLETE`
- WebSocket feeds real-time `yes_ask` prices to `on_ticker()`
- Orders polled every 5s, auto-cancelled after 30min if unfilled
- 30min cooldown after cancelled Leg 1 before retrying same market
- On cancel: reverts to previous watchable state (WATCHING or LEG1_FILLED)
- State persisted to `state.json` on every transition + Ctrl+C

## Key Bugs Fixed
- Loop bug: orders expired by Kalshi return 404 on cancel → now detects `"canceled"` status and skips cancel call
- Cooldown: 30min before re-entering same market after failed Leg 1
- WebSocket ABNORMAL_CLOSURE: auto-reconnect with exponential backoff (5s→60s)
- `tags` field can be `null` in Kalshi API → use `s.get("tags") or []`

## Known Issues / Notes
- NBA game series ticker: `kxnbagame`; competition: "Pro Basketball (M)"
- `yes_ask` from WebSocket may lag actual fill price — orders may sit unfilled at ask
- `leg1_last_attempt` timestamp added to `GamePosition` for cooldown tracking

## Next Steps Planned
- Next.js dashboard (Vercel) consuming the FastAPI
- Cloudflare Tunnel for Mac Mini → internet exposure
- launchd plist for auto-start on boot
- SQLite trade logging already wired in `db.py` / `server.py`
- AI decision layer (Claude API) after collecting trade history (~20+ games)
- Price ladder for Leg 1 (3 levels at current_ask, ask-3¢, ask-6¢)
