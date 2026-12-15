import pandas as pd
import pytest

from app.data_ingestion import DataIngestion


@pytest.mark.parametrize("sql", [
    "DELETE FROM tickets_tbl RETURNING ticket_id",
    "WITH x AS (SELECT 1) DELETE FROM tickets_tbl RETURNING ticket_id",
    "UPDATE tickets_tbl SET status='Resolved' RETURNING ticket_id",
    "DROP TABLE tickets_tbl", "ATTACH DATABASE 'test.db' AS other", "PRAGMA query_only=OFF",
    "SELECT 1; DELETE FROM tickets_tbl", "SELECT load_extension('test')",
    "SELECT readfile('file')", "SELECT * FROM sqlite_master",
])
def test_writes_and_external_access_are_blocked(ingestion, sql):
    with pytest.raises(ValueError):
        ingestion.query_sql(sql)
    assert ingestion.query_sql("SELECT COUNT(*) AS n FROM tickets_tbl").iloc[0, 0] == 500


def test_read_only_cte_is_supported_and_results_are_capped(ingestion):
    frame = ingestion.query_sql("WITH x AS (SELECT * FROM tickets_tbl) SELECT * FROM x", max_rows=7)
    assert len(frame) == 7 and frame.attrs["truncated"] is True


def test_expensive_query_is_cancelled_and_connection_recovers(ingestion):
    sql = "WITH RECURSIVE x(n) AS (SELECT 1 UNION ALL SELECT n+1 FROM x WHERE n<1000000000) SELECT SUM(n) FROM x"
    with pytest.raises(ValueError, match="time limit"):
        ingestion.query_sql(sql, timeout_seconds=0.01)
    assert ingestion.query_sql("SELECT 1 AS ok").iloc[0, 0] == 1


def write_input(tmp_path, frame):
    path = tmp_path / "input.csv"
    frame.to_csv(path, index=False)
    return str(path)


def raw_frame(ingestion):
    return ingestion.df.drop(columns=["is_unresolved", "created_date", "created_month"]).copy()


def test_aliases_and_normalized_headers_work(ingestion, tmp_path):
    frame = raw_frame(ingestion).rename(columns={"response_time_hrs": "resp_time_hrs",
        "resolution_time_hrs": "resol_time_hrs", "customer_rating": "cust_rating", "created_at": " Created At "})
    other = DataIngestion(write_input(tmp_path, frame))
    assert len(other.load()) == 500
    assert "response_time_hrs" in other.df
    other.close()


@pytest.mark.parametrize("column,value", [("created_at", "bad date"), ("customer_rating", 6),
    ("customer_rating", 2.5), ("resolution_time_hrs", -1), ("response_time_hrs", "garbage"),
    ("response_time_hrs", float("inf")), ("priority", "Urgent"), ("agent_id", " ")])
def test_invalid_values_fail_clearly(ingestion, tmp_path, column, value):
    frame = raw_frame(ingestion).astype({column: object})
    frame.loc[0, column] = value
    with pytest.raises(ValueError):
        DataIngestion(write_input(tmp_path, frame)).load()


def test_missing_columns_and_duplicates_are_rejected(ingestion, tmp_path):
    frame = raw_frame(ingestion)
    with pytest.raises(ValueError, match="missing required columns"):
        DataIngestion(write_input(tmp_path, frame.drop(columns="agent_id"))).load()
    frame.loc[1, "ticket_id"] = frame.loc[0, "ticket_id"]
    with pytest.raises(ValueError, match="unique"):
        DataIngestion(write_input(tmp_path, frame)).load()


def test_empty_dataset_is_rejected(ingestion, tmp_path):
    with pytest.raises(ValueError, match="at least one"):
        DataIngestion(write_input(tmp_path, raw_frame(ingestion).iloc[:0])).load()


def test_nullable_stats_are_json_safe(ingestion, tmp_path):
    frame = raw_frame(ingestion).iloc[:1].copy()
    frame["customer_rating"] = None
    frame["resolution_time_hrs"] = None
    other = DataIngestion(write_input(tmp_path, frame))
    other.load()
    assert other.get_summary_stats()["avg_customer_rating"] is None
    assert "Rows: 1" in other.get_schema_description()
    other.close()


def test_reference_time_is_shared_and_configurable(ingestion, monkeypatch):
    monkeypatch.setenv("REFERENCE_TIME", "2024-02-05T12:00:00Z")
    context = ingestion.time_context()
    assert context["reference_time"] == "2024-02-05 12:00:00"
    assert context["week_start"] == "2024-02-05 00:00:00"
    assert context["month_start"] == "2024-02-01 00:00:00"
    monkeypatch.setenv("REFERENCE_TIME", "invalid")
    with pytest.raises(ValueError, match="REFERENCE_TIME"):
        ingestion.reference_time()


def test_csv_xlsx_match(ingestion):
    other = DataIngestion("data/support_tickets.xlsx")
    pd.testing.assert_frame_equal(ingestion.df, other.load())
    other.close()
