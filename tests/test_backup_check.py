"""Which backup records are valid."""

import pytest

from pdm_memory.io._backup_check import RECORD_TYPES, RecordChecker
from pdm_memory.io.backup_errors import InvalidBackupError, UnsupportedBackupError
from tests.backup_records import (
    coverage_gap,
    drawer,
    entity,
    field_membership,
    link,
    memory,
    memory_field,
    mention,
    old,
    relationship,
    source_event,
)


def check(*records):
    checker = RecordChecker(["c", "d"])
    try:
        for record in records:
            checker.add(*record)
        return checker.finish()
    finally:
        checker.close()


def test_the_types_in_file_order():
    assert RECORD_TYPES == (
        "drawer", "source_event", "entity", "memory", "mention", "link",
        "field_membership", "memory_field", "relationship", "coverage_gap",
    )


def test_defaults_are_filled_from_the_table():
    full = RecordChecker(["c"]).add(*memory("m"))
    assert (
        full["revision"], full["t_persistence"], full["decay_rate"], full["metadata"],
        full["validation_status"], full["due"],
    ) == (1, 30.0, 0.9, {}, "UNVALIDATED", None)


def test_counts_split_memories_and_leave_out_zeros():
    assert check(drawer("general"), old("a", "b"), memory("b", revision=2, supersedes="a")) == {
        "c": {"drawer": 1, "memory_superseded": 1, "memory_current": 1}
    }


def test_every_type_with_its_references():
    assert check(
        source_event("e"),
        entity("p"),
        entity("q", merged_into="p"),
        memory("m", source_event_id="e", primary_entity_id="p",
               metadata={"contrary_to": "n", "rests_on": ["n"]}),
        memory("n"),
        mention("t", source_event_id="e", signature_id="m", entity_id="p"),
        mention("u", signature_id="", entity_id=None),
        link("m", "n"),
        field_membership("f", "p"),
        memory_field("g", "m"),
        relationship("r", "p", "q"),
        coverage_gap("sensor"),
    )["c"]["mention"] == 2


def test_the_same_drawer_in_two_collections_is_two_rows():
    assert check(drawer("general", "c"), drawer("general", "d")) == {
        "c": {"drawer": 1}, "d": {"drawer": 1}
    }


@pytest.mark.parametrize("records", [
    [drawer("general"), drawer("general")],  # one collection
    [memory("a", "c"), memory("a", "d")],  # ids are unique in the whole file
    [memory("a"), memory("b"), link("a", "b"), link("a", "b")],
    [coverage_gap("s"), coverage_gap("s")],
    [link("a", "a"), memory("a")],  # out of order
    [memory("a", "elsewhere")],
])
def test_duplicates_and_wrong_order_are_invalid(records):
    with pytest.raises(InvalidBackupError):
        check(*records)


def test_a_memory_may_name_a_drawer_that_has_no_row():
    assert check(memory("a", drawer_domain="unlisted")) == {"c": {"memory_current": 1}}


@pytest.mark.parametrize("record", [("location", "c", {}), memory("a", surprise=1)])
def test_an_unknown_type_or_key_is_unsupported(record):
    with pytest.raises(UnsupportedBackupError):
        check(record)


def _without(key):
    kind, collection, data = memory("a")
    del data[key]
    return kind, collection, data


@pytest.mark.parametrize("record", [
    _without("created_at"),
    _without("compressed_fact"),
    memory(""),
    memory("a", status="gone"),
    memory("a", p_magnitude="50-secret"),
    memory("a", p_magnitude=True),
    memory("a", p_magnitude=float("inf")),
    memory("a", p_magnitude=10**400),
    memory("a", revision=0),
    memory("a", revision=2**70),
    memory("a", created_at="yesterday"),
    memory("a", created_at="2026-12-21T10:00:00"),
    memory("a", t_persistence=None),
    memory("a", compressed_fact=None),
    memory("a", text_sha256="0" * 64),
    memory("a", compressed_fact="half \ud800 secret"),
    old("a", None),
    memory("a", superseded_by="b"),
    memory("a", metadata={"connection_id": "secret"}),
    memory("a", metadata={"revision": 2}),
    memory("a", metadata={"supersedes": "b"}),
    memory("a", metadata={"superseded_by": "b"}),
    memory("a", metadata={"_pdm_backup": {}}),
    link("a", "b", kind="secret"),
    memory("a", intent_tags=["jar", 4]),
])
def test_a_bad_record_is_invalid_and_is_not_quoted(record):
    with pytest.raises(InvalidBackupError) as caught:
        check(record)
    assert "secret" not in str(caught.value) and "yesterday" not in str(caught.value)


@pytest.mark.parametrize("records", [
    [memory("a"), link("a", "gone")],
    [memory("a", "c"), memory("b", "d"), link("a", "b", "c")],
    [memory("a", source_event_id="gone")],
    [memory("a", metadata={"contrary_to": "gone"})],
    [memory("a", metadata={"rests_on": ["gone"]})],
    [old("a", "gone")],
    [memory("a"), memory("b", supersedes="a")],  # the other does not point back
    [old("a", "b"), memory("b", revision=2)],  # nor does the later one
    [old("a", "c"), old("b", "c"), memory("c", revision=2, supersedes="a")],  # a fork
    [old("a", "b", supersedes="b"), old("b", "a", revision=2, supersedes="a")],  # a loop
    [old("a", "b"), memory("b", supersedes="a")],  # equal number
    [mention("t", entity_id="gone")],
    [entity("p", merged_into="gone")],
])
def test_broken_references_and_history_are_invalid(records):
    with pytest.raises(InvalidBackupError):
        check(*records)


def test_one_records_references_are_stored_once_and_in_batches(monkeypatch):
    held, flush = [], RecordChecker._flush

    def watching(self):
        held.append(len(self._refs))
        flush(self)

    monkeypatch.setattr(RecordChecker, "_flush", watching)
    named = [f"n{number}" for number in range(2_500)]
    checker = RecordChecker(["c"])
    try:
        checker.add(*memory("m", metadata={"rests_on": named * 4, "contrary_to": named[0]}))
        for name in named:
            checker.add(*memory(name))
        assert checker.finish()["c"]["memory_current"] == 2_501
        assert checker._db.execute("SELECT COUNT(*) FROM refs").fetchone() == (2_500,)
    finally:
        checker.close()
    assert max(held) <= 1_000


def test_two_types_under_one_name_and_field_are_two_origins():
    named = {"canonical_name": "Apple", "origin_field_id": "work"}
    assert check(
        entity("p", **named, entity_type="organization", disambiguator=""),
        entity("q", **named, entity_type="artifact", disambiguator="work"),
    )["c"]["entity"] == 2


def test_one_type_under_one_name_and_field_is_still_refused():
    named = {"canonical_name": "Apple", "origin_field_id": "work", "entity_type": "place"}
    with pytest.raises(InvalidBackupError):
        check(entity("p", **named, disambiguator=""), entity("q", **named, disambiguator="work"))
