"""The only way in to the case desk: login, roles and rate limits. Accounts are managed from the command line:
python -m aml.gateway add NAME ROLE    (asks for a password; also changes an existing account)
python -m aml.gateway remove NAME
Caddy adds HTTPS in front; over plain HTTP the browser refuses the cookie, so nobody can log in."""
import hashlib
import hmac
import os
import secrets
import sys
from contextlib import asynccontextmanager
from getpass import getpass
from html import escape
from typing import Annotated, Literal
from urllib.parse import quote

import httpx
import redis
from fastapi import Depends, FastAPI, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from .common import db

ROLES = ("viewer", "analyst")  # a viewer reads cases, an analyst also decides them
HOURS = 8  # how long a login lasts
COOKIE = "__Host-session"  # browsers accept this prefix only over HTTPS and never let another host set it
LOGINS_PER_NAME, LOGINS, REQUESTS = 5, 30, 120  # per minute
store = redis.Redis(host="redis", decode_responses=True)
desk = httpx.Client(base_url="http://casedesk:8000", timeout=10)


def same_origin(request: Request):
    if request.method == "POST" and request.headers.get("sec-fetch-site") in ("cross-site", "same-site"):
        raise HTTPException(403, "cross-site request")


@asynccontextmanager
async def lifespan(_):
    with db() as conn:  # here and not in schema.sql, so databases made before the gateway get it too
        conn.execute("CREATE TABLE IF NOT EXISTS users (name text PRIMARY KEY, role text NOT NULL, "
                     "salt bytea NOT NULL, hash bytea NOT NULL, session_key uuid NOT NULL)")
    yield


app = FastAPI(lifespan=lifespan, dependencies=[Depends(same_origin)], docs_url=None, redoc_url=None, openapi_url=None)


def scrypt(password, salt):
    return hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=5)


def add(name, role, password):
    """Create or change an account. The new session_key ends every session the old one had."""
    if role not in ROLES or not 0 < len(name) <= 50 or not name.isascii() or not name.isprintable():
        raise SystemExit(f"need a plain name of up to 50 characters and a role: {' or '.join(ROLES)}")
    if not 12 <= len(password) <= 200:
        raise SystemExit("the password needs 12 to 200 characters")
    salt = os.urandom(16)
    with db() as conn:
        conn.execute("INSERT INTO users VALUES (%s, %s, %s, %s, gen_random_uuid()) ON CONFLICT (name) DO UPDATE SET "
                     "role = excluded.role, salt = excluded.salt, hash = excluded.hash, "
                     "session_key = excluded.session_key", [name, role, salt, scrypt(password, salt)])


def remove(name):
    with db() as conn:
        if not conn.execute("DELETE FROM users WHERE name = %s", [name]).rowcount:
            raise SystemExit("no such account")


def limit(key, most):
    """shortcut: counts per clock window, so a burst across two windows can reach twice the limit."""
    count, _, left = store.pipeline().incr(key).expire(key, 60, nx=True).ttl(key).execute()
    if count > most:
        raise HTTPException(429, f"too many requests, try again in {left} seconds", {"Retry-After": str(left)})


def session(token):
    return "session:" + hashlib.sha256(token.encode()).hexdigest()  # Redis never holds a usable token


def user(request: Request):
    """Who is asking. Read from Postgres every time, so a removed or changed account stops working at once."""
    key = store.get(session(request.cookies.get(COOKIE, "")))
    if key:
        with db() as conn:
            found = conn.execute("SELECT name, role FROM users WHERE session_key = %s", [key]).fetchone()
        if found:
            limit(f"limit:user:{found[0]}", REQUESTS)
            return found
    if request.url.path.startswith("/api/"):
        raise HTTPException(401, "log in first")
    raise HTTPException(303, "log in first", {"Location": "/login"})


User = Annotated[tuple, Depends(user)]


def forward(method, path, who):
    try:
        reply = desk.request(method, path, headers={"X-User": who[0], "X-Role": who[1]})
    except httpx.TransportError:
        raise HTTPException(502, "the case desk is not answering")
    headers = {k: reply.headers[k] for k in ("content-type", "location") if k in reply.headers}
    return Response(reply.content, reply.status_code, headers | {"Cache-Control": "no-store", "X-Frame-Options": "DENY"})


@app.get("/")
def page(who: User):
    return forward("GET", "/", who)


@app.get("/api/cases")
def cases(who: User):
    return forward("GET", "/api/cases", who)


@app.post("/cases/{alert_id}/{decision}")
def decide(alert_id: str, decision: Literal["approve", "reject"], who: User):
    if who[1] != "analyst":
        raise HTTPException(403, "only an analyst can decide a case")
    return forward("POST", f"/cases/{quote(alert_id, safe='')}/{decision}", who)


def login_page(problem=""):
    return ('<!doctype html><html lang="en"><meta charset="utf-8"><title>Log in: case desk</title>'
            '<meta name="viewport" content="width=device-width"><style>body{font-family:system-ui;max-width:20rem;'
            'margin:auto;padding:1rem}label,input{display:block;width:100%;box-sizing:border-box}'
            'input{margin:.25rem 0 1rem;padding:.5rem;font:inherit}</style><h1>Case desk</h1>'
            f'<p role="alert">{escape(problem)}</p><form method="post" action="/login">'
            '<label>Name<input name="name" autocomplete="username" required autofocus></label>'
            '<label>Password<input name="password" type="password" autocomplete="current-password" required></label>'
            '<button>Log in</button></form>')


@app.get("/login", response_class=HTMLResponse)
def show_login():
    return login_page()


@app.post("/login")
def login(name: Annotated[str, Form(max_length=50)], password: Annotated[str, Form(max_length=200)]):
    try:  # before the slow hash, so guessing cannot tie up the processor
        limit("limit:login", LOGINS)
        # shortcut: someone who knows a name can keep it locked out, limit by address too before going public
        limit(f"limit:login:{name}", LOGINS_PER_NAME)
    except HTTPException as e:
        return HTMLResponse(login_page(e.detail), 429, e.headers)
    with db() as conn:
        found = conn.execute("SELECT salt, hash, session_key FROM users WHERE name = %s", [name]).fetchone()
    salt, right, key = found or (b"0" * 16, b"", None)  # an unknown name takes as long as a wrong password
    if not hmac.compare_digest(scrypt(password, salt), right):
        return HTMLResponse(login_page("Wrong name or password."), 401)
    token = secrets.token_urlsafe(32)
    store.set(session(token), str(key), ex=HOURS * 3600)
    reply = RedirectResponse("/", 303)
    reply.set_cookie(COOKIE, token, max_age=HOURS * 3600, secure=True, httponly=True, samesite="lax")
    return reply


@app.post("/logout")
def logout(request: Request):
    store.delete(session(request.cookies.get(COOKIE, "")))
    reply = RedirectResponse("/login", 303)
    reply.delete_cookie(COOKIE, secure=True, httponly=True, samesite="lax")
    return reply


if __name__ == "__main__":
    match sys.argv[1:]:
        case ["add", name, role]:
            password = getpass("Password (12 characters or more): ")
            if getpass("Again: ") != password:
                raise SystemExit("the two passwords differ")
            add(name, role, password)
        case ["remove", name]:
            remove(name)
        case _:
            raise SystemExit(__doc__)
    print("done")
