from datetime import date

import pytest

from alloggiati_worker.adapter import OfficialServiceAdapter
from alloggiati_worker.dates import DateOutsideOfficialWindow, validate_receipt_date


class NoCallOpener:
    def open(self, *_args, **_kwargs):
        raise AssertionError("invalid date contacted the service")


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
        adapter.ricevuta(token="SYNTHETIC_TOKEN", receipt_date=date(2026, 12, 2), today=date(2026, 12, 2))


def test_adapter_rejects_non_tls_endpoint() -> None:
    with pytest.raises(ValueError):
        OfficialServiceAdapter("http://synthetic.invalid/service")
