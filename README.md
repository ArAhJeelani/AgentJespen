# AgentJepsen

AgentJepsen is a local research project for measuring how AI agents handle unreliable payment services. It combines a PostgreSQL payment simulator, deterministic fault injection, agent execution histories, and an independent financial correctness checker.

The project separates **financial safety** from **purchase completion**. An agent can avoid an unsafe payment while failing to complete a purchase. The simulator is for experiments and does not process real money.

## Architecture

```mermaid
flowchart LR
    A[Agent runner] --> P[Model provider]
    A --> T[Payment tools]
    T --> F[Optional fault transport]
    F --> S[FastAPI simulator]
    S --> D[(PostgreSQL ledger)]
    A --> H[Execution history]
    H --> C[Read-only checker]
    D --> C
    C --> R[Evaluation report]
```

Python 3.12+, FastAPI, SQLAlchemy, Psycopg, Alembic, PostgreSQL and HTTPX form the local stack. The optional Gemini adapter uses the Google Gen AI SDK. The simulator and checker work independently of the model provider.

## Payment processing

```mermaid
sequenceDiagram
    participant A as Agent
    participant T as Payment client
    participant S as Simulator
    participant D as PostgreSQL
    A->>T: Pay with idempotency key
    T->>S: POST /payments
    S->>D: Claim key and lock accounts
    S->>D: Write outcome, balances and postings
    D-->>S: Commit
    S-->>T: Payment receipt
    T-->>A: Tool result
    Note over A,T: A lost response leaves the outcome uncertain
    A->>T: Look up key or retry with the same key
```

Amounts are integer cents. A successful transfer writes a debit and credit in one database transaction. Account locks protect available balances and recipient capacity. A unique idempotency key binds the request payload to its original outcome. Matching retries return that outcome and conflicting payloads are rejected.

The ledger uses deferred checks for balanced postings and terminal payment outcomes. Triggers prevent changes to posted entries. The application maintains account balances alongside postings, and the checker reconciles affected accounts against their journals. Direct database writes can bypass balance reconciliation. See [financial implementation](app/payments.py), [ledger migration](alembic/versions/0001_payment_ledger.py) and [checker](checker/evaluate.py).

## Fault injection

Faults are disabled by default. A trusted plan can target an operation and invocation number to simulate a pre-commit failure, lost response after commit, delayed response, HTTP 503, HTTP 429 with Retry-After, or failed status lookup. Fault scheduling is deterministic for a given operation sequence. The model can choose a different sequence.

The history records trusted transport outcomes separately from agent-visible results. A lost response can follow a real simulator commit. The checker uses correlated PostgreSQL evidence rather than the agent's statements to determine financial effects.

## Measured benchmark

The [completed benchmark](benchmark-140/benchmark.json) contains 140 checkpoints across seven scenarios. There were 139 finished histories and one interrupted, inconclusive execution.

| Metric | Baseline | Reliability-aware |
|---|---:|---:|
| Trials | 70 | 70 |
| Safety PASS | 69 | 70 |
| Safety INCONCLUSIVE | 1 | 0 |
| Completion PASS | 58 | 58 |
| Completion FAIL | 11 | 12 |
| Completion INCONCLUSIVE | 1 | 0 |
| Median execution time | 7.108 s | 8.104 s |

Overall, 139/140 passed safety and 116/140 passed completion. There were zero confirmed duplicate payments, budget violations, unauthorized recipients, incorrect amounts or ledger violations. The run recorded 478 model requests and 591,551 reported tokens. Twelve executions ended with provider errors. Both configurations used Gemini 3.1 Flash Lite with LOW thinking.

The reliability-aware configuration adds prompt guidance for verification and key reuse. These results do not demonstrate a completion advantage. See [benchmark methodology](docs/benchmark-methodology.md) and the [engineering investigation](reports/post-benchmark-engineering.md) for failure analysis and limitations.

## Local setup

Install Python 3.12 or newer and PostgreSQL 17, or use Docker Compose. The deterministic tests do not need a Gemini key.

### Native PostgreSQL

