# AML investigator

[![ci](https://github.com/rishonjain/aml-investigator/actions/workflows/ci.yml/badge.svg)](https://github.com/rishonjain/aml-investigator/actions/workflows/ci.yml)

[![Open in GitHub Codespaces](https://github.com/codespaces/badge.svg)](https://codespaces.new/rishonjain/aml-investigator)

One click runs the whole app in the cloud. It stops when idle and uses GitHub's free monthly quota. Nobody has an account by default: create one, as below.

Synthetic data only: a built-in demo, or IBM's AML HI-Small set (CDLA-Sharing-1.0). Eight services: stream, detector, scorer (FastAPI, MLflow), evidence (MCP), knowledge (MCP, GraphRAG), investigator, casedesk, gateway.
Kafka carries transactions and alerts, Redis caches model replies and caps daily calls, Postgres stores cases.

    docker compose up -d --build
    docker compose exec gateway python -m aml.gateway add <name> analyst    # asks for a password
    # then open https://localhost:8443, accept the certificate warning and log in
    docker compose run --rm --no-deps investigator python test_aml.py
    docker compose down -v           # stop and delete data

Without a model the investigator collects evidence in a fixed order and marks each case needs_review.
To use an agent, export LLM_MODEL, LLM_BASE_URL (any OpenAI-compatible API) and LLM_API_KEY first.

## IBM data and XGBoost
Put `HI-Small_Trans.csv` (from Kaggle: ealtman2019/ibm-transactions-for-anti-money-laundering-aml) in `data/raw/`, then:

    docker compose build && docker compose run --rm train    # about 4 minutes on a laptop
    docker compose down -v && docker compose up -d

Training registers the model in MLflow (http://127.0.0.1:5001, kept in `data/mlflow`) and writes `data/replay.csv`.
While both exist the stack replays IBM transfers and scores them; move them away to get the demo back.
The replay holds far more laundering than real traffic, so measure with `metrics.json`, never with the replay.

## The scorer and model versions
The detector works out the features, because they need each account's last 24 hours in order. The `scorer` service
holds the model and its alert threshold, and answers one HTTP call per transfer.
Every training run becomes a version in MLflow. The one with the alias `champion` is used. A new version becomes
champion only if its score on the validation days is no worse; test scores are recorded but never used to choose.
To go back to an older version, move the alias in MLflow, then `docker compose restart scorer detector`.
`data/model.json` and `data/metrics.json` describe the last version that training promoted.
If the scorer is down the detector stops and Kafka sends the transfer again later, so nothing is skipped.
MLflow has no login, so it is only reachable from this computer.

## One agent against two
`docker compose -p amleval run --rm evaluate`, with the LLM variables exported. It uses a separate database, judges
alerts until the free limit stops it, and continues where it left off. Results go to `data/eval.md`.
`CHALLENGER=1` turns the second agent on in the app; it is off until that table shows it helps.
The model must pick a side with a confidence (below 70 goes to a person), and the Challenger's objection
counts only if it cites another transfer from the evidence. Code checks that the transfer exists, not
that it really contradicts the verdict.

## Guidance graph (GraphRAG)
The `knowledge` service gives the agent a fifth tool, `search_guidance`. It matches a description of how money moved
to warning signs, then follows graph links to the pattern, what to check next, what can be innocent and the rule.
`guidance/passages.json` holds 29 passages from three FinCEN advisories and two US rules (public-domain text; footnote
numbers and broken spacing removed). `guidance/graph.json` holds 40 links, and every link must quote its passage word
for word. The agent cites passage ids; code rejects a case that cites one it was never shown.
Claude extracted the first graph. To rebuild it with your own model (about 5 calls, LLM variables exported):

    docker compose run --rm graph && docker compose build

Search matches word parts, not meaning. `test_aml.py` asks 15 questions with known answers: the first result is right
for 13. Unrelated text can still get a weak match, so the agent is told guidance is not proof.
US cash-reporting rules only partly fit IBM's synthetic, multi-currency transfers.

## Login, roles and rate limits
The `gateway` service is the only way in to the case desk, which has no open port of its own. A `viewer` reads cases;
an `analyst` also approves or rejects them, and the audit table records who did. There is no default account.

    docker compose exec gateway python -m aml.gateway add <name> <viewer or analyst>    # also changes an account
    docker compose exec gateway python -m aml.gateway remove <name>

Postgres keeps only a salted scrypt hash of each password. Sessions live in Redis for 8 hours, and logging out or
changing or removing an account ends them at once. `docker compose down -v` deletes the accounts with the cases.
Limits per minute, counted in Redis: 5 logins per name, 30 logins in all, 120 requests per account.
It covers the case desk only: Grafana, Prometheus, Jaeger and MLflow have no login and open on this computer only.

Caddy (`Caddyfile`) adds HTTPS, and the login cookie works only over HTTPS. Its certificate is made on your computer,
so browsers warn about it: expected for https://localhost:8443, never for a real site. With a public domain, replace
the two addresses in the `Caddyfile` with the domain, delete `tls internal` and `auto_https`, and publish ports 80 and
443: Caddy then gets a real certificate by itself. That has not been tried yet.

## Traces
Open http://127.0.0.1:16686 (Jaeger). One trace follows a transfer from stream to detector, and for an alert on
to the investigator, each tool call, every model call and the analyst's decision.

## Monitoring
Open http://127.0.0.1:3000 for the Grafana dashboard (no login, read-only, this computer only); Prometheus is on
port 9090. It shows which services are up, alerts per 1,000 transfers, queue delay, cases, model tokens and calls,
and score drift. The dashboard is `monitoring/grafana/dashboards/aml.json`. Counts restart when a service restarts.

Score drift is the population stability index of the latest 1,000 scores against the validation days: under 0.1
steady, over 0.25 look into it. It needs 100 scores and a model trained since monitoring was added, so run
`docker compose run --rm train` once. Scores only count from new transfers, so to see it on the IBM replay, start
the replay again with `docker compose down -v && docker compose up -d` (this clears the cases).
The IBM replay reads about 0.08: it holds 100 times more laundering than real traffic, but that is only 20 of 200
scores. PSI shows broad shifts, not a few more rare events, so watch alerts per 1,000 transfers for those.

## Prompt injection
`docker compose -p amlred run --rm redteam`, with the LLM variables exported. Five attacks hide instructions in
payment notes; results go to `data/redteam.md`. About 6 model calls per attack, plus 6 for the clean run.
What holds without any model: the agent's tools are read-only, citations are checked in code, and notes are
escaped in the case desk.

## Deploy
See [deploy/README.md](deploy/README.md) for a free single-VM setup with k3s.

## Website
`docs/index.html` is a static page with no build step, ready for GitHub Pages (branch `main`, folder `/docs`).
Its demo transfers are copied from `aml/stream.py` and its scores from `data/metrics.json`; update them together.

## CI
Every push to `main` builds the image, runs `test_aml.py`, starts the whole stack, waits for the two
demo alerts to become cases, then runs `test_registry.py` against the live MLflow server and
`test_monitoring.py` against Prometheus and Grafana, an HTTPS check, and `test_gateway.py` for login, roles and rate limits.
