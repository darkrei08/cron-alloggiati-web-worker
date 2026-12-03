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
from .redaction import RedactedFields, Secret, SecretBytes
from .soap import (
    DEFAULT_MAX_XML_BYTES,
    RicevutaResult,
    TabellaResult,
    parse_authentication_test,
    parse_ricevuta,
    parse_tabella,
    parse_token,
)


SERVICE_NAMESPACE = "AlloggiatiService"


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
        fields = RedactedFields(fields)
        request = Request(
            self.endpoint,
            data=_soap_envelope(operation, fields),
            headers={
                "Content-Type": "text/xml; charset=utf-8",
                "SOAPAction": f'"{SERVICE_NAMESPACE}/{operation}"',
            },
            method="POST",
        )
        # urllib applies one socket timeout to connect and reads. Using the
        # tighter bound ensures neither phase exceeds its configured limit.
        timeout = min(self.limits.connect_timeout, self.limits.read_timeout)
        try:
            response = self._opener.open(request, timeout=timeout)
            try:
                payload = SecretBytes(response.read(self.limits.max_response_bytes + 1))
            finally:
                close = getattr(response, "close", None)
                if close is not None:
                    close()
        except (HTTPError, URLError, TimeoutError, OSError) as exc:
            raise PortalTransportError("official service request failed") from exc
        if len(payload) > self.limits.max_response_bytes:
            raise PortalTransportError("official service response exceeds the configured limit")
        return payload

    def generate_token(self, *, user: str, password: str, wskey: str) -> str:
        user, password, wskey = Secret(user), Secret(password), Secret(wskey)
        _require_values(user, password, wskey)
        return parse_token(
            self._post(
                "GenerateToken",
                {"Utente": user, "Password": password, "WsKey": wskey},
            ),
            max_bytes=self.limits.max_response_bytes,
        )

    def authentication_test(self, *, user: str, token: str) -> bool:
        user, token = Secret(user), Secret(token)
        _require_values(user, token)
        return parse_authentication_test(
            self._post("Authentication_Test", {"Utente": user, "token": token}),
            max_bytes=self.limits.max_response_bytes,
        )

    def tabella(self, *, user: str, token: str, tipo: str = "ListaAppartamenti") -> TabellaResult:
        user, token = Secret(user), Secret(token)
        _require_values(user, token, tipo)
        return parse_tabella(
            self._post("Tabella", {"Utente": user, "token": token, "tipo": tipo}),
            max_bytes=self.limits.max_response_bytes,
        )

    def ricevuta(
        self,
        *,
        user: str,
        token: str,
        receipt_date: date,
        today: date | None = None,
    ) -> RicevutaResult:
        user, token = Secret(user), Secret(token)
        _require_values(user, token)
        # This check intentionally precedes _post: invalid dates never contact the portal.
        validate_receipt_date(receipt_date, today=today)
        return parse_ricevuta(
            self._post(
                "Ricevuta",
                {"Utente": user, "token": token, "Data": f"{receipt_date.isoformat()}T00:00:00"},
            ),
            max_bytes=self.limits.max_response_bytes,
        )


def _require_values(*values: str) -> None:
    if any(not isinstance(value, str) or not value for value in values):
        raise ValueError("service parameters must be non-empty strings")


def _soap_envelope(operation: str, fields: dict[str, str]) -> bytes:
    values = Secret("".join(
        f"<{name}>{escape(value)}</{name}>" for name, value in fields.items()
    ))
    return SecretBytes(
        (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<soap:Envelope xmlns:soap="http://schemas.xmlsoap.org/soap/envelope/">'
            f'<soap:Body><{operation} xmlns="{SERVICE_NAMESPACE}">{values}</{operation}></soap:Body>'
            "</soap:Envelope>"
        ).encode("utf-8")
    )
