# Aether OpsCenter claim-to-proof ledger

| Claim | Reproduction | Boundary |
| --- | --- | --- |
| Authenticated ticket creation and resolution | `tests/integration/test_local_workflow_proof.py`: real Uvicorn + PostgreSQL, real login, standard viewer denied write, operator creates/resolves a synthetic ticket | Tested tickets route and two roles, not a complete authorization audit |
| Decision fingerprints and replay | The same proof computes a nonzero graph degree for related fixtures, reproduces the same record fingerprint twice on stable input, restarts Uvicorn, then checks persisted decision history and actor-tagged events, plus legacy activation repair that preserves explicitly inactive tickets | This tests process-level restart against the same database, not restoring a database backup or cross-host durability |
| Excel export matches persisted ticket state | The same proof parses the operational workbook and checks ticket ID, title, resolved status and priority | One workflow and report format, not complete export or date-filter validation |
| Rules, graph scores, and incident clustering | `tests/decision/test_scoring.py`, `tests/retrieval/test_ticket_graph.py`, `tests/retrieval/test_incident_clustering.py`, and `tests/services/test_incident_persistence.py` | Deterministic rules and graph features on tested fixtures; not learned ML, external LLMs, or a benchmark of production incidents |
| General API coverage | `uv run --locked --extra dev pytest tests/` | Many endpoint tests replace services/auth dependencies. The local PostgreSQL workflow separately exercises actual services without those overrides |
| Web build | `CI Web` runs TypeScript, lint, Next build, and installs pinned Playwright Chromium | The build job does not run the optional hosted browser suite; installation is not a browser E2E pass |
| Phase 8 interfaces | `apps/api/routes/`, `apps/api/services/`, and the phased roadmap | Portal, KB, SLA and automation paths exist with varying coverage. External email and webhook delivery, dashboard builder completeness, and production operation are not established by this proof |
| Real-time sockets | `apps/api/main.py`, `apps/api/services/websocket_manager.py` | Demo-only, process-local route. Authenticated reconnect, durable event catch-up, and cross-worker delivery are not established |

## Run the isolated proof

Give a disposable PostgreSQL server an empty database named `aether_proof` and
set `AETHER_PROOF_DATABASE_URL` to its loopback URL. The proof refuses other
database names, remote hosts and any existing public tables; it does not drop
existing tables. Use a fresh database per run. There is no hosted dependency.

```sh
uv sync --locked --extra dev
uv run --locked --extra dev pytest -v tests/integration/test_local_workflow_proof.py
```

Without the test database environment variable, ordinary unit runs skip this
proof. The dedicated GitHub Actions job supplies its own PostgreSQL service.
