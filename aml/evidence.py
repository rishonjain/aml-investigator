"""MCP server: the only way the agent can look at data. All tools are read-only."""
from mcp.server.fastmcp import FastMCP
from psycopg.rows import dict_row

from .common import db, setup_tracing, traced_tool

mcp = FastMCP("evidence", host="0.0.0.0", port=9000)
tool = traced_tool(mcp)
WATCHLIST = {"OFFSHORE9": "synthetic sanctions entry"}
# Results stay short so that a case fits inside a free model's tokens-per-minute limit.
COLS = "id, src, dst, amount, currency, format, ts::text AS ts, memo"


def query(sql, *args):
    with db() as conn:
        return conn.cursor(row_factory=dict_row).execute(sql, args).fetchall()


@tool
def account_history(account: str) -> list[dict]:
    """The latest 25 transactions sent or received by the account, oldest first."""
    return query(f"""SELECT * FROM (SELECT {COLS} FROM transactions WHERE src = %s OR dst = %s
        ORDER BY transactions.ts DESC, id DESC LIMIT 25) latest ORDER BY ts, id""", account, account)


@tool
def trace_funds(account: str) -> list[dict]:
    """Follow money leaving the account, up to 3 hops forward in time (25 transfers at most)."""
    return query(f"""WITH RECURSIVE hops AS (
        SELECT t.*, 1 AS depth FROM transactions t WHERE src = %s
        UNION
        SELECT t.*, h.depth + 1 FROM transactions t JOIN hops h ON t.src = h.dst AND t.ts > h.ts
        WHERE h.depth < 3 AND t.src <> t.dst)
        SELECT {COLS}, min(depth) AS depth FROM hops
        GROUP BY id, src, dst, amount, currency, format, hops.ts, memo
        ORDER BY depth, hops.ts, id LIMIT 25""", account)


@tool
def linked_accounts(account: str) -> list[dict]:
    """Top 20 counterparties of the account with how often and how much, per currency."""
    return query("""SELECT CASE WHEN src = %s THEN dst ELSE src END AS counterparty, currency,
        count(*)::int AS transfers, round(sum(amount)::numeric, 2)::float8 AS total
        FROM transactions WHERE src = %s OR dst = %s GROUP BY 1, 2 ORDER BY transfers DESC, total DESC, 1 LIMIT 20""",
                 account, account, account)


@tool
def screen_sanctions(account: str) -> dict:
    """Check an account against the watchlist."""
    return {"account": account, "listed": account in WATCHLIST, "entry": WATCHLIST.get(account)}


if __name__ == "__main__":
    setup_tracing("evidence")
    mcp.run(transport="streamable-http")
