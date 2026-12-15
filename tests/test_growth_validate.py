"""Data-definition checks (growth/validate.py) on synthetic periods."""

from datetime import date

from growth import pit, scoring, validate
from growth.config import load_config

CFG = load_config(with_approved=False)
Q = [("2025-04-01", "2025-06-30"), ("2025-07-01", "2025-09-30"), ("2025-10-01", "2025-12-31"),
     ("2026-01-01", "2026-03-31")]


def _p(s, e, m, rev, basis="standalone", filed=None, src="a.xml"):
    return {"start": s, "end": e, "months": m, "revenue": rev, "basis": basis, "filed": filed or e, "src": src}


def _checks(rows, as_of=None):
    return validate.run(pit.view({"periods": rows}, as_of), CFG)


def test_clean_company_passes():
    rows = [_p(s, e, 3, 100 + i) for i, (s, e) in enumerate(Q)]
    rows += [_p("2025-04-01", "2025-09-30", 6, 201), _p("2025-04-01", "2025-12-31", 9, 303),
             _p("2025-04-01", "2026-03-31", 12, 406)]
    assert _checks(rows) == []


def test_period_mix_blocks():
    rows = [_p(*Q[0], 3, 100), _p(*Q[1], 3, 150, src="b.xml"),   # quarter should be 101 (H1 201 - Q1 100)
            _p("2025-04-01", "2025-09-30", 6, 201, src="c.xml")]
    c = _checks(rows)
    assert [x["check"] for x in c if x["severity"] == "block"] == ["period"] and "6-month" in c[0]["detail"]


def test_unit_mixup_blocks():
    rows = [_p(*Q[0], 3, 100e7), _p(*Q[1], 3, 101e5), _p(*Q[2], 3, 102e7)]   # one quarter filed in lakh terms
    assert [x["check"] for x in _checks(rows)] == ["units", "units"]


def test_mixed_basis_in_window_blocks():
    rows = [_p(*Q[0], 3, 100), _p(*Q[1], 3, 101), _p(*Q[2], 3, 300, "consolidated"), _p(*Q[3], 3, 310, "consolidated")]
    assert any(x["check"] == "basis" and x["severity"] == "block" for x in _checks(rows))


def test_restatement_warns_then_blocks_and_is_point_in_time():
    base = [_p(s, e, 3, 100) for s, e in Q]
    small = base + [_p(*Q[1], 3, 112, filed="2026-05-01", src="r.xml")]
    big = base + [_p(*Q[1], 3, 140, filed="2026-05-01", src="r.xml")]
    assert [(x["check"], x["severity"]) for x in _checks(small)] == [("restated", "warn")]
    assert [(x["check"], x["severity"]) for x in _checks(big)] == [("restated", "block")]
    assert _checks(big, date(2026, 4, 30)) == []   # before the restating filing: nothing to see


def test_rebuilt_quarter_is_a_warning():
    rows = [_p(*Q[0], 3, 100), _p(*Q[1], 3, 201, src="x.xml"), _p("2025-04-01", "2025-09-30", 6, 201, src="x.xml")]
    c = _checks(rows)
    assert [(x["check"], x["severity"]) for x in c] == [("period", "warn")] and "rebuilt" in c[0]["detail"]


def test_block_stops_alert_until_confirmed():
    cats = {c: {"sufficient": True, "score": 95, "n_data": 5, "n_applicable": 5} for c in ("growth", "demand", "quality")}
    a = {"categories": cats, "overall": 92, "hard_failed": [], "red_flags": [], "confidence": "High", "metrics": {},
         "step": None, "data_checks": [{"check": "units", "severity": "block", "period": "2025-09-30", "detail": "x"}]}
    ok, why = scoring.qualify(a, CFG)
    assert not ok and "data check failed: units (2025-09-30)" in why[0]
    assert scoring.qualify({**a, "data_verified": True}, CFG)[0]
    assert scoring.qualify({**a, "data_checks": [{**a["data_checks"][0], "severity": "warn"}]}, CFG)[0]


def test_verifydata_command():
    from growth import commands, pipeline
    r = commands.handle("/growth verifydata ABC checked the filing, figures right", date(2026, 12, 16), from_owner=True)[0]
    assert "Saved" in r and pipeline.load_manual()["IN:ABC"]["data_verified"]["as_of"] == "2026-12-16"
    assert "Removed" in commands.handle("/growth unverifydata ABC", date(2026, 12, 16), from_owner=True)[0]
    assert "private chat" in commands.handle("/growth verifydata ABC x", date(2026, 12, 16))[0]


def test_first_quarter_rebuilt_from_half_year_on_the_same_basis():
    rows = [_p(*Q[2], 3, 70), _p(*Q[3], 3, 96),
            _p("2026-04-01", "2026-06-30", 3, 157, "consolidated"),          # Q1 only filed consolidated
            _p("2026-07-01", "2026-09-30", 3, 224, src="h.xml"), _p("2026-04-01", "2026-09-30", 6, 380, src="h.xml")]
    q = [r for r in pit.view({"periods": rows}, None)["periods"] if r["months"] == 3]
    assert [(r["end"], r["basis"], r["revenue"]) for r in q][-2:] == [("2026-06-30", "standalone", 156),
                                                                       ("2026-09-30", "standalone", 224)]
