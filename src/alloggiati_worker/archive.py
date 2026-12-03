"""Canonical, deterministic and idempotent filesystem archive writes."""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
from dataclasses import dataclass
from datetime import date, datetime, timezone
from pathlib import Path
from uuid import UUID


@dataclass(frozen=True)
class Receipt:
    receipt_date: date
    pdf: bytes
    protocol: str | None = None
    schedine_count: int | None = None


@dataclass(frozen=True)
class ArchiveResult:
    pdf_path: Path
    manifest_path: Path
    sha256_path: Path
    sha256: str
    created: bool


class ArchiveConflictError(RuntimeError):
    """An existing canonical artifact does not match the requested receipt."""


class ArchiveWriter:
    def __init__(
        self,
        root: str | os.PathLike[str],
        *,
        application_version: str = "0.1.0",
        contract_version: str = "0.1.0",
    ) -> None:
        if not application_version or not contract_version:
            raise ValueError("archive versions must be non-empty")
        self.root = Path(root)
        self.application_version = application_version
        self.contract_version = contract_version

    def write(
        self,
        *,
        structure_id: str | UUID,
        receipt: Receipt,
        downloaded_at: datetime,
        verification_status: str = "verified",
    ) -> ArchiveResult:
        structure = _structure_id(structure_id)
        if type(receipt.receipt_date) is not date:
            raise TypeError("receipt_date must be a date")
        if not isinstance(receipt.pdf, bytes) or not receipt.pdf:
            raise ValueError("receipt PDF must contain bytes")
        if receipt.protocol is not None and (
            not isinstance(receipt.protocol, str) or len(receipt.protocol) > 64
        ):
            raise ValueError("protocol must be a string of at most 64 characters")
        if receipt.schedine_count is not None and (
            type(receipt.schedine_count) is not int or receipt.schedine_count < 0
        ):
            raise ValueError("schedine_count must be a non-negative integer")
        if verification_status not in {"verified", "corrupt", "unverified"}:
            raise ValueError("invalid verification status")
        digest = hashlib.sha256(receipt.pdf).hexdigest()
        receipt_key = _receipt_key(receipt.protocol, digest)
        directory = self.root / structure / f"{receipt.receipt_date.year:04d}" / f"{receipt.receipt_date.month:02d}"
        pdf_path = directory / f"{receipt_key}.pdf"
        manifest_path = directory / f"{receipt_key}.manifest.json"
        sha_path = directory / f"{receipt_key}.sha256"
        manifest = {
            "structure_id": structure,
            "receipt_date": receipt.receipt_date.isoformat(),
            "protocol": receipt.protocol,
            "schedine_count": receipt.schedine_count,
            "source_operation": "Ricevuta",
            "downloaded_at": _timestamp(downloaded_at),
            "byte_length": len(receipt.pdf),
            "sha256": digest,
            "verification_status": verification_status,
            "application_version": self.application_version,
            "contract_version": self.contract_version,
        }
        manifest_bytes = _canonical_json(manifest)
        sha_bytes = f"{digest}  {pdf_path.name}\n".encode("ascii")
        directory.mkdir(parents=True, exist_ok=True)

        existing = [path.exists() for path in (pdf_path, manifest_path, sha_path)]
        if any(existing):
            _check_existing(
                pdf_path,
                manifest_path,
                sha_path,
                receipt.pdf,
                digest,
                structure,
                receipt,
            )
            if not pdf_path.exists():
                _atomic_write(pdf_path, receipt.pdf)
            if not manifest_path.exists():
                _atomic_write(manifest_path, manifest_bytes)
            if not sha_path.exists():
                _atomic_write(sha_path, sha_bytes)
            return ArchiveResult(pdf_path, manifest_path, sha_path, digest, created=False)

        _atomic_write(pdf_path, receipt.pdf)
        _atomic_write(manifest_path, manifest_bytes)
        _atomic_write(sha_path, sha_bytes)
        return ArchiveResult(pdf_path, manifest_path, sha_path, digest, created=True)


def archived_receipt_exists(root: str | os.PathLike[str], structure_id: str | UUID, receipt_date: date) -> bool:
    """A verified manifest for the date means a re-run must not fetch it again.

    The portal renders a fresh PDF per call, so the digest changes on every
    download and the sha256 receipt key cannot deduplicate on its own.
    """
    structure = _structure_id(structure_id)
    directory = Path(root) / structure / f"{receipt_date.year:04d}" / f"{receipt_date.month:02d}"
    if not directory.is_dir():
        return False
    for manifest_path in directory.glob("*.manifest.json"):
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, ValueError):
            continue
        if manifest.get("receipt_date") == receipt_date.isoformat() and manifest.get("verification_status") == "verified":
            return True
    return False


def _structure_id(value: str | UUID) -> str:
    try:
        return str(UUID(str(value)))
    except (ValueError, AttributeError, TypeError) as exc:
        raise ValueError("structure_id must be a UUID") from exc


def _receipt_key(protocol: str | None, digest: str) -> str:
    if protocol and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", protocol):
        return protocol
    return f"receipt-{digest}"


def _timestamp(value: datetime) -> str:
    if not isinstance(value, datetime) or value.tzinfo is None:
        raise ValueError("downloaded_at must be timezone-aware")
    utc = value.astimezone(timezone.utc)
    return utc.isoformat(timespec="seconds").replace("+00:00", "Z")


def _canonical_json(value: dict[str, object]) -> bytes:
    return (json.dumps(value, sort_keys=True, separators=(",", ":")) + "\n").encode("utf-8")


def _atomic_write(path: Path, payload: bytes) -> None:
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=f".{path.name}.", delete=False) as handle:
        temporary = Path(handle.name)
        handle.write(payload)
        handle.flush()
        os.fsync(handle.fileno())
    try:
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def _check_existing(
    pdf_path: Path,
    manifest_path: Path,
    sha_path: Path,
    pdf: bytes,
    digest: str,
    structure: str,
    receipt: Receipt,
) -> None:
    if pdf_path.exists() and pdf_path.read_bytes() != pdf:
        raise ArchiveConflictError("existing PDF does not match receipt")
    if sha_path.exists():
        try:
            sidecar = sha_path.read_text(encoding="ascii")
        except (OSError, UnicodeError) as exc:
            raise ArchiveConflictError("existing SHA-256 sidecar is invalid") from exc
        if sidecar != f"{digest}  {pdf_path.name}\n":
            raise ArchiveConflictError("existing SHA-256 sidecar does not match receipt")
    if manifest_path.exists():
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, ValueError) as exc:
            raise ArchiveConflictError("existing manifest is invalid") from exc
        if (
            manifest.get("structure_id") != structure
            or manifest.get("receipt_date") != receipt.receipt_date.isoformat()
            or manifest.get("protocol") != receipt.protocol
            or manifest.get("schedine_count") != receipt.schedine_count
            or manifest.get("sha256") != digest
            or manifest.get("byte_length") != len(pdf)
            or manifest.get("source_operation") != "Ricevuta"
        ):
            raise ArchiveConflictError("existing manifest does not match receipt")
