# © 2026 Westfield Innovations LLC. Patent Pending.
# U.S. App. No. 19/739,419 | 63/953,563 | 63/953,842
# MODIFICATION PROHIBITED. USE AS SHIPPED.

"""Tests for PDM Explorer FastAPI dashboard."""

from __future__ import annotations

import base64
import hashlib
import json
import re
import shutil
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient

from pdm_memory import Memory
from pdm_memory.core.signature import SignatureRecord
from pdm_memory.tools.explorer_actions import live_p_effective, record_to_node
from pdm_memory.tools.server import STATIC_DIR, create_app


@pytest.fixture()
def explorer_db(tmp_path: Path) -> Path:
    db = tmp_path / "explorer.db"
    with Memory(store=str(db), user="default") as mem:
        mem.save(
            "Launch date for Orion is 2026-08-01",
            tags=["orion", "launch", "date"],
            drawer="product",
            p_magnitude=85,
            deadline=datetime(2026, 8, 1, tzinfo=timezone.utc),
        )
        mem.save(
            "Launch date for Orion is 2026-09-01",
            tags=["orion", "launch", "date"],
            drawer="product",
            p_magnitude=80,
            deadline=datetime(2026, 9, 1, tzinfo=timezone.utc),
        )
        mem.save(
            "User prefers dark mode",
            tags=["ui", "prefs", "theme"],
            drawer="prefs",
            p_magnitude=40,
        )
    return db


@pytest.fixture()
def client(explorer_db: Path) -> TestClient:
    app = create_app(store=str(explorer_db), user="default")
    return TestClient(app)


class TestExplorerAPI:
    def test_health(self, client: TestClient) -> None:
        res = client.get("/api/v1/health")
        assert res.status_code == 200
        body = res.json()
        assert body["status"] == "ok"

    def test_index_served(self, client: TestClient) -> None:
        assert STATIC_DIR.joinpath("index.html").is_file()
        res = client.get("/")
        assert res.status_code == 200
        assert "PDM" in res.text
        assert "d3" in res.text.lower() or "D3" in res.text

    def test_memory_map(self, client: TestClient) -> None:
        res = client.get("/api/v1/memory-map")
        assert res.status_code == 200
        body = res.json()
        assert body["count"] == 3
        assert len(body["nodes"]) == 3
        node = body["nodes"][0]
        for key in ("id", "text", "p_magnitude", "p_effective", "tags", "torsion_status"):
            assert key in node
        assert body["links"], "expected resonance links between orion memories"
        torsion_nodes = [n for n in body["nodes"] if n["torsion_status"] == "torsion"]
        assert len(torsion_nodes) >= 2

    def test_torsion_latest(self, client: TestClient) -> None:
        res = client.get("/api/v1/torsion")
        assert res.status_code == 200
        body = res.json()
        assert body["count"] >= 1
        assert body["latest"] is not None
        assert "torsion_score" in body["latest"]
        assert "explanation" in body["latest"]


class TestExplorerRunsNoInjectedScript:
    def test_only_the_pages_own_script_may_run(self, client: TestClient) -> None:
        for path in ("/", "/static/index.html"):
            res = client.get(path)
            policy = res.headers["content-security-policy"]
            script_src = re.search(r"script-src ([^;]*)", policy).group(1)
            (script,) = re.findall(r"<script>(.*?)</script>", res.text, re.DOTALL)
            # A browser reads CRLF as LF before it hashes.
            digest = hashlib.sha256(script.replace("\r\n", "\n").encode()).digest()
            assert f"'sha256-{base64.b64encode(digest).decode()}'" in script_src
            assert "unsafe-inline" not in script_src

    def test_every_value_in_a_template_with_html_is_escaped(self) -> None:
        page = STATIC_DIR.joinpath("index.html").read_text(encoding="utf-8")
        script = page[page.index("<script>") :]
        safe = re.compile(
            r"esc\(|Number\(|drawerColor\(|i$|tags \|\| '"  # tags: joined from escaped parts
            r"|d\.torsion_status === \"torsion\" \?|\(r\.explanation \|\| \"\"\)\.length"
        )
        markup = [t for t in re.findall(r"`[^`]*`", script) if re.search(r"<\w", t)]
        assert len(markup) >= 6
        for template in markup:
            for value in re.findall(r"\$\{((?:[^{}]|\{[^{}]*\})*)\}", template):
                assert safe.match(value.strip()), f"{value!r} goes into the page unescaped"


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_the_page_script_handles_late_and_empty_answers() -> None:
    run = subprocess.run(
        ["node", str(Path(__file__).with_name("explorer_page.cjs")), str(STATIC_DIR / "index.html")],
        capture_output=True, encoding="utf-8", timeout=60,
    )
    assert run.returncode == 0, run.stdout + run.stderr
    assert run.stdout.count("ok ") == 4


def test_a_permanent_delete_leaves_no_text_in_the_file(explorer_db: Path, client: TestClient) -> None:
    page = client.get("/").text
    assert "Delete this memory permanently? It cannot be restored." in page
    node = next(n for n in client.get("/api/v1/memory-map").json()["nodes"] if "dark mode" in n["text"])
    assert b"dark mode" in explorer_db.read_bytes()
    assert client.delete(f"/api/v1/memories/{node['id']}").status_code == 200
    assert b"dark mode" not in explorer_db.read_bytes()
    with Memory(store=str(explorer_db), user="default") as mem:
        rows = mem._storage.list(user="default", include_deleted=True)
    assert node["id"] not in {r.id for r in rows} and len(rows) == 2
    assert client.delete(f"/api/v1/memories/{node['id']}").status_code == 404


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
@pytest.mark.parametrize("extra_days", [0, 10, 30, 200])
def test_projected_pressure_is_the_servers(extra_days: int) -> None:
    now = datetime(2026, 12, 1, tzinfo=timezone.utc)
    records = [
        SignatureRecord(
            compressed_fact="Pump one is on.",
            p_magnitude=80,
            t_persistence=t_persistence,
            created_at=now - age,
            metadata=metadata,
            validation_prediction_correct=3,
            validation_prediction_total=4,
        )
        for age in (timedelta(seconds=30), timedelta(days=5))
        for t_persistence in (0, 30)
        for metadata in ({}, {"memory_shape": "structural"})
    ]
    nodes = [record_to_node(rec, now) for rec in records]
    assert [n["half_life"] is None for n in nodes] == [False, True] * 4

    page = STATIC_DIR.joinpath("index.html").read_text(encoding="utf-8")
    begin = page.index("function computeProjectedPEff")
    formula = page[begin : page.index("function displayPEffective", begin)]
    run = subprocess.run(
        ["node", "-"],
        input=f"{formula}\nconsole.log(JSON.stringify({json.dumps(nodes)}"
        f".map((d) => computeProjectedPEff(d, {extra_days}))));",
        capture_output=True, encoding="utf-8", timeout=60, check=False,
    )
    assert run.returncode == 0, run.stderr
    assert json.loads(run.stdout) == pytest.approx(
        [live_p_effective(rec, now, extra_days=extra_days) for rec in records], abs=0.01
    )
