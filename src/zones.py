"""
PE buy levels: a message ONLY when PE reaches a buy level (ladder step 7 / 9 / 11 / 13 / 15% below median),
with the invest % for that level. Nothing else: no "zone ended", reminders, new-month or status messages.

    enter      PE reaches the first buy level it is on (after being outside the buy zone)
    stronger   PE reaches a deeper level than any already alerted since it entered the zone

Falling back to a shallower level sends nothing, and a level already alerted does not alert again until PE has
left the buy zone (leaving is silent). Each NSE date is evaluated once.

Hysteresis: once in the zone, PE only LEAVES it when the discount falls below `exit_below_pct` (config
trigger.exit_below_pct, default 5), not when it dips under the 7% entry level. 7.1 -> 6.9 -> 7.1 sends one alert.
"""

from __future__ import annotations

from datetime import date

import pool as pe_pool

BUY_EVENTS = ("enter", "stronger")
EXIT_BELOW_PCT = 5.0


def ladder_step(discount_pct: float) -> float | None:
    """The ladder floor (7, 9, 11, 13, 15) PE has reached, or None outside the buy zone."""
    for floor, _ in pe_pool.LADDER:            # deepest first
        if discount_pct >= floor - 1e-9:
            return floor
    return None


def decide(state: dict, as_of: date, discount_pct: float,
           exit_below_pct: float = EXIT_BELOW_PCT) -> tuple[str | None, dict]:
    """Returns (event or None, new state). Pure: the caller saves the state after delivering.
    'exit' is returned when PE leaves the zone (state only — no message): discount below exit_below_pct."""
    st = dict(state)
    if st.get("last_eval_as_of") == as_of.isoformat():   # same NSE close again (re-run, holiday): nothing new
        return None, st
    exit_below = min(float(exit_below_pct), pe_pool.LADDER[-1][0])   # never above the first buy level
    step = ladder_step(discount_pct)
    prev = st.get("zone_step")
    alerted = st.get("zone_alert_step")
    ev = None
    if prev is not None and step is None and discount_pct >= exit_below - 1e-9:
        pass                                             # between exit and entry level: still in the zone, silent
    elif step is None:
        if prev is not None:
            ev = "exit"
            for k in ("zone_step", "zone_since", "zone_alert_step", "zone_alert_date", "zone_alert_prev_step"):
                st.pop(k, None)
    else:
        if prev is None:
            ev = "enter"
            st["zone_since"] = as_of.isoformat()
        elif alerted is None or step > alerted:
            ev = "stronger"
        st["zone_step"] = step
        if ev:
            st["zone_alert_prev_step"] = alerted
            st["zone_alert_step"] = max(step, alerted) if alerted is not None else step
            st["zone_alert_date"] = as_of.isoformat()
    st["last_eval_as_of"] = as_of.isoformat()
    return ev, st
