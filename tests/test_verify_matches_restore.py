"""Whatever verifies also restores, and whatever a restore refuses does not verify."""

import io

import pytest

from pdm_memory.io.backup import InvalidBackupError, verify_backup
from pdm_memory.io.restore import prepare_restore
from pdm_memory.storage.event_hash import _parse_iso
from tests import backup_records as build
from tests.test_backup import HEADER, SECRET, raw_file

COLLECTIONS = [{"id": "c", "name": "c"}, {"id": "d", "name": "d"}]


def authentic(records):
    """A sealed file with true counts, written past the writer's own checks."""
    counts = {}
    for kind, collection, data in records:
        name = f"memory_{data['status']}" if kind == "memory" else kind
        group = counts.setdefault(collection, {})
        group[name] = group.get(name, 0) + 1
    return raw_file([
        HEADER | {"collections": COLLECTIONS},
        *({"type": t, "collection": c, "data": d} for t, c, d in records),
        {"type": "end", "counts": counts, "omitted": {}},
    ])


def answers(records, tmp_path):
    """What ``verify_backup`` and ``prepare_restore`` say: None, or the error type."""
    content = authentic(records)
    (tmp_path / "f.pdmbackup").write_bytes(content)

    def said(action):
        try:
            action()
        except Exception as error:  # noqa: BLE001 - the two answers are compared
            return type(error)
        return None

    def restore():
        with prepare_restore(tmp_path / "f.pdmbackup", SECRET, tmp_path / "new.db") as prepared:
            prepared.commit()

    return said(lambda: verify_backup(io.BytesIO(content), SECRET)), said(restore)


PEOPLE = [build.entity("p"), build.entity("q")]


def entities(**second):
    return [
        build.entity("p", canonical_name="Alex  Kim", origin_field_id="work"),
        build.entity("q", **{"canonical_name": "alex kim", "origin_field_id": "home", **second}),
    ]


def twice(make, *args, **changes):
    return [make("r1", *args, **changes), make("r2", *args, **changes)]


REFUSED = {
    "one key on two memories": [
        build.memory("a", idempotency_key="k"), build.memory("b", idempotency_key="k"),
    ],
    "a key on an earlier revision": [
        build.old("a", "b", idempotency_key="k"),
        build.memory("b", revision=2, supersedes="a", idempotency_key="k"),
    ],
    "a key on an earlier revision alone": [
        build.old("a", "b", idempotency_key="k"),
        build.memory("b", revision=2, supersedes="a"),
    ],
    "an empty key": [build.memory("a", idempotency_key="")],
    "one content hash": [
        build.source_event("e", content_hash="h"), build.source_event("f", content_hash="h"),
    ],
    "one name and disambiguator": entities(),
    "one name and origin field": entities(origin_field_id="work", disambiguator="Kim"),
    "one mention": twice(build.mention),
    "two open memberships": [PEOPLE[0], *twice(build.field_membership, "p")],
    "one field spelled twice": [
        PEOPLE[0],
        build.field_membership("r1", "p"),
        build.field_membership("r2", "p", field_id=" work "),
    ],
    "two open memory fields": [build.memory("m"), *twice(build.memory_field, "m")],
    "two open relationships": [*PEOPLE, *twice(build.relationship, "p", "q")],
    "membership state": [PEOPLE[0], build.field_membership("r", "p", state="bogus")],
    "membership origin": [PEOPLE[0], build.field_membership("r", "p", derived_by="bogus")],
    "membership field": [PEOPLE[0], build.field_membership("r", "p", field_id="Bad Field")],
    "memory field origin": [build.memory("m"), build.memory_field("r", "m", derived_by="bogus")],
    "memory field id": [build.memory("m"), build.memory_field("r", "m", field_id="")],
    "relationship state": [*PEOPLE, build.relationship("r", "p", "q", state="bogus")],
    "relationship origin": [*PEOPLE, build.relationship("r", "p", "q", derived_by="bogus")],
    "directionality": [*PEOPLE, build.relationship("r", "p", "q", directionality="both")],
    "no relationship type": [
        *PEOPLE, build.relationship("r", "p", "q", relationship_type=" "),
    ],
    "a relationship with itself": [PEOPLE[0], build.relationship("r", "p", "p")],
    "mention resolution": [build.mention("t", resolution="guess")],
    "a huge number": [build.memory("m", p_magnitude=10**30)],
    "a time before year one in UTC": [
        build.entity("p", created_at="0001-01-01T00:00:00+14:00"),
    ],
    "a time after year 9999 in UTC": [
        build.entity("p", created_at="9999-12-31T23:00:00-14:00"),
    ],
    "an offset of a day": [build.memory("m", created_at="2026-01-01T00:00:00+24:00")],
}

CLOSED = {"valid_to": "2027-01-01T00:00:00+00:00"}
ACCEPTED = {
    "one key in two collections": [
        build.memory("a", "c", idempotency_key="k"), build.memory("b", "d", idempotency_key="k"),
    ],
    "one hash and name in two collections": [
        build.source_event("e", "c", content_hash="h"),
        build.source_event("f", "d", content_hash="h"),
        build.entity("p", "c", canonical_name="Alex"),
        build.entity("q", "d", canonical_name="Alex"),
    ],
    "two people of one name": entities(disambiguator="Kim"),
    "closed rows repeat": [
        *PEOPLE, build.memory("m"),
        *twice(build.field_membership, "p", **CLOSED),
        build.memory_field("g1", "m", **CLOSED), build.memory_field("g2", "m", **CLOSED),
        build.relationship("h1", "p", "q", **CLOSED),
        build.relationship("h2", "p", "q", **CLOSED),
    ],
}


@pytest.mark.parametrize("records", REFUSED.values(), ids=REFUSED)
def test_what_a_restore_cannot_store_does_not_verify(records, tmp_path):
    assert answers(records, tmp_path) == (InvalidBackupError, InvalidBackupError)


@pytest.mark.parametrize("records", ACCEPTED.values(), ids=ACCEPTED)
def test_what_a_store_allows_verifies_and_restores(records, tmp_path):
    assert answers(records, tmp_path) == (None, None)


@pytest.mark.parametrize("offset", ["+24:00", "-99:00", "+9959"])
def test_an_impossible_offset_is_no_time(offset):
    stamp = "2026-01-01T00:00:00" if ":" in offset else "20260101T000000"
    assert _parse_iso(stamp + offset) is None
