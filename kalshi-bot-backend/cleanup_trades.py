#!/usr/bin/env python3
"""
Cleanup script to remove duplicate trades from trades.db
Keeps the oldest entry for each unique (ticker, leg1_price, leg2_price, contracts) combo.
"""

import sqlite3
from db import remove_duplicates, get_history

def main():
    # Show before state
    print("Before cleanup:")
    print(f"Total trades: {len(get_history(limit=10000))}")

    # Remove duplicates
    deleted = remove_duplicates()
    print(f"\nRemoved {deleted} duplicate trade(s)")

    # Show after state
    remaining = get_history(limit=10000)
    print(f"Remaining trades: {len(remaining)}")

    if remaining:
        print("\nMost recent trades:")
        for trade in remaining[:5]:
            print(f"  {trade['ticker']}: {trade['leg1_price']}¢ + {trade['leg2_price']}¢ @ {trade['contracts']} contracts")

if __name__ == "__main__":
    main()
