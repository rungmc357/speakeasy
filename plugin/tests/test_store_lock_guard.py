"""SPK-723: tests touch the store's SQLite connection only under the store's lock.

The server's threads share one connection and always use it under ``store._lock``. Its trace
callback (sqlbudget) takes the GIL inside SQLite's connection mutex, so a test reading or writing
``store._db`` without the lock can hold the GIL while waiting for that mutex: every Python thread
freezes and no timeout fires (SPK-722 lost 23 minutes of a release run to one such read). Tests go
through ``fakes.locked_db`` / ``fakes.store_sql`` (and ``close_store_db`` / ``reopen_store_db``),
which take the lock; this guard fails on any other use of ``._db`` under tests/.
"""
from __future__ import annotations

import ast
from pathlib import Path

TESTS = Path(__file__).resolve().parent
ALLOWED = {"fakes.py"}   # the locked helpers themselves


def bare_db_uses(source: str) -> list[int]:
    """Line numbers where ``<anything>._db`` is used."""
    return sorted({node.lineno for node in ast.walk(ast.parse(source))
                   if isinstance(node, ast.Attribute) and node.attr == "_db"})


def test_the_guard_sees_every_shape_of_a_bare_store_read():
    for snippet in ("store._db.execute('SELECT 1')",
                    "service.store._db.execute('SELECT 1').fetchall()",
                    "with store._lock, store._db:\n    pass",
                    "db = svc.store._db",
                    "s._db.close()"):
        assert bare_db_uses(snippet) == [1], snippet
    for snippet in ("store_sql(store, 'SELECT 1')",
                    "with locked_db(store) as db:\n    db.execute('SELECT 1')",
                    "state_db = home / 'state.db'",
                    "rt.state_db"):
        assert bare_db_uses(snippet) == [], snippet


def test_no_test_touches_the_store_connection_without_its_lock():
    found = [f"{path.name}:{line}" for path in sorted(TESTS.glob("*.py")) if path.name not in ALLOWED
             for line in bare_db_uses(path.read_text())]
    assert not found, ("use fakes.locked_db / fakes.store_sql (they take store._lock) instead of "
                       "store._db: " + ", ".join(found))
