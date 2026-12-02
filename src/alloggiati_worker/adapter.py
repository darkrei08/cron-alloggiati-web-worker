"""TLS-verified, bounded transport boundary for the official SOAP service."""

from __future__ import annotations

import ssl
from dataclasses import dataclass
from datetime import date
from typing import Callable
from urllib.error import HTTPError, URLError
from urllib.request import HTTPSHandler, Request, build_opener
from xml.sax.saxutils import escape

from .dates import validate_receipt_date
from .soap import (
    DEFAULT_MAX_XML_BYTES,
    RicevutaResult,
    TabellaResult,
    parse_authentication_test,
    parse_ricevuta,
    parse_tabella,
    parse_token,
)


class PortalTransportError(RuntimeError):
    """A safe transport error that contains no response body or credentials."""


@dataclass(frozen=True)
class RequestLimits:
    connect_timeout: float = 10.0
    read_timeout: float = 30.0
    max_response_bytes: int = DEFAULT_MAX_XML_BYTES

    def __post_init__(self) -> None:
        if not 0 < self.connect_timeout <= 120 or not 0 < self.read_timeout <= 120:
            raise ValueError("timeouts must be between 0 and 120 seconds")
        if not 0 < self.max_response_bytes <= 16 * 1024 * 1024:
            raise ValueError("max_response_bytes must be between 1 byte and 16 MiB")


TransportOpener = Callable[..., object]


class OfficialServiceAdapter:
    """Minimal official-service boundary; it never stores credentials or raw SOAP."""

    def __init__(
        self,
        endpoint: str,
        *,
        limits: RequestLimits | None = None,
        opener: TransportOpener | None = None,
    ) -> None:
        if not endpoint.startswith("https://"):
            raise ValueError("official service endpoint must use HTTPS")
        self.endpoint = endpoint
        self.limits = limits or RequestLimits()
        if opener is None:
            context = ssl.create_default_context()
            self._opener = build_opener(HTTPSHandler(context=context))
        else:
            self._opener = opener

    def _post(self, operation: str, fields: dict[str, str]) -> bytes:
        body = _soap_envelope(operation, fields)
        request = Request(
            self.endpoint,
            data=body,
            headers={
                "Content-Type": "text/xml; charset=utf-8",
                "SOAPAction": operation,
            },
            method="POST",
        )
        # urllib applies one socket timeout to connect and reads. Using the
        # tighter bound ensures neither phase exceeds its configured limit.
        timeout = min(self.limits.connect_timeout, self.limits.read_timeout)
        try:
            response = self._opener.open(request, timeout=timeout)
            try:
                payload = response.read(self.limits.max_response_bytes + 1)
            finally:
                close = getattr(response, "close", None)
                if close is not None:
                    close()
        except (HTTPError, URLError, TimeoutError, OSError) as exc:
            raise PortalTransportError("official service request failed") from exc
        if len(payload) > self.limits.max_response_bytes:
            raise PortalTransportError("official service response exceeds the configured limit")
        return payload

    def generate_token(self, *, username: str, password: str, matrix_position: str) -> str:
        _require_values(username, password, matrix_position)
        return parse_token(
            self._post(
                "GenerateToken",
                {"Username": username, "Password": password, "Posizione": matrix_position},
            ),
            max_bytes=self.limits.max_response_bytes,
        )

    def authentication_test(self, *, token: str) -> bool:
        _require_values(token)
        return parse_authentication_test(
            self._post("Authentication_Test", {"Token": token}),
            max_bytes=self.limits.max_response_bytes,
        )

    def tabella(self, *, token: str) -> TabellaResult:
        _require_values(token)
        return parse_tabella(
            self._post("Tabella", {"Token": token}),
            max_bytes=self.limits.max_response_bytes,
        )

    def ricevuta(
        self,
        *,
        token: str,
        receipt_date: date,
        today: date | None = None,
    ) -> RicevutaResult:
        _require_values(token)
        # This check intentionally precedes _post: invalid dates never contact the portal.
        validate_receipt_date(receipt_date, today=today)
        return parse_ricevuta(
            self._post(
                "Ricevuta",
                {"Token": token, "Data": receipt_date.isoformat()},
            ),
            max_bytes=self.limits.max_response_bytes,
        )


def _require_values(*values: str) -> None:
    if any(not isinstance(value, str) or not value for value in values):
        raise ValueError("service parameters must be non-empty strings")


def _soap_envelope(operation: str, fields: dict[str, str]) -> bytes:
    values = "".join(
        f"<{name}>{escape(value)}</{name}>" for name, value in fields.items()
    )
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<soap:Envelope xmlns:soap="http://schemas.xmlsoap.org/soap/envelope/">'
        f"<soap:Body><{operation}>{values}</{operation}></soap:Body>"
        "</soap:Envelope>"
    ).encode("utf-8")
