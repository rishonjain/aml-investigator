"""Raises alerts: with XGBoost if data/model.json exists, else with one hand-written rule for the demo."""
import json
from datetime import datetime
from pathlib import Path

import numpy as np
import xgboost as xgb

from .common import consume, db, ensure_topic, producer, publish, setup_tracing
from .features import Features

MODEL, METRICS = Path("data/model.json"), Path("data/metrics.json")
INSERT = """INSERT INTO transactions (id, src, dst, amount, currency, format, ts, memo)
VALUES (%(id)s, %(src)s, %(dst)s, %(amount)s, %(currency)s, %(format)s, %(ts)s, %(memo)s)
ON CONFLICT DO NOTHING"""
# Replay ids are in time order, so this is exactly what came before the first message after a restart.
HISTORY = """SELECT extract(epoch FROM ts)::float8, src, dst, amount, currency, format FROM transactions
WHERE ts >= %(ts)s::timestamptz - interval '24 hours' AND id < %(id)s ORDER BY id"""
INFLOW = """SELECT count(DISTINCT src), coalesce(sum(amount), 0) FROM transactions
WHERE dst = %(src)s AND amount < 10000
AND ts BETWEEN %(ts)s::timestamptz - interval '24 hours' AND %(ts)s::timestamptz"""


def reason(score, tx):
    return (f"model score {score:.2f} on {tx['id']}: sent {tx['amount']} {tx['currency']} "
            f"to {tx['dst']} by {tx['format']}")


def main():
    setup_tracing("detector")
    ensure_topic("alerts")
    conn, out = db(), producer()
    model = xgb.Booster(model_file=MODEL) if MODEL.exists() else None
    threshold = json.loads(METRICS.read_text())["threshold"] if model else None
    state = None
    print("detecting with", "XGBoost" if model else "the demo rule")

    def raise_alert(account, key, tx, reason):
        publish(out, "alerts", {"alert_id": f"{account}:{key}", "account": account, "ts": tx["ts"],
                                "flagged": tx["id"], "reason": reason})
        print("alert", account, reason)

    def handle(tx):
        nonlocal state
        if model and state is None:
            state = Features()
            for row in conn.execute(HISTORY, tx):
                state(*row)
        conn.execute(INSERT, tx)
        if not model:
            senders, total = conn.execute(INFLOW, tx).fetchone()
            conn.commit()
            if senders >= 5 and tx["amount"] >= 0.8 * total:
                raise_alert(tx["src"], tx["id"], tx,
                            f"{senders} senders paid in {total:.0f}, then {tx['amount']:.0f} moved to {tx['dst']}")
            return
        conn.commit()
        row = state(datetime.fromisoformat(tx["ts"]).timestamp(), tx["src"], tx["dst"],
                    tx["amount"], tx["currency"], tx["format"])
        if tx.get("score"):
            p = float(model.inplace_predict(np.array([row], np.float32))[0])
            if p >= threshold:  # one case per account per day
                raise_alert(tx["src"], tx["ts"][:10], tx, reason(p, tx))

    consume("transactions", "detector", handle)


if __name__ == "__main__":
    main()
