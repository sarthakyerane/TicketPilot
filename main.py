"""TicketPilot REST API. Provider failures degrade features, never startup."""

import logging
import time
from contextlib import asynccontextmanager

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Query
from pydantic import BaseModel, Field

from app.analytics import Analytics
from app.anomaly_detector import AnomalyDetector
from app.data_ingestion import DataIngestion
from app.llm import LLMService, LLMUnavailable
from app.nl_query import NLQueryEngine
from app.serialization import json_safe

load_dotenv()
logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')
logger = logging.getLogger(__name__)
state = {}


@asynccontextmanager
async def lifespan(app: FastAPI):
    ingestion = DataIngestion()
    llm = None
    try:
        ingestion.load()
        ingestion.reference_time()  # Fail clearly on invalid data/time configuration.
        llm = LLMService()
        detector = AnomalyDetector(ingestion, llm=llm)
        state.update(ingestion=ingestion, llm=llm, analytics=Analytics(ingestion), detector=detector,
                     nl_engine=NLQueryEngine(ingestion, llm=llm, detector=detector), start_time=time.monotonic())
        yield
    finally:
        ingestion.close()
        if llm:
            llm.close()
        state.clear()


app = FastAPI(
    title='TicketPilot — API', version='2.0.0', lifespan=lifespan,
    description='Support ticket analytics, safe natural-language queries, and statistical anomalies. Groq → Ollama → limited offline recovery.',
)


class QueryRequest(BaseModel):
    question: str = Field(min_length=1, max_length=2000, examples=['How many tickets are currently open?'])


class SQLRequest(BaseModel):
    sql: str = Field(min_length=1, max_length=12000)


@app.get('/health', tags=['System'])
def health():
    """Application liveness. Provider status describes observed requests, not a network probe."""
    return {
        'status': 'ok', 'uptime_s': round(time.monotonic() - state['start_time'], 1),
        'dataset': state['ingestion'].get_summary_stats(), 'time_context': state['ingestion'].time_context(),
        'llm': state['llm'].status(),
    }


@app.post('/query', tags=['NL Query'])
def nl_query(req: QueryRequest):
    if not req.question.strip():
        raise HTTPException(status_code=400, detail='Question cannot be empty.')
    try:
        return {'success': True, **state['nl_engine'].query(req.question)}
    except LLMUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc), headers={'Retry-After': '30'}) from None
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    except Exception:
        logger.exception('Unexpected query failure')
        raise HTTPException(status_code=500, detail='Query failed unexpectedly. Please retry.') from None


@app.get('/anomalies', tags=['Anomalies'])
def get_anomalies(llm_summary: bool = Query(True, description='Try Groq then Ollama; use a statistical summary on outage')):
    return json_safe(state['detector'].detect_all(include_llm_summary=llm_summary))


@app.get('/anomalies/{anomaly_type}', tags=['Anomalies'])
def get_anomalies_by_type(anomaly_type: str):
    try:
        results = state['detector'].detect_by_type(anomaly_type)
        return json_safe({'anomaly_type': anomaly_type, 'count': len(results), 'results': results})
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None


@app.get('/analytics', tags=['Analytics'])
def get_analytics():
    return json_safe(state['analytics'].full_dashboard())


@app.get('/analytics/agents', tags=['Analytics'])
def get_agent_performance():
    analytics = state['analytics']
    return json_safe({'agents': analytics.agent_performance(), 'top_resolver': analytics.top_resolver(),
                      'best_agent': analytics.best_agent(), 'worst_agent': analytics.worst_agent()})


@app.get('/analytics/sla', tags=['Analytics'])
def get_sla_analysis():
    return json_safe(state['analytics'].sla_breach_analysis())


@app.post('/sql', tags=['SQL Explorer'])
def run_sql(req: SQLRequest):
    """Read-only queries with table/function allowlists, a 2-second budget and 1000-row cap."""
    try:
        frame = state['ingestion'].query_sql(req.sql)
        return {'row_count': len(frame), 'data': json_safe(frame.to_dict(orient='records')),
                'truncated': bool(frame.attrs.get('truncated'))}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
