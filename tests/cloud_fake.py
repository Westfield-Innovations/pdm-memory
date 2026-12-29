"""A fake cloud server over real HTTP: the signature list, with or without filters.

``filters=True`` is a server that applies ``tag_any``, ``fact_any`` and
``min_carried`` before it cuts the page and says so in ``filters_applied``; with
``filters=False`` it ignores them and has no such key, as an older server does.
"""

from __future__ import annotations

import base64
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from pdm_memory.auth.jwt_handler import JWTAuth
from pdm_memory.core.signature import SignatureRecord
from pdm_memory.storage.cloud_driver import CloudDriver
from pdm_memory.storage.schema import carried_of

LIST_PATH = "/api/v1/pdm/signatures"


def auth() -> JWTAuth:
    claims = base64.urlsafe_b64encode(json.dumps({"exp": time.time() + 3600}).encode())
    return JWTAuth(token=f"x.{claims.decode().rstrip('=')}.y")


class FakeCloud:
    """Rows of one user, newest-strongest first, served by a thread on a free port."""

    def __init__(self, filters: bool, leaves_out: tuple[str, ...] = ()) -> None:
        self.filters = filters
        self.leaves_out = leaves_out
        self.rows: list[tuple[float, str, float, dict]] = []
        self.requests: list[dict[str, list[str]]] = []
        self.rows_served = 0
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args) -> None:
                pass

            def do_GET(self) -> None:
                url = urlparse(self.path)
                if url.path != LIST_PATH:
                    self.send_response(404)
                    self.end_headers()
                    return
                query = parse_qs(url.query)
                words = [*query.get("tag_any", []), *query.get("fact_any", [])]
                if len(self.requestline) > 4094 or any(len(word) > 128 for word in words):
                    self.send_response(400)  # the web server's and the API's own limits
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                body = json.dumps(owner.answer(query)).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self._server.server_address[1]}"
        threading.Thread(target=self._server.serve_forever, daemon=True).start()

    def add(self, rec: SignatureRecord) -> None:
        self.rows.append(
            (rec.p_magnitude, rec.id, carried_of(rec), CloudDriver._record_to_payload(rec))
        )

    def driver(self) -> CloudDriver:
        return CloudDriver(auth=auth(), base_url=self.url)

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()

    def answer(self, query: dict[str, list[str]]) -> dict:
        self.requests.append(query)
        limit = int(query.get("limit", ["100"])[0])
        floor = float(query.get("min_p", ["0"])[0])
        tags = {t.lower() for t in query.get("tag_any", [])}
        words = [w.lower() for w in query.get("fact_any", [])]
        carried = float(query.get("min_carried", ["0"])[0])
        cursor = query.get("cursor_id", [None])[0]
        self.rows.sort(key=lambda row: (row[0], row[1]), reverse=True)
        rows = [row for row in self.rows if row[0] >= floor]
        applies = {"tag_any", "fact_any", "min_carried"} - set(self.leaves_out)
        if self.filters:
            if tags and "tag_any" in applies:
                rows = [r for r in rows if tags & {t.lower() for t in r[3]["intent_tags"]}]
            if words and "fact_any" in applies:
                rows = [r for r in rows if any(w in r[3]["compressed_fact"].lower() for w in words)]
            if carried and "min_carried" in applies:
                rows = [r for r in rows if r[2] >= carried]
        if cursor:
            rows = rows[[r[1] for r in rows].index(cursor) + 1 :] if cursor in [
                r[1] for r in rows
            ] else [r for r in rows if (r[0], r[1]) < self._place(cursor)]
        page = rows[:limit]
        self.rows_served += len(page)
        body: dict = {
            "signatures": [r[3] for r in page],
            "next_cursor_id": page[-1][1] if len(page) == limit else None,
            "pagination": {"total_count": len(rows)},
        }
        if self.filters:
            body["filters_applied"] = [
                name
                for name, asked in (("tag_any", tags), ("fact_any", words), ("min_carried", carried))
                if asked and name in applies
            ]
        return body

    def _place(self, cursor: str) -> tuple[float, str]:
        return next((r[0], r[1]) for r in self.rows if r[1] == cursor)
