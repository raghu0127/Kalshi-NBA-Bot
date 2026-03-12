import asyncio
import json
import os
import time as _time
from dataclasses import dataclass, field
from enum import Enum
from typing import Dict, List, Optional, Set

from clients import KalshiHttpClient, KalshiWebSocketClient
from db import log_trade, log_outcome

STATE_FILE = "state.json"


class GameState(Enum):
    WATCHING    = "watching"
    LEG1_PLACED = "leg1_placed"
    LEG1_FILLED = "leg1_filled"
    LEG2_PLACED = "leg2_placed"
    COMPLETE    = "complete"
    CANCELLED   = "cancelled"


@dataclass
class GamePosition:
    market_ticker: str
    state: GameState = GameState.WATCHING
    leg1_order_id: Optional[str] = None
    leg1_price_cents: Optional[int] = None
    leg1_contracts: Optional[int] = None
    leg2_order_id: Optional[str] = None
    leg2_price_cents: Optional[int] = None
    leg1_side: str = "yes"                     # "yes" (underdog) or "no" (favorite)
    leg1_last_attempt: Optional[float] = None  # unix timestamp of last leg1 attempt
    leg1_filled_at: Optional[float] = None     # unix timestamp when leg1 was confirmed filled
    last_tick_at: Optional[float] = None       # unix timestamp of last websocket tick for this market
    best_gap_cents: Optional[int] = None       # closest leg2 came to triggering (positive = still short)
    _polling: bool = field(default=False, repr=False)  # True if a poll task is running


