"""Recall right after a bulk import must not wait for the server's table statistics."""

from __future__ import annotations

import os
import random
import time
import uuid

import pytest

from pdm_memory import Memory

DSN = os.environ.get("PDM_TEST_POSTGRES_URL")
WORDS = "pump boiler invoice meeting doctor dentist flight hotel gym tax car repair".split()

pytestmark = pytest.mark.skipif(not DSN, reason="set PDM_TEST_POSTGRES_URL")


@pytest.fixture
def fresh_database():
    """A new database whose tables are never analyzed, as right after an import."""
    psycopg = pytest.importorskip("psycopg")

    name = f"pdm_stats_{uuid.uuid4().hex[:10]}"
    admin = psycopg.connect(DSN, autocommit=True)
    try:
        admin.execute(f"CREATE DATABASE {name}")
    except psycopg.Error:
        admin.close()
        pytest.skip("this role cannot create a database")
    dsn = f"{DSN.rsplit('/', 1)[0]}/{name}"
    Memory(dsn, user="setup").close()
    with psycopg.connect(dsn, autocommit=True) as conn:
        for table in ("pdm_signatures", "pdm_tags"):
            conn.execute(f"ALTER TABLE {table} SET (autovacuum_enabled = false)")
    yield dsn
    admin.execute(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)")
    admin.close()


def test_recall_right_after_a_bulk_import_is_fast(fresh_database):
    rng = random.Random(7)
    memory = Memory(fresh_database, user="shop")
    for start in range(0, 10_000, 1000):
        memory.save_many(
            [
                {
                    "text": f"{rng.choice(WORDS)} {rng.choice(WORDS)} note {start + i}",
                    "tags": [rng.choice(WORDS), rng.choice(WORDS)],
                    "p_magnitude": rng.uniform(10, 95),
                }
                for i in range(1000)
            ],
            dedupe=False,
        )
    started = time.monotonic()
    memory.recall("pump invoice", k=5)
    elapsed = time.monotonic() - started
    memory.close()
    assert elapsed < 1.0, f"recall took {elapsed:.2f}s"
