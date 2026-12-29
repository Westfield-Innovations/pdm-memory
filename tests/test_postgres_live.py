"""
The evidence layer against a real PostgreSQL, or skipped.

Everything Postgres-shaped in this feature — the plpgsql trigger bodies, the
DO block that swallows a duplicate, ON CONFLICT without a conflict target,
psycopg's rowcount — has only ever been asserted as strings. A recorder proves
the SQL was composed; it cannot prove the server accepts it.

Set PDM_TEST_POSTGRES_URL to run these. CI sets it from a service container.
"""

from __future__ import annotations

import os
import threading
import uuid

import pytest

from pdm_memory.core.signature import SignatureRecord
from pdm_memory.storage.events import (
    AppendOnlyViolation,
    EntityMentionRecord,
    SourceEventRecord,
    utc_now,
)

DSN = os.environ.get("PDM_TEST_POSTGRES_URL")

pytestmark = pytest.mark.skipif(
    not DSN,
    reason=(
        "PDM_TEST_POSTGRES_URL is not set — skipping the live PostgreSQL suite. "
        "Example: export PDM_TEST_POSTGRES_URL=postgresql://postgres@localhost:5432/pdm_test"
    ),
)


@pytest.fixture()
def driver():
    pytest.importorskip("psycopg")
    from pdm_memory.storage.eventful_postgres import EventfulPostgresDriver

    drv = EventfulPostgresDriver(dsn=DSN)
    yield drv
    # Each test owns a fresh user, so the shared database needs no teardown
    # beyond dropping what this run wrote.
    drv.close()


@pytest.fixture()
def user() -> str:
    return f"t{uuid.uuid4().hex[:12]}"


def make_event(user: str, **kw) -> SourceEventRecord:
    base = {"user": user, "raw_reference": f"chat:{uuid.uuid4().hex[:8]}"}
    base.update(kw)
    return SourceEventRecord(**base)


class TestSchemaInstalls:
    def test_migration_runs_and_is_idempotent(self, driver):
        """A second driver on the same database must not fight the first."""
        from pdm_memory.storage.eventful_postgres import EventfulPostgresDriver

        second = EventfulPostgresDriver(dsn=DSN)
        second.close()

    def test_reserved_word_column_survived_the_ddl(self, driver, user):
        """`user` is reserved here; an unquoted one would have failed above."""
        assert driver.find_event_by_hash("nothing", user=user) is None


class TestAppendOnlyTrigger:
    def test_the_plpgsql_trigger_refuses_a_rewrite(self, driver, user):
        import psycopg

        event_id = driver.save_source_event(make_event(user), payload="x")
        with pytest.raises(psycopg.errors.RaiseException, match="append-only"):
            driver._conn().execute(
                "UPDATE pdm_source_events SET event_type = 'other' WHERE id = %s",
                (event_id,),
            )
        driver._conn().rollback()

    def test_the_trigger_refuses_a_delete(self, driver, user):
        import psycopg

        event_id = driver.save_source_event(make_event(user), payload="y")
        with pytest.raises(psycopg.errors.RaiseException, match="append-only"):
            driver._conn().execute(
                "DELETE FROM pdm_source_events WHERE id = %s", (event_id,)
            )
        driver._conn().rollback()

    def test_erasure_of_provenance_is_still_permitted(self, driver, user):
        """The carve-out has to behave the same on both backends."""
        event_id = driver.save_source_event(
            make_event(user, provenance={"author": "someone@example.com"}), payload="z"
        )
        driver._conn().execute(
            "UPDATE pdm_source_events SET provenance = '{}', compliance_state = 'erased' "
            "WHERE id = %s",
            (event_id,),
        )
        driver._conn().commit()
        after = driver.get_source_event(event_id)
        assert after.provenance == {}
        assert after.compliance_state == "erased"

    def test_the_python_guard_still_refuses_first(self, driver, user):
        event_id = driver.save_source_event(make_event(user), payload="w")
        with pytest.raises(AppendOnlyViolation):
            driver.delete_source_event(event_id)


