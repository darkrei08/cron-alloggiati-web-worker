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


def test_documented_responses_parse() -> None:
    result = parse_ricevuta(fixture("ricevuta-response.xml"))
    assert result.pdf == b"SAFE_SYNTHETIC_PDF"
    # The service returns the PDF beside RicevutaResult and no protocol fields.
    assert result.protocol is None
    assert result.schedine_count is None
    assert parse_token(fixture("generate-token-response.xml")) == "SYNTHETIC_TOKEN"
    assert parse_authentication_test(fixture("authentication-test-response.xml"))
    assert parse_tabella(fixture("tabella-response.xml")).items[0].code == "0"

def test_empty_receipt_has_no_pdf() -> None:
    assert parse_ricevuta(fixture("ricevuta-empty-response.xml")).pdf is None


def test_soap_fault_is_rejected_without_detail() -> None:
    payload = (
        b'<soap:Envelope xmlns:soap="http://schemas.xmlsoap.org/soap/envelope/"><soap:Body>'
        b"<soap:Fault><faultcode>soap:Server</faultcode>"
        b"<faultstring>Synthetic failure detail</faultstring></soap:Fault>"
        b"</soap:Body></soap:Envelope>"
    )
    with pytest.raises(ServiceError) as raised:
        parse_ricevuta(payload)
    assert raised.value.code == "soap_fault"
    assert "Synthetic" not in str(raised.value)


def test_error_detail_wins_over_a_zero_code() -> None:
    payload = (
        b'<RicevutaResponse xmlns="AlloggiatiService"><RicevutaResult>'
        b"<Errore>0</Errore><ErroreDettaglio>Synthetic failure detail</ErroreDettaglio>"
        b"</RicevutaResult><PDF></PDF></RicevutaResponse>"
    )
    with pytest.raises(ServiceError) as raised:
        parse_ricevuta(payload)
    assert raised.value.code == "service_error"
    assert "Synthetic" not in str(raised.value)


def test_esito_false_is_rejected() -> None:
    payload = (
        b'<Authentication_TestResponse xmlns="AlloggiatiService">'
        b"<Authentication_TestResult><esito>false</esito></Authentication_TestResult>"
        b"</Authentication_TestResponse>"
    )
    with pytest.raises(ServiceError) as raised:
        parse_authentication_test(payload)
    assert raised.value.code == "operation_failed"


@pytest.mark.parametrize(
    ("parse", "payload"),
    [
        (parse_ricevuta, b'<RicevutaResponse xmlns="AlloggiatiService"><PDF>U0FGRV9TWU5USEVUSUNfUERG</PDF></RicevutaResponse>'),
        (parse_authentication_test, b'<Authentication_TestResponse xmlns="AlloggiatiService" />'),
        (parse_tabella, b'<TabellaResponse xmlns="AlloggiatiService" />'),
        (parse_token, b'<GenerateTokenResponse xmlns="AlloggiatiService"><token>SYNTHETIC_TOKEN</token></GenerateTokenResponse>'),
    ],
)
def test_missing_result_element_is_rejected(parse, payload: bytes) -> None:
    with pytest.raises(SoapParseError):
        parse(payload)


def test_line_wrapped_base64_pdf_is_accepted() -> None:
    payload = (
        b'<RicevutaResponse xmlns="AlloggiatiService"><RicevutaResult />'
        b"<PDF> U0FGRV9T WU5USEVU\r\nSUNfUERG </PDF></RicevutaResponse>"
    )
    assert parse_ricevuta(payload).pdf == b"SAFE_SYNTHETIC_PDF"


def test_tabella_csv_rows_skip_the_documented_header() -> None:
    items = parse_tabella(fixture("tabella-response.xml")).items
    # The documented CSV starts with IDAPP;Descrizione;COMUNE;PROV;Indirizzo;Proprietario.
    assert [item.code for item in items] == ["0", "1"]
    assert items[0].description == "Apartment fixture"
    # A quoted semicolon stays inside one field.
    assert items[1].description == "Second apartment; piano 2"


def test_service_error_code_is_preserved_without_its_description() -> None:
    with pytest.raises(ServiceError) as raised:
        parse_ricevuta(fixture("service-error-response.xml"))
    assert raised.value.code == "999"
    assert "Synthetic" not in str(raised.value)


@pytest.mark.parametrize(
    ("fixture_name", "parse", "code"),
    [
        ("generate-token-error-response.xml", parse_token, "1"),
        ("authentication-error-response.xml", parse_authentication_test, "9"),
        ("tabella-error-response.xml", parse_tabella, "9"),
        ("ricevuta-error-response.xml", parse_ricevuta, "9"),
    ],
)
def test_captured_live_errors_are_rejected_without_their_details(fixture_name: str, parse, code: str) -> None:
    with pytest.raises(ServiceError) as raised:
        parse(fixture(fixture_name))
    assert raised.value.code == code
    assert "Token non valido" not in str(raised.value)
    assert "ERRORE_AUTENTICAZIONE" not in str(raised.value)


def test_documented_error_code_is_preserved_without_its_description() -> None:
    payload = (
        b'<Authentication_TestResponse xmlns="AlloggiatiService">'
        b"<Authentication_TestResult><esito>false</esito>"
        b"<ErroreCod>E42</ErroreCod><ErroreDes>Synthetic failure description</ErroreDes>"
        b"</Authentication_TestResult></Authentication_TestResponse>"
    )
    with pytest.raises(ServiceError) as raised:
        parse_authentication_test(payload)
    assert raised.value.code == "E42"
    assert "Synthetic" not in str(raised.value)


def test_numeric_error_code_is_preserved() -> None:
    payload = (
        b'<RicevutaResponse xmlns="AlloggiatiService"><RicevutaResult>'
        b"<Errore>999</Errore><Descrizione>Synthetic service failure</Descrizione>"
        b"</RicevutaResult></RicevutaResponse>"
    )
    with pytest.raises(ServiceError) as raised:
        parse_ricevuta(payload)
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
