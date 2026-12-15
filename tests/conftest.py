"""Tests are deterministic and never use a developer's credentials or network."""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


@pytest.fixture(autouse=True)
def isolated_settings(monkeypatch):
    monkeypatch.setenv("LLM_OFFLINE", "true")
    monkeypatch.setenv("REFERENCE_TIME", "dataset")
    monkeypatch.setenv("LLM_MAX_RETRIES", "0")
    monkeypatch.setenv("LLM_EXPLANATIONS", "false")
    monkeypatch.setenv("GROQ_API_KEY", "")
    monkeypatch.delenv("DATA_FILE", raising=False)


@pytest.fixture
def ingestion():
    from app.data_ingestion import DataIngestion
    instance = DataIngestion()
    instance.load()
    yield instance
    instance.close()


@pytest.fixture
def engine(ingestion):
    from app.nl_query import NLQueryEngine
    instance = NLQueryEngine(ingestion)
    yield instance
    instance.llm.close()
