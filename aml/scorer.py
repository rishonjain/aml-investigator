"""Scores one transfer with the champion model from MLflow. Holds no state: the detector keeps the 24-hour
history and sends the finished features.
shortcut: the model is read at startup, so restart the scorer after promoting another version."""
import numpy as np
from fastapi import FastAPI, HTTPException, Request
from opentelemetry import propagate

from .common import setup_tracing, tracer
from .features import NAMES
from .registry import champion

app = FastAPI()
setup_tracing("scorer")
loaded = champion()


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
    booster, threshold, version = loaded
    with tracer.start_as_current_span("score", context=propagate.extract(request.headers),
                                      attributes={"model.version": version}):
        p = float(booster.inplace_predict(np.array([[features[n] for n in NAMES]], np.float32))[0])
    return {"score": p, "alert": p >= threshold, "version": version}
