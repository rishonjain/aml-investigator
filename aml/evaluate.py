"""One agent against two on alerts the detector really raises on the IBM test days.
`prepare` builds the labelled cases (no model needed). Running it judges as many as the free limits
allow, then continues from there next time. Labels stay in the file and never reach the database."""
import asyncio
import json
import os
import sys
from pathlib import Path

import numpy as np
import redis
import xgboost as xgb

from .common import db
from .detector import INSERT, reason
from .investigator import investigate, llm

CASES, RESULTS, REPORT = Path("data/eval_cases.json"), Path("data/eval_results.jsonl"), Path("data/eval.md")


def prepare(per_class=10):
    from .features import NAMES, Features
    from .train import load, rows_of

    df = load()
    features = Features()
    X = np.empty((len(df), len(NAMES)), np.float32)
    for i, row in enumerate(rows_of(df)):
        X[i] = features(*row)
    test = np.flatnonzero(df.day >= 9)
    scores = xgb.Booster(model_file="data/model.json").inplace_predict(X[test])
    threshold = json.loads(Path("data/metrics.json").read_text())["threshold"]
    score = dict(zip(test[scores >= threshold], scores[scores >= threshold]))
    alerts = df.loc[sorted(score)].drop_duplicates(["src", "day"])  # one per account per day, like the detector
    dirty = set(df.src[df.label == 1]) | set(df.dst[df.label == 1])
    pools = [alerts[alerts.label == 1], alerts[(alerts.label == 0) & ~alerts.src.isin(dirty)]]
    # The first 40 drawn were looked at while the agents were designed, so they are never scored again.
    real, false = [pool.drop(pool.sample(20, random_state=7).index).sample(per_class, random_state=11)
                   for pool in pools]

    cases = []
    for i in (i for pair in zip(real.index, false.index) for i in pair):  # alternate, so partial runs stay balanced
        row = df.loc[i]
        past = df.iloc[: i + 1]
        past = past[past.ts >= row.ts - 3 * 86400]
        near = {row.src, row.dst} | set(past.dst[past.src == row.src])
        past = past[past.src.isin(near) | past.dst.isin([row.src, row.dst])].tail(5000)
        rows = [{"id": f"E{j:08d}", "src": t.src, "dst": t.dst, "amount": float(t.amount), "currency": t.currency,
                 "format": t.format, "memo": "",
                 "ts": f"{np.datetime64(int(t.ts), 's')}+00:00"}
                for j, t in zip(past.index, past.itertuples(index=False))]
        day = rows[-1]["ts"][:10]
        cases.append({"label": int(row.label), "rows": rows, "alert": {
            "alert_id": f"{row.src}:{day}", "account": row.src, "reason": reason(float(score[i]), rows[-1])}})
    CASES.write_text(json.dumps(cases))
    print(f"prepared {len(cases)} cases, half real laundering")


def results():
    return [json.loads(line) for line in RESULTS.read_text().splitlines()] if RESULTS.exists() else []


def run(cases):
    with db() as conn:  # this empties the transactions table, so never point it at the app's database
        if conn.execute("SELECT 1 FROM transactions WHERE id NOT LIKE 'E%%' LIMIT 1").fetchone():
            sys.exit("This database holds app data. Use: docker compose -p amleval run --rm evaluate")
    if not os.environ.get("LLM_MODEL"):
        sys.exit("Set LLM_MODEL, LLM_BASE_URL and LLM_API_KEY first.")
    os.environ["LLM_DAILY_CALLS"] = "2000"  # the provider's own limit is what stops a run
    chat = llm(redis.Redis(host="redis", decode_responses=True))
    done = {r["alert_id"] for r in results() if "final" in r}  # errors are retried
    for number, case in enumerate(cases, 1):
        flagged = case["rows"][-1]  # prepare() ends every history with the flagged transfer
        alert = case["alert"] | {"ts": flagged["ts"], "flagged": flagged["id"]}
        if alert["alert_id"] in done:
            continue
        with db() as conn:
            conn.execute("TRUNCATE transactions")
            conn.cursor().executemany(INSERT, case["rows"])
        mode, out = asyncio.run(investigate(alert, chat, challenger=True))
        record = {"alert_id": alert["alert_id"], "label": case["label"]}
        if mode == "scripted":
            error = out["summary"].split("\n")[0]
            if "Error code: 400" not in error and "Error code: 413" not in error:  # quota, key or network
                print(f"stopped at case {number}: {error[:300]}\nRun the same command later to continue.")
                return
            record["error"] = error[:300]
        else:
            record |= {"first": out["first_verdict"], "final": out["verdict"], "sent_back": bool(out["objection"]),
                       **{k: out[k] for k in ("rejected_objection", "first_leaning", "first_confidence",
                                              "leaning", "confidence")},
                       "summary": out["summary"],
                       **{k: out[k] for k in ("calls_first", "calls", "tokens_first", "tokens")}}
        with RESULTS.open("a") as f:
            f.write(json.dumps(record) + "\n")
        print(f"{number}/{len(cases)} laundering={case['label']} one={record.get('first')} "
              f"two={record.get('final')} tokens={record.get('tokens')}", flush=True)


def report():
    scored = [r for r in results() if "final" in r]
    real, false = [r for r in scored if r["label"]], [r for r in scored if not r["label"]]
    if not scored:
        return print("no results yet")

    def line(name, key, suffix):
        mark = lambda rows, verdict: f"{sum(r[key] == verdict for r in rows) if key else 0}/{len(rows)}"
        sus = (lambda rows: mark(rows, "suspicious")) if key else (lambda rows: f"{len(rows)}/{len(rows)}")
        cost = (f"{sum(r['calls' + suffix] for r in scored) / len(scored):.1f} | "
                f"{sum(r['tokens' + suffix] for r in scored) / len(scored):.0f}") if key else "0 | 0"
        return (f"| {name} | {sus(real)} | {mark(real, 'not_suspicious')} | {sus(false)} | "
                f"{mark(false, 'not_suspicious')} | {cost} |")

    text = "\n".join([
        f"{len(scored)} cases ({len(real)} real laundering, {len(false)} false alarms), "
        f"model {os.environ.get('LLM_MODEL') or 'unknown'}, {sum(r['sent_back'] for r in scored)} sent back, "
        f"{sum(r.get('rejected_objection', False) for r in scored)} objections rejected, "
        f"{len({r['alert_id'] for r in results()} - {r['alert_id'] for r in scored})} errors left out",
        "",
        "| setup | real: suspicious | real: dismissed | false: suspicious | false: dismissed | calls | tokens |",
        "|---|---|---|---|---|---|---|",
        line("detector alone", None, ""), line("one agent", "first", "_first"), line("two agents", "final", ""),
    ])
    REPORT.write_text(text + "\n")
    print(text)


if __name__ == "__main__":
    command = sys.argv[1] if len(sys.argv) > 1 else "run"
    if command == "prepare" or not CASES.exists():
        prepare()
    if command == "run":
        run(json.loads(CASES.read_text()))
    if command != "prepare":
        report()
