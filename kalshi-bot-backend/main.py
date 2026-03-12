import os
import asyncio
from dotenv import load_dotenv
from cryptography.hazmat.primitives import serialization

from clients import KalshiHttpClient, Environment
from bot import NBAArbitrageBot, NBABotWebSocketClient, STATE_FILE

# ── Credentials ──────────────────────────────────────────────────────────────
load_dotenv()
KEYID   = os.getenv('PROD_KEYID')
KEYFILE = os.getenv('PROD_KEYFILE')

with open(KEYFILE, "rb") as f:
    private_key = serialization.load_pem_private_key(f.read(), password=None)

http_client = KalshiHttpClient(
    key_id=KEYID,
    private_key=private_key,
    environment=Environment.PROD,
)

# ── Helpers ───────────────────────────────────────────────────────────────────

def _cents(val) -> int:
    """Convert a raw API price (int cents or float/string dollars) to cents."""
    if val is None:
        return 0
    if isinstance(val, str):
        return round(float(val) * 100)
    if isinstance(val, float):
        return round(val * 100)
    return int(val)


def _pick_nba_series() -> str:
    """
    Fetch Sports series, filter to Basketball+NBA, let user pick.
    Returns the series_ticker for NBA games (e.g. 'kxnbagame').
    """
    print("  Loading Basketball series...\n")
    try:
        resp = http_client.get_series(category="Sports")
        all_series = resp.get("series", [])
    except Exception as e:
        print(f"  Error fetching series: {e}\n")
        return ""

    # Filter to series tagged Basketball + NBA
    def tags(s):
        return s.get("tags") or []

    nba_series = [
        s for s in all_series
        if "Basketball" in tags(s) and "NBA" in tags(s)
    ]

    if not nba_series:
        print("  No NBA series found. Showing all Basketball series:\n")
        nba_series = [s for s in all_series if "Basketball" in tags(s)]

    if not nba_series:
        print("  No Basketball series found at all.\n")
        return ""

    col_w = 40
    print(f"  {'#':<4} {'Series':<{col_w}} {'Ticker'}")
    print(f"  {'-'*4} {'-'*col_w} {'-'*20}")
    for i, s in enumerate(nba_series, 1):
        title = s.get("title", s.get("ticker", ""))[:col_w]
        ticker = s.get("ticker", "")
        print(f"  {i:<4} {title:<{col_w}} {ticker}")
    print()

    if len(nba_series) == 1:
        chosen = nba_series[0]["ticker"]
        print(f"  Auto-selected: {chosen}\n")
        return chosen

    while True:
        raw = input("  Select series (e.g. 1): ").strip()
        try:
            idx = int(raw)
            if 1 <= idx <= len(nba_series):
                return nba_series[idx - 1]["ticker"]
        except ValueError:
            pass
        print(f"  Enter a number between 1 and {len(nba_series)}\n")


def _fetch_nba_markets(series_ticker: str) -> list:
    """
    Fetch open events for the series with nested markets, flatten to a market list.
    """
    print(f"  Fetching live games for '{series_ticker}'...\n")
    try:
        resp = http_client.get_events(
            series_ticker=series_ticker,
            status="open",
            with_nested_markets=True,
        )
        events = resp.get("events", [])
    except Exception as e:
        print(f"  Error fetching events: {e}\n")
        return []

    all_markets = []
    for event in events:
        for m in event.get("markets", []):
            m.setdefault("event_title", event.get("title", ""))
            all_markets.append(m)

    all_markets.sort(key=lambda m: m.get("volume", 0) or 0, reverse=True)
    return all_markets

def _display_markets(markets: list) -> None:
    if not markets:
        print("  No live NBA markets found right now.")
        return

    col_w = 42
    print(f"  {'#':<4} {'Market':<{col_w}} {'Yes Ask':>8}  {'No Ask':>8}  {'Volume':>10}")
    print(f"  {'-'*4} {'-'*col_w} {'-'*8}  {'-'*8}  {'-'*10}")
    for i, m in enumerate(markets, 1):
        title     = m.get("title", m.get("ticker", ""))[:col_w]
        yes_ask   = _cents(m.get("yes_ask"))
        no_ask    = _cents(m.get("no_ask"))
        volume    = m.get("volume", 0)
        yes_str   = f"{yes_ask}¢" if yes_ask else "—"
        no_str    = f"{no_ask}¢"  if no_ask  else "—"
        vol_str   = f"${volume:,.0f}" if volume else "—"
        print(f"  {i:<4} {title:<{col_w}} {yes_str:>8}  {no_str:>8}  {vol_str:>10}")
    print()

def _prompt_games(markets: list) -> set:
    """Let the user pick which games to monitor."""
    while True:
        raw = input('  Select games by number (e.g. "1,3" or "all"): ').strip().lower()
        if raw == "all":
            return {m["ticker"] for m in markets}
        try:
            indices = [int(x.strip()) for x in raw.split(",")]
            if all(1 <= i <= len(markets) for i in indices):
                return {markets[i - 1]["ticker"] for i in indices}
        except ValueError:
            pass
        print(f"  Invalid — enter numbers between 1 and {len(markets)}, or 'all'\n")

