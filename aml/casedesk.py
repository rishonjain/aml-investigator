"""A person approves or rejects each case. Local only.
shortcut: no login, add authentication before exposing this to the internet."""
import os
from html import escape

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from opentelemetry import propagate
from psycopg.rows import dict_row

from .common import db, setup_tracing, tracer

app = FastAPI()
setup_tracing("casedesk")
# For a public demo: visitors can read cases but nobody can decide them.
READONLY = os.environ.get("CASEDESK_READONLY") == "1"


@app.get("/api/cases")
def cases():
    with db() as conn:
        return conn.cursor(row_factory=dict_row).execute("SELECT * FROM cases ORDER BY created").fetchall()


@app.get("/", response_class=HTMLResponse)
def page():
    items = []
    for c in cases():
        buttons = "".join(
            f'<form method="post" action="/cases/{escape(c["alert_id"])}/{d}"><button>{d}</button></form>'
            for d in ("approve", "reject")) if c["status"] == "pending" and not READONLY else ""
        items.append(
            f"<article><h2>{escape(c['account'])}: {escape(c['verdict'])}</h2>"
            f"<p>{escape(c['status'])} · {escape(c['mode'])} · cites {escape(', '.join(c['cited']))}</p>"
            f"<pre>{escape(c['summary'])}</pre>{buttons}</article>")
    return ('<!doctype html><html lang="en"><meta charset="utf-8"><title>Case desk</title>'
            "<style>body{font-family:system-ui;max-width:60rem;margin:auto;padding:1rem}"
            "pre{white-space:pre-wrap;overflow-wrap:anywhere}form{display:inline;margin-right:.5rem}</style>"
            f"<h1>Case desk</h1>{''.join(items) or '<p>No cases yet.</p>'}")


@app.post("/cases/{alert_id}/{decision}")
def decide(alert_id: str, decision: str, request: Request):
    if READONLY:
        raise HTTPException(403, "read-only demo")
    if request.headers.get("sec-fetch-site") in ("cross-site", "same-site"):
        raise HTTPException(403, "cross-site request")
    if decision not in ("approve", "reject"):
        raise HTTPException(404)
    with db() as conn:
        status = "approved" if decision == "approve" else "rejected"
        row = conn.execute("UPDATE cases SET status = %s WHERE alert_id = %s AND status = 'pending' "
                           "RETURNING trace", [status, alert_id]).fetchone()
        if not row:
            raise HTTPException(409, "case missing or already decided")
        with tracer.start_as_current_span(f"case {status}", context=propagate.extract(row[0] or {})):
            conn.execute("INSERT INTO audit (alert_id, decision) VALUES (%s, %s)", [alert_id, status])
    return RedirectResponse("/", status_code=303)
