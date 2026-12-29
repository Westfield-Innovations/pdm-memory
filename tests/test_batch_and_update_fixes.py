"""Batch saves say what they stored, and an update leaves alone what it was not given."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from pdm_memory import Claim, Memory
from pdm_memory.core.signature import SignatureRecord
from pdm_memory.storage.sqlite_driver import SQLiteDriver
from tests.test_sync import FakeCompanion

USER = "u"
TAGS = ["one", "two", "three"]
D1 = datetime(2027, 3, 3, 10, tzinfo=timezone.utc)
D2 = D1 + timedelta(days=6)
EVENT = D1 - timedelta(days=30)


@pytest.fixture
def mem(tmp_path):
    with Memory(store=str(tmp_path / "m.db"), user=USER) as m:
        yield m


@pytest.fixture
def cloud():
    return Memory(storage=FakeCompanion(), user=USER)


def test_a_long_text_never_piles_up(mem):
    # Refused, as save() does; outer spaces do not count toward the limit.
    items = [{"text": "long fact " * 60 + "tail"}, {"text": f"  {'x' * 500}  "}]
    counts = [mem.save_many([{**item, "tags": TAGS} for item in items]) for _ in range(3)]
    assert [c["saved"] for c in counts] == [1, 0, 0]
    assert all((c["errors"], c["too_long"]) == (1, [0]) for c in counts)
    (rec,) = mem._storage.list(user=USER)
    assert rec.compressed_fact == "x" * 500


def _rec(user, text, memory_id=None):
    given = {"id": memory_id} if memory_id else {}
    return SignatureRecord(user=user, compressed_fact=text, intent_tags=TAGS, **given)


def test_an_id_of_another_user_is_an_error_not_a_success(tmp_path):
    driver = SQLiteDriver(str(tmp_path / "b.db"))
    hers = _rec("alice", "hers")
    driver.save(hers)
    fresh = _rec("bob", "fresh")
    taken, saved = driver.save_batch([_rec("bob", "his", hers.id), fresh])
    assert (taken.id, taken.error) == (None, "Duplicate id already exists")
    assert (saved.id, saved.error) == (fresh.id, None)
    assert [r.compressed_fact for r in driver.list(user="bob")] == ["fresh"]
    assert driver.get(hers.id, user="alice").compressed_fact == "hers"
    # The refused row left no tags behind that would find it.
    assert [r.id for r in driver.list(user="bob", tag_any=TAGS)] == [fresh.id]
    driver.close()


@pytest.mark.parametrize("store", ["mem", "cloud"])
@pytest.mark.parametrize("batch", [False, True])
@pytest.mark.parametrize(("event_at", "expected"), [(None, D2), (EVENT, EVENT)])
def test_a_filled_in_event_date_follows_the_deadline(request, store, batch, event_at, expected):
    memory = request.getfixturevalue(store)
    mid = memory.save("Send the report", tags=TAGS, p_magnitude=80, deadline=D1, event_at=event_at)
    if batch:
        assert memory.update_batch([(mid, {"deadline": D2})])["updated"] == 1
    else:
        memory.update(mid, deadline=D2)
    rec = memory._storage.get(mid, user=USER)
    assert (rec.t_deadline, rec.t_event_at) == (D2, expected)


@pytest.mark.parametrize("batch", [False, True])
def test_a_cloud_claim_survives_a_metadata_update(cloud, batch):
    mid = cloud.save(
        "The pump will fail", tags=TAGS, p_magnitude=80, event_at=EVENT, idempotency_key="k",
        metadata={"kept": 1}, claim=Claim(direction="occurs", due=D1, outcome_source="scada"),
    )
    before = cloud._storage.get(mid, user=USER)
    # A key a later SDK keeps there is not ours to drop.
    cloud._storage.rows[mid]["metadata"]["_pdm_sdk"]["later"] = "x"
    if batch:
        assert cloud.update_batch([(mid, {"metadata": {"note": "x"}})])["updated"] == 1
    else:
        cloud.update(mid, metadata={"note": "x"})
    after = cloud._storage.get(mid, user=USER)
    for field in ("direction", "due", "outcome_source", "t_event_at", "origin_id",
                  "idempotency_key", "created_at"):
        assert getattr(after, field) == getattr(before, field), field
    assert after.direction == "occurs" and after.due == D1
    assert (after.metadata["kept"], after.metadata["note"]) == (1, "x")
    assert "_pdm_sdk" not in after.metadata
    assert cloud._storage.rows[mid]["metadata"]["_pdm_sdk"]["later"] == "x"


def test_a_batch_metadata_update_of_a_missing_cloud_row_is_an_error(cloud):
    (result,) = cloud._storage.update_batch([("gone", {"metadata": {"a": 1}})], user=USER)
    assert "not found" in result.error
