"""Against the running demo: login, roles, rate limits and who decided what. Adds two accounts and decides both cases."""
import secrets

import httpx

from aml import gateway
from aml.common import db

URL = "https://caddy:8443"
password = secrets.token_urlsafe(16)


def client():
    return httpx.Client(base_url=URL, timeout=30, verify=False)  # CI checks the certificate itself with curl


def signed_in(name, role):
    gateway.add(name, role, password)
    c = client()
    reply = c.post("/login", data={"name": name, "password": password})
    assert reply.status_code == 303, reply.text
    cookie = reply.headers["set-cookie"].lower()
    assert cookie.startswith("__host-session=") and "secure" in cookie and "httponly" in cookie, cookie.split("=")[0]
    return c


gateway.store.delete("limit:login", *(f"limit:login:test-{n}" for n in ("viewer", "analyst", "nobody")))
anyone = client()
assert anyone.get("/").headers["location"] == "/login" and anyone.get("/login").status_code == 200
assert anyone.get("/api/cases").status_code == 401
assert anyone.get("/api/cases", headers={"X-User": "x", "X-Role": "analyst"}).status_code == 401  # headers prove nothing
assert anyone.get("/api/cases", cookies={gateway.COOKIE: "made-up"}).status_code == 401
assert client().post("/cases/x/approve").headers["location"] == "/login"
assert client().get("/docs").status_code == 404

viewer, analyst = signed_in("test-viewer", "viewer"), signed_in("test-analyst", "analyst")
first, second = [c["alert_id"] for c in viewer.get("/api/cases").json()][:2]
approve = f"/cases/{first}/approve"
assert "test-viewer" in viewer.get("/").text and "<button>approve" not in viewer.get("/").text
assert viewer.post(approve, headers={"X-Role": "analyst"}).status_code == 403  # cannot promote themselves
assert "<button>approve" in analyst.get("/").text
assert analyst.post(approve, headers={"sec-fetch-site": "same-site"}).status_code == 403  # another page's form
assert analyst.post(f"/cases/{first}/delete").status_code == 422
assert analyst.post(approve).status_code == 303 and analyst.post(approve).status_code == 409  # only once
assert analyst.post(f"/cases/{second}/reject").status_code == 303
with db() as conn:
    log = conn.execute("SELECT decision, decided_by FROM audit WHERE alert_id = ANY(%s) ORDER BY id", [[first, second]])
    assert log.fetchall() == [("approved", "test-analyst"), ("rejected", "test-analyst")]

old = dict(analyst.cookies)
assert analyst.post("/logout").status_code == 303
assert client().get("/api/cases", cookies=old).status_code == 401  # the server forgot it, not only the browser
analyst = signed_in("test-analyst", "analyst")
gateway.add("test-analyst", "viewer", password)
assert analyst.get("/api/cases").status_code == 401  # a changed account ends its sessions

gateway.store.delete("limit:login")
tries = [client().post("/login", data={"name": "test-nobody", "password": "wrong"}) for _ in range(6)]
assert [t.status_code for t in tries] == [401] * 5 + [429] and int(tries[-1].headers["retry-after"]) <= 60
gateway.store.delete("limit:user:test-viewer")
codes = [viewer.get("/api/cases").status_code for _ in range(gateway.REQUESTS + 1)]
assert codes == [200] * gateway.REQUESTS + [429], codes
gateway.remove("test-viewer")
gateway.store.delete("limit:user:test-viewer")
assert viewer.get("/api/cases").status_code == 401  # removed while logged in
gateway.remove("test-analyst")
print("ok")
