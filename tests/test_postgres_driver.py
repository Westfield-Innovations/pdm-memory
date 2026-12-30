"""Unit tests for PostgresDriver batch insert behavior."""

from __future__ import annotations

import threading
from types import SimpleNamespace

from pdm_memory.core.signature import SignatureRecord
from pdm_memory.storage.postgres_driver import PostgresDriver


def make_sig(text="Test memory", p_magnitude=60.0, user="test_user", drawer="test_drawer"):
    return SignatureRecord(
        user=user,
        compressed_fact=text,
        source="test",
        p_magnitude=p_magnitude,
        intent_tags=["test", "unit", "memory"],
        drawer_domain=drawer,
    )


class _FakeCursor:
    def __init__(self, rows=None, rowcount=0):
        self._rows = rows or []
        self.rowcount = rowcount
        self._idx = 0

    def fetchall(self):
        return list(self._rows)

    def fetchone(self):
        if self._idx < len(self._rows):
            res = self._rows[self._idx]
            self._idx += 1
            return res
        return None

    def nextset(self):
        return False


class _FakeMultiStatementCursor:
    def __init__(self, result_sets: list[object | None]):
        self._result_sets = result_sets
        self._idx = 0

    def fetchone(self):
        if self._idx < len(self._result_sets):
            return self._result_sets[self._idx]
        return None

    def nextset(self):
        self._idx += 1
        return self._idx < len(self._result_sets)


class _FakePostgresCursor(_FakeCursor):
    def __init__(self, conn):
        super().__init__()
        self._conn = conn
        self._active_cursor = None

    def executemany(self, sql, params_seq, **kwargs):
        self._active_cursor = self._conn.executemany(sql, params_seq, **kwargs)
        if isinstance(self._active_cursor, _FakeMultiStatementCursor):
            return self._active_cursor
        self.rowcount = getattr(self._active_cursor, "rowcount", 0)
        self._rows = getattr(self._active_cursor, "_rows", [])
        self._idx = 0
        return self

    def fetchone(self):
        if self._active_cursor and hasattr(self._active_cursor, "fetchone"):
            return self._active_cursor.fetchone()
        return super().fetchone()

    def nextset(self):
        if self._active_cursor and hasattr(self._active_cursor, "nextset"):
            return self._active_cursor.nextset()
        return super().nextset()


class _FakePostgresConnection:
    def __init__(self):
        self.calls: list[tuple[str, list[object]]] = []
        self.executemany_calls: list[tuple[str, list[tuple[object, ...]]]] = []
        self.signature_rows: list[tuple[object, ...]] = []
        self.drawer_rows: list[tuple[object, ...]] = []
        self.commits = 0
        self.rollbacks = 0
        self.closed = False
        self.info = SimpleNamespace(transaction_status=SimpleNamespace(name="IDLE"))

    def execute(self, sql, params=None):
        param_list = list(params or [])
        normalized_sql = " ".join(sql.split())
        self.calls.append((normalized_sql, param_list))

        if normalized_sql == "BEGIN":
            return _FakeCursor()

        if normalized_sql.startswith("INSERT INTO pdm_signatures"):
            sig_id = param_list[0]
            existing_ids = {row[0] for row in self.signature_rows}
            if sig_id in existing_ids:
                return _FakeCursor(rows=[], rowcount=0)
            self.signature_rows.append(tuple(param_list))
            return _FakeCursor(rows=[{"id": sig_id}], rowcount=1)

        if normalized_sql.startswith("INSERT INTO pdm_drawers"):
            self.drawer_rows.append(tuple(param_list))
            return _FakeCursor(rowcount=1)

        if normalized_sql.startswith("SELECT id FROM pdm_signatures WHERE"):
            user = param_list[0]
            ids = set(param_list[1:])
            rows = [{"id": row[0]} for row in self.signature_rows if row[1] == user and row[0] in ids]
            return _FakeCursor(rows=rows, rowcount=len(rows))

        if normalized_sql.startswith('SELECT * FROM pdm_signatures WHERE "user" ='):
            user = param_list[0]
            ids = set(param_list[1:])
            matched_rows = []
            for row in self.signature_rows:
                if row[1] == user and row[0] in ids:
                    matched_rows.append({
                        "id": row[0],
                        "user": row[1],
                        "compressed_fact": row[2],
                        "compressed_fact_hash": row[3],
                        "source": row[4],
                        "p_magnitude": row[5],
                        "t_persistence": row[6],
                        "phase_privilege": row[7],
                        "effective_spike": row[8],
                        "intent_tags": row[9],
                        "question_regime": row[10],
                        "domain": row[11],
                        "drawer_domain": row[12],
                        "retrieval_count": row[13],
                        "last_retrieved": row[14],
                        "created_at": row[15],
                        "validation_prediction_total": row[16],
                        "validation_prediction_correct": row[17],
                        "decay_rate": row[18],
                        "t_deadline": row[19],
                        "t_event_at": row[20],
                        "urgency_rate": row[21],
                        "metadata": row[22],
                        "is_deleted": row[23],
                        "idempotency_key": row[24],
                    })
            return _FakeCursor(rows=matched_rows, rowcount=len(matched_rows))

        return _FakeCursor()

    def executemany(self, sql, params_seq, **kwargs):
        normalized_sql = " ".join(sql.split())
        rows = [tuple(params) for params in params_seq]
        self.executemany_calls.append((normalized_sql, rows))
        if normalized_sql.startswith("UPDATE pdm_signatures SET"):
            return _FakeCursor(rowcount=len(rows))
        if normalized_sql.startswith("INSERT INTO pdm_signatures"):
            result_sets: list[object | None] = []
            existing_ids = {row[0] for row in self.signature_rows}
            for row in rows:
                sig_id = row[0]
                if sig_id not in existing_ids:
                    self.signature_rows.append(row)
                    existing_ids.add(sig_id)
                    result_sets.append({"id": sig_id})
                else:
                    result_sets.append(None)
            return _FakeMultiStatementCursor(result_sets)
        if normalized_sql.startswith("INSERT INTO pdm_drawers"):
            self.drawer_rows.extend(rows)
            return _FakeCursor(rowcount=len(rows))
        return _FakeCursor()

    def cursor(self):
        return _FakePostgresCursor(self)

    def commit(self):
        self.commits += 1

    def rollback(self):
        self.rollbacks += 1

    def close(self):
        return None


