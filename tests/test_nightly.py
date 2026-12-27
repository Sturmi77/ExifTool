from datetime import datetime, time

from src.core.gap_index import GapIndex
from src.core.nightly import next_run, parse_time


def test_parse_time():
    assert parse_time(" 02:30 ") == time(2, 30)
    assert parse_time("") is None
    assert parse_time("25:00") is None


def test_next_run():
    at = time(2, 30)
    assert next_run(at, datetime(2026, 12, 31, 1)) == datetime(2026, 12, 31, 2, 30)
    assert next_run(at, datetime(2026, 12, 31, 2, 30)) == datetime(2027, 1, 1, 2, 30)


def test_totals_count_gaps_and_last_complete_scan(tmp_path):
    index = GapIndex(tmp_path / "g.sqlite")
    assert index.totals() == {"photos": 0, "missing_date": 0, "missing_gps": 0, "last_scan": None}
    job = index.create_job()
    index.update_job(job, status="cancelled", finished=True)
    assert index.totals()["last_scan"] is None
    index.update_job(index.create_job(), status="done", finished=True)
    assert index.totals()["last_scan"]
    index.close()
