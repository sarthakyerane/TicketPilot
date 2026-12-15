# Architecture and walkthrough notes

## Problem and system boundary

TicketPilot turns a static support-ticket file into an analytical tool. The API and UI both expose NL questions, statistical anomalies and exact query results. LLM availability is independent from dataset initialization. An unavailable cloud service must not remove access to local analytics.

## Component decisions

| Decision | Reason | Trade-off |
|---|---|---|
| pandas plus in-memory SQLite | Straightforward CSV/XLSX cleaning and standard SQL without another server | Startup snapshots; memory-bound; one serialized query connection per process |
| Reusable business modules | API and UI behavior share validation, time rules and SQL protection | Separate processes each load their own immutable snapshot |
| Groq primary, Ollama secondary | Hosted speed with a local recovery path | Local model needs preparation, RAM and adequate model quality |
| Limited offline catalog | Important known questions still work during a total provider outage | Explicitly limited coverage; cannot replace general LLM understanding |
| Pydantic query plans | Separate SQL requests from statistical tool requests; reject unknown fields | Valid structure does not prove semantic accuracy |
| SQLite authorizer and query-only mode | Enforce safety underneath every entry point, including CTEs | Safe function/table allowlists can reject otherwise useful queries |
| Timeouts, caps and cooldown | Bound work and avoid retrying known failures for every request | A recovering provider can wait until cooldown expires |

## Query lifecycle

1. Validate the question and capture a shared time context.
2. Ask Groq for a JSON plan with the real schema and explicit reference dates.
3. Validate types and permitted fields. Execute only safe SQL, or call the selected statistical tool.
4. Invalid JSON/SQL receives repair feedback containing the validation error. Transient provider errors receive bounded retries. Authentication/missing-model errors immediately fall through.
5. Try Ollama with the same validation and execution boundary. Failed providers enter cooldown, then are eligible again automatically.
6. If both fail, match only a documented offline intent. Unknown questions return 503 with retry guidance while other routes stay available.
7. Keep exact rows and a deterministic computed answer. Optional `LLM_EXPLANATIONS=true` adds provider-generated prose; its failure cannot erase the result. UI/API disclose the provider, mode, truncation and reference date.

The provider chain is shared by query planning, answer explanations and anomaly summaries within a process. JSON output is requested using each provider's API. Repair is for output shape/execution errors, not proof of question meaning. Recognized catalog forms additionally compare the actual generated result with a deterministic intent contract before accepting it. A mismatch returns the reference plan as repair feedback. Unknown questions have no such semantic guarantee. The independent evaluation script tests semantics for the five assessment examples.

## Recovery and health

A 200 `/health` response measures application liveness and a loaded dataset. Provider state starts unverified and reflects actual requests; it is not an assertion that the next inference will work. After an outage, the cooldown expires and the primary is tried again. Exact local analytics and read-only exploration do not need a provider.

There is no distributed circuit breaker across API/UI processes. A deployment with many workers should share provider health and request limits in a service such as Redis. The prototype instead keeps the implementation inspectable and self-contained.

## Data and statistical interpretation

Full names and the assessment preview aliases normalize to a canonical schema before validation. Extra columns are excluded. The original assessment CSV must be supplied separately; the bundled data is explicitly labelled sample data.

All time calculations use UTC. The dataset clock is reproducible for historical files, while `REFERENCE_TIME=now` is suitable for a current snapshot. Monthly resolved counts use creation dates because resolution timestamps do not exist. Statistical time windows filter flagged creation dates after calculating the full-data IQR baseline. Anomaly flag counts can overlap; unique ticket counts are reported separately.

## Deployment and scaling

`python run.py` supervises API/UI processes. Compose can also run them independently with restarts and health checks, a non-root application user, local-only published ports and a read-only dataset volume. An optional Compose override hosts Ollama and persists its downloaded model. Missing providers never block startup; invalid datasets intentionally do.

For larger or live workloads, add an ingestion pipeline with schema versions, resolved timestamps and incremental updates; move the snapshot into a shared analytical database; use read-only database credentials; put authentication, tenant authorization and request limits in front of the API; queue expensive work; collect latency/error/accuracy metrics; and add labelled question and anomaly datasets. These are future changes, not features claimed by this prototype.

## Walkthrough sequence

1. Start both interfaces, show the actual dataset and reference time.
2. Ask one aggregate, one date-filtered question and one statistical anomaly question. Inspect the generated plan and returned rows.
3. Demonstrate Groq unavailable with working Ollama; inspect the reported answer provider.
4. Demonstrate `LLM_OFFLINE=true`: known queries remain usable, an unknown query gives an honest 503, and dashboards remain available.
5. Attempt a SQL mutation and confirm the ticket count is unchanged.
6. Explain data provenance, lack of resolved timestamps, IQR thresholds, semantic model risk and the scaling changes above.
