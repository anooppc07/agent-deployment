"""Your own code. The model decides when to call it; Python does the arithmetic, so the date is never a guess."""
from datetime import date, timedelta
from typing import Annotated

WORKING_DAYS = {"standard": 3}      # EXAMPLE: replace with your own rule. Keep it the same as in instructions.md


def request_due_date(
    request_type: Annotated[str, "The kind of request. Allowed value: standard."],
    submitted_on: Annotated[str, "The day the request was submitted, as YYYY-MM-DD."],
) -> str:
    """Return the date by which a request is completed. Counts Monday to Friday; public holidays are not counted."""
    # The model chooses the arguments, so treat them as untrusted input. A refusal is a sentence the model can pass on.
    days = WORKING_DAYS.get(request_type.strip().lower())
    if days is None:
        return f"Unknown request type. Known types: {', '.join(WORKING_DAYS)}."
    try:
        day = date.fromisoformat(submitted_on.strip())
    except ValueError:
        return "submitted_on must be a real date written as YYYY-MM-DD."
    if not 2000 <= day.year <= 2100:
        return "submitted_on must be between the years 2000 and 2100."
    while days:
        day += timedelta(days=1)
        if day.weekday() < 5:
            days -= 1
    return day.isoformat()
