"""Validated CSV/XLSX ingestion and a bounded, read-only SQLite query boundary."""

import os
import re
import sqlite3
import threading
import time
from pathlib import Path

import pandas as pd

from app.serialization import json_safe

DATA_DIR = Path(__file__).resolve().parent.parent / 'data'
DEFAULT_CSV = DATA_DIR / 'support_tickets.csv'
DEFAULT_XLSX = DATA_DIR / 'support_tickets.xlsx'
REQUIRED_COLUMNS = {
    'ticket_id', 'created_at', 'category', 'priority', 'status', 'response_time_hrs',
    'resolution_time_hrs', 'agent_id', 'customer_rating', 'issue_summary',
}
ALIASES = {'resp_time_hrs': 'response_time_hrs', 'resol_time_hrs': 'resolution_time_hrs',
           'cust_rating': 'customer_rating'}
SAFE_FUNCTIONS = {
    'abs', 'avg', 'coalesce', 'count', 'date', 'datetime', 'ifnull', 'iif', 'instr',
    'julianday', 'length', 'like', 'lower', 'ltrim', 'max', 'min', 'nullif', 'replace',
    'round', 'rtrim', 'strftime', 'substr', 'substring', 'sum', 'time', 'total', 'trim', 'upper',
    'row_number', 'rank', 'dense_rank', 'lag', 'lead', 'first_value', 'last_value', 'unixepoch',
}


