"""Local, opt-in receipt index used by the optional vector search.

The engine is deliberately small and dependency free: it reads the text operators of the
archived PDFs, maps them to a hashed bag-of-words vector and answers cosine queries from a
JSON index kept outside the canonical archive. It is lexical, not semantic, and it is off
until a caller enables it for a structure.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import zlib
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Iterable
from uuid import UUID

DIMENSIONS = 512
CHUNK_CHARS = 700
INDEX_VERSION = 1
MAX_QUERY_CHARS = 300
_TOKEN = re.compile(r"[a-z0-9]{2,24}")
_TEXT_OPERATOR = re.compile(rb"\((?:\\.|[^\\)])*\)\s*Tj|\[(?:[^\]])*\]\s*TJ|BT|ET")


class VectorIndexError(ValueError):
    """The vector index request or its stored data is invalid."""


@dataclass(frozen=True)
class Chunk:
    structure_id: str
    receipt_date: str
    sha256: str
    index: int
    text: str


def pdf_text(payload: bytes) -> str:
    """Return the visible text of a simple PDF, or an empty string.

    Only uncompressed strings and zlib streams are read; anything else is skipped instead of
    guessed, because a wrong extraction is worse than a missing chunk.
    """
    if not payload.startswith(b"%PDF-"):
        raise VectorIndexError("not a pdf")
    pieces: list[bytes] = [payload]
    for match in re.finditer(rb"stream\r?\n(.*?)endstream", payload, re.S):
        block = match.group(1)
        try:
            pieces.append(zlib.decompress(block))
        except zlib.error:
            continue
    text: list[str] = []
    for piece in pieces:
        for literal in re.finditer(rb"\((?:\\.|[^\\)])*\)", piece):
            raw = literal.group(0)[1:-1]
            raw = raw.replace(b"\\(", b"(").replace(b"\\)", b")").replace(b"\\\\", b"\\")
            try:
                decoded = raw.decode("latin-1")
            except UnicodeDecodeError:
                continue
            if sum(ch.isalpha() for ch in decoded) >= 2:
                text.append(decoded)
    return " ".join(text)


def chunk_text(text: str, *, size: int = CHUNK_CHARS) -> list[str]:
    words = text.split()
    chunks: list[str] = []
    current: list[str] = []
    length = 0
    for word in words:
        if length + len(word) + 1 > size and current:
            chunks.append(" ".join(current))
            current, length = [], 0
        current.append(word)
        length += len(word) + 1
    if current:
        chunks.append(" ".join(current))
    return chunks


def embed(text: str) -> list[float]:
    """Hashed bag of words with signed buckets, normalised to unit length."""
    vector = [0.0] * DIMENSIONS
    for token in _TOKEN.findall(text.lower()):
        digest = hashlib.sha256(token.encode("utf-8")).digest()
        bucket = int.from_bytes(digest[:4], "big") % DIMENSIONS
        vector[bucket] += 1.0 if digest[4] % 2 else -1.0
    norm = math.sqrt(sum(value * value for value in vector))
    if norm == 0:
        return vector
    return [value / norm for value in vector]


def cosine(left: Iterable[float], right: Iterable[float]) -> float:
    return sum(a * b for a, b in zip(left, right))


def index_path(root: str | Path, structure_id: str | UUID) -> Path:
    try:
        structure = str(UUID(str(structure_id)))
    except (ValueError, AttributeError, TypeError) as exc:
        raise VectorIndexError("structure_id must be a UUID") from exc
    return Path(root) / structure / f"index-v{INDEX_VERSION}.json"


def build_index(
    *,
    archive_root: str | Path,
    vector_root: str | Path,
    structure_id: str | UUID,
) -> dict[str, object]:
    """Rebuild the structure index from the archived PDFs and their manifests."""
    structure = str(UUID(str(structure_id)))
    archive = Path(archive_root) / structure
    records: list[dict[str, object]] = []
    skipped: list[str] = []
    for manifest_path in sorted(archive.rglob("*.manifest.json")):
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            skipped.append(manifest_path.name)
            continue
        if manifest.get("verification_status") != "verified":
            skipped.append(manifest_path.name)
            continue
        pdf_path = manifest_path.with_suffix("").with_suffix(".pdf")
        if not pdf_path.is_file():
            skipped.append(manifest_path.name)
            continue
        text = pdf_text(pdf_path.read_bytes())
        if not text:
            skipped.append(pdf_path.name)
            continue
        sha = str(manifest.get("sha256", ""))[:64]
        for position, chunk in enumerate(chunk_text(text)):
            records.append(
                {
                    "receipt_date": str(manifest.get("receipt_date", "")),
                    "sha256": sha,
                    "chunk": position,
                    "text": chunk,
                    "vector": embed(chunk),
                }
            )
    payload = {"version": INDEX_VERSION, "structure_id": structure, "records": records}
    target = index_path(vector_root, structure)
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(payload, sort_keys=True), encoding="utf-8")
    temporary.replace(target)
    return {
        "structure_id": structure,
        "records": len(records),
        "skipped": len(skipped),
        "index": str(target),
    }


def search(*, vector_root: str | Path, structure_id: str | UUID, query: str, limit: int = 10) -> list[dict[str, object]]:
    if not isinstance(query, str) or not query.strip():
        raise VectorIndexError("query must be a non-empty string")
    if len(query) > MAX_QUERY_CHARS:
        raise VectorIndexError("query is too long")
    if not isinstance(limit, int) or not 1 <= limit <= 50:
        raise VectorIndexError("limit is out of range")
    path = index_path(vector_root, structure_id)
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise VectorIndexError("index_unavailable") from exc
    except ValueError as exc:
        raise VectorIndexError("index_invalid") from exc
    if not isinstance(payload, dict) or payload.get("version") != INDEX_VERSION:
        raise VectorIndexError("index_invalid")
    vector = embed(query)
    scored: list[tuple[float, dict[str, object]]] = []
    for record in payload.get("records", []):
        if not isinstance(record, dict) or not isinstance(record.get("vector"), list):
            continue
        score = cosine(vector, record["vector"])
        if score > 0:
            scored.append((score, record))
    scored.sort(key=lambda item: (-item[0], str(item[1].get("receipt_date"))))
    result: list[dict[str, object]] = []
    for score, record in scored[:limit]:
        result.append(
            {
                "receipt_date": record.get("receipt_date"),
                "sha256": record.get("sha256"),
                "chunk": record.get("chunk"),
                "score": round(score, 6),
                "text": record.get("text"),
            }
        )
    return result
