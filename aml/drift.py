"""Has the mix of scores moved since training? Population stability index (PSI) over ten score ranges.
Common rule of thumb: under 0.1 steady, over 0.25 look into it."""
import numpy as np


def shares(scores, edges):
    counts = np.bincount(np.searchsorted(edges, scores, side="right"), minlength=len(edges) + 1)
    return counts / counts.sum()


def baseline(scores):
    """Ranges that each hold about a tenth of these scores, and the share each really holds."""
    edges = np.unique(np.quantile(scores, np.linspace(0.1, 0.9, 9)))
    return {"edges": edges.tolist(), "shares": shares(scores, edges).tolist()}


def psi(base, scores):
    live, then = (np.maximum(s, 1e-4) for s in (shares(scores, base["edges"]), base["shares"]))  # no log of zero
    return float(np.sum((live - then) * np.log(live / then)))