class NBAArbitrageBot:
    """
    Monitors selected NBA markets and executes two-leg momentum arbitrage.

    Strategy:
      Leg 1 — Buy Yes (underdog) when price <= leg1_max_price
      Leg 2 — Buy No  (opponent) after momentum shifts, when No price makes
               the combined cost profitable at the target ROI
    """

    def __init__(
        self,
        http_client: KalshiHttpClient,
        wager_per_game: float,
        target_roi: float,
        watched_tickers: Set[str],
        leg1_max_price_cents: int = 40,
    ):
        self.http = http_client
        self.wager_per_game = wager_per_game
        self.target_roi = target_roi
        self.watched_tickers = watched_tickers
        self.leg1_max_price = leg1_max_price_cents
        self._stale_checker_running = False
        self.max_combined_cents: int = int(100 / (1 + target_roi))
        self.positions: Dict[str, GamePosition] = {}

        print(f"\n{'='*50}")
        print(f"  NBA Arbitrage Bot")
        print(f"  Wager:      ${wager_per_game:.2f} per game")
        print(f"  Target ROI: {target_roi * 100:.0f}%  (min)")
        print(f"  Max combined entry: {self.max_combined_cents}¢")
        print(f"  Leg 1 triggers at:  ≤{self.leg1_max_price}¢")
        print(f"  Watching {len(watched_tickers)} market(s)")

        print(f"{'='*50}\n")

    # ------------------------------------------------------------------
    # Persistence
    # ------------------------------------------------------------------

    def save_state(self):
        """Write current positions to state.json."""
        data = {
            "wager_per_game": self.wager_per_game,
            "target_roi": self.target_roi,
            "leg1_max_price": self.leg1_max_price,
            "watched_tickers": list(self.watched_tickers),
            "positions": {
                ticker: {
                    "market_ticker": p.market_ticker,
                    "state": p.state.value,
                    "leg1_side": p.leg1_side,
                    "leg1_order_id": p.leg1_order_id,
                    "leg1_price_cents": p.leg1_price_cents,
                    "leg1_contracts": p.leg1_contracts,
                    "leg2_order_id": p.leg2_order_id,
                    "leg2_price_cents": p.leg2_price_cents,
                }
                for ticker, p in self.positions.items()
            },
        }
        with open(STATE_FILE, "w") as f:
            json.dump(data, f, indent=2)

    def load_and_resume(self):
        """
        Load state.json, verify each order's current status via the API,
        and reconstruct positions accurately.
        Returns True if any active positions were resumed.
        """
        if not os.path.exists(STATE_FILE):
            return False

        try:
            with open(STATE_FILE) as f:
                data = json.load(f)
        except Exception as e:
            print(f"  Warning: could not read state.json ({e}) — starting fresh\n")
            return False

        saved_positions = data.get("positions", {})
        if not saved_positions:
            return False

        print("  Checking saved positions...\n")
        resumed = 0

        for ticker, d in saved_positions.items():
            pos = GamePosition(
                market_ticker=d["market_ticker"],
                state=GameState(d["state"]),
                leg1_side=d.get("leg1_side", "yes"),
                leg1_order_id=d.get("leg1_order_id"),
                leg1_price_cents=d.get("leg1_price_cents"),
                leg1_contracts=d.get("leg1_contracts"),
                leg2_order_id=d.get("leg2_order_id"),
                leg2_price_cents=d.get("leg2_price_cents"),
            )

            # Verify and correct state by checking order statuses
            pos = self._verify_position(pos)

            if pos.state not in (GameState.COMPLETE, GameState.CANCELLED):
                self.positions[ticker] = pos
                self.watched_tickers.add(ticker)
                print(f"  Resumed [{ticker}] — state: {pos.state.value}")
                resumed += 1
            else:
                print(f"  Skipped [{ticker}] — already {pos.state.value}")

        if resumed:
            print(f"\n  {resumed} position(s) resumed.\n")
        return resumed > 0

    def _verify_position(self, pos: GamePosition) -> GamePosition:
        """Cross-check saved state against live order statuses from the API."""
        def order_status(order_id):
            if not order_id:
                return None
            try:
                resp = self.http.get_order(order_id)
                return resp.get("order", {}).get("status")
            except Exception:
                return None

        s1 = order_status(pos.leg1_order_id)
        s2 = order_status(pos.leg2_order_id)

        filled = ("executed", "filled")
        # If leg 2 is filled, we're done
        if s2 in filled:
            pos.state = GameState.COMPLETE
        # If leg 2 is resting/open, resume polling
        elif s2 in ("resting", "open") and pos.state != GameState.LEG2_PLACED:
            pos.state = GameState.LEG2_PLACED
        # If leg 1 is filled but leg 2 not started, watch for leg 2 entry
        elif s1 in filled and pos.state not in (GameState.LEG1_FILLED, GameState.LEG2_PLACED, GameState.COMPLETE):
            pos.state = GameState.LEG1_FILLED
        # If leg 1 is resting, resume polling it
        elif s1 in ("resting", "open") and pos.state != GameState.LEG1_PLACED:
            pos.state = GameState.LEG1_PLACED

        return pos

    def resume_polling(self):
        """Restart poll tasks for any positions in PLACED states after resume."""
        for pos in self.positions.values():
            if pos._polling:
                continue  # already polling — don't start a second task
            if pos.state == GameState.LEG1_PLACED:
                asyncio.create_task(self._safe_poll(pos, leg=1))
            elif pos.state == GameState.LEG2_PLACED:
                asyncio.create_task(self._safe_poll(pos, leg=2))
        # Only start one stale-game checker regardless of how many WS reconnects happen
        if not self._stale_checker_running:
            self._stale_checker_running = True
            asyncio.create_task(self._stale_game_checker())

    async def _stale_game_checker(self):
        """
        Periodically check LEG1_FILLED positions for stale games.
        If no ticks have arrived for 10 minutes, assume the game ended
        and log a no_swing outcome.
        """
        STALE_SECONDS = 600  # 10 minutes without a tick = game likely over
        while True:
            await asyncio.sleep(60)  # check every minute
            now = _time.time()
            stale = [
                pos for pos in list(self.positions.values())
                if pos.state == GameState.LEG1_FILLED
                and pos.last_tick_at is not None
                and (now - pos.last_tick_at) > STALE_SECONDS
            ]
            for pos in stale:
                mins = int((now - pos.last_tick_at) / 60)
                best = pos.best_gap_cents
                if best is None:
                    gap_note = "no ticks recorded"
                elif best > 0:
                    gap_note = f"closest gap: {best}¢ short of trigger"
                else:
                    gap_note = f"reached trigger (gap={best}¢)"
                print(f"[{pos.market_ticker}] Game appears over — no ticks for {mins}min; logging no_swing")
                log_outcome(pos.market_ticker, "no_swing",
                            leg1_price=pos.leg1_price_cents, contracts=pos.leg1_contracts,
                            notes=f"no ticks for {mins}min — game likely ended; {gap_note}")
                pos.state = GameState.CANCELLED
                self.positions.pop(pos.market_ticker, None)
                self.save_state()

    # ------------------------------------------------------------------
    # Core math helpers
    # ------------------------------------------------------------------

    def _max_leg2_price(self, leg1_price: int) -> int:
        return self.max_combined_cents - leg1_price

    def _contract_count(self, leg1_price: int, leg2_price: int) -> int:
        cost_per_pair = (leg1_price + leg2_price) / 100.0
        return max(1, int(self.wager_per_game / cost_per_pair))

    def _projected_profit(self, leg1_price: int, leg2_price: int, contracts: int) -> float:
        fee1 = 0.07 * contracts * (leg1_price / 100) * (1 - leg1_price / 100)
        fee2 = 0.07 * contracts * (leg2_price / 100) * (1 - leg2_price / 100)
        total_cost = contracts * (leg1_price + leg2_price) / 100.0
        net_payout = contracts * 1.0 - fee1 - fee2
        return net_payout - total_cost

    def _roi(self, leg1_price: int, leg2_price: int) -> float:
        combined = (leg1_price + leg2_price) / 100.0
        gross_profit = 1.0 - combined
        fees = (0.07 * (leg1_price / 100) * (1 - leg1_price / 100) +
                0.07 * (leg2_price / 100) * (1 - leg2_price / 100))
        return (gross_profit - fees) / combined

    # ------------------------------------------------------------------
    # Ticker handler
    # ------------------------------------------------------------------

    async def on_ticker(self, market_ticker: str, yes_ask_cents: int):
        if market_ticker not in self.watched_tickers:
            return

        if market_ticker not in self.positions:
            self.positions[market_ticker] = GamePosition(market_ticker=market_ticker)

        pos = self.positions[market_ticker]

        if pos.state == GameState.WATCHING:
            no_approx = 100 - yes_ask_cents
            # Underdog entry: Yes is cheap (team is trailing)
            if yes_ask_cents <= self.leg1_max_price:
                entry_side, entry_price = "yes", yes_ask_cents
            # Favorite entry: No is cheap (opponent has big lead, comeback opportunity)
            elif no_approx <= self.leg1_max_price:
                entry_side, entry_price = "no", no_approx
            else:
                return

            max_leg2 = self._max_leg2_price(entry_price)
            if max_leg2 >= 10:
                # Cooldown: wait 30 min after a failed/cancelled leg 1
                if pos.leg1_last_attempt and (_time.time() - pos.leg1_last_attempt) < 1800:
                    return
                await self._place_leg1(pos, entry_price, entry_side)

        elif pos.state == GameState.LEG1_FILLED:
            pos.last_tick_at = _time.time()
            max_leg2 = self._max_leg2_price(pos.leg1_price_cents)
            if pos.leg1_side == "yes":
                # Bought Yes cheap; now buy No after momentum swing
                no_approx = 100 - yes_ask_cents
                gap = no_approx - max_leg2  # positive = still short; negative = triggered
                if pos.best_gap_cents is None or gap < pos.best_gap_cents:
                    pos.best_gap_cents = gap
                target_leg2 = min(no_approx, max_leg2)
                if target_leg2 >= 10 and no_approx <= max_leg2:
                    await self._place_leg2(pos, target_leg2)
            else:
                # Bought No cheap; now buy Yes after comeback
                gap = yes_ask_cents - max_leg2
                if pos.best_gap_cents is None or gap < pos.best_gap_cents:
                    pos.best_gap_cents = gap
                target_leg2 = min(yes_ask_cents, max_leg2)
                if target_leg2 >= 10 and yes_ask_cents <= max_leg2:
                    await self._place_leg2(pos, target_leg2)

    # ------------------------------------------------------------------
    # Order placement
    # ------------------------------------------------------------------

    async def _place_leg1(self, pos: GamePosition, price_cents: int, side: str):
        max_leg2 = self._max_leg2_price(price_cents)
        contracts = self._contract_count(price_cents, max_leg2)
        cost = contracts * price_cents / 100.0
        roi_pct = self._roi(price_cents, max_leg2) * 100

        # Place at leg1_max_price so the order fills immediately via price improvement.
        # Kalshi fills at the actual ask (≤ limit), not the limit itself.
        limit_price = self.leg1_max_price

        order_kwargs = dict(
            ticker=pos.market_ticker,
            side=side,
            action="buy",
            count=contracts,
        )
        if side == "yes":
            order_kwargs["yes_price"] = limit_price
        else:
            order_kwargs["no_price"] = limit_price

        try:
            resp = self.http.create_order(**order_kwargs)
            order = resp.get("order", {})
            print(f"[{pos.market_ticker}] LEG 1 ORDER RESPONSE: {json.dumps(order, indent=2)}")
            pos.leg1_order_id = order.get("order_id")
            pos.leg1_price_cents = price_cents  # optimistic estimate; updated on fill
            pos.leg1_contracts = contracts
            pos.leg1_side = side
            pos.leg1_last_attempt = _time.time()
            pos.state = GameState.LEG1_PLACED
            self.save_state()

            label = "Yes (underdog)" if side == "yes" else "No (favorite comeback)"
            print(f"[{pos.market_ticker}] LEG 1 PLACED — Buy {label}")
            print(f"  {contracts} contracts @ {price_cents}¢  (cost: ${cost:.2f})")
            print(f"  Need Leg 2 @ ≤{max_leg2}¢ to lock {roi_pct:.1f}% ROI\n")

            pos._polling = True
            asyncio.create_task(self._safe_poll(pos, leg=1))

        except Exception as e:
            print(f"[{pos.market_ticker}] Leg 1 order failed: {e}")

    async def _place_leg2(self, pos: GamePosition, price_cents: int):
        leg2_side = "no" if pos.leg1_side == "yes" else "yes"
        contracts = pos.leg1_contracts
        max_leg2 = self._max_leg2_price(pos.leg1_price_cents)

        # Place at max_leg2 as limit so the order fills immediately via price improvement.
        # Kalshi fills at the actual ask (≤ limit), not the limit itself.
        limit_price = max_leg2

        cost = contracts * (pos.leg1_price_cents + price_cents) / 100.0
        profit = self._projected_profit(pos.leg1_price_cents, price_cents, contracts)
        roi_pct = self._roi(pos.leg1_price_cents, price_cents) * 100

        order_kwargs = dict(
            ticker=pos.market_ticker,
            side=leg2_side,
            action="buy",
            count=contracts,
        )
        if leg2_side == "yes":
            order_kwargs["yes_price"] = limit_price
        else:
            order_kwargs["no_price"] = limit_price

        try:
            resp = self.http.create_order(**order_kwargs)
            order = resp.get("order", {})
            pos.leg2_order_id = order.get("order_id")
            pos.leg2_price_cents = price_cents  # optimistic estimate; actual fill ≤ max_leg2
            pos.state = GameState.LEG2_PLACED
            self.save_state()

            label = "No" if leg2_side == "no" else "Yes (comeback)"
            print(f"[{pos.market_ticker}] LEG 2 PLACED — ARBITRAGE LOCKED IN")
            print(f"  Buy {label}: {contracts} contracts @ limit {limit_price}¢ (estimated fill ~{price_cents}¢)")
            print(f"  Total invested:      ${cost:.2f}")
            print(f"  Guaranteed profit:   ${profit:.2f}  ({roi_pct:.1f}% ROI)")
            print(f"  Payout regardless of winner: ${contracts:.2f}\n")

            pos._polling = True
            asyncio.create_task(self._safe_poll(pos, leg=2))

        except Exception as e:
            print(f"[{pos.market_ticker}] Leg 2 order failed: {e}")

    # ------------------------------------------------------------------
    # Order fill polling (wrapped to catch silent task crashes)
    # ------------------------------------------------------------------

    async def _safe_poll(self, pos: GamePosition, leg: int):
        """Wrapper that catches and logs any unhandled exception in poll tasks."""
        pos._polling = True
        try:
            await self._poll_order_fill(pos, leg)
        except Exception as e:
            print(f"[{pos.market_ticker}] Poll task crashed (leg {leg}): {e}")
            # Reset to safe state
            if leg == 1:
                pos.state = GameState.WATCHING
            else:
                pos.state = GameState.LEG1_FILLED
            self.save_state()
        finally:
            pos._polling = False

    async def _poll_order_fill(self, pos: GamePosition, leg: int):
        """Poll every 5s for up to 10 minutes."""
        order_id = pos.leg1_order_id if leg == 1 else pos.leg2_order_id
        expected_state = GameState.LEG1_PLACED if leg == 1 else GameState.LEG2_PLACED
        timeout_ticks = 360  # 360 × 5s = 30 minutes

        for _ in range(timeout_ticks):
            await asyncio.sleep(5)

            if pos.state != expected_state:
                return

            try:
                resp = self.http.get_order(order_id)
                order = resp.get("order", {})
                status = order.get("status", "")

                if status in ("executed", "filled"):
                    if leg == 1:
                        print(f"[{pos.market_ticker}] LEG 1 FILL POLL RESPONSE: {json.dumps(order, indent=2)}")
                        # Compute actual avg fill price from fill cost / contracts.
                        # Orders filled immediately (taker) have taker_fill_cost_dollars set;
                        # resting orders (maker) use maker_fill_cost_dollars. Try both.
                        fill_count = order.get("fill_count") or 0
                        taker_cost = order.get("taker_fill_cost_dollars") or 0.0
                        maker_cost = order.get("maker_fill_cost_dollars") or 0.0
                        fill_cost_dollars = float(taker_cost) if taker_cost else float(maker_cost) if maker_cost else 0.0
                        computed = round(fill_cost_dollars / fill_count * 100) if fill_count and fill_cost_dollars else None
                        if computed is not None and computed <= self.leg1_max_price:
                            pos.leg1_price_cents = computed
                        elif pos.leg1_side == "yes" and order.get("yes_price"):
                            pos.leg1_price_cents = order["yes_price"]
                        elif pos.leg1_side == "no" and order.get("no_price"):
                            pos.leg1_price_cents = order["no_price"]
                        pos.state = GameState.LEG1_FILLED
                        pos.leg1_filled_at = _time.time()
                        self.save_state()
                        print(f"[{pos.market_ticker}] Leg 1 filled @ {pos.leg1_price_cents}¢ — watching for momentum swing...")
                    else:
                        if pos.state == GameState.COMPLETE:
                            return  # another task already logged this trade
                        pos.state = GameState.COMPLETE
                        self.save_state()
                        profit = self._projected_profit(
                            pos.leg1_price_cents, pos.leg2_price_cents, pos.leg1_contracts
                        )
                        roi_pct = self._roi(pos.leg1_price_cents, pos.leg2_price_cents) * 100
                        cost = pos.leg1_contracts * (pos.leg1_price_cents + pos.leg2_price_cents) / 100.0
                        log_trade(
                            ticker=pos.market_ticker,
                            leg1_price=pos.leg1_price_cents,
                            leg2_price=pos.leg2_price_cents,
                            contracts=pos.leg1_contracts,
                            cost=cost,
                            profit=profit,
                            roi_pct=roi_pct,
                        )
                        print(f"\n{'*'*50}")
                        print(f"[{pos.market_ticker}] ARBITRAGE COMPLETE!")
                        print(f"  Both legs filled. Guaranteed profit: ${profit:.2f}  ({roi_pct:.1f}% ROI)")
                        print(f"{'*'*50}\n")
                    return

                elif status in ("canceled", "cancelled"):
                    if leg == 1:
                        pos.state = GameState.WATCHING
                        log_outcome(pos.market_ticker, "leg1_cancelled",
                                    leg1_price=pos.leg1_price_cents, contracts=pos.leg1_contracts,
                                    notes="order cancelled before fill")
                        print(f"[{pos.market_ticker}] Leg 1 cancelled — back to watching")
                    else:
                        pos.state = GameState.LEG1_FILLED
                        log_outcome(pos.market_ticker, "leg2_cancelled",
                                    leg1_price=pos.leg1_price_cents, contracts=pos.leg1_contracts,
                                    notes="leg2 cancelled; leg1 filled but no lock")
                        print(f"[{pos.market_ticker}] Leg 2 cancelled — re-watching for entry")
                    self.save_state()
                    return

            except Exception as e:
                print(f"[{pos.market_ticker}] Error polling leg {leg}: {e}")

        # Timed out — check fill/cancel status before trying to cancel
        try:
            resp = self.http.get_order(order_id)
            status = resp.get("order", {}).get("status", "")
            if status in ("executed", "filled"):
                if leg == 1:
                    pos.state = GameState.LEG1_FILLED
                    print(f"[{pos.market_ticker}] Leg 1 filled (detected at timeout)")
                else:
                    pos.state = GameState.COMPLETE
                    print(f"[{pos.market_ticker}] Leg 2 filled (detected at timeout) — COMPLETE")
                self.save_state()
                return
            elif status in ("canceled", "cancelled"):
                # Already cancelled by Kalshi — skip cancel call, just reset
                if leg == 1:
                    pos.state = GameState.WATCHING
                    log_outcome(pos.market_ticker, "leg1_cancelled",
                                leg1_price=pos.leg1_price_cents, contracts=pos.leg1_contracts,
                                notes="Kalshi auto-cancelled leg1 (30min expiry)")
                else:
                    pos.state = GameState.LEG1_FILLED
                    best = pos.best_gap_cents
                    if best is None:
                        gap_note = "no ticks recorded"
                    elif best > 0:
                        gap_note = f"closest gap: {best}¢ short of trigger"
                    else:
                        gap_note = f"reached trigger (gap={best}¢)"
                    log_outcome(pos.market_ticker, "no_swing",
                                leg1_price=pos.leg1_price_cents, contracts=pos.leg1_contracts,
                                notes=f"Kalshi auto-cancelled leg2; no momentum swing in time; {gap_note}")
                print(f"[{pos.market_ticker}] Leg {leg} expired (Kalshi auto-cancelled) — resetting state")
                self.save_state()
                return
        except Exception:
            pass

        try:
            self.http.cancel_order(order_id)
            if leg == 1:
                pos.state = GameState.WATCHING
                log_outcome(pos.market_ticker, "leg1_cancelled",
                            leg1_price=pos.leg1_price_cents, contracts=pos.leg1_contracts,
                            notes="leg1 timed out after 30min (bot cancelled)")
            else:
                pos.state = GameState.LEG1_FILLED
                log_outcome(pos.market_ticker, "no_swing",
                            leg1_price=pos.leg1_price_cents, contracts=pos.leg1_contracts,
                            notes="no momentum swing in 30min; leg2 cancelled")
            print(f"[{pos.market_ticker}] Leg {leg} timed out — cancelled")
        except Exception as e:
            if leg == 1:
                pos.state = GameState.WATCHING
                log_outcome(pos.market_ticker, "leg1_cancelled",
                            leg1_price=pos.leg1_price_cents, contracts=pos.leg1_contracts,
                            notes=f"leg1 cancel error: {e}")
            else:
                pos.state = GameState.LEG1_FILLED
                log_outcome(pos.market_ticker, "no_swing",
                            leg1_price=pos.leg1_price_cents, contracts=pos.leg1_contracts,
                            notes=f"leg2 cancel error: {e}")
            print(f"[{pos.market_ticker}] Leg {leg} cancel skipped ({e}) — resetting state")
        self.save_state()


