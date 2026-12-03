"""Operator-run live check against the official Alloggiati Web Service.

The live test is skipped unless a local, git-ignored `.env.portal.test` file contains
portal credentials. It never prints credentials and writes receipts only to a
git-ignored directory. The window logic is also exercised offline with a fake adapter.
"""

from __future__ import annotations

import os
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

from alloggiati_worker.adapter import OfficialServiceAdapter
from alloggiati_worker.archive import ArchiveWriter
from alloggiati_worker.archive import Receipt
from alloggiati_worker.redaction import Secret
from alloggiati_worker.soap import RicevutaResult, ServiceError

ROOT = Path(__file__).resolve().parents[1]
SECRET_PATH = Path(os.environ.get("ALLOGGIATI_PORTAL_SECRET", ROOT / ".env.portal.test"))
DEFAULT_ENDPOINT = "https://alloggiatiweb.poliziadistato.it/service/service.asmx"
DEFAULT_STRUCTURE_ID = "00000000-0000-4000-8000-000000000001"
REQUIRED_KEYS = ("ALLOGGIATI_UTENTE", "ALLOGGIATI_PASSWORD", "ALLOGGIATI_WSKEY")


def secret_values(path: Path) -> dict[str, Secret]:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return {}
    values: dict[str, Secret] = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        values[key.strip()] = Secret(value.strip().strip("\"'"))
    return values


def _has_credentials() -> bool:
    values = secret_values(SECRET_PATH)
    return all(values.get(key) for key in REQUIRED_KEYS)


def download_window(
    *,
    adapter,
    user: str,
    token: str,
    writer: ArchiveWriter,
    structure: str,
    today: date,
    delay: float = 0.0,
) -> tuple[list[str], int, list[str]]:
    """Walk the 30 complete days before *today* and archive the receipts found."""
    downloaded: list[str] = []
    empty = 0
    rejected: list[str] = []
    for offset in range(1, 31):
        day = today - timedelta(days=offset)
        try:
            result = adapter.ricevuta(user=user, token=token, receipt_date=day, today=today)
        except ServiceError as exc:
            # The service reports "no transmission on this date" as an operation error.
            rejected.append(exc.code)
            time.sleep(delay)
            continue
        if result.pdf is None:
            empty += 1
            time.sleep(delay)
            continue
        # Validate before archiving: the manifest must never claim a verified non-PDF.
        assert result.pdf.startswith(b"%PDF-"), f"{day.isoformat()} returned bytes that are not a PDF"
        archive = writer.write(
            structure_id=structure,
            receipt=Receipt(
                receipt_date=day,
                pdf=result.pdf,
                protocol=result.protocol,
                schedine_count=result.schedine_count,
            ),
            downloaded_at=datetime.now(timezone.utc),
        )
        downloaded.append(f"{day.isoformat()} {archive.sha256[:12]} {archive.pdf_path}")
        time.sleep(delay)
    return downloaded, empty, rejected


@pytest.mark.skipif(
    not _has_credentials(),
    reason=f"live portal test needs {SECRET_PATH.name} with portal credentials",
)
def test_live_receipt_download() -> None:
    values = secret_values(SECRET_PATH)
    assert all(values.get(key) for key in REQUIRED_KEYS)

    user = values["ALLOGGIATI_UTENTE"]
    output = Path(values.get("ALLOGGIATI_ARCHIVE_OUT") or ROOT / ".live-archive")
    delay = float(values.get("ALLOGGIATI_QUERY_DELAY_SECONDS") or 1.0)
    structure = values.get("ALLOGGIATI_STRUCTURE_ID") or DEFAULT_STRUCTURE_ID
    adapter = OfficialServiceAdapter(os.environ.get("ALLOGGIATI_SERVICE_ENDPOINT", DEFAULT_ENDPOINT))

    token = adapter.generate_token(
        user=user,
        password=values["ALLOGGIATI_PASSWORD"],
        wskey=values["ALLOGGIATI_WSKEY"],
    )
    assert adapter.authentication_test(user=user, token=token)

    # Apartment management is an account capability; the CSV columns are only
    # verifiable on a live run, so report what the service returned.
    try:
        tabella = adapter.tabella(user=user, token=token)
    except ServiceError as exc:
        print(f"tabella unavailable for this account: code={exc.code}")
    else:
        assert all(item.code for item in tabella.items)
        described = sum(1 for item in tabella.items if item.description)
        print(f"tabella rows={len(tabella.items)} described={described}")

    writer = ArchiveWriter(output)
    downloaded, empty, rejected = download_window(
        adapter=adapter,
        user=user,
        token=token,
        writer=writer,
        structure=structure,
        today=date.today(),
        delay=delay,
    )

    print(
        f"downloaded={len(downloaded)} empty={empty} rejected={len(rejected)} "
        f"codes={sorted(set(rejected))} output={output}"
    )
    for line in downloaded:
        print(f"  {line}")
    assert downloaded, (
        "no receipt PDF was downloaded in the last 30 days; the account may have no "
        f"transmissions in the window (empty={empty}, rejected={len(rejected)}, "
        f"codes={sorted(set(rejected))})"
    )


class FakeAdapter:
    """Offline stand-in for the adapter: unknown dates behave like empty days."""

    def __init__(self, responses: dict[date, RicevutaResult]) -> None:
        self.responses = responses
        self.calls: list[date] = []

    def ricevuta(self, *, user: str, token: str, receipt_date: date, today: date | None = None):
        self.calls.append(receipt_date)
        if receipt_date in self.responses:
            return self.responses[receipt_date]
        raise ServiceError(code="service_error")


def test_download_window_archives_only_the_receipts_returned(tmp_path) -> None:
    adapter = FakeAdapter({
        date(2026, 12, 1): RicevutaResult("0", b"%PDF-1.7 synthetic", None, None),
    })

    downloaded, empty, rejected = download_window(
        adapter=adapter,
        user="SYNTHETIC_USER",
        token="SYNTHETIC_TOKEN",
        writer=ArchiveWriter(tmp_path),
        structure=DEFAULT_STRUCTURE_ID,
        today=date(2026, 12, 2),
    )

    assert len(downloaded) == 1
    assert empty == 0
    assert rejected == ["service_error"] * 29
    assert adapter.calls[0] == date(2026, 12, 1)
    pdf_files = list(tmp_path.rglob("*.pdf"))
    assert len(pdf_files) == 1
    assert pdf_files[0].read_bytes() == b"%PDF-1.7 synthetic"
    manifest = next(tmp_path.rglob("*.manifest.json")).read_text(encoding="utf-8")
    assert '"receipt_date":"2026-12-01"' in manifest


def test_download_window_rejects_non_pdf_before_archiving(tmp_path) -> None:
    adapter = FakeAdapter({
        date(2026, 12, 1): RicevutaResult("0", b"<html>not a receipt</html>", None, None),
    })

    with pytest.raises(AssertionError):
        download_window(
            adapter=adapter,
            user="SYNTHETIC_USER",
            token="SYNTHETIC_TOKEN",
            writer=ArchiveWriter(tmp_path),
            structure=DEFAULT_STRUCTURE_ID,
            today=date(2026, 12, 2),
        )

    assert not list(tmp_path.rglob("*.*"))
