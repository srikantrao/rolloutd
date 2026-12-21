import json
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from rolloutd.env.query import QueryResult, run


def test_execution_contract(tmp_path: Path) -> None:
    """Check row-set equality, SQL restrictions and preview isolation"""
    path = tmp_path / "tiny.sqlite"
    with closing(sqlite3.connect(path)) as db:
        db.executescript("CREATE TABLE t(x); INSERT INTO t VALUES (1),(1),(2);")

    def score(sql: str) -> QueryResult:
        """Run a candidate in final mode against the same fixture."""
        return run(path, sql, final=True)

    gold = score("SELECT DISTINCT x FROM t ORDER BY x")
    assert gold["status"] == "ok" and "digest" in gold
    assert score("SELECT x*1.0 FROM t ORDER BY x DESC") == gold
    assert score("SELECT CAST(x AS TEXT) FROM t") != gold
    assert score("SELECT NULL") != score("SELECT 'NULL'")
    assert score("SELECT 1 WHERE 0")["status"] == "ok"
    for bad in ["-- comment", "", "SELECT 1; SELECT 2", "DELETE FROM t",
                "ATTACH ':memory:' AS aux", "PRAGMA database_list"]:
        assert score(bad)["status"] == "invalid"
    assert "digest" not in run(path, "SELECT x FROM t", final=False)
    assert score("SELECT COUNT(*) FROM t") == score("SELECT 3")
