import json
from datetime import date, datetime, timezone
from pathlib import Path
from threading import Thread
from urllib.request import Request, urlopen

import pytest

from alloggiati_worker.archive import ArchiveWriter
from alloggiati_worker.dispatch import (
    CONTRACT_VERSION,
    DispatchConfig,
    DispatchError,
    execute_dispatch,
    parse_dispatch_request,
    read_vault_file,
)
from alloggiati_worker.service import DispatchService, WorkerHTTPServer
from alloggiati_worker.soap import RicevutaResult, ServiceError

STRUCTURE_ID = "11111111-1111-4111-8111-111111111111"
JOB_ID = "22222222-2222-4222-8222-222222222222"


def request_payload(**overrides: str) -> bytes:
    value = {
        "contract_version": CONTRACT_VERSION,
        "job_id": JOB_ID,
        "structure_id": STRUCTURE_ID,
        "from": "2026-12-01",
        "to": "2026-12-01",
        "vault_reference": "vault://structures/synthetic.env",
    }
    value.update(overrides)
    return json.dumps(value).encode("utf-8")


def make_vault(tmp_path: Path) -> Path:
    path = tmp_path / "vault" / "structures" / "synthetic.env"
    path.parent.mkdir(parents=True)
    path.write_text(
        "ALLOGGIATI_UTENTE=SYNTHETIC_USER\n"
        "ALLOGGIATI_PASSWORD=SYNTHETIC_PASSWORD\n"
        "ALLOGGIATI_WSKEY=SYNTHETIC_WSKEY\n",
        encoding="utf-8",
    )
    return path.parent.parent


class FakeAdapter:
    def __init__(self, _endpoint: str) -> None:
        self.calls: list[date] = []

    def generate_token(self, *, user: str, password: str, wskey: str) -> str:
        assert (user, password, wskey) == (
            "SYNTHETIC_USER",
            "SYNTHETIC_PASSWORD",
            "SYNTHETIC_WSKEY",
        )
        return "SYNTHETIC_TOKEN"

    def authentication_test(self, *, user: str, token: str) -> bool:
        assert (user, token) == ("SYNTHETIC_USER", "SYNTHETIC_TOKEN")
        return True

    def ricevuta(self, *, user: str, token: str, receipt_date: date, today: date):
        assert (user, token) == ("SYNTHETIC_USER", "SYNTHETIC_TOKEN")
        self.calls.append(receipt_date)
        if receipt_date == date(2026, 12, 1):
            return RicevutaResult("0", b"%PDF-1.7 synthetic", "SYNTHETIC-1", 1)
        raise ServiceError(code="empty")


def test_parse_dispatch_request_rejects_extra_fields_and_window_errors() -> None:
    parsed = parse_dispatch_request(request_payload(), today=date(2026, 12, 2))
    assert parsed.job_id == JOB_ID
    assert parsed.from_date == date(2026, 12, 1)
    with pytest.raises(DispatchError, match="invalid_request"):
        parse_dispatch_request(request_payload(extra="not accepted"), today=date(2026, 12, 2))
    with pytest.raises(DispatchError, match="outside_receipt_window"):
        parse_dispatch_request(request_payload(**{"from": "2026-11-01", "to": "2026-11-01"}), today=date(2026, 12, 2))


def test_parse_dispatch_request_accepts_a_cursor_inside_the_range() -> None:
    parsed = parse_dispatch_request(
        request_payload(**{"from": "2026-11-30", "to": "2026-12-02", "resume_cursor": "2026-12-01"}),
        today=date(2026, 12, 3),
    )
    assert parsed.resume_after == date(2026, 12, 1)

    for cursor in ("2026-11-29", "2026-12-03", "not-a-date", ""):
        with pytest.raises(DispatchError, match="invalid_request"):
            parse_dispatch_request(
                request_payload(**{"from": "2026-11-30", "to": "2026-12-02", "resume_cursor": cursor}),
                today=date(2026, 12, 3),
            )


def test_read_vault_file_rejects_escape_and_requires_all_values(tmp_path: Path) -> None:
    root = make_vault(tmp_path)
    values = read_vault_file(root, "vault://structures/synthetic.env")
    assert values["ALLOGGIATI_UTENTE"] == "SYNTHETIC_USER"
    with pytest.raises(DispatchError, match="invalid_vault_reference"):
        read_vault_file(root, "vault://../secret.env")


def test_execute_dispatch_archives_pdf_and_returns_safe_counts(tmp_path: Path) -> None:
    root = make_vault(tmp_path)
    config = DispatchConfig(tmp_path / "archive", root, query_delay_seconds=0)
    adapter = FakeAdapter("synthetic")

    result = execute_dispatch(
        parse_dispatch_request(request_payload(), today=date(2026, 12, 2)),
        config=config,
        today=date(2026, 12, 2),
        now=datetime(2026, 12, 2, tzinfo=timezone.utc),
        adapter_factory=lambda _endpoint: adapter,
        sleep=lambda _delay: None,
    )

    assert result["state"] == "succeeded"
    assert result["downloaded_count"] == 1
    assert result["rejected_count"] == 0
    assert result["archive_entries"][0]["sha256"]
    assert len(list((tmp_path / "archive").rglob("*.pdf"))) == 1
    assert adapter.calls == [date(2026, 12, 1)]


