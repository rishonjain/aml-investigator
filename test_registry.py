"""Against a real MLflow server: a version survives the round trip, and a worse one is not promoted."""
import uuid

import mlflow
import numpy as np
import xgboost as xgb

from aml.registry import champion, register

name = f"test-{uuid.uuid4().hex[:8]}"  # never the real model
X = np.random.default_rng(7).random((200, 3), np.float32)
train = lambda depth: xgb.train({"objective": "binary:logistic", "max_depth": depth}, xgb.DMatrix(X, X[:, 0] > .5), 3)
good, worse = train(3), train(1)
threshold = 0.1289631873369217
try:
    assert champion(name) is None
    ranges = {"edges": [0.5], "shares": [0.25, 0.75]}
    assert register(good, {}, {"validation_pr_auc": 0.5, "threshold": threshold}, name, ranges) == (1, True)
    assert register(worse, {}, {"validation_pr_auc": 0.4, "threshold": 0.9}, name) == (2, False)
    model, limit, version, base = champion(name)
    assert (limit, version, base) == (threshold, 1, ranges)
    assert (model.inplace_predict(X) == good.inplace_predict(X)).all()
    assert register(worse, {}, {"validation_pr_auc": 0.6, "threshold": 0.9}, name) == (3, True) and champion(name)[2:] == (3, None)
finally:
    client = mlflow.MlflowClient()
    if client.search_registered_models(f"name = '{name}'"):
        client.delete_registered_model(name)
    if found := client.get_experiment_by_name(name):
        client.delete_experiment(found.experiment_id)
print("ok")
