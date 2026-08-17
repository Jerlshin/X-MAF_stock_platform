"""The point-in-time boundary must not depend on where the process runs.

`platform/time.py::known_by_datetime` is, per CLAUDE.md, "where 'what may this
decision see' is decided". It resolved "is this as-of date today?" against
`date.today()`, which is the *machine's local* date. That made the answer
depend on the host's timezone: at 06:55Z on 2026-08-17 a machine in
`America/Los_Angeles` still read 2026-08-16 locally, so an as-of date of
2026-08-17 took the historical branch and returned 23:59:59Z — seventeen hours
past the actual instant, and the opposite of what the function's own docstring
promises for "today". The same command on a UTC machine returned `now`.

These tests pin the repaired behaviour: the boundary is resolved in UTC, so one
command at one instant yields one window everywhere.
"""

from __future__ import annotations

import os
import time as _time
from datetime import datetime, timedelta, timezone

from investment_research.platform.time import known_by_datetime


def _with_timezone(name: str, fn):
    """Run `fn` with TZ set to `name`, restoring the process zone afterwards."""

    previous = os.environ.get("TZ")
    os.environ["TZ"] = name
    _time.tzset()
    try:
        return fn()
    finally:
        if previous is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = previous
        _time.tzset()


def test_todays_boundary_is_identical_across_host_timezones() -> None:
    """One command, one instant, one visibility window — on any machine.

    The zones are chosen to straddle the date line relative to UTC, so at least
    one of them reads a different local calendar day than UTC for most of the
    day. Under the old local-date logic these produced different branches.
    """

    utc_today = datetime.now(timezone.utc).date().isoformat()
    results = {
        zone: _with_timezone(zone, lambda: known_by_datetime(utc_today))
        for zone in ("UTC", "Pacific/Midway", "America/Los_Angeles", "Asia/Kolkata", "Pacific/Kiritimati")
    }

    # "Today" means now, so each call returns its own instant rather than a
    # fixed one; what must not differ is that none of them jumps to end of day.
    now = datetime.now(timezone.utc)
    for zone, resolved in results.items():
        assert resolved.tzinfo is not None, f"{zone}: boundary must be tz-aware"
        assert abs(resolved - now) < timedelta(minutes=5), (
            f"{zone} resolved today's boundary to {resolved.isoformat()}, which "
            f"is not 'now' ({now.isoformat()}). A host timezone must not change "
            "what a decision may see."
        )


def test_a_historical_date_is_end_of_that_utc_day_in_every_timezone() -> None:
    """The other branch must be zone-independent too."""

    expected = datetime(2020, 3, 5, 23, 59, 59, tzinfo=timezone.utc)
    for zone in ("UTC", "Pacific/Midway", "Asia/Kolkata", "Pacific/Kiritimati"):
        resolved = _with_timezone(zone, lambda: known_by_datetime("2020-03-05"))
        assert resolved == expected, f"{zone} resolved 2020-03-05 to {resolved}"


def test_a_future_date_never_resolves_to_now() -> None:
    """Fail-closed: a date after today keeps the end-of-day branch, not `now`."""

    future = (datetime.now(timezone.utc) + timedelta(days=30)).date().isoformat()
    resolved = known_by_datetime(future)
    assert resolved.hour == 23 and resolved.minute == 59 and resolved.second == 59
    assert resolved > datetime.now(timezone.utc)


def test_an_empty_as_of_date_means_now_in_utc() -> None:
    for value in (None, "", "   "):
        resolved = known_by_datetime(value)
        assert abs(resolved - datetime.now(timezone.utc)) < timedelta(minutes=5)


def test_an_explicit_offset_is_normalised_to_utc() -> None:
    """A caller-supplied offset is respected, not reinterpreted as UTC."""

    resolved = known_by_datetime("2020-03-05T10:00:00+05:30")
    assert resolved == datetime(2020, 3, 5, 4, 30, tzinfo=timezone.utc)


def test_no_local_clock_read_survives_in_the_boundary_path() -> None:
    """Guard the specific regression: no `date.today()` in executable code.

    Checked against the function's statements rather than its text, so the
    docstring above — which has to name the defect to explain it — cannot
    satisfy or trip the assertion.
    """

    import ast
    import inspect

    tree = ast.parse(inspect.getsource(known_by_datetime))
    function = tree.body[0]
    assert isinstance(function, ast.FunctionDef)
    if ast.get_docstring(function) is not None:
        function.body = function.body[1:]

    calls = {
        ast.unparse(node.func)
        for node in ast.walk(ast.Module(body=function.body, type_ignores=[]))
        if isinstance(node, ast.Call)
    }
    assert "date.today" not in calls, (
        "known_by_datetime resolves 'today' against the machine's local date "
        "again; use datetime.now(timezone.utc).date()."
    )
    assert any(call.startswith("datetime.now") for call in calls)