class TestOnConflictAndRowcount:
    def test_the_same_event_twice_yields_one_row(self, driver, user):
        event = make_event(user, raw_reference="chat:same")
        first = driver.save_source_event(event, payload="identical")
        again = make_event(user, raw_reference="chat:same")
        second = driver.save_source_event(again, payload="identical")
        assert first == second
        assert again.was_deduplicated is True

    def test_rowcount_reports_a_fresh_insert(self, driver, user):
        event = make_event(user)
        driver.save_source_event(event, payload="fresh")
        assert event.was_deduplicated is False

    def test_link_signature_reports_what_it_claimed(self, driver, user):
        first = driver.save_source_event(make_event(user), payload="a")
        second = driver.save_source_event(make_event(user), payload="b")
        sig = SignatureRecord(user=user, compressed_fact="f", intent_tags=["a", "b", "c"])
        driver.save(sig)

        assert driver.link_signature(sig.id, source_event_id=first, user=user) is True
        assert driver.link_signature(sig.id, source_event_id=first, user=user) is True
        assert driver.link_signature(sig.id, source_event_id=second, user=user) is False


class TestIdentityOnPostgres:
    def test_same_name_two_fields_two_identities(self, driver, user):
        work = driver.resolve_or_create_entity(
            user=user, surface_form="Alex", field_id="work"
        )
        family = driver.resolve_or_create_entity(
            user=user, surface_form="Alex", field_id="family"
        )
        assert work != family

    def test_two_types_make_two_identities(self, driver, user):
        organization = driver.resolve_or_create_entity(
            user=user, surface_form="Apple", field_id="work", entity_type="organization"
        )
        artifact = driver.resolve_or_create_entity(
            user=user, surface_form="Apple", field_id="work", entity_type="artifact"
        )
        assert organization != artifact
        assert driver.resolve_or_create_entity(
            user=user, surface_form="apple", field_id="work", entity_type="organization"
        ) == organization

    def test_an_old_index_is_upgraded_when_a_second_driver_opens(self, user):
        """In a schema of its own: the old index cannot be rebuilt next to other tests' rows."""
        import psycopg

        from pdm_memory.storage.eventful_postgres import EventfulPostgresDriver

        schema = f"old_{uuid.uuid4().hex[:10]}"
        separator = "&" if "?" in DSN else "?"
        scoped = f"{DSN}{separator}options=-csearch_path%3D{schema}"
        with psycopg.connect(DSN, autocommit=True) as admin:
            admin.execute(f"CREATE SCHEMA {schema}")
        try:
            first_driver = EventfulPostgresDriver(dsn=scoped)
            first = first_driver.resolve_or_create_entity(
                user=user, surface_form="Apple", field_id="work", entity_type="organization"
            )
            with first_driver.transaction():
                conn = first_driver._conn()
                conn.execute("DROP INDEX idx_pdm_entities_origin")
                conn.execute(
                    "CREATE UNIQUE INDEX idx_pdm_entities_origin "
                    'ON pdm_entities ("user", canonical_norm, origin_field_id)'
                )
            second_driver = EventfulPostgresDriver(dsn=scoped)
            try:
                definition = second_driver._conn().execute(
                    "SELECT indexdef FROM pg_indexes WHERE schemaname = %s "
                    "AND indexname = 'idx_pdm_entities_origin'",
                    (schema,),
                ).fetchone()
                assert "entity_type" in definition["indexdef"]
                assert second_driver.resolve_or_create_entity(
                    user=user, surface_form="Apple", field_id="work", entity_type="artifact"
                ) != first
            finally:
                second_driver.close()
                first_driver.close()
        finally:
            with psycopg.connect(DSN, autocommit=True) as admin:
                admin.execute(f"DROP SCHEMA {schema} CASCADE")

    def test_concurrent_creation_settles_on_one(self, driver, user):
        """
        One driver, many threads — its connections are thread-local, so this is
        how an application actually uses it.

        Deliberately not six drivers constructed at once: every driver runs the
        schema migration in __init__, and concurrent DDL deadlocks on
        AccessExclusiveLock. That is true of the stock PostgresDriver too,
        without any of this feature's tables, so it is not what this test is
        about.
        """
        results: list[str] = []
        errors: list[str] = []
        start = threading.Barrier(6)

        def create() -> None:
            try:
                start.wait()
                results.append(
                    driver.resolve_or_create_entity(
                        user=user, surface_form="Nadia", field_id="work"
                    )
                )
            except Exception as exc:  # noqa: BLE001
                errors.append(f"{type(exc).__name__}: {exc}")

        threads = [threading.Thread(target=create) for _ in range(6)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        assert not errors, errors
        assert len(set(results)) == 1

    def test_a_failed_write_leaves_the_session_usable(self, driver, user):
        """
        Postgres aborts the whole transaction on a constraint violation, with
        no savepoint to fall back on. If the failure is not cleared, the next
        statement dies with InFailedSqlTransaction rather than doing its job.
        """
        import psycopg

        sig = SignatureRecord(user=user, compressed_fact="g", intent_tags=["a", "b", "c"])
        driver.save(sig)
        with pytest.raises(psycopg.Error):
            driver.link_signature(sig.id, source_event_id="no-such-event", user=user)

        assert driver.find_event_by_hash("anything", user=user) is None


class TestIntegrityOnPostgres:
    def test_check_integrity_runs_and_reports_clean(self, driver, user):
        event_id = driver.save_source_event(make_event(user), payload="q")
        mention = driver.record_mention(
            EntityMentionRecord(user=user, surface_form="Alex", source_event_id=event_id)
        )
        entity = driver.resolve_or_create_entity(
            user=user, surface_form="Alex", field_id="work"
        )
        driver.resolve_mention(mention, entity_id=entity, method="user_confirmed")

        report = driver.check_integrity(user=user)
        assert report.ok, report.render()

    def test_paging_walks_every_row(self, driver, user):
        for n in range(12):
            driver.save_source_event(make_event(user), payload=f"m{n}")
        assert len(list(driver.iter_source_events(user=user, batch=5))) == 12


class TestCarriedOnPostgres:
    def test_count_below_carried_counts_the_quiet_rows(self, driver, user):
        # No verdicts: V = 0.5, so P 20 carries 10 and P 80 carries 40.
        for p in (20.0, 80.0):
            driver.save(SignatureRecord(
                user=user, compressed_fact=f"p{p}", intent_tags=["a", "b", "c"], p_magnitude=p,
            ))
        assert driver.count_below_carried(user, 30.0) == 1


class TestSnapshotOnPostgres:
    def test_a_snapshot_does_not_see_a_later_save(self, driver, user):
        from pdm_memory.storage.eventful_postgres import EventfulPostgresDriver

        writer = EventfulPostgresDriver(dsn=DSN)
        tags = ["a", "b", "c"]
        driver.save(SignatureRecord(user=user, compressed_fact="one", intent_tags=tags))
        with driver.read_snapshot() as snapshot:
            writer.save(SignatureRecord(user=user, compressed_fact="two", intent_tags=tags))
            rows = [row["compressed_fact"] for row in snapshot.rows("pdm_signatures", user)]
        assert rows == ["one"]
        assert driver.count(user) == 2
        writer.close()

    def test_rows_streams_more_than_one_fetch(self, driver, user):
        driver.save_batch([
            SignatureRecord(user=user, compressed_fact=f"fact {n}", intent_tags=["a"])
            for n in range(5000)
        ])
        with driver.read_snapshot() as snapshot:
            assert sum(1 for _ in snapshot.rows("pdm_signatures", user)) == 5000
            assert list(snapshot.rows("pdm_relationships", user)) == []
        assert driver.count(user) == 5000


class TestBackupFromPostgres:
    def test_an_eventful_store_restores_as_it_was(self, driver, user, tmp_path):
        from pdm_memory import Memory
        from pdm_memory.io.backup import (
            BackupCollection,
            new_recovery_secret,
            open_backup,
        )
        from pdm_memory.io.restore import prepare_restore
        from pdm_memory.io.store_backup import backup_store

        secret = new_recovery_secret()
        tags = ["jar", "colour", "kitchen"]
        event = driver.save_source_event(make_event(user), payload="said")
        alex = driver.resolve_or_create_entity(user=user, surface_form="Alex", field_id="work")
        orion = driver.resolve_or_create_entity(user=user, surface_form="Orion", field_id="work")
        driver.add_field_membership(user=user, entity_id=alex, field_id="work", role="lead")
        driver.link(alex, orion, "leads", user=user)
        old, new = f"{user}-old", f"{user}-new"
        driver.save(SignatureRecord(
            id=old, user=user, compressed_fact="the jar is red", intent_tags=tags,
            metadata={"superseded_by": new},
        ))
        driver.delete(old, user=user)
        driver.save(SignatureRecord(
            id=new, user=user, compressed_fact="the jar is green", intent_tags=tags,
            metadata={"supersedes": old, "revision": 2}, idempotency_key="once",
        ))
        driver.link_signature(new, source_event_id=event, primary_entity_id=alex, user=user)
        driver.file_signature_in_field(user=user, signature_id=new, field_id="work")
        driver.record_mention(EntityMentionRecord(
            user=user, surface_form="Alex", source_event_id=event, signature_id=new,
            entity_id=alex,
        ))
        driver.record_mention(EntityMentionRecord(
            user=user, surface_form="Orion", signature_id=new, entity_id=orion,
        ))
        driver.save_coverage_gap(user, "sensor", utc_now(), utc_now())

        def records(path):
            with open(path, "rb") as source, open_backup(source, secret) as reader:
                return [(item.type, item.data) for item in reader]

        first = backup_store(
            driver, tmp_path / "pg.pdmbackup", secret,
            collections=[BackupCollection(user, user)],
        )
        assert set(first.counts[user]) == {
            "drawer", "source_event", "entity", "memory_current", "memory_superseded",
            "mention", "field_membership", "memory_field", "relationship", "coverage_gap",
        }
        with prepare_restore(tmp_path / "pg.pdmbackup", secret, tmp_path / "copy.db") as prepared:
            prepared.commit()
        with Memory(str(tmp_path / "copy.db"), user=user) as copy:
            assert [row.compressed_fact for row in copy.history(new)] == ["the jar is red"]
        with Memory(storage=driver, user=user) as original:
            assert [row.id for row in original.history(new)] == [old]
        from pdm_memory.storage.eventful_sqlite import EventfulSQLiteDriver

        restored = EventfulSQLiteDriver(str(tmp_path / "copy.db"))
        again = backup_store(
            restored, tmp_path / "again.pdmbackup", secret,
            collections=[BackupCollection(user, user)],
        )
        restored.close()
        assert again.counts == first.counts
        assert records(tmp_path / "again.pdmbackup") == records(tmp_path / "pg.pdmbackup")


class TestListByTextOnPostgres:
    def test_text_in_any_case_and_literal_wildcards(self, driver, user):
        texts = ("Trailer 7718 washed", "Причеп помито", "Load is 50% done", "Load is 500 done")
        ids = {
            text: driver.save(SignatureRecord(user=user, compressed_fact=text)) for text in texts
        }
        for words, expected in (
            (["7718"], [texts[0]]),
            (["причеп"], [texts[1]]),
            (["50%"], [texts[2]]),
            (["trailer", "причеп"], [texts[0], texts[1]]),
        ):
            for found in (
                driver.list(user=user, fact_any=words),
                driver.list_for_field("small", user=user, fact_any=words),
            ):
                assert {rec.id for rec in found} == {ids[text] for text in expected}


class TestListForFieldOnPostgres:
    def test_the_field_is_applied_in_the_query(self, driver, user):
        here = SignatureRecord(user=user, compressed_fact="valve here", p_magnitude=50)
        nowhere = SignatureRecord(user=user, compressed_fact="valve nowhere", p_magnitude=40)
        elsewhere = SignatureRecord(user=user, compressed_fact="valve elsewhere", p_magnitude=90)
        for record in (here, nowhere, elsewhere):
            driver.save(record)
        driver.file_signature_in_field(here.id, "small", user=user)
        driver.file_signature_in_field(elsewhere.id, "big", user=user)

        found = driver.list_for_field("small", user=user)
        assert [record.id for record in found] == [here.id, nowhere.id]

    def test_paging_over_equal_strength_loses_nothing(self, driver, user):
        records = [
            SignatureRecord(user=user, compressed_fact=f"valve {number}", p_magnitude=50)
            for number in range(7)
        ]
        for record in records:
            driver.save(record)
            driver.file_signature_in_field(record.id, "small", user=user)
        seen, cursor = [], None
        while True:
            page = driver.list_for_field("small", user=user, limit=3, cursor_id=cursor)
            seen += [record.id for record in page]
            if len(page) < 3:
                break
            cursor = page[-1].id
        assert sorted(seen) == sorted(record.id for record in records)


@pytest.mark.parametrize("text, expected", [("x" * 1200, 3), ("The pump was replaced.", 1)])
def test_simultaneous_extractions_keep_one_set(user, text, expected):
    """READ COMMITTED does not serialise writers, so the event row is the lock."""
    pytest.importorskip("psycopg")
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from pdm_memory import Memory
    from pdm_memory.event_log import EventLog
    from pdm_memory.storage.eventful_postgres import EventfulPostgresDriver

    event_log = EventLog(Memory(storage=EventfulPostgresDriver(dsn=DSN), user=user))
    event = event_log.event(event_type="note", source_system="test", raw_reference=user)
    event_id = event_log.record(event, payload=text)
    workers = 4
    ready = Barrier(workers)

    def extract(_: int) -> int:
        ready.wait(timeout=10)  # each thread has its own connection
        return len(event_log.extract_signatures(event_id, text))

    with ThreadPoolExecutor(max_workers=workers) as pool:
        counts = list(pool.map(extract, range(workers)))
    stored = len(event_log.signatures_for(event_id))
    event_log._memory.close()
    assert stored == expected
    assert counts == [expected] * workers
