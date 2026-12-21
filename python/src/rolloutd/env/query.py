"""Shared SQLite semantics. The container receives only this module"""
import argparse
import hashlib
import json
import re
import sqlite3
import sys
import time
from contextlib import closing
from pathlib import Path

from typing import Literal, NotRequired, TypedDict

type SQLiteValue = int | float | str | bytes | None

BLOCKED_FUNCTIONS = {
    "load_extension", "readfile", "writefile", "random", "randomblob",
    "current_time", "current_date", "current_timestamp",
}

CLOCK_EXPRESSION = re.compile(
    r"""['"](?:now|localtime|utc)['"]|\b(?:time|date|datetime|julianday|unixepoch)\s*\(\s*\)""",
    re.IGNORECASE,
)

class QueryResult(TypedDict):
    """A successful query yields a preview for exploration or a digest for scoring"""
    status: Literal["ok", "invalid", "timeout", "limit"]
    preview: NotRequired[str]
    digest: NotRequired[str]


def authorize(
    action: int,
    arg1: str | None,
    arg2: str | None,
    database: str | None,
    trigger: str | None,
) -> int:
    """Apply the read policy using SQLite's five-argument authorizer callback.
    arguments are needed to meet the signature requirements
    """
    if action == sqlite3.SQLITE_SELECT:
        return sqlite3.SQLITE_OK
    if action == sqlite3.SQLITE_READ and database in ("main", None):
        return sqlite3.SQLITE_OK
    # For SQLITE_FUNCTION, SQLite passes the function name in arg2.
    if action == sqlite3.SQLITE_FUNCTION and arg2 and arg2.lower() not in BLOCKED_FUNCTIONS:
        return sqlite3.SQLITE_OK
    return sqlite3.SQLITE_DENY

def cell(value: SQLiteValue) -> str | None | list[str | int]:
    """Encode a SQLite value for JSON while preserving exact numeric equality."""
    if isinstance(value, (int, float)):
        return ["number", *value.as_integer_ratio()]
    if isinstance(value, bytes):
        return ["blob", value.hex()]
    return value  # JSON distinguishes text and NULL

def run(path: Path, sql: str, final: bool) -> QueryResult:
    """Execute one read-only query an return a preview, full-set digest or failure"""
    # Reject common clock-dependent expressions in the fixed workfload.
    if CLOCK_EXPRESSION.search(sql):
        return {"status": "invalid"}
    started = time.monotonic()

    def timed_out() -> bool:
        """Tell SQLite to interrupt the query after ten seconds."""
        return time.monotonic() - started > 10

    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.execute("PRAGMA query_only=ON")
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("PRAGMA temp_store=MEMORY")
        db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 1 << 20) # 1MB output row size limit
        db.setlimit(sqlite3.SQLITE_LIMIT_SQL_LENGTH, 32768) #32 KB SQL query limit
        db.set_authorizer(authorize)
        db.set_progress_handler(timed_out, 10_000)

        try:
            cur = db.execute(sql)
            # statements should produce valid result set.
            if cur.description is None:
                return {"status": "invalid"}
            # if not final, model is still exploring the database.
            if not final:
                head = []
                # take metadata for at most the top 20 columns.
                for c in cur.description[:20]:
                    column_name = c[0]
                    truncated_name = column_name[:64]
                    head.append(truncated_name)
                preview = [repr(row)[:300] for row in cur.fetchmany(10)]
                return {"status": "ok", "preview": repr([head, preview])[:1600]}

            # convert to set to remove duplicates
            rows: set[str] = set()
            size = 0
            for row in cur:
                encoded = json.dumps([cell(v) for v in row], separators=(",", ":"))
                size += len(encoded)
                # check application-level limits
                if size > 8 << 20 or len(rows) >= 100_000:
                    return {"status": "limit"}
                rows.add(encoded)
            payload = "\n".join(sorted(rows)).encode() # sorting establishes a deterministic order
            return {"status": "ok", "digest": hashlib.sha256(payload).hexdigest()}
        except sqlite3.Error as e:
            code = getattr(e, "sqlite_errorcode", None)
            if code == sqlite3.SQLITE_INTERRUPT:
                return {"status": "timeout"}
            if isinstance(e, sqlite3.ProgrammingError) or code in (
                sqlite3.SQLITE_ERROR, sqlite3.SQLITE_AUTH, sqlite3.SQLITE_TOOBIG,
                sqlite3.SQLITE_MISMATCH, sqlite3.SQLITE_RANGE,
            ):
                return {"status": "invalid", "preview": str(e)[:300]}
            raise  # I/O, corruption and unknown failures invalidate the run
        except (OverflowError, ValueError):
            return {"status": "limit"}


def main() -> None:
    """Read SQL from stdin and write one timed JSON result for the sandbox caller"""
    parser = argparse.ArgumentParser(description="Run one read-only SQLite query from stdin")
    parser.add_argument("name", help="SQLite filename under /db, without a directory")
    parser.add_argument("mode", choices=("explore", "final"), help="return a preview or a digest")
    args = parser.parse_args()
    if Path(args.name).name != args.name or not args.name.endswith(".sqlite"):
        parser.error("name must be a .sqlite filename without a directory")

    start = time.monotonic()
    result = run(Path("/db") / args.name, sys.stdin.read(), final=args.mode == "final")
    runner_ms = (time.monotonic() - start) * 1000
    print(json.dumps({**result, "runner_ms": runner_ms}))


if __name__ == "__main__":
    main()
