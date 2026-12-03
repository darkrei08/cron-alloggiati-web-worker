import hashlib
import json
from datetime import date
from pathlib import Path

import pytest

from alloggiati_worker.vector_index import (
    DIMENSIONS,
    VectorIndexError,
    build_index,
    chunk_text,
    cosine,
    embed,
    index_path,
    pdf_text,
    search,
)

STRUCTURE_ID = "11111111-1111-4111-8111-111111111111"


def make_pdf(text: str) -> bytes:
    body = f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET".encode("latin-1")
    return b"%PDF-1.4\n1 0 obj\n<< /Length " + str(len(body)).encode() + b" >>\nstream\n" + body + b"\nendstream\nendobj\n%%EOF\n"


def write_receipt(archive: Path, receipt_date: str, text: str) -> None:
    directory = archive / STRUCTURE_ID / receipt_date[:4] / receipt_date[5:7]
    directory.mkdir(parents=True, exist_ok=True)
    pdf = make_pdf(text)
    digest = hashlib.sha256(pdf).hexdigest()
    base = directory / f"receipt-{digest}"
    base.with_suffix(".pdf").write_bytes(pdf)
    base.with_suffix(".manifest.json").write_text(
        json.dumps(
            {
                "structure_id": STRUCTURE_ID,
                "receipt_date": receipt_date,
                "sha256": digest,
                "verification_status": "verified",
            }
        ),
        encoding="utf-8",
    )


def test_pdf_text_reads_literal_strings_and_rejects_non_pdf() -> None:
    assert "Tizio Caio" in pdf_text(make_pdf("Tizio Caio camera 3"))
    with pytest.raises(VectorIndexError, match="not a pdf"):
        pdf_text(b"not a pdf at all")


def test_chunk_and_embed_are_stable_and_normalised(tmp_path: Path) -> None:
    text = " ".join(["ospite"] * 400)
    chunks = chunk_text(text, size=100)
    assert len(chunks) > 1
    first = embed("ospite camera")
    assert len(first) == DIMENSIONS
    assert first == embed("ospite camera")
    assert abs(cosine(first, first) - 1.0) < 1e-9
    assert cosine(embed("ospite camera"), embed("totalmente diverso")) < 0.5


def test_build_index_skips_unverified_and_answers_queries(tmp_path: Path) -> None:
    archive = tmp_path / "archive"
    vectors = tmp_path / "vectors"
    write_receipt(archive, "2026-11-23", "ospite Mario Rossi camera 3 documento AX123")
    write_receipt(archive, "2026-11-28", "ospite Luca Bianchi camera 7 documento BY999")

    built = build_index(archive_root=archive, vector_root=vectors, structure_id=STRUCTURE_ID)
    assert built["records"] >= 2
    assert built["skipped"] == 0
    assert Path(str(built["index"])).is_file()

    hits = search(vector_root=vectors, structure_id=STRUCTURE_ID, query="Mario Rossi", limit=5)
    assert hits and hits[0]["receipt_date"] == "2026-11-23"
    assert hits[0]["score"] > 0

    assert index_path(vectors, STRUCTURE_ID).is_file()


def test_search_rejects_bad_input_and_an_unavailable_index(tmp_path: Path) -> None:
    with pytest.raises(VectorIndexError, match="query"):
        search(vector_root=tmp_path, structure_id=STRUCTURE_ID, query="   ")
    with pytest.raises(VectorIndexError, match="too long"):
        search(vector_root=tmp_path, structure_id=STRUCTURE_ID, query="x" * 400)
    with pytest.raises(VectorIndexError, match="limit"):
        search(vector_root=tmp_path, structure_id=STRUCTURE_ID, query="ok", limit=0)
    with pytest.raises(VectorIndexError, match="index_unavailable"):
        search(vector_root=tmp_path, structure_id=STRUCTURE_ID, query="ok")


def test_index_stays_outside_the_canonical_archive(tmp_path: Path) -> None:
    archive = tmp_path / "archive"
    vectors = tmp_path / "vectors"
    write_receipt(archive, "2026-11-23", "ospite Mario Rossi")
    build_index(archive_root=archive, vector_root=vectors, structure_id=STRUCTURE_ID)
    assert index_path(vectors, STRUCTURE_ID).is_file()
    assert not list(archive.rglob("index-v*.json"))
