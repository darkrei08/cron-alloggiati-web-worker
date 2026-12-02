"""Local validation for the official receipt download window."""

from datetime import date, timedelta


class DateOutsideOfficialWindow(ValueError):
    """The requested date is not one of the 30 complete days before today."""


def validate_receipt_date(receipt_date: date, *, today: date | None = None) -> date:
    """Return *receipt_date* when it is in [today - 30 days, today)."""
    if not isinstance(receipt_date, date):
        raise TypeError("receipt_date must be a date")
    current = today or date.today()
    if not isinstance(current, date):
        raise TypeError("today must be a date")
    if current - timedelta(days=30) <= receipt_date < current:
        return receipt_date
    raise DateOutsideOfficialWindow(
        "receipt date is outside the official 30-day window"
    )
