"""Reference checks for chronological, label-free feature state."""

import pytest

from finsight.features import haversine, score_events


def event(time, amount, merchant="m", category="c", row=1, split=0):
    return (split, row, str(row), "card", "clock", time, amount, merchant, category, 0, 0, 0, 0)


def test_cold_start_moments_ties_and_future_invariance():
    events = [event(0, 10), event(0, 30, "other", "other", 2), event(20, 40, row=3)]
    rows = [row for _, row in score_events(events, 2)]
    for row in rows[:2]:
        assert row[6:15] == (0, None, None, None, 0, 0, None, False, False)
        assert row[-2:] == (True, True)
    assert rows[2][6:15] == pytest.approx((2, 20, 200**0.5, 2, 2, 2, 20, True, True))
    assert rows[2][-2:] == (False, False)
    assert [row for _, row in score_events([*events, event(30, 1000)], 2)][:3] == rows


def test_both_windows_include_lower_boundary_and_exclude_upper_boundary():
    times = [0, 3600, 3601, 86400, 86401]
    rows = [row for _, row in score_events([event(t, 1) for t in times], 2)]
    assert [row[10:12] for row in rows] == [(0, 0), (1, 1), (1, 2), (0, 3), (1, 3)]


def test_missing_amount_zero_baseline_and_familiarity():
    events = [event(0, None), event(1, 0), event(2, 0), event(3, 5, "new", "new"), event(4, 1, None, None)]
    rows = [row for _, row in score_events(events, 2)]
    assert rows[1][6:10] == (1, None, None, None)
    assert rows[2][6:10] == (2, 0, None, None)
    assert rows[3][6:10] == (3, 0, 0, None)
    assert rows[3][13:15] == (False, False)
    assert rows[4][13:15] == (None, None)


@pytest.mark.parametrize(
    ("coordinates", "expected"),
    [
        ((0, 0, 0, 0), 0),
        ((0, 0, 0, 1), 111.1950802),
        ((0, -180, 0, 0), 20015.114442),
        ((90, 180, 90, 180), 0),
        ((0, 181, 0, 0), None),
        ((None, 0, 0, 0), None),
        ((0, 0, float("nan"), 0), None),
    ],
)
def test_haversine(coordinates, expected):
    assert haversine(*coordinates) == pytest.approx(expected)
