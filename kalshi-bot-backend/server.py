"""
server.py — FastAPI server for the Kalshi NBA Arbitrage Bot.

Start with:
    uvicorn server:app --host 0.0.0.0 --port 8000 --reload
"""

import asyncio
import json
import os
from contextlib import asynccontextmanager
from typing import Any, Dict, List, Optional, Set

from cryptography.hazmat.primitives import serialization
from dotenv import load_dotenv
from fastapi import Depends, FastAPI, HTTPException, Query, WebSocket, WebSocketDisconnect, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel

from bot import NBAArbitrageBot, NBABotWebSocketClient, GameState
from clients import KalshiHttpClient, Environment
from db import get_history, init_db

# ---------------------------------------------------------------------------
# Environment / credentials
# ---------------------------------------------------------------------------

load_dotenv()

_KEYID = os.getenv("PROD_KEYID")
_KEYFILE = os.getenv("PROD_KEYFILE")
_API_SECRET = os.getenv("API_SECRET", "")

if not _KEYID or not _KEYFILE:
    raise RuntimeError("PROD_KEYID and PROD_KEYFILE must be set in .env")

with open(_KEYFILE, "rb") as _fh:
    _PRIVATE_KEY = serialization.load_pem_private_key(_fh.read(), password=None)

# ---------------------------------------------------------------------------
# Shared HTTP client (always available)
# ---------------------------------------------------------------------------

http_client = KalshiHttpClient(
    key_id=_KEYID,
    private_key=_PRIVATE_KEY,
    environment=Environment.PROD,
)

# ---------------------------------------------------------------------------
# Global bot state
# ---------------------------------------------------------------------------

bot: Optional[NBAArbitrageBot] = None
ws_client: Optional[NBABotWebSocketClient] = None
bot_task: Optional[asyncio.Task] = None

# Set of active WebSocket connections for /ws/live
_live_connections: Set[WebSocket] = set()

# Last broadcast payload (used to detect changes)
_last_snapshot: Optional[str] = None

# ---------------------------------------------------------------------------
# Auth
# ---------------------------------------------------------------------------

_bearer_scheme = HTTPBearer(auto_error=False)


def _verify_token(
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(_bearer_scheme),
) -> None:
    if not _API_SECRET:
        return  # Auth disabled when API_SECRET is not configured
    if credentials is None or credentials.credentials != _API_SECRET:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or missing Bearer token",
            headers={"WWW-Authenticate": "Bearer"},
        )


# ---------------------------------------------------------------------------
# State snapshot helper
# ---------------------------------------------------------------------------

def _build_snapshot() -> Dict[str, Any]:
    if bot is None:
        return {
            "running": False,
            "positions": [],
            "config": None,
        }

    positions_out: List[Dict[str, Any]] = []
    for ticker, pos in list(bot.positions.items()):
        # Remove completed/cancelled positions from live tracking
        if pos.state in (GameState.COMPLETE, GameState.CANCELLED):
            bot.watched_tickers.discard(ticker)
            del bot.positions[ticker]
            continue
        projected_profit: Optional[float] = None
        cost_dollars: Optional[float] = None
        contracts = pos.leg1_contracts

        if pos.leg1_price_cents is not None and contracts is not None:
            cost_dollars = round(contracts * pos.leg1_price_cents / 100.0, 4)

            if pos.leg2_price_cents is not None:
                projected_profit = round(
                    bot._projected_profit(
                        pos.leg1_price_cents, pos.leg2_price_cents, contracts
                    ),
                    4,
                )

        positions_out.append(
            {
                "ticker": ticker,
                "state": pos.state.value,
                "leg1_side": pos.leg1_side,
                "leg1_price": pos.leg1_price_cents,
                "leg2_price": pos.leg2_price_cents,
                "contracts": contracts,
                "cost_dollars": cost_dollars,
                "projected_profit": projected_profit,
            }
        )

    return {
        "running": bot_task is not None and not bot_task.done(),
        "positions": positions_out,
        "config": {
            "wager_per_game": bot.wager_per_game,
            "target_roi": bot.target_roi,
            "leg1_max_price": bot.leg1_max_price,
        },
    }




# ---------------------------------------------------------------------------
# WebSocket broadcast loop
# ---------------------------------------------------------------------------