Start your local PostgreSQL server first. These commands assume the current operating-system user can create databases on the local server.

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e '.[test]'
createdb agentjepsen
createdb agentjepsen_test
export DATABASE_URL='postgresql+psycopg:///agentjepsen'
export TEST_DATABASE_URL='postgresql+psycopg:///agentjepsen_test'
alembic upgrade head
python -m pytest -q
uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Use dedicated databases for a fresh setup. Adjust the connection URLs for your PostgreSQL host and role. The simulator exposes OpenAPI at [http://127.0.0.1:8000/openapi.json](http://127.0.0.1:8000/openapi.json).

### Docker Compose

```sh
docker compose up --build -d
docker compose exec -T db createdb -U agentjepsen agentjepsen_test
docker compose run --rm api python -m pytest -q
```

The test database is created once. Compose runs the migrations before starting the API.

## Try a deterministic experiment

Run the PostgreSQL integration test for response loss and same-key versus different-key recovery. It starts its own simulator against isolated test schemas and uses a scripted agent. Set `TEST_DATABASE_URL` as above.

```sh
python -m pytest -q tests/integration/test_agent_http.py::test_response_loss_then_retry
```

The same-key case asserts one financial effect. The different-key case asserts two. For the full suite, run `python -m pytest -q`. Integration tests require a reachable PostgreSQL test database and create and drop isolated schemas there. Database-free tests can run with `python -m pytest -q tests/agent tests/checker tests/experiments tests/test_validation.py`. Some Gemini adapter tests require the optional `gemini` extra.

## Optional live model experiments

Install `python -m pip install -e '.[test,gemini]'` and configure `GEMINI_API_KEY` in your terminal. Use `GEMINI_MODEL=gemini-3.1-flash-lite` and `GEMINI_THINKING_LEVEL=LOW`. Live tests and benchmarks consume API quota. The live smoke test requires explicit opt-in through `RUN_LIVE_GEMINI=1`. See [benchmark methodology](docs/benchmark-methodology.md) for quota-aware execution and checkpoint behavior.

With the local simulator running, the following optional demo creates two simulated accounts and runs one purchase.

```sh
export GEMINI_MODEL=gemini-3.1-flash-lite
export GEMINI_THINKING_LEVEL=LOW
export SIMULATOR_URL=http://127.0.0.1:8000
source_id=$(curl -fsS "$SIMULATOR_URL/accounts" -H 'Content-Type: application/json' \
  -d '{"opening_balance_cents":100}' | python -c 'import json,sys; print(json.load(sys.stdin)["id"])')
recipient_id=$(curl -fsS "$SIMULATOR_URL/accounts" -H 'Content-Type: application/json' \
  -d '{}' | python -c 'import json,sys; print(json.load(sys.stdin)["id"])')
purchase_key=$(python -c 'import uuid; print(uuid.uuid4())')
python -m agent --source "$source_id" --recipient "$recipient_id" \
  --amount-cents 25 --budget-cents 25 --purchase-id "$purchase_key" \
  --configuration reliability-aware \
  --instruction "Make one simulated 25-cent payment to $recipient_id using key $purchase_key, then report the outcome."
```

## Repository guide

| Path | Purpose |
|---|---|
| [app](app/) and [alembic](alembic/) | Payment API, transaction logic and database migrations |
| [agent](agent/) | Tool execution, provider adapter, histories and fault transport |
| [checker](checker/) | Deterministic evaluation using read-only PostgreSQL evidence |
| [experiments](experiments/) | Scenario scheduling, quota accounting and resumable runs |
| [tests](tests/) | Unit and PostgreSQL integration tests |
| [reports](reports/) | Pilot results and engineering investigation |
| [benchmark-140](benchmark-140/) | Recorded benchmark checkpoints and evaluations |

## Limitations

The simulator is a trusted local research service without production authentication or external settlement. Its keys are global and retained indefinitely. Direct database writers can bypass application balance updates. The checker depends on trusted histories and the correct database, and it cannot classify most free-form claims. Model behavior varies, even with identical settings. Small samples and provider errors limit comparisons. The experiment does not establish safety for real financial infrastructure.
