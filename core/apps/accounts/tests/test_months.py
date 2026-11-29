import datetime

from core.utils.months import (
    date_add_months,
    month_add,
    month_range,
    month_span,
    month_start,
)


def test_month_start_drops_the_day():
    assert month_start(datetime.date(2026, 10, 15)) == datetime.date(2026, 10, 1)


def test_month_add_crosses_year_boundaries_in_both_directions():
    assert month_add(datetime.date(2026, 11, 1), 3) == datetime.date(2027, 2, 1)
    assert month_add(datetime.date(2026, 1, 1), -1) == datetime.date(2025, 12, 1)
    assert month_add(datetime.date(2026, 9, 1), 0) == datetime.date(2026, 9, 1)


def test_month_span_is_inclusive():
    assert month_span(datetime.date(2026, 9, 1), datetime.date(2027, 7, 1)) == 11
    assert month_span(datetime.date(2026, 9, 1), datetime.date(2026, 9, 1)) == 1


def test_month_range_lists_every_month():
    months = month_range(datetime.date(2026, 11, 1), datetime.date(2027, 2, 1))

    assert months == [
        datetime.date(2026, 11, 1),
        datetime.date(2026, 12, 1),
        datetime.date(2027, 1, 1),
        datetime.date(2027, 2, 1),
    ]


def test_date_add_months_brings_the_anchor_day_back_to_shorter_months():
    january = datetime.date(2027, 1, 31)

    february = date_add_months(january, 1, anchor_day=31)
    march = date_add_months(february, 1, anchor_day=31)
    april = date_add_months(march, 1, anchor_day=31)

    assert february == datetime.date(2027, 2, 28)
    assert march == datetime.date(2027, 3, 31)
    assert april == datetime.date(2027, 4, 30)


def test_date_add_months_handles_a_leap_day_and_a_year_boundary():
    leap_day = datetime.date(2028, 2, 29)

    assert date_add_months(leap_day, 12, anchor_day=29) == datetime.date(2029, 2, 28)
    assert date_add_months(
        datetime.date(2026, 11, 15), 3, anchor_day=15
    ) == datetime.date(2027, 2, 15)
