"""Against the running demo: Prometheus reads the services, and every dashboard panel's query works."""
import json
import time
from urllib.parse import urlencode
from urllib.request import urlopen


def get(url):
    with urlopen(url, timeout=10) as response:
        return json.load(response)


def prom(query):
    return get("http://prometheus:9090/api/v1/query?" + urlencode({"query": query}))["data"]["result"]


def value(query):
    found = prom(query)
    return float(found[0]["value"][1]) if found else None


WANT = {"sum(up)": 3, "sum(aml_alerts_total)": 2, "sum(aml_cases_total)": 2,
        "count(aml_queue_delay_seconds_count > 0)": 2}  # both queues were read
for _ in range(30):
    got = {query: value(query) for query in WANT}
    if got == WANT:
        break
    time.sleep(1)
assert got == WANT, got
assert value("sum(aml_transfers_total)") > 100
for panel in get("http://grafana:3000/api/dashboards/uid/aml")["dashboard"]["panels"]:
    for target in panel["targets"]:
        prom(target["expr"])  # a query Prometheus cannot parse raises
print("ok")
