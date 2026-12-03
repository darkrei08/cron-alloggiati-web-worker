import json
from pathlib import Path
from threading import Thread
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest

from alloggiati_worker.dispatch import DispatchConfig, DispatchError
from alloggiati_worker.service import SEARCH_PATH, DispatchService, WorkerHTTPServer
from alloggiati_worker.vector_index import VectorIndexError

STRUCTURE_ID = "11111111-1111-4111-8111-111111111111"


def config() -> DispatchConfig:
    return DispatchConfig(Path("/tmp/archive"), Path("/tmp/vault"), query_delay_seconds=0)


def service(searcher=None) -> DispatchService:
    return DispatchService(
        config(),
        "SYNTHETIC_WORKER_TOKEN",
        vector_root=Path("/tmp/vectors"),
        searcher=searcher or (lambda **_kwargs: [{"receipt_date": "2026-11-23", "score": 1.0, "text": "ospite"}]),
    )


def call(instance: DispatchService, body: dict[str, object], token: str = "SYNTHETIC_WORKER_TOKEN") -> dict[str, object]:
    return instance.search(json.dumps(body).encode("utf-8"), token)


def test_search_requires_the_internal_token_and_a_valid_body() -> None:
    instance = service()
    with pytest.raises(DispatchError, match="unauthorized"):
        call(instance, {"structure_id": STRUCTURE_ID, "query": "ospite"}, token="WRONG")
    with pytest.raises(DispatchError, match="invalid_search_request"):
        instance.search(b"not json", "SYNTHETIC_WORKER_TOKEN")
    with pytest.raises(DispatchError, match="invalid_search_request"):
        call(instance, {"structure_id": STRUCTURE_ID, "query": "x" * 400})
    with pytest.raises(DispatchError, match="invalid_search_request"):
        call(instance, {"structure_id": STRUCTURE_ID, "query": "ok", "limit": "10"})


def test_search_returns_the_index_result_and_maps_index_errors() -> None:
    instance = service()
    result = call(instance, {"structure_id": STRUCTURE_ID, "query": "ospite", "limit": 5})
    assert result["count"] == 1
    assert result["structure_id"] == STRUCTURE_ID
    assert result["results"][0]["receipt_date"] == "2026-11-23"

    def broken(**_kwargs):
        raise VectorIndexError("index_unavailable")

    with pytest.raises(DispatchError, match="index_unavailable"):
        call(service(broken), {"structure_id": STRUCTURE_ID, "query": "ospite"})


def test_worker_http_service_exposes_search_with_its_own_path() -> None:
    server = WorkerHTTPServer(("127.0.0.1", 0), service())
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        request = Request(
            f"http://127.0.0.1:{server.server_port}{SEARCH_PATH}",
            data=json.dumps({"structure_id": STRUCTURE_ID, "query": "ospite"}).encode("utf-8"),
            headers={"Content-Type": "application/json", "X-Worker-Token": "SYNTHETIC_WORKER_TOKEN"},
            method="POST",
        )
        with urlopen(request) as response:
            body = json.loads(response.read())
        assert body["count"] == 1

        unauthorized = Request(
            f"http://127.0.0.1:{server.server_port}{SEARCH_PATH}",
            data=b"{}",
            headers={"Content-Type": "application/json", "X-Worker-Token": "WRONG"},
            method="POST",
        )
        with pytest.raises(HTTPError) as failure:
            urlopen(unauthorized)
        assert failure.value.code == 401
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
