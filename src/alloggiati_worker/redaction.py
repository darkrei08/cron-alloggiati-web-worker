"""Values that never render in logs, tracebacks or reports."""

from __future__ import annotations


class Secret(str):
    """Credential, token or receipt field whose repr is redacted."""

    __slots__ = ()

    def __repr__(self) -> str:
        return "<redacted>"


class SecretBytes(bytes):
    """Session payload or PDF bytes whose repr is redacted."""

    __slots__ = ()

    def __repr__(self) -> str:
        return "<redacted>"


class RedactedFields(dict[str, str]):
    """SOAP request fields whose repr is redacted."""

    def __repr__(self) -> str:
        return "<redacted>"
