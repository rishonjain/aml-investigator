"""Scores one transfer with the champion model from MLflow. Holds no state: the detector keeps the 24-hour
history and sends the finished features.
shortcut: the model is read at startup, so restart the scorer after promoting another version."""
from collections import deque
from contextlib import asynccontextmanager

import numpy as np
from fastapi import FastAPI, HTTPException, Request
from opentelemetry import propagate
from prometheus_client import Gauge, Summary

from .common import serve_metrics, setup_tracing, tracer
from .drift import psi
from .features import NAMES
from .registry import champion


@asynccontextmanager
async def lifespan(_):
    serve_metrics()
    yield


app = FastAPI(lifespan=lifespan)
setup_tracing("scorer")
loaded = champion()
MIN_SCORES = 100  # fewer than this says nothing about the mix
recent = deque(maxlen=1000)


def score_drift():
    """PSI of the latest scores against the validation days, or NaN while there is nothing to compare."""
    if not loaded or not loaded[3] or len(recent) < MIN_SCORES:
        return float("nan")
    return psi(loaded[3], np.array(list(recent)))


SCORES = Summary("aml_score", "Scores the model has given")
Gauge("aml_score_drift_psi", "How far recent scores have moved since training").set_function(score_drift)
Gauge("aml_model_version", "Model version in use").set_function(lambda: loaded[2] if loaded else float("nan"))


@app.get("/model")
def model():
    """Which version is in use. A null version means nothing has been trained."""
    return {"version": loaded[2], "threshold": loaded[1]} if loaded else {"version": None}


@app.post("/score")
def score(features: dict[str, float], request: Request):
    if not loaded:
        raise HTTPException(503, "no trained model")
    if features.keys() != set(NAMES):
        raise HTTPException(422, f"expected exactly these features: {', '.join(NAMES)}")
    booster, threshold, version, _ = loaded
    with tracer.start_as_current_span("score", context=propagate.extract(request.headers),
                                      attributes={"model.version": version}):
        p = float(booster.inplace_predict(np.array([[features[n] for n in NAMES]], np.float32))[0])
    SCORES.observe(p)
    recent.append(p)
    return {"score": p, "alert": p >= threshold, "version": version}
