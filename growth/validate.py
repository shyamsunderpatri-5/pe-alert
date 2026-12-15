"""Data-definition checks on a company's point-in-time facts. Run on every fetch (logged + stored) and on every
analysis (live and backtest, with only the data public at that date). A "block" result stops the alert until the
data is fixed or confirmed (manual_inputs: data_verified); a "warn" result is shown only.

  period    quarter + previous cumulative = cumulative (Q1+Q2 = H1, H1+Q3 = 9M, 9M+Q4 = FY), same basis
  basis     the growth window (last 8 quarters) mixes standalone and consolidated figures
  units     a quarter's revenue 20x above / below its neighbours (lakh / crore / thousand mix-up)
  restated  a later filing changed a reported figure (revenue) by more than the limit
"""

from __future__ import annotations

from datetime import date

DEFAULTS = {"additivity_tol_pct": 2.0, "unit_jump_x": 20.0, "restated_warn_pct": 10.0, "restated_block_pct": 25.0,
            "window_quarters": 8}


def _cfg(cfg: dict | None) -> dict:
    return {**DEFAULTS, **((cfg or {}).get("data_checks") or {})}


def run(view: dict, cfg: dict | None = None) -> list[dict]:
    C = _cfg(cfg)
    out: list[dict] = []
    periods = view.get("periods") or []
    q = sorted((p for p in periods if p.get("months") == 3 and p.get("revenue") is not None), key=lambda p: p["end"])
    recent = q[-C["window_quarters"]:]
    window_start = recent[0]["end"] if recent else "9999"

    # -- period type: additivity of quarter + previous cumulative (reported, not derived) -----------------------
    by = {(p.get("start"), p["end"], p.get("months"), p.get("basis")): p for p in periods if p.get("revenue") is not None}
    for (s, e, m, b), cum in by.items():
        if m not in (6, 9, 12) or e < window_start:
            continue
        prev = next((p for (s2, e2, m2, b2), p in by.items() if s2 == s and m2 == m - 3 and b2 == b and e2 < e), None)
        qtr = next((p for (s2, e2, m2, b2), p in by.items() if e2 == e and m2 == 3 and b2 == b and not p.get("derived")),
                   None)
        if not prev or not qtr or not cum["revenue"]:
            continue
        diff = abs(prev["revenue"] + qtr["revenue"] - cum["revenue"]) / abs(cum["revenue"]) * 100
        if diff > C["additivity_tol_pct"]:
            out.append({"check": "period", "severity": "block", "period": e,
                        "detail": f"quarter to {e} + {m - 3}-month figure ≠ {m}-month figure ({diff:.1f}% off): "
                                  f"a period-type mix-up in the filing?"})

    # -- basis ----------------------------------------------------------------------------------------------------
    bases = {p.get("basis") for p in recent}
    if len(bases) > 1:
        out.append({"check": "basis", "severity": "block", "period": recent[-1]["end"],
                    "detail": "growth window mixes standalone and consolidated quarters (only one basis filed for "
                              "some quarters)"})

    # -- units ----------------------------------------------------------------------------------------------------
    for a, b in zip(recent, recent[1:]):
        ra, rb = a["revenue"], b["revenue"]
        if ra and rb and ra > 0 and rb > 0 and max(ra / rb, rb / ra) >= C["unit_jump_x"]:
            out.append({"check": "units", "severity": "block", "period": b["end"],
                        "detail": f"revenue {rb / ra:.3g}x the previous quarter: lakh/crore/thousand mix-up?"})

    for p in recent:
        if p.get("derived"):
            out.append({"check": "period", "severity": "warn", "period": p["end"],
                        "detail": f"quarter to {p['end']} rebuilt from cumulative figures (quarter not filed or filed "
                                  f"with the cumulative value)"})

    # -- restatements -----------------------------------------------------------------------------------------------
    for r in view.get("restatements") or []:
        if r["end"] < window_start:
            continue
        sev = "block" if abs(r["pct"]) >= C["restated_block_pct"] else "warn" if abs(r["pct"]) >= C["restated_warn_pct"] \
            else None
        if sev:
            out.append({"check": "restated", "severity": sev, "period": r["end"],
                        "detail": f"{r['months']}-month revenue to {r['end']} restated {r['pct']:+.0f}% "
                                  f"(filed {r['filed']}; first reported {r['first_filed']})"})
    return out


def blocking(checks: list[dict]) -> list[dict]:
    return [c for c in checks if c["severity"] == "block"]


def summary(checks: list[dict]) -> str:
    if not checks:
        return "all passed"
    return "; ".join(f"{'⛔' if c['severity'] == 'block' else '⚠️'} {c['check']}: {c['detail']}" for c in checks)


def restatements(rows: list[dict], cut: str | None) -> list[dict]:
    """From ALL stored period rows visible at `cut`: periods reported more than once with different revenue."""
    from collections import defaultdict
    groups = defaultdict(list)
    for r in rows:
        f = str(r.get("filed") or "")[:10]
        if r.get("derived") or r.get("revenue") is None or (cut and (not f or f > cut)):
            continue
        groups[(r["end"], r.get("months"), r.get("basis"))].append(r)
    out = []
    for (end, months, basis), rs in groups.items():
        rs.sort(key=lambda r: str(r.get("filed")))
        first, last = rs[0], rs[-1]
        if first is last or not first["revenue"]:
            continue
        pct = (last["revenue"] / first["revenue"] - 1) * 100
        if abs(pct) >= 0.5:
            out.append({"end": end, "months": months, "basis": basis, "pct": round(pct, 1),
                        "filed": str(last.get("filed"))[:10], "first_filed": str(first.get("filed"))[:10]})
    return out


def as_of_iso(d: date | None) -> str | None:
    return d.isoformat() if d else None