def _make_driver(conn: _FakePostgresConnection) -> PostgresDriver:
    driver = PostgresDriver.__new__(PostgresDriver)
    driver.dsn = "postgresql://tests/pdm"
    driver.store_raw = True
    driver._local = threading.local()
    driver._local.conn = conn
    return driver


class TestPostgresDriverSaveMany:
    def test_save_many_best_effort_uses_bulk_insert(self):
        conn = _FakePostgresConnection()
        driver = _make_driver(conn)

        sigs = [make_sig(text=f"Fact {i}") for i in range(10)]
        sigs[8].id = sigs[1].id
        sigs[9].id = sigs[3].id

        results = driver.save_batch(sigs)

        assert [result.index for result in results] == list(range(10))
        assert sum(result.error is None for result in results) == 8
        assert sum(result.error is not None for result in results) == 2
        assert results[8].id is None
        assert "Duplicate id in batch" in results[8].error
        assert results[9].id is None
        assert "Duplicate id in batch" in results[9].error

        signature_inserts = [
            rows for sql, rows in conn.executemany_calls if sql.startswith("INSERT INTO pdm_signatures")
        ]
        drawer_inserts = [
            rows for sql, rows in conn.executemany_calls if sql.startswith("INSERT INTO pdm_drawers")
        ]

        assert len(signature_inserts) == 1
        assert len(drawer_inserts) == 1
        assert len(signature_inserts[0]) == 8
        assert len(drawer_inserts[0]) == 1
        assert conn.commits == 1
        assert conn.rollbacks == 0

    def test_save_many_chunks_signature_and_drawer_inserts(self):
        conn = _FakePostgresConnection()
        driver = _make_driver(conn)

        sigs = [
            make_sig(text=f"Fact {i}", drawer=f"drawer-{i}")
            for i in range(501)
        ]

        results = driver.save_batch(sigs)

        assert all(result.error is None for result in results)

        signature_insert_params = [
            params
            for sql, params in conn.executemany_calls
            if sql.startswith("INSERT INTO pdm_signatures")
        ]
        drawer_insert_params = [
            params
            for sql, params in conn.executemany_calls
            if sql.startswith("INSERT INTO pdm_drawers")
        ]

        assert [len(params) for params in signature_insert_params] == [500, 1]
        assert [len(params) for params in drawer_insert_params] == [500, 1]


class TestPostgresDriverUpdateBatch:
    def test_update_batch_groups_rows_by_column_set(self):
        conn = _FakePostgresConnection()
        driver = _make_driver(conn)

        driver.update_batch(
            [
                ("sig-1", {"p_magnitude": 80.0, "retrieval_count": 4}),
                ("sig-2", {"retrieval_count": 9, "p_magnitude": 55.0}),
                ("sig-3", {"drawer_domain": "licenses"}),
            ],
            user="alice",
        )

        assert len(conn.executemany_calls) == 2
        first_sql, first_rows = conn.executemany_calls[0]
        second_sql, second_rows = conn.executemany_calls[1]

        assert 'UPDATE pdm_signatures SET p_magnitude = %s, retrieval_count = %s, updated_at = %s WHERE id = %s AND "user" = %s RETURNING id' == first_sql
        assert [(*row[:2], *row[3:]) for row in first_rows] == [
            (80.0, 4, "sig-1", "alice"),
            (55.0, 9, "sig-2", "alice"),
        ]
        assert second_sql == (
            'UPDATE pdm_signatures SET drawer_domain = %s, updated_at = %s WHERE id = %s AND "user" = %s RETURNING id'
        )
        assert [(row[0], *row[2:]) for row in second_rows] == [("licenses", "sig-3", "alice")]
        assert ("BEGIN", []) in conn.calls
        assert conn.commits == 1
        assert conn.rollbacks == 0


class TestPostgresDriverGetMany:
    def test_get_many_mixed_ids(self):
        conn = _FakePostgresConnection()
        driver = _make_driver(conn)

        sig1 = make_sig(text="Alice memory 1", user="alice")
        sig2 = make_sig(text="Alice memory 2", user="alice")
        sig_bob = make_sig(text="Bob memory", user="bob")

        driver.save_batch([sig1, sig2, sig_bob])

        requested_ids = [sig1.id, "missing-id-99", sig_bob.id, sig2.id]
        res = driver.get_many(requested_ids, user="alice")

        assert isinstance(res, dict)
        assert len(res) == 2
        assert sig1.id in res
        assert sig2.id in res
        assert "missing-id-99" not in res
        assert sig_bob.id not in res

    def test_get_many_empty(self):
        conn = _FakePostgresConnection()
        driver = _make_driver(conn)
        assert driver.get_many([], user="alice") == {}

