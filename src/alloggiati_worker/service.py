"""Small internal HTTP service for backend-to-worker receipt jobs."""

from __future__ import annotations

import hmac
import json
import os
import threading
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Callable

from .dispatch import (
    CONTRACT_VERSION,
    MAX_REQUEST_BYTES,
    DispatchConfig,
    DispatchError,
    execute_dispatch,
    parse_dispatch_request,
)
from .vector_index import VectorIndexError, search as search_index

HEALTH_PATH = "/health"
JOB_PATH = "/internal/v1/receipt-jobs"
SEARCH_PATH = "/internal/v1/search"
MAX_QUERY_CHARS = 300
DEFAULT_VECTOR_ROOT = "/var/lib/alloggiati/vectors"


class DispatchService:
    def __init__(
        self,
        config: DispatchConfig,
        shared_token: str,
        *,
        executor: Callable[..., dict[str, object]] = execute_dispatch,
        vector_root: Path | str | None = None,
        searcher: Callable[..., list[dict[str, object]]] = search_index,
    ) -> None:
        if not shared_token:
            raise ValueError("worker shared token must be configured")
        self.config = config
        self.shared_token = shared_token
        self.executor = executor
        self.vector_root = Path(vector_root or os.environ.get("VECTOR_ROOT", DEFAULT_VECTOR_ROOT))
        self.searcher = searcher
        self._locks: dict[str, threading.Lock] = {}
        self._locks_guard = threading.Lock()

    def health(self) -> dict[str, str]:
        return {"status": "ok", "contract_version": CONTRACT_VERSION}

    def dispatch(self, payload: bytes, supplied_token: str | None) -> dict[str, object]:
        if supplied_token is None or not hmac.compare_digest(supplied_token, self.shared_token):
            raise DispatchError("unauthorized")
        request = parse_dispatch_request(payload)
        lock = self._lock_for(request.structure_id)
        if not lock.acquire(blocking=False):
            raise DispatchError("structure_busy")
        try:
            return self.executor(request, config=self.config)
        finally:
            lock.release()

    def search(self, payload: bytes, supplied_token: str | None) -> dict[str, object]:
        if supplied_token is None or not hmac.compare_digest(supplied_token, self.shared_token):
            raise DispatchError("unauthorized")
        try:
            request = json.loads(payload)
        except ValueError as exc:
            raise DispatchError("invalid_search_request") from exc
        if not isinstance(request, dict):
            raise DispatchError("invalid_search_request")
        structure_id = request.get("structure_id")
        query = request.get("query")
        limit = request.get("limit", 10)
        if not isinstance(structure_id, str) or not isinstance(query, str) or not isinstance(limit, int):
            raise DispatchError("invalid_search_request")
        if len(query) > MAX_QUERY_CHARS:
            raise DispatchError("invalid_search_request")
        try:
            results = self.searcher(
                vector_root=self.vector_root,
                structure_id=structure_id,
                query=query,
                limit=limit,
            )
        except VectorIndexError as exc:
            raise DispatchError(str(exc)) from exc
        return {
            "contract_version": CONTRACT_VERSION,
            "structure_id": structure_id,
            "count": len(results),
            "results": results,
        }

    def _lock_for(self, structure_id: str) -> threading.Lock:
        with self._locks_guard:
            return self._locks.setdefault(structure_id, threading.Lock())


class _Handler(BaseHTTPRequestHandler):
    server: "WorkerHTTPServer"

    def do_GET(self) -> None:
        if self.path != HEALTH_PATH:
            self._json(HTTPStatus.NOT_FOUND, {"code": "not_found"})
            return
        self._json(HTTPStatus.OK, self.server.service.health())

    def do_POST(self) -> None:
        if self.path not in (JOB_PATH, SEARCH_PATH):
            self._json(HTTPStatus.NOT_FOUND, {"code": "not_found"})
            return
        length = self.headers.get("Content-Length")
        try:
            size = int(length or "-1")
        except ValueError:
            size = -1
        if size < 0 or size > MAX_REQUEST_BYTES:
            self._json(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, {"code": "request_too_large"})
            return
        payload = self.rfile.read(size)
        token = self.headers.get("X-Worker-Token")
        try:
            if self.path == SEARCH_PATH:
                result = self.server.service.search(payload, token)
            else:
                result = self.server.service.dispatch(payload, token)
        except DispatchError as exc:
            status = HTTPStatus.UNAUTHORIZED if str(exc) == "unauthorized" else HTTPStatus.BAD_REQUEST
            self._json(status, {"code": str(exc)})
            return
        except Exception:
            self._json(HTTPStatus.SERVICE_UNAVAILABLE, {"code": "worker_unavailable"})
            return
        self._json(HTTPStatus.OK, result)

    def log_message(self, _format: str, *_args: object) -> None:
        return None

    def _json(self, status: HTTPStatus, value: dict[str, object]) -> None:
        payload = json.dumps(value, separators=(",", ":")).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


class WorkerHTTPServer(ThreadingHTTPServer):
    def __init__(self, address: tuple[str, int], service: DispatchService) -> None:
        super().__init__(address, _Handler)
        self.service = service


def config_from_env() -> tuple[DispatchConfig, str, str, int, Path]:
    try:
        delay = float(os.environ.get("ALLOGGIATI_QUERY_DELAY_SECONDS", "1"))
        port = int(os.environ.get("ALLOGGIATI_WORKER_PORT", "8080"))
    except ValueError as exc:
        raise ValueError("worker numeric environment value is invalid") from exc
    if not 0 <= delay <= 60 or not 1 <= port <= 65535:
        raise ValueError("worker numeric environment value is out of range")
    shared_token = os.environ.get("WORKER_SHARED_TOKEN", "")
    host = os.environ.get("ALLOGGIATI_WORKER_HOST", "0.0.0.0")
    config = DispatchConfig(
        archive_root=Path(os.environ.get("ARCHIVE_ROOT", "/var/lib/alloggiati/archive")),
        vault_root=Path(os.environ.get("ALLOGGIATI_VAULT_ROOT", "/run/alloggiati/vault")),
        endpoint=os.environ.get(
            "ALLOGGIATI_SERVICE_ENDPOINT",
            "https://alloggiatiweb.poliziadistato.it/service/service.asmx",
        ),
        query_delay_seconds=delay,
    )
    vector_root = Path(os.environ.get("VECTOR_ROOT", DEFAULT_VECTOR_ROOT))
    return config, shared_token, host, port, vector_root


def main() -> None:
    config, shared_token, host, port, vector_root = config_from_env()
    service = DispatchService(config, shared_token, vector_root=vector_root)
    server = WorkerHTTPServer((host, port), service)
    server.serve_forever()


if __name__ == "__main__":
    main()
