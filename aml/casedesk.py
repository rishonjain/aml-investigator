"""A person approves or rejects each case. It believes the X-User and X-Role headers, so only the gateway may reach it:
never publish its port, except read-only."""
import os
from contextlib import asynccontextmanager
from html import escape
from typing import Annotated

from fastapi import FastAPI, Header, HTTPException
from fastapi.responses import HTMLResponse, RedirectResponse
from opentelemetry import propagate
from psycopg.rows import dict_row

from .common import db, setup_tracing, tracer


@asynccontextmanager
async def lifespan(_):
    with db() as conn:  # for databases made before decisions had a name
        conn.execute("ALTER TABLE audit ADD COLUMN IF NOT EXISTS decided_by text")
    yield


app = FastAPI(lifespan=lifespan)
setup_tracing("casedesk")
# For a public demo: visitors can read cases but nobody can decide them.
READONLY = os.environ.get("CASEDESK_READONLY") == "1"


@app.get("/api/cases")
def cases():
    with db() as conn:
        return conn.cursor(row_factory=dict_row).execute("SELECT * FROM cases ORDER BY created").fetchall()


@app.get("/", response_class=HTMLResponse)
def page(x_user: Annotated[str, Header()] = "", x_role: Annotated[str, Header()] = ""):
    items = []
    can_decide = x_role == "analyst" and not READONLY
    for c in cases():
        buttons = "".join(
            f'<form method="post" action="/cases/{escape(c["alert_id"])}/{d}"><button>{d}</button></form>'
            for d in ("approve", "reject")) if c["status"] == "pending" and can_decide else ""
        items.append(
            f"<article><h2>{escape(c['account'])}: {escape(c['verdict'])}</h2>"
            f"<p>{escape(c['status'])} · {escape(c['mode'])} · cites {escape(', '.join(c['cited']))}</p>"
            f"<pre>{escape(c['summary'])}</pre>{buttons}</article>")
    account = (f'<form method="post" action="/logout">{escape(x_user)} ({escape(x_role)}) <button>Log out</button></form>'
               if x_user else "")
    return ('<!doctype html><html lang="en"><meta charset="utf-8"><title>Case desk</title>'
            "<style>body{font-family:system-ui;max-width:60rem;margin:auto;padding:1rem}"
            "pre{white-space:pre-wrap;overflow-wrap:anywhere}form{display:inline;margin-right:.5rem}</style>"
            f"<h1>Case desk</h1>{account}{''.join(items) or '<p>No cases yet.</p>'}")


@app.post("/cases/{alert_id}/{decision}")
def decide(alert_id: str, decision: str, x_user: Annotated[str, Header()] = "", x_role: Annotated[str, Header()] = ""):
    if READONLY:
        raise HTTPException(403, "read-only demo")
    if not x_user or x_role != "analyst":
        raise HTTPException(403, "only an analyst can decide a case")
    if decision not in ("approve", "reject"):
        raise HTTPException(404)
    with db() as conn:
        status = "approved" if decision == "approve" else "rejected"
        row = conn.execute("UPDATE cases SET status = %s WHERE alert_id = %s AND status = 'pending' "
                           "RETURNING trace", [status, alert_id]).fetchone()
        if not row:
            raise HTTPException(409, "case missing or already decided")
        with tracer.start_as_current_span(f"case {status}", context=propagate.extract(row[0] or {})):
            conn.execute("INSERT INTO audit (alert_id, decision, decided_by) VALUES (%s, %s, %s)",
                         [alert_id, status, x_user])
    return RedirectResponse("/", status_code=303)
