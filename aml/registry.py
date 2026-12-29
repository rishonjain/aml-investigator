"""The scoring model's versions, kept in MLflow. The version with the alias `champion` is the one in use."""
import json
import os

import mlflow
import mlflow.xgboost
import xgboost as xgb
from mlflow.exceptions import MlflowException

NAME = "aml-scorer"


def champion_version(client, name):
    try:
        return client.get_model_version_by_alias(name, "champion")
    except MlflowException as e:
        if e.error_code in ("RESOURCE_DOES_NOT_EXIST", "INVALID_PARAMETER_VALUE"):  # no such model, or no champion yet
            return None
        raise  # MLflow is unreachable or broken: never mistake that for "no model"


def champion(name=NAME):
    """(model, alert threshold, version, score baseline or None), or None if nothing has been trained."""
    if not os.environ.get("MLFLOW_TRACKING_URI"):
        return None
    client = mlflow.MlflowClient()
    version = champion_version(client, name)
    if not version:
        return None
    model = mlflow.xgboost.load_model(f"models:/{name}/{version.version}")
    run = client.get_run(version.run_id).data
    baseline = json.loads(run.params.get("score_baseline", "null"))  # versions trained before monitoring lack it
    return model, run.metrics["threshold"], int(version.version), baseline


def register(model, params, metrics, name=NAME, baseline=None):
    """Save a new version. It becomes champion only if it is no worse on the validation days.
    Test scores are recorded but never used to choose."""
    client = mlflow.MlflowClient()
    current = champion_version(client, name)
    best = client.get_run(current.run_id).data.metrics["validation_pr_auc"] if current else 0
    mlflow.set_experiment(name)
    with mlflow.start_run():
        mlflow.log_params(params | ({"score_baseline": json.dumps(baseline)} if baseline else {}))
        mlflow.log_metrics({k: v for k, v in metrics.items() if isinstance(v, (int, float))})
        mlflow.log_dict(metrics, "metrics.json")
        info = mlflow.xgboost.log_model(model, name="model", registered_model_name=name,
                                        pip_requirements=[f"xgboost-cpu=={xgb.__version__}"])
    promoted = metrics["validation_pr_auc"] >= best
    if promoted:
        client.set_registered_model_alias(name, "champion", info.registered_model_version)
    return int(info.registered_model_version), promoted