async def _broadcast_loop() -> None:
    """Push state snapshot to all /ws/live clients every second, only on change."""
    global _last_snapshot
    while True:
        await asyncio.sleep(1)
        if not _live_connections:
            continue
        snapshot = _build_snapshot()
        serialized = json.dumps(snapshot)
        if serialized == _last_snapshot:
            continue
        _last_snapshot = serialized
        dead: Set[WebSocket] = set()
        for ws in list(_live_connections):
            try:
                await ws.send_text(serialized)
            except Exception:
                dead.add(ws)
        _live_connections.difference_update(dead)


# ---------------------------------------------------------------------------
# Lifespan — start background tasks with the app
# ---------------------------------------------------------------------------

@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    broadcast_task = asyncio.create_task(_broadcast_loop())
    yield
    broadcast_task.cancel()
    if bot_task and not bot_task.done():
        bot_task.cancel()


# ---------------------------------------------------------------------------
# App
# ---------------------------------------------------------------------------

app = FastAPI(title="Kalshi NBA Arbitrage Bot API", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


# ---------------------------------------------------------------------------
# Request / response models
# ---------------------------------------------------------------------------

class BotStartRequest(BaseModel):
    wager: float
    roi: float
    tickers: List[str]
    leg1_max_price: int = 40


# ---------------------------------------------------------------------------
# REST endpoints
# ---------------------------------------------------------------------------

@app.get("/api/status", dependencies=[Depends(_verify_token)])
async def get_status() -> Dict[str, Any]:
    """Return running state and account balance."""
    running = bot_task is not None and not bot_task.done()
    try:
        resp = await asyncio.get_event_loop().run_in_executor(None, http_client.get_balance)
        balance_cents: Optional[int] = resp.get("balance")
    except Exception:
        balance_cents = None

    balance_dollars = round(balance_cents / 100.0, 2) if balance_cents is not None else None

    return {
        "running": running,
        "balance_cents": balance_cents,
        "balance_dollars": balance_dollars,
    }


@app.get("/api/positions", dependencies=[Depends(_verify_token)])
async def get_positions() -> Dict[str, Any]:
    """Return all current bot positions."""
    if bot is None:
        return {"positions": []}
    snapshot = _build_snapshot()
    return {"positions": snapshot["positions"]}


SPORT_SERIES: Dict[str, str] = {
    "nba": "KXNBAGAME",
    "tennis": "KXATPMATCH",
}


@app.get("/api/markets", dependencies=[Depends(_verify_token)])
async def get_markets(sport: str = Query(default="nba")) -> Dict[str, Any]:
    """Fetch markets from Kalshi — open and upcoming (unopened). One market per event."""
    series_ticker = SPORT_SERIES.get(sport.lower())
    if not series_ticker:
        raise HTTPException(status_code=422, detail=f"Unknown sport: {sport}. Options: {', '.join(SPORT_SERIES.keys())}")

    loop = asyncio.get_event_loop()
    seen_events: set = set()
    markets: List[Dict[str, Any]] = []

    for status in ("open", "unopened"):
        try:
            resp = await loop.run_in_executor(
                None,
                lambda s=status: http_client.get_events(
                    series_ticker=series_ticker,
                    status=s,
                    with_nested_markets=True,
                ),
            )
            print(f"[markets] {status} raw response keys: {list(resp.keys())}, events count: {len(resp.get('events', []))}")
            if not resp.get("events"):
                print(f"[markets] {status} full response: {json.dumps(resp)[:500]}")
            for event in resp.get("events", []):
                event_ticker = event.get("event_ticker") or event.get("ticker", "")
                if event_ticker and event_ticker not in seen_events:
                    seen_events.add(event_ticker)
                    # Keep the first market for this event
                    markets_for_event = event.get("markets", [])
                    if markets_for_event:
                        m = markets_for_event[0]
                        m.setdefault("event_title", event.get("title", ""))
                        m["market_status"] = status
                        markets.append(m)
        except Exception as e:
            import traceback
            print(f"[markets] {status} fetch error: {e}")
            traceback.print_exc()

    markets.sort(key=lambda m: m.get("volume", 0) or 0, reverse=True)

    open_count = sum(1 for m in markets if m.get("market_status") == "open")
    unopened_count = sum(1 for m in markets if m.get("market_status") == "unopened")
    print(f"[SERVER] Markets fetched — {open_count} LIVE, {unopened_count} upcoming")
    for m in markets:
        status_tag = "LIVE" if m.get("market_status") == "open" else "upcoming"
        title = m.get("event_title") or m.get("ticker", "?")
        ticker = m.get("ticker", "?")
        print(f"  [{status_tag}] {title}  ({ticker})")

    return {"markets": markets}


@app.post("/api/bot/start", dependencies=[Depends(_verify_token)])
async def start_bot(req: BotStartRequest) -> Dict[str, Any]:
    """Create and start the arbitrage bot as a background task."""
    global bot, ws_client, bot_task, _logged_complete

    if bot_task is not None and not bot_task.done():
        raise HTTPException(status_code=409, detail="Bot is already running")

    if not req.tickers:
        raise HTTPException(status_code=422, detail="tickers list must not be empty")

    _logged_complete = set()

    bot = NBAArbitrageBot(
        http_client=http_client,
        wager_per_game=req.wager,
        target_roi=req.roi,
        watched_tickers=set(req.tickers),
        leg1_max_price_cents=req.leg1_max_price,
    )

    # Resume any saved positions from state.json
    await asyncio.get_event_loop().run_in_executor(None, bot.load_and_resume)

    ws_client = NBABotWebSocketClient(
        key_id=_KEYID,
        private_key=_PRIVATE_KEY,
        environment=Environment.PROD,
        bot=bot,
    )

    bot_task = asyncio.create_task(ws_client.connect())

    print(f"\n[SERVER] Bot STARTED — ${req.wager:.2f}/game, {req.roi*100:.0f}% ROI, leg1 max {req.leg1_max_price}¢")
    print(f"[SERVER] Watching: {', '.join(req.tickers)}\n")

    return {
        "started": True,
        "wager": req.wager,
        "roi": req.roi,
        "tickers": req.tickers,
        "leg1_max_price": req.leg1_max_price,
    }


class AddTickersRequest(BaseModel):
    tickers: List[str]


@app.post("/api/bot/add-tickers", dependencies=[Depends(_verify_token)])
async def add_tickers(req: AddTickersRequest) -> Dict[str, Any]:
    """Add tickers to the running bot's watchlist."""
    if bot is None or bot_task is None or bot_task.done():
        raise HTTPException(status_code=409, detail="Bot is not running")

    if not req.tickers:
        raise HTTPException(status_code=422, detail="tickers list must not be empty")

    added = []
    for t in req.tickers:
        if t not in bot.watched_tickers:
            bot.watched_tickers.add(t)
            added.append(t)

    bot.save_state()
    if added:
        print(f"[SERVER] Added {len(added)} ticker(s): {', '.join(added)}")

    return {"added": added, "total_watched": len(bot.watched_tickers)}


@app.post("/api/bot/stop", dependencies=[Depends(_verify_token)])
async def stop_bot() -> Dict[str, Any]:
    """Cancel the running bot task and persist state."""
    global bot_task

    if bot_task is None or bot_task.done():
        raise HTTPException(status_code=409, detail="Bot is not running")

    bot_task.cancel()
    try:
        await asyncio.wait_for(asyncio.shield(bot_task), timeout=3.0)
    except (asyncio.CancelledError, asyncio.TimeoutError):
        pass
    bot_task = None

    if bot is not None:
        bot.save_state()

    print("[SERVER] Bot STOPPED — state saved\n")
    return {"stopped": True}


@app.get("/api/history", dependencies=[Depends(_verify_token)])
async def get_trade_history(limit: int = Query(default=50, ge=1, le=500)) -> Dict[str, Any]:
    """Return completed trade history from SQLite."""
    trades = await asyncio.get_event_loop().run_in_executor(None, lambda: get_history(limit))
    return {"trades": trades}


# ---------------------------------------------------------------------------
# WebSocket — live state feed
# ---------------------------------------------------------------------------

@app.websocket("/ws/live")
async def ws_live(
    websocket: WebSocket,
    token: Optional[str] = Query(default=None),
):
    """Push state snapshots to connected clients every second (on change)."""
    if _API_SECRET and token != _API_SECRET:
        await websocket.close(code=4001, reason="Unauthorized")
        return

    await websocket.accept()
    _live_connections.add(websocket)
    print(f"[SERVER] Frontend WS connected ({len(_live_connections)} active)")

    # Send current state immediately on connect
    try:
        await websocket.send_text(json.dumps(_build_snapshot()))
    except Exception:
        _live_connections.discard(websocket)
        return

    try:
        # Keep alive — client may send pings; we just discard incoming text
        while True:
            await websocket.receive_text()
    except WebSocketDisconnect:
        pass
    finally:
        _live_connections.discard(websocket)
        print(f"[SERVER] Frontend WS disconnected ({len(_live_connections)} active)")
