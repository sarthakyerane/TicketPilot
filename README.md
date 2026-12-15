# TicketPilot

AI-powered support ticket analysis with a REST API and Streamlit dashboard. Ask questions, inspect exact query results, and flag statistical anomalies.

Published: December 15, 2026.

## Run locally

Python 3.11+ is required. From the repository folder:

```bash
python -m pip install -r requirements.txt
```

Optionally copy `.env.example` to `.env` (`Copy-Item .env.example .env` in PowerShell, or `cp .env.example .env` in a POSIX shell). Set a Groq key, prepare Ollama, or configure both:

```env
GROQ_API_KEY=your_key
GROQ_MODEL=openai/gpt-oss-20b
OLLAMA_BASE_URL=http://127.0.0.1:11434
OLLAMA_MODEL=llama3.2:latest
```

For local inference, [install Ollama](https://ollama.com/download), then download the model once:

```bash
ollama pull llama3.2:latest
```

Ollama must be running; use `ollama serve` if its desktop service is not already running. Then start both TicketPilot interfaces with one command:

```bash
python run.py
```

- Dashboard: http://localhost:8501
- API documentation: http://localhost:8000/docs
- Health: http://localhost:8000/health

The supervisor stops both child processes when interrupted or when either exits. API-only startup is `python -m uvicorn main:app`; UI-only startup is `python -m streamlit run streamlit_app.py`.

Missing LLM credentials never block startup. With no working provider, exact answers remain available for the limited offline catalog below; unrestricted natural-language queries require Groq or Ollama.

## Run with Docker

With Docker Desktop running, start the API and UI:

```bash
docker compose up --build
```

Compose reads optional variables from `.env`; a missing `.env` is allowed. Both services bind to localhost, run as a non-root user, and use Python-based health checks. The data mount is read-only. Docker uses `DOCKER_OLLAMA_BASE_URL` (default `http://host.docker.internal:11434`) to reach an Ollama server on the host. This is separate from the local Python setting `OLLAMA_BASE_URL`.

To also run Ollama inside Docker and download its model automatically:

```bash
docker compose -f docker-compose.yml -f docker-compose.ollama.yml up --build
```

The first run needs internet access and sufficient disk/RAM for the model. While it downloads, the app can use Groq or the offline catalog. Later runs reuse the `ollama_models` volume. Stop using the matching `docker compose ... down` command; model files are retained unless the volume is explicitly removed.

## Architecture and design

```mermaid
flowchart TD
    CSV[CSV / XLSX] --> Ingest[Normalize and validate schema]
    Ingest --> DB[In-memory SQLite / pandas]
    API[FastAPI] --> Query[Query planner]
    UI[Streamlit] --> Query
    Query --> Chain[Shared LLM service]
    Chain --> Groq[Groq primary]
    Groq -->|failure / invalid output| Ollama[Local Ollama]
    Ollama -->|both unavailable| Offline[Limited offline catalog]
    Query --> Plan[Pydantic plan validation]
    Plan --> SQL[Read-only SQLite boundary]
    SQL --> DB
    Plan --> Stats[Statistical anomaly tools]
    Stats --> DB
    SQL --> Results[Exact rows and grounded answer]
    Stats --> Results
```

- **Python, pandas and SQLite:** no database server or migration setup; appropriate for a 500-row analytical prototype.
- **Groq:** hosted primary provider, configurable model. A supported model is selected rather than relying on a retired identifier.
- **Ollama:** local fallback without a cloud API key. It must be running with the configured model installed.
- **FastAPI and Streamlit:** share the same business modules. The UI calls these modules directly; the two processes each have an immutable dataset snapshot.
- **Pydantic:** validates model output before execution. SQL and anomaly detection are distinct plan types.
- **Statistical tools:** anomaly questions invoke actual IQR/Z-score detectors instead of asking the LLM to invent thresholds.

See [architecture and walkthrough notes](docs/ARCHITECTURE.md) for decisions, recovery behavior and scaling trade-offs.

## Availability and SQL safety

Requests try **Groq → Ollama**. Each provider has explicit timeouts, at most one retry by default, and a 30-second cooldown after failures. Invalid JSON, invalid plan fields and invalid SQL get a repair attempt before fallback. Authentication and missing-model errors immediately advance to the next provider. SDK retries are disabled to avoid multiplying the retry budget.

If both providers fail:

- Documented offline questions return computed answers with `mode: "offline"` and a visible warning.
- Other natural-language questions return HTTP 503 with retry guidance; the API process remains available.
- Health, dashboard, SQL Explorer and statistical anomalies continue working.
- Anomaly summaries use labelled statistical text.
- If only prose generation fails, the already-computed query result is retained and rendered deterministically.

No software can guarantee zero downtime. Invalid datasets, unavailable hardware and application defects can still prevent service. Local inference availability and answer accuracy depend on the installed model.

Every SQL entry point uses the same SQLite boundary: `query_only`, an operation authorizer, a table/function allowlist, one statement per request, a two-second execution budget and a result cap. Read-only CTEs are supported. Writes, attachment of files/databases, schema access, extension loading and unsafe functions are denied. Natural-language results are capped at 50 rows; raw SQL results at 1,000. Responses explicitly report truncation. Answers use deterministic formatting by default, avoiding an extra inference call and keeping all numbers grounded. Set `LLM_EXPLANATIONS=true` for optional LLM prose; exact computed results are always retained.

## Dataset and time policy

The bundled CSV/XLSX are matching **sample data**, containing 500 tickets from January 1 through March 30, 2024. They are not asserted to be the original assessment CSV. Replace the sample with the evaluator's supplied file or set `DATA_FILE` to its path. Do not run the sample generator over the evaluator's file.

Both full column names and the assessment preview aliases are accepted:

| Alias | Canonical column |
|---|---|
| `resp_time_hrs` | `response_time_hrs` |
| `resol_time_hrs` | `resolution_time_hrs` |
| `cust_rating` | `customer_rating` |

Headers are normalized before parsing. Missing fields, duplicate ticket IDs, invalid timestamps, invalid categories/statuses/priorities, negative durations and ratings outside integer 1–5 produce clear errors. Blank duration/rating values are preserved as null. Extra columns are excluded from the query schema. Timestamps with offsets are normalized to UTC; naive timestamps are interpreted as UTC.

`REFERENCE_TIME=dataset` uses the latest ticket timestamp, **2024-03-30 18:06:00 UTC** for the sample. Query prompts, offline queries and overdue detection share this reference. Set `REFERENCE_TIME=now` for current UTC time, or use an explicit ISO timestamp.

- “This month” means ticket creation from the first day of the reference month through the reference timestamp.
- “This week” means ticket creation from Monday 00:00 UTC through the reference timestamp.
- There is no `resolved_at` column. Monthly resolved counts therefore mean currently resolved tickets *created* in that month.
- Unresolved age comes from `created_at`; a null resolution duration is never treated as zero.

## Example questions and verified computed outputs

These are the supported offline question forms, also accepted by the LLM path. Values below are reproducible with the bundled sample and the default time policy:

| Question | Computed result |
|---|---|
| How many tickets are currently open? | 111 |
| Which agent resolved the most tickets this month? | AGT-01, 16 |
| Show me all Critical tickets not resolved within 12 hours. | 34 matching tickets |
| What is the average customer rating for Technical category tickets? | 3.74 / 5 |
| Are there any anomalies in resolution times this week? | 5 resolution outliers |
| How many critical tickets are unresolved? | 31 |
| Which agent has the lowest average customer rating? | AGT-08, 3.48 / 5 |

The offline catalog also accepts the top resolver without a month restriction, high-priority unresolved counts, average ratings for Billing/General, positive hour thresholds in the Critical-ticket query, and resolution anomalies without a time filter or with “this month.” Other phrasings require an LLM; the catalog does not pretend to understand arbitrary questions.

For a complete reproducible check:

```bash
python scripts/evaluate.py --provider offline
python scripts/evaluate.py --provider groq
python scripts/evaluate.py --provider ollama
python scripts/evaluate.py --provider chain
```

For recognized catalog question forms, the LLM-generated result is also checked against a deterministic semantic contract; mismatches trigger repair or fallback. Other phrasings rely on the model. Live modes fail their check if they silently use offline recovery. They compare results against independent pandas calculations. Reports can be saved with `--output report.json`.

An abridged offline API response:

```json
{
  "success": true,
  "question": "How many tickets are currently open?",
  "data": [{"open_tickets": 111}],
  "answer": "The computed open tickets is 111.",
  "provider": "offline",
  "mode": "offline",
  "degraded": true,
  "reference_time": "2024-03-30 18:06:00"
}
```

## REST API

| Method | Endpoint | Purpose |
|---|---|---|
| GET | `/health` | Application liveness, dataset, time policy and observed provider status |
| POST | `/query` | JSON `{"question":"..."}`; SQL or statistical tool plan |
| GET | `/anomalies?llm_summary=false` | All statistical flags without provider requests |
| GET | `/anomalies` | Flags plus Groq/Ollama or deterministic summary |
| GET | `/anomalies/{type}` | One supported detector |
| GET | `/analytics` | Full dashboard data |
| GET | `/analytics/agents` | Agent performance and rankings |
| GET | `/analytics/sla` | Resolved-ticket SLA breaches by priority |
| POST | `/sql` | JSON `{"sql":"SELECT ..."}`; read-only exploration |

```bash
curl -X POST http://localhost:8000/query -H "Content-Type: application/json" -d '{"question":"How many tickets are currently open?"}'
```

`/health` status `ok` means the application and dataset are available. Provider status is `unverified` until an inference request is observed; it is not a synthetic readiness probe. HTTP 400 identifies invalid queries, 422 invalid request shapes/lengths, and 503 an unavailable LLM for a question outside offline coverage. Provider exceptions and credentials are not exposed in responses.

## Anomaly methods

| Detector | Rule |
|---|---|
| `slow_resolution` | Duration > Q3 + 2 × IQR; minimum 10 non-null observations |
| `overdue_high_priority` | Open/Escalated High or Critical ticket age > 24 hours |
| `critical_unresolved` | Any unresolved Critical ticket |
| `slow_response` | First-response time > Q3 + 2.5 × IQR; minimum 10 observations |
| `low_rated_agents` | Agent mean rating below the agent-mean population average with absolute sample Z-score > 1.5; at least 5 rated tickets and 3 eligible agents |

For the sample: **18, 80, 31, 0 and 2 flags**, respectively. Total **131 flags** cover **98 unique ticket IDs** plus agent-level findings; categories can overlap. Time-filtered resolution anomalies use the full dataset's IQR baseline, then filter flagged tickets by creation date. This is a transparent statistical heuristic, not a trained fraud detector.

## Tests

```bash
python -m pip install -r requirements-dev.txt
python -m pytest tests/ -q
```

**107 automated tests passed** in the final local run. Live Groq and Ollama each passed all five assignment checks; both Docker services were verified healthy. The suite covers data validation, SQL mutation attempts and time budgets, provider order/retries/cooldown/recovery, malformed output and SQL repair, all five assessment queries during total outage, API validation and errors, and Streamlit navigation/query behavior. Automated tests use mocks or intentionally offline mode and never require live credentials. Live checks are separate. See [validation evidence](docs/VALIDATION.md).

## Configuration

| Variable | Default | Purpose |
|---|---|---|
| `GROQ_API_KEY` | empty | Optional hosted-provider credential |
| `GROQ_MODEL` | `openai/gpt-oss-20b` | Hosted model; must be available to your account |
| `OLLAMA_ENABLED` | `true` | Enable local fallback |
| `OLLAMA_MODEL` | `llama3.2:latest` | Installed local model |
| `OLLAMA_BASE_URL` | `http://127.0.0.1:11434` | Local Python connection |
| `DOCKER_OLLAMA_BASE_URL` | `http://host.docker.internal:11434` | Compose connection to host Ollama |
| `LLM_TIMEOUT_SECONDS` | `20` | Groq request timeout |
| `OLLAMA_TIMEOUT_SECONDS` | `60` | Local request timeout, including model loading |
| `LLM_MAX_RETRIES` | `1` | Additional attempts per provider, permitted 0–2 |
| `LLM_EXPLANATIONS` | `false` | Optional model prose in addition to computed evidence |
| `LLM_COOLDOWN_SECONDS` | `30` | Delay before retrying a failed provider |
| `LLM_OFFLINE` | `false` | Intentionally skip both providers |
| `REFERENCE_TIME` | `dataset` | `dataset`, `now`, or an ISO timestamp |
| `DATA_FILE` | bundled sample | Replacement CSV/XLSX path; container paths apply in Docker |
| `API_PORT`, `UI_PORT` | `8000`, `8501` | Compose host ports |

## Limitations and walkthrough trade-offs

- The original assessment dataset is not included here; verify the system against that file before submission. Sample data must not be presented as the original.
- Data is an immutable startup snapshot; replacing a file requires restart. The API/UI use separate in-memory copies. This keeps the prototype simple but is not live helpdesk ingestion.
- LLM SQL can be semantically wrong even when it executes. Schema validation, independent evaluation, exact result tables and date rules reduce risk; they do not prove arbitrary question accuracy. Generated prose may also be wrong; use the computed evidence.
- No fallback guarantees zero downtime. Unrestricted queries need an available, sufficiently capable model. Cold local loading, hardware limits and sequential retries can add latency; failed providers enter cooldown.
- SQL access is bounded, but this is a local prototype without user authentication or tenant isolation. Add authentication, access controls, request limits and deployment monitoring before exposing it publicly.
- IQR and Z-score thresholds are explainable heuristics. The small sample and missing resolution timestamps limit operational conclusions.
- Dependencies have compatible version bounds rather than a platform-specific full lockfile. GPU acceleration for Docker Ollama is optional and must be configured for the host.

Provider references: [Groq JSON outputs](https://console.groq.com/docs/structured-outputs), [Groq model](https://console.groq.com/docs/model/openai/gpt-oss-20b), [Ollama chat API](https://docs.ollama.com/api/chat), [Ollama Docker setup](https://docs.ollama.com/docker).