def _prompt_wager() -> float:
    while True:
        raw = input("  Wager per game ($):  ").strip().lstrip("$")
        try:
            v = float(raw)
            if v > 0:
                return v
        except ValueError:
            pass
        print("  Enter a positive dollar amount (e.g. 25)\n")

def _prompt_roi() -> float:
    """Return target ROI as a decimal (e.g. 0.25 for 25%)."""
    presets = {
        "1": ("5%  — easy,   fills often,  small profit", 0.05),
        "2": ("15% — medium, fills sometimes", 0.15),
        "3": ("25% — hard,   fills rarely,  solid profit", 0.25),
        "4": ("50% — rare,   big score", 0.50),
        "5": ("Custom", None),
    }
    print()
    print("  ROI target presets:")
    for k, (label, _) in presets.items():
        print(f"    {k})  {label}")
    print()
    while True:
        choice = input("  Choose (1-5): ").strip()
        if choice in presets:
            label, val = presets[choice]
            if val is not None:
                return val
            # Custom
            while True:
                raw = input("  Enter custom ROI % (e.g. 30): ").strip().rstrip("%")
                try:
                    v = float(raw)
                    if 0 < v < 100:
                        return v / 100
                except ValueError:
                    pass
                print("  Enter a percentage between 1 and 99\n")
        print("  Enter 1–5\n")

def _confirm_summary(tickers: set, wager: float, roi: float, markets: list) -> bool:
    max_combined = int(100 / (1 + roi))
    name_map = {m["ticker"]: m.get("title", m["ticker"]) for m in markets}

    print()
    print("  ┌─ Configuration ──────────────────────────────────────────┐")
    for t in sorted(tickers):
        print(f"  │  Game:   {name_map.get(t, t)}")
    print(f"  │  Wager:  ${wager:.2f} per game")
    print(f"  │  ROI:    ≥{roi*100:.0f}%  (max combined entry: {max_combined}¢)")
    print(f"  │  Leg 1 triggers when Yes price ≤ 40¢")
    print(f"  │  Leg 2 locks in profit when No  price ≤ {max_combined - 40}¢+")
    print("  └──────────────────────────────────────────────────────────┘")
    print()
    ans = input("  Start bot? (y/n): ").strip().lower()
    return ans == "y"

# ── Main ──────────────────────────────────────────────────────────────────────

def main():
    print()
    print("  ╔══════════════════════════════════════╗")
    print("  ║       NBA Momentum Arbitrage Bot     ║")
    print("  ╚══════════════════════════════════════╝")
    print()

    # ── Resume from saved state? ──────────────────────────────────────
    if os.path.exists(STATE_FILE):
        ans = input("  Saved session found. Resume? (y/n): ").strip().lower()
        if ans == "y":
            import json
            with open(STATE_FILE) as f:
                saved = json.load(f)
            wager = saved["wager_per_game"]
            roi   = saved["target_roi"]
            watched_tickers = set(saved["watched_tickers"])
            bot = NBAArbitrageBot(
                http_client=http_client,
                wager_per_game=wager,
                target_roi=roi,
                watched_tickers=watched_tickers,
                leg1_max_price_cents=saved.get("leg1_max_price", 40),
            )
            bot.load_and_resume()
            ws_client = NBABotWebSocketClient(
                key_id=KEYID,
                private_key=private_key,
                environment=Environment.PROD,
                bot=bot,
            )
            print("  Bot running — press Ctrl+C to stop.\n")
            try:
                asyncio.run(ws_client.connect())
            except KeyboardInterrupt:
                bot.save_state()
                print("\n  Bot stopped. State saved to state.json\n")
            return

    # ── Fresh start ───────────────────────────────────────────────────

    # 1. Pick NBA series (Basketball + NBA tagged)
    series_ticker = _pick_nba_series()
    if not series_ticker:
        print("  Could not determine series. Exiting.\n")
        return

    # 2. Fetch live game markets via events (with nested markets)
    markets = _fetch_nba_markets(series_ticker)
    if not markets:
        print("  No open markets found for that series.\n")
        return

    _display_markets(markets)

    # 3. Game selection
    watched_tickers = _prompt_games(markets)
    print(f"\n  Watching {len(watched_tickers)} game(s).\n")

    # 4. Wager
    wager = _prompt_wager()

    # 5. ROI target
    roi = _prompt_roi()

    # 6. Confirm + launch
    if not _confirm_summary(watched_tickers, wager, roi, markets):
        print("  Aborted.\n")
        return

    # 7. Build bot + websocket
    bot = NBAArbitrageBot(
        http_client=http_client,
        wager_per_game=wager,
        target_roi=roi,
        watched_tickers=watched_tickers,
        leg1_max_price_cents=40,
    )

    ws_client = NBABotWebSocketClient(
        key_id=KEYID,
        private_key=private_key,
        environment=Environment.PROD,
        bot=bot,
    )

    print("  Bot running — press Ctrl+C to stop.\n")
    try:
        asyncio.run(ws_client.connect())
    except KeyboardInterrupt:
        bot.save_state()
        print("\n  Bot stopped. State saved to state.json\n")


if __name__ == "__main__":
    main()