def test_second_run_skips_dates_already_archived(tmp_path: Path) -> None:
    root = make_vault(tmp_path)
    config = DispatchConfig(tmp_path / "archive", root, query_delay_seconds=0)
    payload = parse_dispatch_request(request_payload(), today=date(2026, 12, 2))
    first = execute_dispatch(
        payload,
        config=config,
        today=date(2026, 12, 2),
        now=datetime(2026, 12, 2, tzinfo=timezone.utc),
        adapter_factory=lambda _endpoint: FakeAdapter("synthetic"),
        sleep=lambda _delay: None,
    )
    assert first["downloaded_count"] == 1

    second = execute_dispatch(
        payload,
        config=config,
        today=date(2026, 12, 2),
        now=datetime(2026, 12, 2, tzinfo=timezone.utc),
        adapter_factory=lambda _endpoint: FakeAdapter("synthetic"),
        sleep=lambda _delay: None,
    )

    assert second["state"] == "skipped"
    assert second["downloaded_count"] == 0
    assert second["skipped_count"] == 1
    assert second["archive_entries"] == []
    assert len(list((tmp_path / "archive").rglob("*.pdf"))) == 1


def test_execute_dispatch_resumes_after_the_cursor(tmp_path: Path) -> None:
    root = make_vault(tmp_path)
    config = DispatchConfig(tmp_path / "archive", root, query_delay_seconds=0)
    adapter = FakeAdapter("synthetic")

    result = execute_dispatch(
        parse_dispatch_request(
            request_payload(**{"from": "2026-12-01", "to": "2026-12-02", "resume_cursor": "2026-12-01"}),
            today=date(2026, 12, 3),
        ),
        config=config,
        today=date(2026, 12, 3),
        now=datetime(2026, 12, 3, tzinfo=timezone.utc),
        adapter_factory=lambda _endpoint: adapter,
        sleep=lambda _delay: None,
    )

    assert adapter.calls == [date(2026, 12, 2)]
    assert result["resume_cursor"] == "2026-12-02"

    # The worker walks newest first, so a finished range reports its newest date.
    finished = execute_dispatch(
        parse_dispatch_request(
            request_payload(**{"from": "2026-11-27", "to": "2026-11-29", "resume_cursor": "2026-11-27"}),
            today=date(2026, 12, 3),
        ),
        config=config,
        today=date(2026, 12, 3),
        now=datetime(2026, 12, 3, tzinfo=timezone.utc),
        adapter_factory=lambda _endpoint: FakeAdapter("synthetic"),
        sleep=lambda _delay: None,
    )
    assert finished["resume_cursor"] == "2026-11-29"


class QuietAdapter(FakeAdapter):
    def ricevuta(self, *, user: str, token: str, receipt_date: date, today: date):
        raise ServiceError(code="51")


def test_no_receipt_error_code_is_an_empty_day_not_a_rejection(tmp_path: Path) -> None:
    root = make_vault(tmp_path)
    config = DispatchConfig(tmp_path / "archive", root, query_delay_seconds=0)

    result = execute_dispatch(
        parse_dispatch_request(request_payload(**{"from": "2026-11-30", "to": "2026-12-01"}), today=date(2026, 12, 2)),
        config=config,
        today=date(2026, 12, 2),
        now=datetime(2026, 12, 2, tzinfo=timezone.utc),
        adapter_factory=lambda _endpoint: QuietAdapter("synthetic"),
        sleep=lambda _delay: None,
    )

    assert result["state"] == "skipped"
    assert result["empty_count"] == 2
    assert result["rejected_count"] == 0
    assert result["last_error_code"] is None


def test_dispatch_service_requires_internal_token() -> None:
    config = DispatchConfig(Path("/tmp/archive"), Path("/tmp/vault"), query_delay_seconds=0)
    service = DispatchService(config, "SYNTHETIC_WORKER_TOKEN", executor=lambda *_args, **_kwargs: {"ok": True})
    with pytest.raises(DispatchError, match="unauthorized"):
        service.dispatch(request_payload(), "WRONG_TOKEN")
    assert service.dispatch(request_payload(), "SYNTHETIC_WORKER_TOKEN") == {"ok": True}


def test_worker_http_service_exposes_health_and_dispatch() -> None:
    config = DispatchConfig(Path("/tmp/archive"), Path("/tmp/vault"), query_delay_seconds=0)
    service = DispatchService(
        config,
        "SYNTHETIC_WORKER_TOKEN",
        executor=lambda *_args, **_kwargs: {"contract_version": CONTRACT_VERSION, "state": "succeeded"},
    )
    server = WorkerHTTPServer(("127.0.0.1", 0), service)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with urlopen(f"http://127.0.0.1:{server.server_port}/health") as response:
            assert json.loads(response.read()) == {"status": "ok", "contract_version": CONTRACT_VERSION}
        request = Request(
            f"http://127.0.0.1:{server.server_port}/internal/v1/receipt-jobs",
            data=request_payload(),
            headers={"Content-Type": "application/json", "X-Worker-Token": "SYNTHETIC_WORKER_TOKEN"},
            method="POST",
        )
        with urlopen(request) as response:
            assert json.loads(response.read())["state"] == "succeeded"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
