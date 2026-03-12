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
- `db.py` — SQLite helpers: `init_db`, `log_trade`, `get_history`, `log_ai_decision`
- `ai_advisor.py` — Claude-powered Leg 1 entry decisions (extended thinking)
- `nba_context.py` — Live NBA game data from nba_api
- `main.py` — Legacy terminal UI (still works standalone)
- `.env` — `PROD_KEYID`, `PROD_KEYFILE`, `API_SECRET`, `ANTHROPIC_API_KEY`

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

## AI Advisor System (Claude-Powered Entry Decisions)

### Overview
The bot uses Claude Opus 4.6 with extended thinking to evaluate Leg 1 entry opportunities. Every decision is logged with full context for analysis and learning.

### How It Works

**1. Leg 1 Entry Trigger**
```
Bot detects trailing team at ≤40¢ entry price
    ↓
if ai_advisor_enabled:
    call ai_advisor.should_enter() with:
    - market_ticker: "KXNBAGAME-CHI-BOS"
    - yes_ask_cents: 30
    - game_context: {score, period, clock, teams}
    - recent_trades: [11 profitable trades]
```

**2. AI Evaluation Process**

a) **Dynamic System Prompt** (`ai_advisor.py:_build_system_prompt()`)
   - Strategy overview (both legs, guaranteed profit math)
   - Bot's 11-trade history (100% win rate, 2% avg ROI)
   - Key success factors (Q1-Q3 entries, 5-15pt deficits, low prices)
   - Decision thresholds (≥75% = enter, 50-74% = marginal, <50% = skip)

b) **Match-Specific Data** (minimal, essential only)
   ```json
   {
     "market": "KXNBAGAME-CHI-BOS",
     "yes_team": "CHI",
     "no_team": "BOS",
     "yes_ask_cents": 30,
     "yes_score": 92,
     "no_score": 98,
     "score_diff": 6,
     "period": 2,
     "clock": "3:45",
     "bot_history": "11/11 wins, 2.0% avg ROI"
   }
   ```

c) **Claude Extended Thinking**
   - Analyzes deficit size (is 6 pts realistic for swing?)
   - Assesses time remaining (Q2 = ideal)
   - Evaluates entry price vs Leg 2 budget (30¢ leaves 50¢)
   - Compares to past winning patterns

d) **JSON Response**
   ```json
   {
     "enter": true,
     "confidence": 88,
     "reason": "Down 6 with 3:45 left in Q2, strong momentum window"
   }
   ```

### Database Logging

**ai_decisions table** (auto-created, migrated for existing DBs)
```sql
id              — Unique decision ID
market_ticker   — Game identifier
yes_ask_cents   — Entry price evaluated
yes_team, no_team — Teams involved
yes_score, no_score, score_diff — Live game state
period, game_clock, game_status — Timing info
decided_enter   — True = ENTER, False = SKIP
confidence      — 0-100 confidence level
reasoning       — Claude's one-sentence explanation
trade_history_wins, trade_history_total, trade_history_roi — Bot state at decision time
decided_at      — Timestamp (ISO 8601 UTC)
```

### Integration with Bot

**In bot.py** (line 294-319):
```python
if self.ai_advisor_enabled:
    if pos.ai_skip_until and time.time() < pos.ai_skip_until:
        return  # 5-min cooldown between re-evaluations

    enter, confidence, reason = await should_enter(
        market_ticker, yes_ask_cents, game_ctx, recent
    )

    if not enter:
        pos.ai_skip_until = time.time() + 300  # Skip for 5 min
        print(f"[{market_ticker}] AI SKIP: {confidence}% confidence — {reason}")
        return

    print(f"[{market_ticker}] AI ENTER: {confidence}% confidence — {reason}")

await self._place_leg1(pos, entry_price, entry_side)
```

### Testing AI Advisor

```bash
# Test with live Lakers vs Minnesota game
source venv/bin/activate
python3 test_minnesota_live.py

# View all AI decisions logged
python3 view_ai_decisions.py
```

**Output example:**
```
🏀 LIVE GAME: Lakers vs Minnesota
✅ Found: MIN vs LAL
Score: MIN 84 - LAL 105 (diff: 21)
Period: 4, Clock: PT06M18.00S
✅ Trade history: 11/11 wins, Avg ROI: 2.0%

🤖 Calling Claude with extended thinking...
✅ API Key loaded: sk-ant-api03-1mJfajs...

❌ SKIP LEG 1
Confidence: 97% [███████████████████]
Reasoning: Down 16 with only 2:18 left in Q4, comeback is virtually impossible
```

### Decision History Analysis

```bash
python3 view_ai_decisions.py
```

Shows:
- Entry vs skip decisions (win rate)
- Confidence distribution
- Which decisions led to profits
- Patterns in successful entries

### Environment Setup

Add to `.env`:
```
ANTHROPIC_API_KEY=sk-ant-...
```

Get key from: https://console.anthropic.com/

### Key Features

✅ **Extended Thinking** — Claude deeply analyzes each decision
✅ **Learning from History** — System prompt includes bot's 11-trade patterns
✅ **Confidence Scores** — 0-100 metric for decision quality
✅ **Full Audit Trail** — Every decision logged with context
✅ **Graceful Degradation** — Falls back to skip (confidence 0) on API errors
✅ **Dynamic Prompts** — System prompt updates with new trade data
✅ **Fast Decisions** — Only match-specific data sent per decision

### Performance Baseline

Bot's 11 completed trades (before AI advisor):
- Win rate: 100% (11/11 profitable)
- Avg ROI: 2.0%
- Avg Leg 1 entry: 31¢
- Avg Leg 2 entry: 55¢
- Typical deficit: 5-10 points
- Time frame: Q1-Q3 mostly

AI advisor uses this as baseline for confidence scoring.

## Next Steps Planned
- Next.js dashboard (Vercel) consuming FastAPI + AI decisions
- Cloudflare Tunnel for Mac Mini → internet exposure
- launchd plist for auto-start on boot
- AI advisor fine-tuning based on decision outcomes
- Price ladder for Leg 1 (3 levels at current_ask, ask-3¢, ask-6¢)
- Real-time decision notifications (Slack/Discord)
