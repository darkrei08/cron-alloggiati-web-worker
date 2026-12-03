from datetime import date

import pytest

from alloggiati_worker.adapter import OfficialServiceAdapter
from alloggiati_worker.dates import DateOutsideOfficialWindow, validate_receipt_date


class NoCallOpener:
    def open(self, *_args, **_kwargs):
        raise AssertionError("invalid date contacted the service")


class FakeResponse:
    def __init__(self, payload: bytes) -> None:
        self.payload = payload

    def read(self, amount: int = -1) -> bytes:
        return self.payload if amount < 0 else self.payload[:amount]

    def close(self) -> None:
        return None


class RecordingOpener:
    def __init__(self, payload: bytes) -> None:
        self.payload = payload
        self.requests = []

    def open(self, request, timeout=None):
        self.requests.append(request)
        return FakeResponse(self.payload)


def test_official_window_excludes_today_and_older_dates() -> None:
    today = date(2026, 12, 2)
    assert validate_receipt_date(date(2026, 11, 2), today=today) == date(2026, 11, 2)
    assert validate_receipt_date(date(2026, 12, 1), today=today) == date(2026, 12, 1)
    for value in (today, date(2026, 11, 1)):
        with pytest.raises(DateOutsideOfficialWindow):
            validate_receipt_date(value, today=today)


def test_adapter_rejects_invalid_date_before_network() -> None:
    adapter = OfficialServiceAdapter("https://synthetic.invalid/service", opener=NoCallOpener())
    with pytest.raises(DateOutsideOfficialWindow):
        adapter.ricevuta(
            user="SYNTHETIC_USER",
            token="SYNTHETIC_TOKEN",
            receipt_date=date(2026, 12, 2),
            today=date(2026, 12, 2),
        )


def test_adapter_rejects_non_tls_endpoint() -> None:
    with pytest.raises(ValueError):
        OfficialServiceAdapter("http://synthetic.invalid/service")


def test_generate_token_posts_the_documented_request() -> None:
    payload = (
        b'<GenerateTokenResponse xmlns="AlloggiatiService"><GenerateTokenResult>'
        b"<issued>2026-12-02T10:00:00</issued><expires>2026-12-02T10:30:00</expires>"
        b"<token>SYNTHETIC_TOKEN</token></GenerateTokenResult>"
        b"<result><ErroreDettaglio></ErroreDettaglio></result></GenerateTokenResponse>"
    )
    opener = RecordingOpener(payload)
    adapter = OfficialServiceAdapter("https://synthetic.invalid/service", opener=opener)

    assert adapter.generate_token(
        user="SYNTHETIC_USER",
        password="SYNTHETIC_PASSWORD",
        wskey="SYNTHETIC_WSKEY",
    ) == "SYNTHETIC_TOKEN"

    request = opener.requests[0]
    body = request.data.decode("utf-8")
    assert '<GenerateToken xmlns="AlloggiatiService">' in body
    assert "<Utente>SYNTHETIC_USER</Utente>" in body
    assert "<Password>SYNTHETIC_PASSWORD</Password>" in body
    assert "<WsKey>SYNTHETIC_WSKEY</WsKey>" in body
    assert "Posizione" not in body
    assert request.get_header("Soapaction") == '"AlloggiatiService/GenerateToken"'


def test_ricevuta_posts_user_token_and_datetime_and_reads_the_sibling_pdf() -> None:
    payload = (
        b'<RicevutaResponse xmlns="AlloggiatiService"><RicevutaResult>'
        b"<ErroreDettaglio></ErroreDettaglio></RicevutaResult>"
        b"<PDF>U0FGRV9TWU5USEVUSUNfUERG</PDF></RicevutaResponse>"
    )
    opener = RecordingOpener(payload)
    adapter = OfficialServiceAdapter("https://synthetic.invalid/service", opener=opener)

    result = adapter.ricevuta(
        user="SYNTHETIC_USER",
        token="SYNTHETIC_TOKEN",
        receipt_date=date(2026, 12, 1),
        today=date(2026, 12, 2),
    )

    assert result.pdf == b"SAFE_SYNTHETIC_PDF"
    body = opener.requests[0].data.decode("utf-8")
    assert f'<Ricevuta xmlns="AlloggiatiService">' in body
    assert "<Utente>SYNTHETIC_USER</Utente>" in body
    assert "<token>SYNTHETIC_TOKEN</token>" in body
    assert "<Data>2026-12-01T00:00:00</Data>" in body


def test_secret_values_stay_usable_and_redacted() -> None:
    from alloggiati_worker.redaction import RedactedFields, Secret, SecretBytes

    assert repr(Secret("SYNTHETIC_PASSWORD")) == "<redacted>"
    assert repr(SecretBytes(b"SAFE_SYNTHETIC_PDF")) == "<redacted>"
    assert repr(RedactedFields({"Password": "SYNTHETIC_PASSWORD"})) == "<redacted>"
    assert Secret("SYNTHETIC_PASSWORD") == "SYNTHETIC_PASSWORD"
    assert SecretBytes(b"SAFE").startswith(b"SAFE")


def test_authentication_test_posts_user_and_token() -> None:
    payload = (
        b'<Authentication_TestResponse xmlns="AlloggiatiService"><Authentication_TestResult>'
        b"<esito>true</esito><ErroreDettaglio></ErroreDettaglio>"
        b"</Authentication_TestResult></Authentication_TestResponse>"
    )
    opener = RecordingOpener(payload)
    adapter = OfficialServiceAdapter("https://synthetic.invalid/service", opener=opener)

    assert adapter.authentication_test(user="SYNTHETIC_USER", token="SYNTHETIC_TOKEN")

    body = opener.requests[0].data.decode("utf-8")
    assert f'<Authentication_Test xmlns="AlloggiatiService">' in body
    assert "<Utente>SYNTHETIC_USER</Utente>" in body
    assert "<token>SYNTHETIC_TOKEN</token>" in body


def test_tabella_posts_user_token_and_type() -> None:
    payload = (
        b'<TabellaResponse xmlns="AlloggiatiService"><TabellaResult><esito>true</esito>'
        b"</TabellaResult><CSV>IDAPP;Descrizione\n0;Apartment fixture</CSV></TabellaResponse>"
    )
    opener = RecordingOpener(payload)
    adapter = OfficialServiceAdapter("https://synthetic.invalid/service", opener=opener)

    assert adapter.tabella(user="SYNTHETIC_USER", token="SYNTHETIC_TOKEN").items[0].code == "0"

    body = opener.requests[0].data.decode("utf-8")
    assert f'<Tabella xmlns="AlloggiatiService">' in body
    assert "<Utente>SYNTHETIC_USER</Utente>" in body
    assert "<token>SYNTHETIC_TOKEN</token>" in body
    assert "<tipo>ListaAppartamenti</tipo>" in body
