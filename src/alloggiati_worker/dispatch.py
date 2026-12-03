"""Internal backend-to-worker receipt dispatch boundary."""

from __future__ import annotations

import json
import time
from dataclasses import dataclass
from datetime import date, datetime, timezone, timedelta
from pathlib import Path, PurePosixPath
from typing import Callable
from uuid import UUID

from .adapter import OfficialServiceAdapter
from .archive import ArchiveWriter, Receipt, archived_receipt_exists
from .dates import validate_receipt_date
from .redaction import Secret
from .soap import ServiceError

CONTRACT_VERSION = "0.1.0"

# The portal answers "no receipt for this date" with an operation error, code 51.
# Counting it as a rejection would turn a quiet window into permanent_failure.
NO_RECEIPT_ERROR_CODES = frozenset({"51"})
MAX_REQUEST_BYTES = 64 * 1024
REQUIRED_SECRET_KEYS = ("ALLOGGIATI_UTENTE", "ALLOGGIATI_PASSWORD", "ALLOGGIATI_WSKEY")


class DispatchError(ValueError):
    """The internal dispatch request or local vault reference is invalid."""


@dataclass(frozen=True)
class DispatchRequest:
    job_id: str
    structure_id: str
    from_date: date
    to_date: date
    vault_reference: str
    resume_after: date | None = None


@dataclass(frozen=True)
class DispatchConfig:
    archive_root: Path
    vault_root: Path
    endpoint: str = "https://alloggiatiweb.poliziadistato.it/service/service.asmx"
    query_delay_seconds: float = 1.0


def parse_dispatch_request(payload: bytes, *, today: date | None = None) -> DispatchRequest:
    if not isinstance(payload, bytes) or len(payload) > MAX_REQUEST_BYTES:
        raise DispatchError("request_too_large")
    try:
        value = json.loads(payload)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise DispatchError("invalid_json") from exc
    if not isinstance(value, dict):
        raise DispatchError("invalid_request")
    expected = {"contract_version", "job_id", "structure_id", "from", "to", "vault_reference"}
    optional = {"resume_cursor"}
    if set(value) - optional != expected or value["contract_version"] != CONTRACT_VERSION:
        raise DispatchError("invalid_request")
    if not all(isinstance(value[key], str) and value[key] for key in expected - {"contract_version"}):
        raise DispatchError("invalid_request")
    try:
        job_id = str(UUID(value["job_id"]))
        structure_id = str(UUID(value["structure_id"]))
    except ValueError as exc:
        raise DispatchError("invalid_request") from exc
    try:
        from_date = date.fromisoformat(value["from"])
        to_date = date.fromisoformat(value["to"])
    except ValueError as exc:
        raise DispatchError("invalid_request") from exc
    if from_date.isoformat() != value["from"] or to_date.isoformat() != value["to"] or to_date < from_date:
        raise DispatchError("invalid_request")
    current = today or date.today()
    try:
        validate_receipt_date(from_date, today=current)
        validate_receipt_date(to_date, today=current)
    except ValueError as exc:
        raise DispatchError("outside_receipt_window") from exc
    if not value["vault_reference"].startswith("vault://"):
        raise DispatchError("invalid_vault_reference")
    cursor = value.get("resume_cursor")
    if cursor is not None:
        if not isinstance(cursor, str) or not cursor:
            raise DispatchError("invalid_request")
        try:
            cursor_date = date.fromisoformat(cursor)
        except ValueError as exc:
            raise DispatchError("invalid_request") from exc
        if cursor_date.isoformat() != cursor or not from_date <= cursor_date <= to_date:
            raise DispatchError("invalid_request")
    return DispatchRequest(
        job_id,
        structure_id,
        from_date,
        to_date,
        value["vault_reference"],
        cursor_date if cursor is not None else None,
    )


def read_vault_file(root: Path, reference: str) -> dict[str, Secret]:
    relative = reference.removeprefix("vault://")
    path_value = PurePosixPath(relative)
    if not relative or path_value.is_absolute() or ".." in path_value.parts:
        raise DispatchError("invalid_vault_reference")
    root = root.resolve()
    path = (root / Path(*path_value.parts)).resolve()
    if root not in path.parents:
        raise DispatchError("invalid_vault_reference")
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError as exc:
        raise DispatchError("vault_unavailable") from exc
    values: dict[str, Secret] = {}
    for raw in lines:
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        values[key.strip()] = Secret(value.strip().strip("\"'"))
    if not all(values.get(key) for key in REQUIRED_SECRET_KEYS):
        raise DispatchError("vault_incomplete")
    return values


