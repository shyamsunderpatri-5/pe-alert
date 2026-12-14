"""PE buy-zone rules (src/zones.py): alerts only on enter / deeper step / new month / 7-day reminder / exit."""

import sys
from datetime import date, timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

import zones  # noqa: E402


def walk(days):
    """days: [(date, discount %)] -> list of events, run day by day from an empty state."""
    st, out = {}, []
    for d, disc in days:
        ev, st = zones.decide(st, d, disc)
        out.append(ev)
    return out, st


D = date(2026, 12, 1)


def day(n):
    return D + timedelta(days=n)


@pytest.mark.parametrize("disc,step", [(6.99, None), (7.0, 7.0), (8.9, 7.0), (9.0, 9.0), (12.5, 11.0),
                                       (14.99, 13.0), (15.0, 15.0), (30.0, 15.0), (-3.0, None)])
def test_ladder_step(disc, step):
    assert zones.ladder_step(disc) == step


def test_enter_stay_quiet_each_deeper_step_then_exit():
    ev, st = walk([(day(0), 5.0), (day(1), 7.2), (day(2), 7.5), (day(3), 9.1), (day(4), 8.0),
                   (day(5), 9.5), (day(6), 11.0), (day(7), 15.3), (day(8), 6.0), (day(9), 5.0)])
    assert ev == [None, "enter", None, "stronger", None, None, "stronger", "stronger", "exit", None]
    assert "zone_step" not in st and "zone_alert_step" not in st


def test_no_1_5_pct_rule_any_more():
    # PE 2% lower but still on the same ladder step: no alert
    ev, _ = walk([(day(0), 7.1), (day(1), 8.9)])
    assert ev == ["enter", None]


def test_reminder_after_14_days_in_zone():
    ev, _ = walk([(day(0), 7.5)] + [(day(i), 7.6) for i in range(1, 16)])
    assert ev == ["enter"] + [None] * 13 + ["reminder", None]


def test_new_month_only_in_zone_and_on_a_different_step():
    ev, _ = walk([(date(2026, 11, 27), 8.0), (date(2026, 11, 30), 8.0), (date(2026, 12, 1), 8.0)])
    assert ev == ["enter", None, None]                   # same step (same invest %): no new-month message
    ev, _ = walk([(date(2026, 11, 20), 9.5), (date(2026, 11, 30), 8.0), (date(2026, 12, 1), 8.0)])
    assert ev == ["enter", None, "new_month"]            # step 9 told, now step 7 (25% instead of 40%)
    ev, _ = walk([(date(2026, 11, 27), 8.0), (date(2026, 11, 30), 3.0), (date(2026, 12, 1), 3.0)])
    assert ev == ["enter", "exit", None]                 # out of the zone: no new-month message


def test_same_nse_date_evaluated_once():
    ev, st = walk([(day(0), 7.5)])
    ev2, st2 = zones.decide(st, day(0), 9.5)              # re-run / holiday with the same close
    assert ev2 is None and st2 == st


def test_stronger_records_previous_step():
    _, st = walk([(day(0), 7.5), (day(1), 11.2)])
    assert st["zone_alert_prev_step"] == 7.0 and st["zone_alert_step"] == 11.0


def test_step_already_alerted_never_repeats_after_new_month_or_reminder():
    # Sep/Oct 2026 replay: 9% alerted, new month at 8.6% (different step), back to 9.6% -> 9% must NOT alert again
    ev, st = walk([(date(2026, 9, 24), 7.4), (date(2026, 9, 29), 9.2), (date(2026, 10, 1), 8.6),
                   (date(2026, 10, 8), 9.6), (date(2026, 10, 15), 7.4), (date(2026, 10, 21), 9.6),
                   (date(2026, 10, 23), 11.5)])
    assert ev == ["enter", "stronger", "new_month", None, "reminder", None, "stronger"]   # 15 Oct: 14 days after 1 Oct
    assert st["zone_alert_step"] == 11.0
