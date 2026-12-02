from pathlib import Path

import pytest

from alloggiati_worker.soap import (
    ServiceError,
    SoapParseError,
    parse_authentication_test,
    parse_ricevuta,
    parse_tabella,
    parse_token,
)


FIXTURES = Path(__file__).parents[1] / "contracts" / "fixtures" / "soap"


def fixture(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


def test_synthetic_responses_parse() -> None:
    result = parse_ricevuta(fixture("ricevuta-response.xml"))
    assert result.pdf == b"SAFE_SYNTHETIC_PDF"
    assert result.protocol == "SYNTHETIC-0001"
    assert result.schedine_count == 0
    assert parse_token(fixture("generate-token-response.xml")) == "SYNTHETIC_TOKEN"
    assert parse_authentication_test(fixture("authentication-test-response.xml"))
    assert parse_tabella(fixture("tabella-response.xml")).items[0].code == "SYNTHETIC-APT-01"


def test_empty_and_service_error_are_safe() -> None:
    assert parse_ricevuta(fixture("ricevuta-empty-response.xml")).pdf is None
    with pytest.raises(ServiceError) as raised:
        parse_ricevuta(fixture("service-error-response.xml"))
    assert raised.value.code == "999"
    assert "Synthetic" not in str(raised.value)


@pytest.mark.parametrize(
    "payload",
    [
        b'<!DOCTYPE foo [<!ENTITY x SYSTEM "file:///secret">]><foo>&x;</foo>',
        b'<foo xmlns:x="http://www.w3.org/2001/XInclude"><x:include href="file:///secret" /></foo>',
        b'<foo href="https://example.test/secret" />',
    ],
)
def test_forbidden_xml_is_rejected(payload: bytes) -> None:
    with pytest.raises(SoapParseError):
        parse_ricevuta(payload)


def test_xml_size_limit_is_rejected() -> None:
    with pytest.raises(SoapParseError):
        parse_ricevuta(b"<foo />", max_bytes=3)