def execute_dispatch(
    request: DispatchRequest,
    *,
    config: DispatchConfig,
    today: date | None = None,
    now: datetime | None = None,
    adapter_factory: Callable[[str], OfficialServiceAdapter] = OfficialServiceAdapter,
    writer_factory: Callable[[Path], ArchiveWriter] = ArchiveWriter,
    sleep: Callable[[float], None] = time.sleep,
) -> dict[str, object]:
    current = today or date.today()
    credentials = read_vault_file(config.vault_root, request.vault_reference)
    adapter = adapter_factory(config.endpoint)
    try:
        token = adapter.generate_token(
            user=credentials["ALLOGGIATI_UTENTE"],
            password=credentials["ALLOGGIATI_PASSWORD"],
            wskey=credentials["ALLOGGIATI_WSKEY"],
        )
        adapter.authentication_test(user=credentials["ALLOGGIATI_UTENTE"], token=token)
    except ServiceError as exc:
        return _response(request, "permanent_failure", 0, 0, 0, 0, [], exc.code)

    writer = writer_factory(config.archive_root)
    downloaded = 0
    skipped = 0
    empty = 0
    rejected = 0
    entries: list[dict[str, object]] = []
    last_error: str | None = None
    cursor: date | None = request.resume_after
    start = request.resume_after + timedelta(days=1) if request.resume_after else request.from_date
    for offset in range((current - request.to_date).days, (current - start).days + 1):
        receipt_date = current - timedelta(days=offset)
        # The loop walks newest first, so the furthest progress is the highest date seen.
        cursor = max(cursor, receipt_date) if cursor else receipt_date
        if archived_receipt_exists(config.archive_root, request.structure_id, receipt_date):
            skipped += 1
            continue
        try:
            result = adapter.ricevuta(
                user=credentials["ALLOGGIATI_UTENTE"],
                token=token,
                receipt_date=receipt_date,
                today=current,
            )
        except ServiceError as exc:
            if exc.code in NO_RECEIPT_ERROR_CODES:
                empty += 1
            else:
                rejected += 1
                last_error = exc.code
            sleep(config.query_delay_seconds)
            continue
        if result.pdf is None:
            empty += 1
            sleep(config.query_delay_seconds)
            continue
        if not result.pdf.startswith(b"%PDF-"):
            return _response(request, "permanent_failure", downloaded, skipped, empty, rejected, entries, "non_pdf_response")
        archive = writer.write(
            structure_id=request.structure_id,
            receipt=Receipt(
                receipt_date=receipt_date,
                pdf=result.pdf,
                protocol=result.protocol,
                schedine_count=result.schedine_count,
            ),
            downloaded_at=now or datetime.now(timezone.utc),
        )
        downloaded += 1
        entries.append({
            "receipt_date": receipt_date.isoformat(),
            "protocol": result.protocol,
            "sha256": archive.sha256,
            "verification_status": "verified",
        })
        sleep(config.query_delay_seconds)

    state = "succeeded" if downloaded else ("permanent_failure" if rejected else "skipped")
    return _response(
        request,
        state,
        downloaded,
        skipped,
        empty,
        rejected,
        entries,
        last_error,
        cursor.isoformat() if cursor and cursor >= start else None,
    )


def _response(
    request: DispatchRequest,
    state: str,
    downloaded: int,
    skipped: int,
    empty: int,
    rejected: int,
    entries: list[dict[str, object]],
    last_error: str | None,
    resume_cursor: str | None = None,
) -> dict[str, object]:
    return {
        "contract_version": CONTRACT_VERSION,
        "job_id": request.job_id,
        "state": state,
        "resume_cursor": resume_cursor,
        "last_error_code": last_error,
        "downloaded_count": downloaded,
        "skipped_count": skipped,
        "empty_count": empty,
        "rejected_count": rejected,
        "archive_entries": entries,
    }
