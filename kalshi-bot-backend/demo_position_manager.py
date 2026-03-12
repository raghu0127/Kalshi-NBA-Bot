#!/usr/bin/env python3
"""
Demo: Position averaging with Claude decision-making.

Scenario:
  - Entered 10 contracts @ 32¢ (cost: $3.20)
  - Price drops to 17¢ (YES team getting stronger!)
  - We have $50 available capital
  - Question: Should we buy more at 17¢?
"""

import asyncio
from dotenv import load_dotenv
from position_manager import should_average_down
from db import get_history

load_dotenv()


async def main():
    print("\n" + "="*70)
    print("  POSITION AVERAGING DECISION")
    print("="*70 + "\n")

    print("📊 CURRENT POSITION:")
    print("  Contracts: 10")
    print("  Entry price: 32¢")
    print("  Cost: $3.20")
    print("  Current price: 17¢")
    print("  Price drop: 46.9% (STRONG signal!)")
    print("  Available capital: $50.00\n")

    print("Game context:")
    print("  Score: CHI 92 - BOS 98 (trailing by 6)")
    print("  Period: 2")
    print("  Clock: 3:45 (plenty of time)")
    print("  Status: In Progress\n")

    game_context = {
        "yes_team": "CHI",
        "no_team": "BOS",
        "yes_team_score": 92,
        "no_team_score": 98,
        "score_diff": 6,
        "period": 2,
        "game_clock": "3:45",
        "game_status": "In Progress",
    }

    recent_trades = get_history(20)

    print("🤖 ASKING CLAUDE...\n")

    should_add, confidence, num_contracts, reason = await should_average_down(
        market_ticker="KXNBAGAME-CHI-BOS",
        leg1_entry_price=32,
        current_yes_price=17,
        current_position_contracts=10,
        available_capital_usd=50.00,
        game_context=game_context,
        recent_trades=recent_trades,
    )

    print("-" * 70)
    decision = "✅ ADD CONTRACTS" if should_add else "❌ HOLD POSITION"
    confidence_bar = "█" * (confidence // 5) + "░" * ((100 - confidence) // 5)
    print(f"\n{decision}")
    print(f"Confidence: {confidence}% [{confidence_bar}]")
    print(f"Contracts to add: {num_contracts if should_add else 0}")
    print(f"Reasoning: {reason}\n")

    if should_add and num_contracts > 0:
        total_contracts = 10 + num_contracts
        new_avg = (32 * 10 + 17 * num_contracts) / total_contracts
        new_cost = new_avg * total_contracts / 100
        print(f"📈 RESULT IF WE ADD:")
        print(f"  New position: {total_contracts} contracts")
        print(f"  New average entry: {new_avg:.1f}¢ (was 32¢)")
        print(f"  Total cost: ${new_cost:.2f} (was $3.20)")
        print(f"  Improvement: {((32 - new_avg) / 32 * 100):.1f}% lower entry\n")

    print("-" * 70 + "\n")


if __name__ == "__main__":
    asyncio.run(main())
