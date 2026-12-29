"""Paging outlives its cursor row, one word sets no half-life, and an import says what it did."""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

import pytest

from pdm_memory import Memory
from pdm_memory.core.math import MEMORY_SHAPE_KEY
from pdm_memory.storage.eventful_sqlite import EventfulSQLiteDriver

USER = "u"
TAGS = ["pump", "note", "site"]
DUE = datetime(2027, 3, 3, 10, tzinfo=timezone.utc)


@pytest.fixture
def mem(tmp_path):
    with Memory(store=str(tmp_path / "m.db"), user=USER) as m:
        yield m


def _fill(mem, count=9):
    # Pressures repeat, so the id decides inside a page too.
    return [
        mem.save(f"Pump note {n}", tags=TAGS, p_magnitude=70.1 + n // 5) for n in range(count)
    ]


# --- SDK-13 ---------------------------------------------------------------


def test_paging_goes_on_when_the_cursor_row_is_erased(mem):
    ids = _fill(mem)
    seen, cursor = [], None
    while True:
        page = mem.list(limit=2, cursor_id=cursor)
        seen += [hit.id for hit in page.items]
        cursor = page.next_cursor_id
        if cursor is None:
            break
        mem._storage.hard_delete(page.items[-1].id, user=USER)
    assert len(seen) == len(ids) and set(seen) == set(ids)


def test_an_id_still_works_as_a_cursor_and_a_lost_one_is_refused(mem):
    _fill(mem)
    everything = [hit.id for hit in mem.list(limit=50).items]
    assert [h.id for h in mem.list(limit=50, cursor_id=everything[3]).items] == everything[4:]
    mem._storage.hard_delete(everything[3], user=USER)
    with pytest.raises(ValueError, match="cursor"):
        mem.list(cursor_id=everything[3])
    for bad in ("after:", "after:x:id", "after:5.0:"):
        with pytest.raises(ValueError, match="cursor"):
            mem.list(cursor_id=bad)


def test_a_field_page_goes_on_when_the_cursor_row_is_erased(tmp_path):
    store = EventfulSQLiteDriver(str(tmp_path / "f.db"))
    _fill(Memory(storage=store, user=USER))
    first = store.list_for_field("ops", user=USER, limit=4)
    cursor = store.cursor_after(first[-1])
    store.hard_delete(first[-1].id, user=USER)
    rest = store.list_for_field("ops", user=USER, limit=50, cursor_id=cursor)
    assert len(rest) == 5 and not {r.id for r in rest} & {r.id for r in first}


@pytest.mark.parametrize("cue", ["pump note", "site", ""])
@pytest.mark.parametrize("count", [9, 80])
def test_a_continuation_goes_on_when_its_row_is_erased(mem, cue, count):
    ids = _fill(mem, count)
    seen, token = [], None
    for _ in range(count):
        part = mem.retrieve(cue, k=1000, budget=7, continuation=token)
        seen += [hit.id for hit in part.hits]
        token = part.continuation
        if token is None:
            break
        mem._storage.hard_delete(token.rpartition(":")[2], user=USER)
    assert len(seen) == len(ids) and set(seen) == set(ids)


# --- SDK-14 ---------------------------------------------------------------


@pytest.mark.parametrize("tags", [["invoice", "status", "page"], ["billing", "links", "web"]])
def test_an_important_fact_with_a_status_word_is_found_a_day_later(mem, tags):
    text = "Invoice status page moved to the new billing site"
    mid = mem.save(text, tags=tags, p_magnitude=90)
    day_ago = datetime.now(tz=timezone.utc) - timedelta(hours=24)
    mem._storage.update(mid, user=USER, created_at=day_ago, last_retrieved=day_ago)
    assert MEMORY_SHAPE_KEY not in mem._storage.get(mid, user=USER).metadata
    assert [hit.id for hit in mem.recall("invoice page")] == [mid]


def test_a_word_in_the_text_does_not_make_a_fact_permanent(mem):
    mid = mem.save("Parts come from Lviv", tags=TAGS)
    assert mem.explain(mid).memory_shape is None


# --- SDK-15 ---------------------------------------------------------------

CSV = (
    "text,importance,tags,deadline,event_at,metadata,shape,colour\n"
    'Send the report,80,"a,b,c",2027-03-03T10:00:00Z,,"{""ref"": 7}",,red\n'
    'Visit the site,70,"a,b,c",2027-03-03T12:00:00+02:00,2027-01-05,,behavioral,blue\n'
    'Send the report,80,"a,b,c",,,,,red\n'
)


def test_an_import_twice_stores_once_and_keeps_every_field(mem, tmp_path, caplog):
    path = tmp_path / "facts.csv"
    path.write_text(CSV, encoding="utf-8")
    with caplog.at_level(logging.WARNING):
        assert mem.ingest(str(path), batch_size=1) == {"saved": 2, "skipped": 1, "errors": 0}
    assert [r.message for r in caplog.records if "colour" in r.message] == [
        "[PDM-Ingest] Columns not imported, no memory field matches: colour"
    ]
    assert mem.ingest(path) == {"saved": 0, "skipped": 3, "errors": 0}
    report, visit = mem._storage.list(user=USER)
    assert (report.t_deadline, report.t_event_at, report.metadata) == (DUE, DUE, {"ref": 7})
    assert (visit.t_deadline, visit.t_event_at) == (DUE, datetime(2027, 1, 5, tzinfo=timezone.utc))
    assert visit.metadata == {MEMORY_SHAPE_KEY: "behavioral"}


def test_a_mapping_may_use_the_names_of_save(mem, caplog):
    rows = [{"msg": "Send the report", "due": DUE, "event_at": "2027-01-05", "words": "a,b,c"}]
    with caplog.at_level(logging.WARNING):
        mem.ingest(rows, mapping={"msg": "text", "due": "deadline", "words": "tags"})
    (rec,) = mem._storage.list(user=USER)
    assert (rec.t_deadline, rec.t_event_at.day, rec.intent_tags) == (DUE, 5, ["a", "b", "c"])
    assert not caplog.records


def test_an_idempotency_key_and_dedupe_off(mem):
    rows = [{"text": "one", "idempotency_key": "k"}, {"text": "two", "idempotency_key": "k"}]
    assert mem.ingest(rows, dedupe=False) == {"saved": 1, "skipped": 1, "errors": 0}
    assert mem.ingest([{"text": "one"}], dedupe=False)["saved"] == 1


def test_an_imported_shape_decays_as_a_saved_one(mem):
    mem.ingest([{"text": "At lunch", "tags": TAGS, "shape": "ephemeral"}])
    mem.ingest([{"text": "A temporary office opened downtown"}])
    lunch, office = sorted(mem._storage.list(user=USER), key=lambda r: r.compressed_fact, reverse=True)
    assert lunch.t_persistence == 0.0
    # Tags cut from the text do not decide how long the row lasts.
    assert mem.explain(office.id).memory_shape is None


@pytest.mark.parametrize(
    "bad", [{"deadline": "soon"}, {"metadata": "[1]"}, {"metadata": "{"}, {"shape": "square"}]
)
def test_a_cell_that_cannot_be_read_fails_its_row_only(mem, bad):
    counts = mem.ingest([{"text": "bad", **bad}, {"text": "good"}])
    assert counts == {"saved": 1, "skipped": 0, "errors": 1}


# --- SDK-16 ---------------------------------------------------------------


def test_a_wrong_path_is_an_error(mem, tmp_path):
    for path in (tmp_path / "missing.csv", str(tmp_path / "missing.csv")):
        with pytest.raises(FileNotFoundError):
            mem.ingest(path)


def test_an_excel_csv_is_read(mem, tmp_path):
    path = tmp_path / "excel.csv"
    path.write_bytes("text,importance\r\nПерший факт,80\r\n".encode("utf-8-sig"))
    assert mem.ingest(str(path))["saved"] == 1
    assert mem.ingest("\ufefftext\nsecond fact\n")["saved"] == 1
    assert {r.compressed_fact for r in mem._storage.list(user=USER)} == {"Перший факт", "second fact"}


@pytest.mark.parametrize("number", ["NaN", "inf", "-inf"])
def test_a_number_that_is_not_finite_is_refused(mem, tmp_path, number):
    path = tmp_path / "nan.csv"
    path.write_text(f"text,importance\nbad,{number}\ngood,40\n", encoding="utf-8")
    assert mem.ingest(str(path)) == {"saved": 1, "skipped": 0, "errors": 1}
    assert [r.p_magnitude for r in mem._storage.list(user=USER)] == [40.0]
