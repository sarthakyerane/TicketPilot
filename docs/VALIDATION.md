# Validation evidence

The final revision was evaluated against the assessment rubric using the bundled sample data. This is implementation evidence, not an official assessment grade. The original assessment CSV and the evaluator's private questions have not been supplied.

## Completed checks

| Check | Observed result |
|---|---|
| Automated Python tests | **107 passed**; one dependency deprecation warning from the installed Streamlit/Altair combination |
| Groq live inference | **5/5 assignment questions passed**, using `openai/gpt-oss-20b`; every check used an LLM rather than offline recovery |
| Ollama live inference | **5/5 assignment questions passed**, using installed `llama3.2:latest`; every check used local inference rather than offline recovery |
| Total provider outage | **5/5 assignment questions passed** through the explicitly labelled offline catalog |
| Docker build and startup | Both API/UI images built and containers became healthy |
| Container HTTP smoke checks | API `/health` **200**, Streamlit `/_stcore/health` **200** |
| Independent in-container offline evaluation | **5/5 passed** |
| SQL mutation attempts | Rejected by central SQLite policy; ticket count unchanged |
| UI navigation and query paths | Tested with Streamlit AppTest, including offline questions and rejected mutations |
| Alternate assessment header names | Accepted after normalization |
| Credentials and duplicate checkout | Excluded from Git, Docker context and submission ZIP |

Machine-readable reports: [Groq](evaluation-groq.json), [Ollama](evaluation-ollama.json), [offline](evaluation-offline.json). Each includes generated SQL, output summary, measured latency and correctness against independent pandas calculations. These reports are snapshots, not a guarantee of future model output.

## Reproduce

```bash
python -m pip install -r requirements-dev.txt
python -m pytest tests/ -q
python scripts/evaluate.py --provider offline
python scripts/evaluate.py --provider groq
python scripts/evaluate.py --provider ollama
```

CI runs deterministic tests on Python 3.11 and 3.12 without credentials. The workflow is included; its remote execution result must be checked on GitHub after pushing.

## Rubric review

| Criterion | Evidence addressing the original weaknesses |
|---|---|
| Functionality, 30% | Real CSV ingestion, all five sample questions on each real provider, safe SQL, actual statistical detection, API and UI |
| Architecture, 25% | Shared modules and provider service, explicit recovery states, centralized SQL policy, reproducible time semantics and deployment trade-offs |
| Code quality, 20% | Validated input/output, bounded query work, lifecycle cleanup, meaningful API/UI/provider/safety regression tests and CI |
| LLM integration, 15% | Structured output, dynamic schema, examples, validation-driven repair, known-intent semantic contracts, Groq-to-Ollama failover, cooldown and explicit offline recovery |
| Documentation, 10% | Working startup commands, actual sample outputs, model configuration, dataset provenance, limitations, architecture and live validation records |

These changes target a 90+ submission. The final score depends on the evaluator's original dataset, unseen questions and walkthrough. Arbitrary LLM accuracy and continuous uptime are not guaranteed.

## Remaining boundaries

- Groq or Ollama must be working for unrestricted natural-language questions. The offline catalog is deliberately limited and labelled.
- Containerized Ollama's optional download profile was configuration-validated; the live local Ollama path was tested. That optional profile was not used to download another model during validation.
- The API and UI use separate immutable startup snapshots. Replacing a data file requires restart.
- Optional LLM explanation text can be inaccurate; computed rows and deterministic evidence remain visible.
- This local prototype does not implement authentication, tenant isolation or production request monitoring.
