"""Alloggiati worker public boundary."""

from .adapter import OfficialServiceAdapter, PortalTransportError, RequestLimits
from .archive import ArchiveConflictError, ArchiveResult, ArchiveWriter, Receipt
from .dates import DateOutsideOfficialWindow, validate_receipt_date
from .soap import (
    RicevutaResult,
    ServiceError,
    SoapParseError,
    TabellaItem,
    TabellaResult,
    forbid_dtd,
    forbid_entities,
    forbid_external,
    parse_authentication_test,
    parse_ricevuta,
    parse_tabella,
    parse_token,
)

__all__ = [
    "ArchiveConflictError",
    "ArchiveResult",
    "ArchiveWriter",
    "DateOutsideOfficialWindow",
    "OfficialServiceAdapter",
    "PortalTransportError",
    "Receipt",
    "RequestLimits",
    "RicevutaResult",
    "ServiceError",
    "SoapParseError",
    "TabellaItem",
    "TabellaResult",
    "forbid_dtd",
    "forbid_entities",
    "forbid_external",
    "parse_authentication_test",
    "parse_ricevuta",
    "parse_tabella",
    "parse_token",
    "validate_receipt_date",
]
