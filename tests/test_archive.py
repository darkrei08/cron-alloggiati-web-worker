from datetime import date, datetime, timezone

from alloggiati_worker.archive import ArchiveWriter, Receipt


STRUCTURE = "00000000-0000-4000-8000-000000000001"


def test_archive_is_canonical_and_idempotent(tmp_path) -> None:
    receipt = Receipt(
        receipt_date=date(2026, 12, 1),
        pdf=b"SAFE_SYNTHETIC_PDF",
        protocol="SYNTHETIC-0001",
        schedine_count=0,
    )
    writer = ArchiveWriter(tmp_path)
    downloaded_at = datetime(2026, 12, 2, 10, tzinfo=timezone.utc)
    first = writer.write(structure_id=STRUCTURE, receipt=receipt, downloaded_at=downloaded_at)
    second = writer.write(structure_id=STRUCTURE, receipt=receipt, downloaded_at=downloaded_at)

    assert first.created
    assert not second.created
    assert first.pdf_path.relative_to(tmp_path).as_posix() == (
        f"{STRUCTURE}/2026/12/SYNTHETIC-0001.pdf"
    )
    assert first.pdf_path.read_bytes() == b"SAFE_SYNTHETIC_PDF"
    assert first.manifest_path.read_text() == (
        '{"application_version":"0.1.0","byte_length":18,'
        '"contract_version":"0.1.0","downloaded_at":"2026-12-02T10:00:00Z",'
        '"protocol":"SYNTHETIC-0001","receipt_date":"2026-12-01",'
        '"schedine_count":0,"sha256":"'
        + first.sha256
        + '","source_operation":"Ricevuta","structure_id":"'
        + STRUCTURE
        + '","verification_status":"verified"}\n'
    )
    assert first.sha256_path.read_text() == f"{first.sha256}  SYNTHETIC-0001.pdf\n"
