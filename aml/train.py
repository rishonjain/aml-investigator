"""Trains XGBoost on IBM HI-Small, registers it in MLflow and writes a small replay slice to data/.
If the new version becomes champion, data/model.json and data/metrics.json are updated to match it."""
import json

import numpy as np
import pandas as pd
import xgboost as xgb
from sklearn.metrics import average_precision_score, precision_recall_curve

from .drift import baseline
from .features import NAMES, Features
from .registry import register

RAW = "data/raw/HI-Small_Trans.csv"


def load():
    df = pd.read_csv(RAW, dtype={"From Bank": str, "To Bank": str, "Account": str, "Account.1": str})
    # After 10 Sept only a few hundred rows remain and ~60% are laundering: a generator artifact
    # that would inflate every score.
    df = df[df["Timestamp"] < "2022/09/11"].sort_values("Timestamp", kind="stable").reset_index(drop=True)
    when = pd.to_datetime(df["Timestamp"], format="%Y/%m/%d %H:%M", utc=True)
    return pd.DataFrame({
        "src": df["From Bank"] + "_" + df["Account"], "dst": df["To Bank"] + "_" + df["Account.1"],
        "amount": df["Amount Paid"], "currency": df["Payment Currency"], "format": df["Payment Format"],
        "ts": (when - pd.Timestamp(0, tz="UTC")).dt.total_seconds(), "day": when.dt.day,
        "label": df["Is Laundering"],
    })


def rows_of(df):
    return zip(df.ts, df.src, df.dst, df.amount, df.currency, df["format"])


def replay_slice(df, X):
    """200 test transfers to score, plus every earlier transfer that their features depend on."""
    recent = df[df.day >= 8]
    degree = pd.concat([recent.src, recent.dst]).value_counts()
    quiet = df[(df.day >= 9) & (df.src != df.dst)]
    quiet = quiet[(quiet.src.map(degree) <= 100) & (quiet.dst.map(degree) <= 100)]
    targets = pd.concat([quiet[quiet.label == 1].sample(20, random_state=7),
                         quiet[quiet.label == 0].sample(180, random_state=7)])
    accounts = set(targets.src) | set(targets.dst)
    part = df[(df.src.isin(accounts) | df.dst.isin(accounts))
              & df.ts.between(targets.ts.min() - 86400, targets.ts.max())]
    score = part.index.isin(targets.index)

    live = Features()  # proves the detector will see the same numbers the model was tested on
    for index, row, scored in zip(part.index, rows_of(part), score):
        values = live(*row)
        if scored:
            assert np.allclose(values, X[index], rtol=1e-4), (index, values, X[index])

    ids = [f"I{i:07d}" for i in range(len(part))]
    pd.DataFrame({
        "id": ids, "src": part.src.values, "dst": part.dst.values, "amount": part.amount.values,
        "currency": part.currency.values, "format": part["format"].values,
        "ts": pd.to_datetime(part.ts.values, unit="s", utc=True).strftime("%Y-%m-%dT%H:%M:%S+00:00"),
        "score": score.astype(int),
    }).to_csv("data/replay.csv", index=False)
    # Kept apart from the replay so that labels never reach the database or the agent.
    with open("data/replay_labels.json", "w") as f:
        json.dump([i for i, label, s in zip(ids, part.label, score) if s and label], f)
    return len(part)


def main():
    df = load()
    features = Features()
    X = np.empty((len(df), len(NAMES)), np.float32)
    for i, row in enumerate(rows_of(df)):
        X[i] = features(*row)
    assert (X[:, 1:3] >= 0).all(), "unknown currency or payment format"
    y = df.label.to_numpy()
    train, val, test = (df.day <= 6).to_numpy(), df.day.isin([7, 8]).to_numpy(), (df.day >= 9).to_numpy()
    print("features done:", train.sum(), val.sum(), test.sum(), flush=True)

    dval = xgb.DMatrix(X[val], y[val], feature_names=NAMES)
    params = {"objective": "binary:logistic", "eval_metric": "aucpr", "max_depth": 6, "eta": 0.1,
              "tree_method": "hist", "seed": 7}
    model = xgb.train(
        params, xgb.DMatrix(X[train], y[train], feature_names=NAMES), 400,
        evals=[(dval, "val")], early_stopping_rounds=30, verbose_eval=50)
    model = model[: model.best_iteration + 1]

    guesses = model.predict(dval)
    precision, recall, thresholds = precision_recall_curve(y[val], guesses)
    f1 = 2 * precision * recall / np.maximum(precision + recall, 1e-9)
    threshold = float(thresholds[np.argmax(f1[:-1])])  # chosen on validation, never on test

    scores = model.predict(xgb.DMatrix(X[test], feature_names=NAMES))
    truth, flagged = y[test], scores >= threshold
    hits = int((flagged & (truth == 1)).sum())
    metrics = {
        "split": "train 1-6 Sep, validation 7-8, test 9-10 (2022); 11-18 dropped",
        "rows": {"train": int(train.sum()), "validation": int(val.sum()), "test": int(test.sum())},
        "test_laundering": int(truth.sum()), "test_base_rate": float(truth.mean()),
        "validation_pr_auc": float(average_precision_score(y[val], guesses)),
        "pr_auc": float(average_precision_score(truth, scores)), "threshold": threshold,
        "alerts": int(flagged.sum()), "caught": hits,
        "precision": hits / max(int(flagged.sum()), 1), "recall": hits / int(truth.sum()),
        "precision_top_100": float(truth[np.argsort(scores)[-100:]].mean()),
        "trees": model.num_boosted_rounds(),
    }
    metrics["replay_rows"] = replay_slice(df, X)
    version, promoted = register(model, params, metrics, baseline=baseline(guesses))
    if promoted:
        model.save_model("data/model.json")
        with open("data/metrics.json", "w") as f:
            json.dump(metrics, f, indent=2)
    print(json.dumps(metrics, indent=2))
    print(f"version {version}:", "now champion, restart the scorer" if promoted else "worse than the champion, not used")


if __name__ == "__main__":
    main()
