"""The cloud store sends its filters to the server when the server applies them."""

from __future__ import annotations

import pytest

from pdm_memory import Memory
from pdm_memory.core.signature import SignatureRecord
from pdm_memory.storage.base import best_by_text
from tests.cloud_fake import FakeCloud

MATCH = 400


def _make(rows: int, **kwargs) -> FakeCloud:
    cloud = FakeCloud(**kwargs)
    for number in range(rows):
        word = "violin zq91" if number == MATCH else "cello" if number % 100 == 7 else ""
        cloud.add(
            SignatureRecord(
                user="default",
                id=f"{number:08d}-0000-0000-0000-000000000000",
                compressed_fact=f"Delivery note {number} for the north yard {word}".strip(),
                intent_tags=["delivery", "note", "yard"],
                p_magnitude=50 + (number % 50),
                drawer_domain="general",
            )
        )
    return cloud


def _everything(cloud: FakeCloud) -> list[SignatureRecord]:
    return [cloud.driver()._payload_to_record(row[3]) for row in sorted(cloud.rows, reverse=True)]


@pytest.fixture(scope="module", params=["server filters", "older server"])
def shared(request):
    fake = _make(1_200, filters=request.param == "server filters")
    yield fake
    fake.close()


@pytest.fixture
def cloud(shared):
    shared.requests.clear()
    shared.rows_served = 0
    return shared


def _sent(cloud: FakeCloud, name: str) -> int:
    return sum(name in query for query in cloud.requests)


def test_recall_gives_the_same_notes_from_either_server(cloud):
    memory = Memory(storage=cloud.driver(), user="default")
    top = [hit.text for hit in memory.recall("violin", k=3)]
    assert top[0].startswith(f"Delivery note {MATCH} ")
    assert memory.recall("where is zq91", k=3)[0].text == top[0]
    assert len(memory.recall("delivery note", k=3)) == 3
    assert memory.recall("zq99", k=3) == []


def test_the_list_filters_are_sent_and_checked(cloud):
    driver = cloud.driver()
    rows = driver.list(limit=50, tag_any=["Delivery", "zq91"], min_carried=1, fact_any=["violin"])
    assert [row.id for row in rows] == [f"{MATCH:08d}-0000-0000-0000-000000000000"]
    query = cloud.requests[0]
    assert query["tag_any"] == ["delivery", "zq91"]
    assert query["fact_any"] == ["violin"]
    assert float(query["min_carried"][0]) == 1


def test_a_server_that_filters_is_read_without_the_rows_it_would_drop():
    cloud = _make(1_200, filters=True)
    driver = cloud.driver()
    driver.list(limit=10, fact_any=["violin"])  # the answer tells the driver
    cloud.requests.clear()
    cloud.rows_served = 0
    assert len(driver.list(limit=10, tag_any=["delivery"], fact_any=["cello"])) == 10
    assert (len(cloud.requests), cloud.rows_served) == (1, 10)
    assert not driver.filters_locally
    cloud.close()


@pytest.mark.parametrize("words", [["violin"], ["cello", "violin"], ["note"], ["cello", "note", "zq91"]])
@pytest.mark.parametrize("limit", [1, 5, 50])
def test_search_text_gives_the_best_rows_from_either_server(cloud, words, limit):
    found = cloud.driver().search_text(words, user="default", limit=limit)
    assert [row.id for row in found] == [
        row.id for row in best_by_text(_everything(cloud), words, limit)
    ]


def test_search_text_stops_when_the_best_rows_are_in():
    cloud = _make(3_000, filters=True)
    driver = cloud.driver()
    assert len(driver.search_text(["note"], user="default", limit=5)) == 5
    assert (len(cloud.requests), cloud.rows_served) == (3, 500)  # 500 rows, in pages of 200
    cloud.requests.clear()
    cloud.rows_served = 0
    assert len(driver.search_text(["violin"], user="default", limit=5)) == 1
    assert (len(cloud.requests), cloud.rows_served) == (1, 1)
    cloud.close()


def test_a_server_that_leaves_out_a_filter_is_filtered_here():
    cloud = _make(1_200, filters=True, leaves_out=("fact_any",))
    driver = cloud.driver()
    found = driver.search_text(["violin", "cello"], user="default", limit=5)
    assert [row.id for row in found] == [
        row.id for row in best_by_text(_everything(cloud), ["violin", "cello"], 5)
    ]
    assert driver.filters_locally
    memory = Memory(storage=cloud.driver(), user="default")
    assert memory.recall("violin", k=3)[0].text.startswith(f"Delivery note {MATCH} ")
    cloud.close()


def test_an_older_server_gets_no_more_requests_than_before():
    # 13 requests and 2,100 rows per recall: what the store cost before the filters.
    cloud = _make(1_200, filters=False)
    memory = Memory(storage=cloud.driver(), user="default")
    for cue in ("violin", "delivery note", "violin"):
        cloud.requests.clear()
        cloud.rows_served = 0
        memory.recall(cue, k=3)
        assert (len(cloud.requests), cloud.rows_served) == (13, 2_100)
    cloud.close()


def test_a_server_that_filters_is_asked_for_less():
    old, new = _make(3_000, filters=False), _make(3_000, filters=True)
    served = []
    for cloud in (old, new):
        memory = Memory(storage=cloud.driver(), user="default")
        memory.recall("violin", k=3)
        cloud.requests.clear()
        cloud.rows_served = 0
        assert memory.recall("violin", k=3)[0].text.startswith(f"Delivery note {MATCH} ")
        served.append((len(cloud.requests), cloud.rows_served))
        cloud.close()
    assert served[1][0] < served[0][0] / 2
    assert served[1][1] < served[0][1] / 2


@pytest.mark.parametrize(
    "extra",
    [
        " ".join(f"надзвичайнодовгеслово{chr(1072 + number)}" for number in range(30)),
        "x" * 200,
    ],
    ids=["many long words", "one very long word"],
)
def test_a_question_too_long_for_the_address_is_still_answered(shared, extra):
    memory = Memory(storage=shared.driver(), user="default")
    hits = memory.recall(f"violin {extra}", k=3)
    assert "violin" in hits[0].text


def test_a_filter_left_out_for_length_is_applied_here(shared):
    words = ["violin", *(f"надзвичайнодовгеслово{chr(1072 + number)}" for number in range(30))]
    rows = shared.driver().list(user="default", limit=5, tag_any=["yard"], fact_any=words)
    assert ["violin" in row.compressed_fact for row in rows] == [True]