# ----------------------------------------------------------------------
# WebSocket client wired to the bot
# ----------------------------------------------------------------------

class NBABotWebSocketClient(KalshiWebSocketClient):
    """
    Extends KalshiWebSocketClient to feed NBA ticker data into NBAArbitrageBot.
    Filters all incoming ticker messages for watched NBA markets only.
    """

    def __init__(self, *args, bot: NBAArbitrageBot, **kwargs):
        super().__init__(*args, **kwargs)
        self.bot = bot
        self._last_printed: Dict[str, int] = {}  # ticker -> last yes_ask printed
        self._tick_count: int = 0

    async def on_open(self):
        print(f"\n[WS] Connected — subscribing to tickers...")
        print(f"[WS] Watching: {', '.join(sorted(self.bot.watched_tickers))}")
        await self.subscribe_to_tickers()
        # Restart poll tasks for any positions resumed from state.json
        self.bot.resume_polling()

    async def on_message(self, message: str):
        try:
            data = json.loads(message)
        except (json.JSONDecodeError, TypeError):
            return

        if data.get("type") != "ticker":
            return

        msg = data.get("msg", {})
        market_ticker = msg.get("market_ticker", "")

        yes_ask_raw = msg.get("yes_ask") or msg.get("yes_ask_dollars")
        if yes_ask_raw is None:
            return

        if isinstance(yes_ask_raw, str):
            yes_ask_cents = round(float(yes_ask_raw) * 100)
        elif isinstance(yes_ask_raw, float):
            yes_ask_cents = round(yes_ask_raw * 100)
        else:
            yes_ask_cents = int(yes_ask_raw)

        if not (1 <= yes_ask_cents <= 99):
            return

        # Log tick when price changes for a watched market
        if market_ticker in self.bot.watched_tickers:
            last = self._last_printed.get(market_ticker)
            if last != yes_ask_cents:
                self._last_printed[market_ticker] = yes_ask_cents
                no_approx = 100 - yes_ask_cents
                pos = self.bot.positions.get(market_ticker)
                state_str = pos.state.value if pos else "new"

                if state_str == "watching":
                    # Show how far from entry trigger
                    best_entry = min(yes_ask_cents, no_approx)
                    gap = best_entry - self.bot.leg1_max_price
                    side = "Yes" if yes_ask_cents <= no_approx else "No"
                    if gap <= 0:
                        print(f"[{market_ticker}] TICK: Yes={yes_ask_cents}¢  No~{no_approx}¢  | {side} TRIGGERS @ {best_entry}¢  <=  {self.bot.leg1_max_price}¢ limit")
                    else:
                        print(f"[{market_ticker}] TICK: Yes={yes_ask_cents}¢  No~{no_approx}¢  | {side}={best_entry}¢ — {gap}¢ above entry limit")

                elif state_str == "leg1_filled":
                    # Show gap to leg2 trigger
                    max_leg2 = self.bot._max_leg2_price(pos.leg1_price_cents)
                    if pos.leg1_side == "yes":
                        leg2_price = no_approx
                        gap = leg2_price - max_leg2
                        print(f"[{market_ticker}] TICK: Yes={yes_ask_cents}¢  No~{no_approx}¢  | Leg2 needs No<={max_leg2}¢ — gap: {gap}¢")
                    else:
                        leg2_price = yes_ask_cents
                        gap = leg2_price - max_leg2
                        print(f"[{market_ticker}] TICK: Yes={yes_ask_cents}¢  No~{no_approx}¢  | Leg2 needs Yes<={max_leg2}¢ — gap: {gap}¢")

                elif state_str in ("leg1_placed", "leg2_placed"):
                    print(f"[{market_ticker}] TICK: Yes={yes_ask_cents}¢  No~{no_approx}¢  | ({state_str} — polling for fill)")

                else:
                    print(f"[{market_ticker}] TICK: Yes={yes_ask_cents}¢  No~{no_approx}¢  | state={state_str}")

        await self.bot.on_ticker(market_ticker, yes_ask_cents)