class DataIngestion:
    def __init__(self, file_path: str | None = None):
        configured = file_path or os.getenv('DATA_FILE')
        self.file_path = Path(configured) if configured else DEFAULT_CSV if DEFAULT_CSV.exists() else DEFAULT_XLSX
        self.df: pd.DataFrame | None = None
        self.con: sqlite3.Connection | None = None
        self._lock = threading.RLock()

    def _load_raw(self) -> pd.DataFrame:
        suffix = self.file_path.suffix.lower()
        if suffix == '.csv':
            return pd.read_csv(self.file_path, encoding='utf-8-sig')
        if suffix == '.xlsx':
            return pd.read_excel(self.file_path, sheet_name=0)
        raise ValueError('Unsupported dataset format. Use UTF-8 CSV or XLSX.')

    def load(self) -> pd.DataFrame:
        df = self._load_raw()
        df.columns = [str(c).strip().lower().replace(' ', '_') for c in df.columns]
        df = df.rename(columns=ALIASES)
        if df.columns.duplicated().any():
            raise ValueError('Dataset has duplicate columns after normalization.')
        missing = sorted(REQUIRED_COLUMNS - set(df.columns))
        if missing:
            raise ValueError(f"Dataset is missing required columns: {', '.join(missing)}")
        if df.empty:
            raise ValueError('Dataset must contain at least one ticket.')
        # Keep only the documented schema; extra input columns cannot leak into LLM queries.
        df = df[[c for c in df.columns if c in REQUIRED_COLUMNS]].copy()
        df['created_at'] = pd.to_datetime(df['created_at'], format='mixed', errors='coerce', utc=True).dt.tz_convert(None)
        if df['created_at'].isna().any():
            raise ValueError('created_at must contain valid timestamps for every ticket.')
        for col in ('response_time_hrs', 'resolution_time_hrs', 'customer_rating'):
            original = df[col].replace(r'^\s*$', None, regex=True)
            numeric = pd.to_numeric(original, errors='coerce')
            if (original.notna() & numeric.isna()).any() or numeric.isin([float('inf'), -float('inf')]).any():
                raise ValueError(f'{col} must contain finite numbers or blanks.')
            if (numeric.dropna() < 0).any():
                raise ValueError(f'{col} cannot be negative.')
            df[col] = numeric
        ratings = df['customer_rating'].dropna()
        if ((ratings < 1) | (ratings > 5) | (ratings % 1 != 0)).any():
            raise ValueError('customer_rating must be an integer from 1 to 5 or blank.')
        for col in ('ticket_id', 'agent_id', 'issue_summary', 'category', 'priority', 'status'):
            if df[col].isna().any() or df[col].astype(str).str.strip().eq('').any():
                raise ValueError(f'{col} cannot be blank.')
            df[col] = df[col].astype(str).str.strip()
        if df['ticket_id'].duplicated().any():
            raise ValueError('ticket_id must be unique.')
        for col, allowed in {'category': {'Billing', 'Technical', 'General'},
                             'priority': {'Low', 'Medium', 'High', 'Critical'},
                             'status': {'Open', 'Resolved', 'Escalated'}}.items():
            df[col] = df[col].str.title()
            if not set(df[col]).issubset(allowed):
                raise ValueError(f"Invalid {col}; expected {', '.join(sorted(allowed))}.")
        df['is_unresolved'] = df['status'].isin(['Open', 'Escalated']).astype(int)
        df['created_date'] = df['created_at'].dt.strftime('%Y-%m-%d')
        df['created_month'] = df['created_at'].dt.strftime('%Y-%m')
        with self._lock:
            self.close()
            connection = sqlite3.connect(':memory:', check_same_thread=False)
            df.to_sql('tickets_tbl', connection, if_exists='replace', index=False)
            connection.execute('PRAGMA query_only = ON')
            connection.set_authorizer(self._authorize)
            self.con, self.df = connection, df
        return df

    @staticmethod
    def _authorize(action, arg1, arg2, database, source):
        if action in (sqlite3.SQLITE_SELECT, sqlite3.SQLITE_RECURSIVE):
            return sqlite3.SQLITE_OK
        if action == sqlite3.SQLITE_READ and arg1 == 'tickets_tbl':
            return sqlite3.SQLITE_OK
        if action == sqlite3.SQLITE_FUNCTION and (arg2 or '').lower() in SAFE_FUNCTIONS:
            return sqlite3.SQLITE_OK
        return sqlite3.SQLITE_DENY

    def query_sql(self, sql: str, *, max_rows: int = 1000, timeout_seconds: float = 2.0) -> pd.DataFrame:
        if not isinstance(sql, str) or not sql.strip() or len(sql) > 12000:
            raise ValueError('SQL must contain 1 to 12000 characters.')
        if not 1 <= max_rows <= 1000 or not 0 < timeout_seconds <= 10:
            raise ValueError('Query limits are outside the permitted range.')
        # SQLite authorizes each operation, including writes hidden inside WITH.
        if not re.match(r'^\s*(?:SELECT|WITH)\b', sql, re.IGNORECASE):
            raise ValueError('Only read-only SELECT or WITH queries are allowed.')
        with self._lock:
            if self.con is None:
                raise RuntimeError('Data not loaded. Call load() first.')
            deadline = time.monotonic() + timeout_seconds
            self.con.set_progress_handler(lambda: int(time.monotonic() > deadline), 1000)
            try:
                cursor = self.con.execute(sql)
                rows = cursor.fetchmany(max_rows + 1)
                frame = pd.DataFrame.from_records(rows[:max_rows], columns=[c[0] for c in cursor.description])
                frame.attrs['truncated'] = len(rows) > max_rows
                return frame
            except sqlite3.Error as exc:
                if 'interrupted' in str(exc):
                    raise ValueError('Query exceeded its execution time limit.') from None
                raise ValueError(f'Invalid or unsafe SQL: {exc}') from None
            finally:
                self.con.set_progress_handler(None, 0)

    def reference_time(self) -> pd.Timestamp:
        value = os.getenv('REFERENCE_TIME', 'dataset').strip()
        if value.lower() == 'dataset':
            return self.df['created_at'].max()
        if value.lower() == 'now':
            return pd.Timestamp.now(tz='UTC').tz_localize(None)
        try:
            timestamp = pd.to_datetime(value, utc=True).tz_convert(None)
            if pd.isna(timestamp):
                raise ValueError('Empty timestamp')
            return timestamp
        except (ValueError, TypeError):
            raise ValueError('REFERENCE_TIME must be dataset, now, or an ISO timestamp.') from None

    def time_context(self) -> dict:
        now = self.reference_time()
        week_start = now.normalize() - pd.Timedelta(days=now.weekday())
        return {'reference_time': str(now), 'week_start': str(week_start),
                'month_start': str(now.normalize().replace(day=1)),
                'policy': os.getenv('REFERENCE_TIME', 'dataset')}

    def get_schema_description(self) -> str:
        if self.df is None:
            raise RuntimeError('Load the dataset before requesting its schema.')
        return (
            'Table: tickets_tbl (SQLite). Columns:\n'
            'ticket_id TEXT, created_at TEXT (UTC timestamp), category TEXT, priority TEXT, status TEXT,\n'
            'response_time_hrs REAL, resolution_time_hrs REAL, agent_id TEXT, customer_rating REAL,\n'
            'issue_summary TEXT, is_unresolved INTEGER, created_date TEXT, created_month TEXT.\n'
            'resolution_time_hrs and customer_rating may be NULL. is_unresolved=1 for Open/Escalated.\n'
            'Categories: Billing, Technical, General. Priorities: Low, Medium, High, Critical.\n'
            'Statuses: Open, Resolved, Escalated. Never assume unresolved duration is resolution_time_hrs; '
            'calculate age from created_at to the reference time.\n'
            f"Rows: {len(self.df)}. Agents: {', '.join(sorted(self.df['agent_id'].unique()))}.\n"
            f"Date range: {self.df['created_at'].min()} to {self.df['created_at'].max()}."
        )

    def get_summary_stats(self) -> dict:
        if self.df is None:
            return {}
        df = self.df
        return json_safe({
            'total_tickets': len(df), 'source_file': self.file_path.name,
            'open_tickets': int((df['status'] == 'Open').sum()),
            'resolved_tickets': int((df['status'] == 'Resolved').sum()),
            'escalated_tickets': int((df['status'] == 'Escalated').sum()),
            'critical_tickets': int((df['priority'] == 'Critical').sum()),
            'high_priority_tickets': int((df['priority'] == 'High').sum()),
            'avg_resolution_time_hrs': round(float(df['resolution_time_hrs'].mean()), 2),
            'avg_response_time_hrs': round(float(df['response_time_hrs'].mean()), 2),
            'avg_customer_rating': round(float(df['customer_rating'].mean()), 2),
            'unique_agents': int(df['agent_id'].nunique()),
            'date_range': {'from': str(df['created_at'].min()), 'to': str(df['created_at'].max())},
            'categories': df['category'].value_counts().to_dict(),
            'priority_distribution': df['priority'].value_counts().to_dict(),
            'status_distribution': df['status'].value_counts().to_dict(),
        })

    def close(self):
        with self._lock:
            if self.con is not None:
                self.con.close()
                self.con = None
