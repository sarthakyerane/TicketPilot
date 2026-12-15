"""Reproducible assessment checks: python scripts/evaluate.py --provider offline."""

import argparse
import json
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from dotenv import load_dotenv
import pandas as pd

from app.data_ingestion import DataIngestion
from app.llm import LLMService
from app.nl_query import NLQueryEngine

QUESTIONS = [
    'How many tickets are currently open?',
    'Which agent resolved the most tickets this month?',
    'Show me all Critical tickets not resolved within 12 hours.',
    'What is the average customer rating for Technical category tickets?',
    'Are there any anomalies in resolution times this week?',
]


def correct(index, result, ingestion):
    df = ingestion.df
    rows = result['data']
    now = ingestion.reference_time()
    if index == 0:
        return len(rows) == 1 and list(rows[0].values()) == [int(df.status.eq('Open').sum())]
    if index == 1:
        sub = df[df.status.eq('Resolved') & df.created_at.ge(now.normalize().replace(day=1)) & df.created_at.le(now)]
        counts = sub.groupby('agent_id').size()
        if counts.empty:
            return not rows
        tops = set(counts[counts == counts.max()].index)
        return bool(rows) and all(any(value in tops for value in row.values() if isinstance(value, str))
                                  and int(counts.max()) in row.values() for row in rows)
    if index == 2:
        age = (now - df.created_at).dt.total_seconds() / 3600
        sub = df[df.priority.eq('Critical') & ((df.status.eq('Resolved') & df.resolution_time_hrs.gt(12)) |
                                             (df.is_unresolved.eq(1) & age.gt(12)))]
        expected = set(sub.ticket_id)
        actual = {row.get('ticket_id') for row in rows}
        return actual <= expected and len(rows) == min(50, len(expected))
    if index == 3:
        expected = df.loc[df.category.eq('Technical'), 'customer_rating'].mean()
        return len(rows) == 1 and len(rows[0]) == 1 and abs(float(next(iter(rows[0].values()))) - expected) < 0.011
    values = df.resolution_time_hrs.dropna()
    q1, q3 = values.quantile(.25), values.quantile(.75)
    week = now.normalize() - pd.Timedelta(days=now.weekday())
    expected = set(df.loc[df.resolution_time_hrs.gt(q3 + 2 * (q3 - q1)) & df.created_at.ge(week) & df.created_at.le(now), 'ticket_id'])
    return result['kind'] == 'anomalies' and {row.get('ticket_id') for row in rows} == expected


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--provider', choices=['chain', 'groq', 'ollama', 'offline'], default='offline')
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    load_dotenv(Path(__file__).resolve().parents[1] / '.env')
    os.environ['LLM_OFFLINE'] = 'true' if args.provider == 'offline' else 'false'
    if args.provider == 'groq':
        os.environ['OLLAMA_ENABLED'] = 'false'
    elif args.provider == 'ollama':
        os.environ['GROQ_API_KEY'] = ''
        os.environ['OLLAMA_ENABLED'] = 'true'
    ingestion = DataIngestion()
    ingestion.load()
    llm = LLMService()
    engine = NLQueryEngine(ingestion, llm=llm)
    checks = []
    try:
        for index, question in enumerate(QUESTIONS):
            started = time.monotonic()
            try:
                result = engine.query(question)
                grounded = bool(correct(index, result, ingestion))
                used_llm = result['mode'] == 'llm'
                passed = grounded and (used_llm if args.provider != 'offline' else not used_llm)
                entry = {'question': question, 'passed': passed, 'correct_data': grounded,
                         'mode': result['mode'], 'provider': result['provider'], 'rows': result['row_count'],
                         'sql': result['sql'], 'answer': result['answer']}
            except Exception as exc:
                entry = {'question': question, 'passed': False, 'error_type': type(exc).__name__}
            entry['elapsed_seconds'] = round(time.monotonic() - started, 2)
            checks.append(entry)
            print(json.dumps(entry, ensure_ascii=True), flush=True)
        report = {'provider_requested': args.provider, 'reference_time': str(ingestion.reference_time()),
                  'passed': sum(c['passed'] for c in checks), 'total': len(checks), 'checks': checks}
        if args.output:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(json.dumps(report, indent=2, ensure_ascii=True) + '\n', encoding='utf-8')
        print(f"{report['passed']}/{report['total']} passed ({args.provider})", flush=True)
        return 0 if report['passed'] == report['total'] else 1
    finally:
        llm.close()
        ingestion.close()


if __name__ == '__main__':
    raise SystemExit(main())
