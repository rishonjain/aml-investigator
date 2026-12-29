"""Replays data/replay.csv (IBM) if training has made it, else a small synthetic demo."""
import csv
import random
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .common import ensure_topic, producer, publish, setup_tracing

START = datetime(2026, 1, 5, 9, tzinfo=timezone.utc)
REPLAY = Path("data/replay.csv")


def replay():
    with REPLAY.open() as f:
        return [r | {"amount": float(r["amount"]), "score": r["score"] == "1", "memo": ""}
                for r in csv.DictReader(f)]


def transactions():
    rng = random.Random(7)
    rows = []

    def add(src, dst, amount, minute, memo=""):
        rows.append({"id": f"T{len(rows):04d}", "src": src, "dst": dst, "amount": amount,
                     "ts": (START + timedelta(minutes=minute)).isoformat(), "memo": memo,
                     "currency": "US Dollar", "format": "Wire"})

    for i in range(200):
        a, b = rng.sample(range(40), 2)
        add(f"ACC{a:03d}", f"ACC{b:03d}", rng.randint(50, 4000), i * 3, "transfer")
    # Structuring: many deposits just under 10,000, then moved on through a shell.
    for i in range(6):
        add(f"MULE{i}", "HUB1", rng.randint(9000, 9900), 100 + i * 7, "gift")
    add("HUB1", "SHELL1", 52000, 200, "consulting fee")
    add("SHELL1", "OFFSHORE9", 51000, 260, "invoice 88")
    # Looks similar, but it is a shop paying its supplier.
    for i in range(8):
        add(f"CUST{i}", "SHOP1", rng.randint(300, 900), 300 + i * 5, f"order {1000 + i}")
    add("SHOP1", "SUPPLIER1", 4200, 400, "stock invoice January")
    return sorted(rows, key=lambda r: r["ts"])


if __name__ == "__main__":
    setup_tracing("stream")
    ensure_topic("transactions")
    p = producer()
    rows = replay() if REPLAY.exists() else transactions()
    publish(p, "transactions", *rows)
    print(f"sent {len(rows)} transactions")
