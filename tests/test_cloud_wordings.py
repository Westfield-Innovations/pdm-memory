"""The cloud store keeps wordings on the server, through the wordings endpoints."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone

import pytest

from pdm_memory import Memory, WordingRefused
from pdm_memory.auth.jwt_handler import JWTAuth
from pdm_memory.core.wording import FOUND
from pdm_memory.storage.base import StoredWording
from pdm_memory.storage.cloud_driver import CloudDriver
from pdm_memory.storage.errors import (
    CloudConflictError,
    CloudNotFoundError,
    CloudStorageError,
)
from tests.test_wording_replay import exact, file_four

USER = "shop"
WORDINGS = "/api/v1/pdm/wordings"
SIGNATURES = "/api/v1/pdm/signatures"
CONFIRMED_AT = datetime(2026, 12, 1, tzinfo=timezone.utc)


class _Response:
    status_code = 200
    content = b"{}"

    def __init__(self, body=None, status_code=200):
        self._body = body
        self.status_code = status_code

    def json(self):
        return self._body


class FakeServer(CloudDriver):
    """The real driver over a server that follows the wordings contract."""

    def __init__(self, *, keeps_wordings=True, limit=1_000):
        super().__init__(auth=JWTAuth(token="t"), base_url="https://cloud.test", user=USER)
        self.rows: dict[str, dict] = {}
        self.wording_rows: dict[str, dict] = {}
        self.keeps_wordings = keeps_wordings
        self.limit = limit
        self.broken: dict[str, Exception] = {}
        self.calls: list[tuple[str, str]] = []

    # --- signatures: enough for save, list and get -----------------------------
    def _ingest(self, item):
        row_id = str(uuid.uuid4())
        kept = ("compressed_fact", "source", "p_magnitude", "t_persistence", "phase_privilege",
                "intent_tags", "urgency_rate", "t_deadline", "metadata", "drawer_domain",
                "idempotency_key")
        self.rows[row_id] = {
            "id": row_id, "user": USER, "is_deleted": False, "deleted_at": None,
            "created_at": datetime.now(tz=timezone.utc).isoformat(),
            **{key: item.get(key) for key in kept},
        }
        return row_id

    def _wording(self, row):
        return {**row, "confirmed_by": "caller", "confirmed_at": CONFIRMED_AT.isoformat(),
                "own": True, "added_later": "ignored"}

    def _fail(self, verb):
        if verb in self.broken:
            raise self.broken[verb]

    def _post(self, path, payload, *, timeout=None):
        self.calls.append(("POST", path))
        if path == WORDINGS:
            self._fail("POST")
            if not self.keeps_wordings:
                raise CloudNotFoundError("off", status_code=404)
            words, means = sorted(payload["words"]), sorted(payload["means"])
            for row in self.wording_rows.values():
                if (row["words"], row["kind"], row["means"]) == (words, payload["kind"], means):
                    return _Response(self._wording(row), 200)
            if len(self.wording_rows) >= self.limit:
                raise CloudConflictError("full", error_code="too_many_wordings", path=path)
            if not words or not payload["means"]:
                raise CloudStorageError("bad", status_code=400, path=path)
            row = {"id": str(uuid.uuid4()), "words": words, "kind": payload["kind"], "means": means}
            self.wording_rows[row["id"]] = row
            return _Response(self._wording(row), 201)
        assert path.endswith("/ingest")
        return _Response({"id": self._ingest(payload)})

    def _get(self, path, params=None):
        self.calls.append(("GET", path))
        if path == WORDINGS:
            self._fail("GET")
            if not self.keeps_wordings:
                raise CloudNotFoundError("off", status_code=404)
            return _Response({"wordings": [self._wording(r) for r in self.wording_rows.values()]})
        if path.startswith((SIGNATURES + "/by-idempotency-key", SIGNATURES + "/by-hash")):
            raise CloudNotFoundError("none", status_code=404)
        assert path == SIGNATURES
        rows = sorted(self.rows.values(), key=lambda r: (r["p_magnitude"], r["id"]), reverse=True)
        if params.get("cursor_id"):
            at = [r["id"] for r in rows].index(params["cursor_id"])
            rows = rows[at + 1 :]
        rows = [r for r in rows if not r["is_deleted"]]
        for name, test in (
            ("tag_any", lambda r, w: any(t.lower() in w for t in r["intent_tags"])),
            ("fact_any", lambda r, w: any(x in r["compressed_fact"].lower() for x in w)),
        ):
            if params.get(name):
                wanted = {w.lower() for w in params[name]}
                rows = [r for r in rows if test(r, wanted)]
        return _Response({"signatures": rows[: params["limit"]], "filters_applied": ["tag_any", "fact_any"]})

    def _delete(self, path):
        self.calls.append(("DELETE", path))
        self._fail("DELETE")
        row_id = path.rsplit("/", 1)[1]
        if row_id not in self.wording_rows:
            raise CloudNotFoundError("gone", status_code=404)
        del self.wording_rows[row_id]
        return _Response(None, 204)


def stored(words=("coming", "get"), kind="time", means=("pickup",)):
    return StoredWording("local", tuple(words), kind, tuple(means), "caller", CONFIRMED_AT)


def test_list_add_twice_remove():
    server = FakeServer()
    assert server.wordings(USER) == []
    first = server.save_wording(USER, stored())
    again = server.save_wording(USER, stored(words=("get", "coming")))
    assert again.id == first.id
    assert first.words == ("coming", "get") and first.means == ("pickup",)
    assert server.wordings(USER) == [first]
    assert server.delete_wording(USER, first.id) is True
    assert server.delete_wording(USER, first.id) is False
    assert server.wordings(USER) == []


def test_a_server_without_wordings_says_so():
    server = FakeServer(keeps_wordings=False)
    with pytest.raises(NotImplementedError):
        server.wordings(USER)
    with pytest.raises(NotImplementedError):
        server.save_wording(USER, stored())
    assert Memory(storage=server, user=USER).wordings() == []


def test_too_many_wordings_is_a_refusal():
    server = FakeServer(limit=1)
    server.save_wording(USER, stored())
    with pytest.raises(WordingRefused) as caught:
        server.save_wording(USER, stored(words=("other",)))
    assert caught.value.reason == "too_many_wordings"


def test_an_invalid_wording_is_a_refusal():
    with pytest.raises(WordingRefused) as caught:
        FakeServer().save_wording(USER, stored(means=()))
    assert caught.value.reason == "invalid_wording"


@pytest.mark.parametrize("failure", [CloudStorageError("down", status_code=500), CloudStorageError("slow")])
def test_a_failed_read_raises_and_never_says_unclear(failure):
    server = FakeServer()
    mem = Memory(storage=server, user=USER)
    mem.save("Job 7718 pickup time is 8:00 Tuesday.", tags=["7718", "pickup", "kind:time"])
    server.broken["GET"] = failure
    with pytest.raises(CloudStorageError):
        mem.ask("When are they coming to get 7718?")
    server.broken.clear()
    server.broken["POST"] = failure
    first = mem.ask("When are they coming to get 7718?").hits[0].id
    with pytest.raises(CloudStorageError):
        mem.confirm_wording("When are they coming to get 7718?", first)


def test_an_unknown_field_is_ignored():
    server = FakeServer()
    saved = server.save_wording(USER, stored())
    assert not hasattr(saved, "added_later")
    assert saved.confirmed_at == CONFIRMED_AT


def test_a_malformed_wording_is_set_aside():
    server = FakeServer()
    good = server.save_wording(USER, stored())
    server.wording_rows["bad"] = {"id": "bad", "words": ["x"], "kind": "time", "means": ["y"]}
    server._wording = lambda row: (  # the bad row has no confirmed_by
        {"id": row["id"], "words": row["words"]} if row["id"] == "bad" else FakeServer._wording(server, row)
    )
    assert server.wordings(USER) == [good]


def test_same_results_as_local():
    mem = Memory(storage=FakeServer(), user=USER)
    questions = file_four(mem)
    direct = reworded = absent = 0
    for job, rid, fact, direct_q, reworded_q, absent_q in questions:
        direct += exact(mem.ask(direct_q.format(job=job)), rid, fact)
        reworded += mem.ask(reworded_q.format(job=job)).outcome == FOUND
        absent += mem.ask(absent_q.format(job=job)).outcome == FOUND
    assert (direct, reworded, absent) == (40, 0, 0)
    for job, rid, _fact, _direct, reworded_q, _absent in questions[:4]:
        mem.confirm_wording(reworded_q.format(job=job), rid)
    transfer = absent = 0
    for job, rid, fact, _direct, reworded_q, absent_q in questions[4:]:
        transfer += exact(mem.ask(reworded_q.format(job=job)), rid, fact)
        absent += mem.ask(absent_q.format(job=job)).outcome == FOUND
    assert (transfer, absent) == (36, 0)


def test_a_failed_save_does_not_repeat_the_words():
    server = FakeServer()
    server.broken["POST"] = CloudStorageError("Cloud HTTP 500 body=coming get pickup", status_code=500)
    with pytest.raises(CloudStorageError) as caught:
        server.save_wording(USER, stored())
    assert caught.value.status_code == 500
    assert "coming" not in str(caught.value) and "pickup" not in str(caught.value)


@pytest.mark.parametrize("body", [{}, [], None, {"id": "x"}])
def test_a_saved_wording_that_makes_no_sense_is_a_store_error(body):
    server = FakeServer()
    server._post = lambda path, payload, **_: _Response(body)
    with pytest.raises(CloudStorageError):
        server.save_wording(USER, stored())
