"""MCP server: GraphRAG over official laundering guidance.
Finds the warning signs that match an observation, then follows their links to the pattern, what else to
check, what can be innocent and which rule applies. Every link quotes a passage in guidance/passages.json."""
import json
from pathlib import Path

from mcp.server.fastmcp import FastMCP
from sklearn.feature_extraction.text import TfidfVectorizer

from .common import setup_tracing, traced_tool

GUIDANCE = Path(__file__).parent.parent / "guidance"
RELATIONS = {"sign_of", "related_to", "caution_for", "rule_for"}  # each link points at a pattern
MIN_SCORE = 0.15  # below this an observation counts as unmatched
mcp = FastMCP("knowledge", host="0.0.0.0", port=9100)


def problem(link, passages):
    """Why a link can't be trusted, or None. A quote must appear word for word in the passage it names."""
    if not isinstance(link, dict) or not all(
            isinstance(link.get(k), str) and link[k].strip() for k in ("from", "relation", "to", "source", "quote")):
        return "a field is missing"
    if link["relation"] not in RELATIONS:
        return "unknown relation"
    if link["source"] not in passages:
        return "unknown source"
    if len(link["quote"]) < 20 or link["quote"] not in passages[link["source"]]:
        return "the quote is not in the source"


class Graph:
    def __init__(self, documents, links):
        passages = {i: text for d in documents for i, text in d["passages"].items()}
        for link in links:
            if why := problem(link, passages):
                raise ValueError(f"{why}: {link}")
        self.links = links
        self.origin = {i: (d["title"], d["url"]) for d in documents for i in d["passages"]}
        self.signs = {}  # one sign can point at several patterns
        for link in links:
            if link["relation"] == "sign_of":
                self.signs.setdefault(link["from"], []).append(link)
        # shortcut: matches word parts, not meaning; use embeddings (pgvector) once the guidance outgrows a few pages
        self.vectorizer = TfidfVectorizer(analyzer="char_wb", ngram_range=(3, 5), sublinear_tf=True)
        self.index = self.vectorizer.fit_transform(
            f"{sign} {sign} {' '.join(link['quote'] for link in found)}" for sign, found in self.signs.items())

    def into(self, pattern, relation):
        return [link for link in self.links if link["to"] == pattern and link["relation"] == relation]

    def search(self, observation, limit=3):
        scores = (self.index @ self.vectorizer.transform([observation]).T).toarray().ravel()
        names = list(self.signs)
        best = [names[i] for i in scores.argsort()[::-1][:limit] if scores[i] >= MIN_SCORE]
        rows, patterns = [], []
        for sign in best:
            found = self.signs[sign]
            title, url = self.origin[found[0]["source"]]
            suggests = [link["to"] for link in found]
            patterns += [p for p in suggests if p not in patterns]
            rows.append({"guidance": found[0]["source"], "sign": sign, "quote": found[0]["quote"],
                         "suggests": suggests, "document": title, "url": url})
        for pattern in patterns[:2]:
            row = {"pattern": pattern, "check_next": [
                name for name in dict.fromkeys(l["from"] for l in self.into(pattern, "sign_of")) if name not in best][:4]}
            row["related"] = sorted({l["to"] if l["from"] == pattern else l["from"] for l in self.links
                                     if l["relation"] == "related_to" and pattern in (l["from"], l["to"])})
            for key, relation in (("caution", "caution_for"), ("rule", "rule_for")):
                row[key] = [{"guidance": l["source"], "says": l["from"]} for l in self.into(pattern, relation)[:1]]
            rows.append(row)
        return rows or [{"result": "no guidance matches; describe the movement of money in other words"}]


def load():
    read = lambda name: json.loads((GUIDANCE / name).read_text(encoding="utf-8"))
    return Graph(read("passages.json"), read("graph.json"))


graph = load()


@traced_tool(mcp)
def search_guidance(observation: str) -> list[dict]:
    """Official guidance (FinCEN, US rules) that matches how the money moved. Describe the movement in plain
    words, without account ids. Returns matching warning signs with quotes, what to check next, and cautions."""
    return graph.search(observation)


if __name__ == "__main__":
    setup_tracing("knowledge")
    mcp.run(transport="streamable-http")
