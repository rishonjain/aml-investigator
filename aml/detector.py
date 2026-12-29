"""Raises alerts: with the scorer service if it has a trained model, else with one hand-written rule for the demo."""
from datetime import datetime

import httpx
from prometheus_client import Counter

from .common import carrier, consume, db, ensure_topic, producer, publish, serve_metrics, setup_tracing
from .features import NAMES, Features

INSERT = """INSERT INTO transactions (id, src, dst, amount, currency, format, ts, memo)
VALUES (%(id)s, %(src)s, %(dst)s, %(amount)s, %(currency)s, %(format)s, %(ts)s, %(memo)s)
ON CONFLICT DO NOTHING"""
# Replay ids are in time order, so this is exactly what came before the first message after a restart.
HISTORY = """SELECT extract(epoch FROM ts)::float8, src, dst, amount, currency, format FROM transactions
WHERE ts >= %(ts)s::timestamptz - interval '24 hours' AND id < %(id)s ORDER BY id"""
INFLOW = """SELECT count(DISTINCT src), coalesce(sum(amount), 0) FROM transactions
WHERE dst = %(src)s AND amount < 10000
AND ts BETWEEN %(ts)s::timestamptz - interval '24 hours' AND %(ts)s::timestamptz"""


TRANSFERS = Counter("aml_transfers", "Transfers the detector has checked")
ALERTS = Counter("aml_alerts", "Alerts the detector has raised")


def reason(score, tx):
    return (f"model score {score:.2f} on {tx['id']}: sent {tx['amount']} {tx['currency']} "
            f"to {tx['dst']} by {tx['format']}")


def main():
    setup_tracing("detector")
    serve_metrics()
    ensure_topic("alerts")
    conn, out = db(), producer()
    # Any failed call stops the detector; Kafka sends the transfer again once it is back.
    scorer = httpx.Client(base_url="http://scorer:8100", timeout=10)
    model = scorer.get("/model").raise_for_status().json()["version"]
    state = None
    print("detecting with", f"model version {model}" if model else "the demo rule")

    def raise_alert(account, key, tx, reason):
        publish(out, "alerts", {"alert_id": f"{account}:{key}", "account": account, "ts": tx["ts"],
                                "flagged": tx["id"], "reason": reason})
        ALERTS.inc()
        print("alert", account, reason)

    def handle(tx):
        nonlocal state
        if "score" in tx and not model:
            raise SystemExit("The IBM replay needs a trained model: docker compose run --rm train")
        if model and state is None:
            state = Features()
            for row in conn.execute(HISTORY, tx):
                state(*row)
        conn.execute(INSERT, tx)
        TRANSFERS.inc()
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
            result = scorer.post("/score", json=dict(zip(NAMES, map(float, row))), headers=carrier())
            result = result.raise_for_status().json()
            if result["alert"]:  # one case per account per day
                raise_alert(tx["src"], tx["ts"][:10], tx, reason(result["score"], tx))

    consume("transactions", "detector", handle)


if __name__ == "__main__":
    main()
