"""Rebuilds guidance/graph.json with a model: one call per document, usually. Code keeps a link only if its
quote is in the passage it names, and nothing is written unless every document gave links."""
import asyncio
import json
import os
import sys

import redis

from .investigator import llm, loop
from .knowledge import GUIDANCE, RELATIONS, Graph, problem

PROMPT = """Turn anti-money-laundering guidance into graph links. Read every passage and call submit_links once.
Each link goes from a short plain-English phrase to the name of a laundering pattern. relation is one of:
sign_of (a warning sign seen in account activity), caution_for (why the sign can be innocent),
rule_for (a legal duty or ban), related_to (from is another pattern's name).
source is the passage id. quote is 20 or more characters copied exactly from that passage.
Use at most 6 patterns, and reuse these names where they fit: {known}."""
LINKS = {"type": "function", "function": {
    "name": "submit_links", "description": "Save the links.",
    "parameters": {"type": "object", "required": ["links"], "properties": {"links": {"type": "array", "items": {
        "type": "object", "required": ["from", "relation", "to", "source", "quote"], "properties": {
            "from": {"type": "string"}, "relation": {"type": "string", "enum": sorted(RELATIONS)},
            "to": {"type": "string"}, "source": {"type": "string"}, "quote": {"type": "string"}}}}}}}}


async def build(documents, chat):
    links = []
    for doc in documents:
        known = ", ".join(sorted({link["to"] for link in links})) or "none yet"
        answer = await loop([{"role": "system", "content": PROMPT.format(known=known)},
                             {"role": "user", "content": json.dumps(doc["passages"], ensure_ascii=False)}],
                            [], LINKS, None, chat, set(), max_steps=2)
        found = (answer or {}).get("links") or []
        good = [link for link in found if not problem(link, doc["passages"])]
        print(f"{doc['id']}: kept {len(good)} of {len(found)} links", flush=True)
        if not good:
            raise RuntimeError(f"no usable links from {doc['id']}")
        links += good
    return links


def main():
    if not os.environ.get("LLM_MODEL"):
        sys.exit("Set LLM_MODEL, LLM_BASE_URL and LLM_API_KEY first.")
    documents = json.loads((GUIDANCE / "passages.json").read_text(encoding="utf-8"))
    links = asyncio.run(build(documents, llm(redis.Redis(host="redis", decode_responses=True))))
    Graph(documents, links)  # must load before it replaces the old one
    text = "[\n" + ",\n".join(json.dumps(link, ensure_ascii=False) for link in links) + "\n]\n"
    (GUIDANCE / "graph.json").write_text(text, encoding="utf-8")
    print(f"wrote {len(links)} links; run test_aml.py, then rebuild the image")


if __name__ == "__main__":
    main()
