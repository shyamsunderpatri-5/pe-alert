"""
PE buy-zone alerts: a message only when something changes for a buyer.

    enter      PE reaches the buy zone (first ladder step, 7% below median)
    stronger   PE reaches a deeper ladder step than the last alert (9 / 11 / 13 / 15%) -> new invest %
    new_month  first evaluation of a new month while still in the zone, only when PE is on a different ladder step
               than in the last message (so a different invest % applies); otherwise the reminder covers it
    reminder   still in the zone REMIND_DAYS (14) after the last alert
    exit       PE leaves the zone (one short message)

Falling back to a shallower step inside the zone sends nothing, and a step already alerted does not alert again
until PE has left the zone. Each NSE date is evaluated once.
"""

from __future__ import annotations

from datetime import date

import pool as pe_pool

REMIND_DAYS = 14
BUY_EVENTS = ("enter", "stronger", "new_month", "reminder")


def ladder_step(discount_pct: float) -> float | None:
    """The ladder floor (7, 9, 11, 13, 15) PE has reached, or None outside the buy zone."""
    for floor, _ in pe_pool.LADDER:            # deepest first
        if discount_pct >= floor - 1e-9:
            return floor
    return None


def decide(state: dict, as_of: date, discount_pct: float, remind_days: int = REMIND_DAYS) -> tuple[str | None, dict]:
    """Returns (event or None, new state). Pure: the caller saves the state after delivering."""
    st = dict(state)
    if st.get("last_eval_as_of") == as_of.isoformat():   # same NSE close again (re-run, holiday): nothing new
        return None, st
    step = ladder_step(discount_pct)
    prev = st.get("zone_step")
    alerted = st.get("zone_alert_step")
    last = st.get("zone_alert_date")
    ev = None
    if step is None:
        if prev is not None:
            ev = "exit"
            for k in ("zone_step", "zone_since", "zone_alert_step", "zone_alert_date", "zone_msg_step"):
                st.pop(k, None)
    else:
        if prev is None:
            ev = "enter"
            st["zone_since"] = as_of.isoformat()
        elif alerted is None or step > alerted:
            ev = "stronger"
        elif last and last[:7] != as_of.isoformat()[:7] and step != st.get("zone_msg_step", alerted):
            ev = "new_month"
        elif last and (as_of - date.fromisoformat(last)).days >= remind_days:
            ev = "reminder"
        st["zone_step"] = step
        if ev:
            st["zone_alert_prev_step"] = alerted
            # the deepest step already alerted stays "used" until PE leaves the zone: a new-month or reminder
            # message at a shallower step must not let the same deeper step alert again
            st["zone_alert_step"] = max(step, alerted) if alerted is not None else step
            st["zone_alert_date"] = as_of.isoformat()
            st["zone_msg_step"] = step          # the step (invest %) the last message told you
    st["last_eval_as_of"] = as_of.isoformat()
    return ev, st
