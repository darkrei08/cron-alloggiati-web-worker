"""Small, hardened parsers for the synthetic and official SOAP responses."""

from __future__ import annotations

import base64
import csv
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from io import StringIO

from .redaction import Secret, SecretBytes


DEFAULT_MAX_XML_BYTES = 4 * 1024 * 1024
_DTD = re.compile(rb"<!\s*doctype\b", re.IGNORECASE)
_ENTITY = re.compile(
    rb"<!\s*entity\b|&(?!(?:amp|lt|gt|apos|quot);)[A-Za-z_][\w.-]*;",
    re.IGNORECASE,
)
_EXTERNAL = re.compile(
    rb"(?:xinclude|schemaLocation|noNamespaceSchemaLocation)\b|"
    rb"<\s*[A-Za-z_][\w.-]*:?(?:include|import)\b|"
    rb"\b(?:href|src)\s*=\s*[\"'](?:file:|https?:|ftp:)",
    re.IGNORECASE,
)


class SoapParseError(ValueError):
    """The service response is malformed or contains forbidden XML features."""


class ServiceError(RuntimeError):
    """The official service returned an operation error without exposing its body."""

    def __init__(self, message: str = "official service rejected operation", *, code: str):
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class RicevutaResult:
    error_code: str
    pdf: bytes | None
    protocol: str | None
    schedine_count: int | None


@dataclass(frozen=True)
class TabellaItem:
    code: str
    description: str


@dataclass(frozen=True)
class TabellaResult:
    error_code: str
    items: tuple[TabellaItem, ...]


def forbid_dtd(payload: bytes) -> None:
    if _DTD.search(payload):
        raise SoapParseError("XML contains a forbidden DTD")


def forbid_entities(payload: bytes) -> None:
    if _ENTITY.search(payload):
        raise SoapParseError("XML contains a forbidden entity")


def forbid_external(payload: bytes) -> None:
    if _EXTERNAL.search(payload):
        raise SoapParseError("XML contains a forbidden external reference")


def parse_xml(payload: bytes, *, max_bytes: int = DEFAULT_MAX_XML_BYTES) -> ET.Element:
    """Parse XML without DTD/entity/external-reference or huge-tree support."""
    if not isinstance(payload, bytes):
        raise TypeError("XML payload must be bytes")
    if len(payload) > max_bytes:
        raise SoapParseError("XML response exceeds the configured limit")
    forbid_dtd(payload)
    forbid_entities(payload)
    forbid_external(payload)
    try:
        # ElementTree does not expose a huge-tree option; intentionally do not add one.
        return ET.fromstring(payload)
    except ET.ParseError as exc:
        raise SoapParseError("XML response is malformed") from exc


def _local_name(tag: str) -> str:
    # The service mixes cases (`token` on the wire, `Token` in older fixtures).
    return tag.rsplit("}", 1)[-1].lower()


def _descendant(root: ET.Element, name: str) -> ET.Element | None:
    wanted = name.lower()
    for element in root.iter():
        if _local_name(element.tag) == wanted:
            return element
    return None


def _text(root: ET.Element, name: str) -> str | None:
    element = _descendant(root, name)
    if element is None or element.text is None:
        return None
    value = element.text.strip()
    return value or None


def _error(root: ET.Element) -> str:
    """Map the documented EsitoOperazioneServizio to a safe code."""
    if _descendant(root, "Fault") is not None:
        return "soap_fault"
    # The manual documents ErroreCod/ErroreDes; older responses used Errore.
    for name in ("ErroreCod", "Errore"):
        code = _text(root, name)
        if code is not None and code != "0":
            return code
    if _text(root, "ErroreDettaglio"):
        return "service_error"
    if (_text(root, "esito") or "").lower() in {"false", "0", "no"}:
        return "operation_failed"
    return "0"


def _require_result(root: ET.Element, name: str) -> None:
    if _descendant(root, name) is None:
        raise SoapParseError(f"response has no {name}")


def _raise_service_error(root: ET.Element, code: str) -> None:
    if code != "0":
        # Do not include service descriptions: they are untrusted and may contain secrets.
        raise ServiceError(code=code)


def parse_ricevuta(payload: bytes, *, max_bytes: int = DEFAULT_MAX_XML_BYTES) -> RicevutaResult:
    root = parse_xml(payload, max_bytes=max_bytes)
    code = _error(root)
    _raise_service_error(root, code)
    _require_result(root, "RicevutaResult")
    encoded = _text(root, "PDF")
    pdf = None
    if encoded is not None:
        try:
            # XML line wrapping may split the base64 payload across lines.
            pdf = SecretBytes(base64.b64decode("".join(encoded.split()), validate=True))
        except (ValueError, base64.binascii.Error) as exc:
            raise SoapParseError("Ricevuta PDF is not valid base64") from exc
    count_text = _text(root, "Schedine")
    try:
        schedine_count = int(count_text) if count_text is not None else None
    except ValueError as exc:
        raise SoapParseError("Ricevuta schedine count is invalid") from exc
    return RicevutaResult(
        error_code=code,
        pdf=pdf,
        protocol=_text(root, "Protocollo"),
        schedine_count=schedine_count,
    )


def parse_tabella(payload: bytes, *, max_bytes: int = DEFAULT_MAX_XML_BYTES) -> TabellaResult:
    root = parse_xml(payload, max_bytes=max_bytes)
    code = _error(root)
    _raise_service_error(root, code)
    _require_result(root, "TabellaResult")
    items: list[TabellaItem] = []
    for element in root.iter():
        if _local_name(element.tag) != "elemento":
            continue
        code_value = _text(element, "Codice")
        description = _text(element, "Descrizione")
        if code_value is not None:
            items.append(TabellaItem(code_value, description or ""))
    if not items:
        items = _csv_items(_text(root, "CSV"))
    return TabellaResult(error_code=code, items=tuple(items))


def _csv_items(csv_text: str | None) -> list[TabellaItem]:
    """Read the documented `;`-separated Tabella CSV, which starts with a header."""
    if csv_text is None:
        return []
    items: list[TabellaItem] = []
    for row in csv.reader(StringIO(csv_text), delimiter=";"):
        if not row or not row[0].strip().isdigit():
            # shortcut: only ListaAppartamenti is used, where column 1 is numeric IDAPP.
            continue
        items.append(TabellaItem(row[0].strip(), row[1].strip() if len(row) > 1 else ""))
    return items


def parse_token(payload: bytes, *, max_bytes: int = DEFAULT_MAX_XML_BYTES) -> str:
    root = parse_xml(payload, max_bytes=max_bytes)
    code = _error(root)
    _raise_service_error(root, code)
    _require_result(root, "GenerateTokenResult")
    token = _text(root, "Token")
    if token is None:
        raise SoapParseError("GenerateToken response has no token")
    return Secret(token)


def parse_authentication_test(payload: bytes, *, max_bytes: int = DEFAULT_MAX_XML_BYTES) -> bool:
    root = parse_xml(payload, max_bytes=max_bytes)
    code = _error(root)
    _raise_service_error(root, code)
    _require_result(root, "Authentication_TestResult")
    return True
