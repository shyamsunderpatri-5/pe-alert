"""Sample IPO fixtures for the IPO tests."""

from __future__ import annotations

import copy
from datetime import date
from pathlib import Path

from ipo.config import load_config
from ipo.models import IPO

FIX = Path(__file__).resolve().parent / "fixtures_ipo"


def fixture(name: str) -> str:
    return (FIX / name).read_text(encoding="utf-8")


def cfg() -> dict:
    c = load_config()
    c["_calibration"] = None
    return copy.deepcopy(c)


def healthy(**kw) -> IPO:
    """A clean, well-subscribed mainboard IPO: every rule should PASS."""
    ipo = IPO(
        name="Good Industries Limited", symbol="GOODIND", board="mainboard",
        open_date=date(2026, 12, 10), close_date=date(2026, 12, 14), allotment_date=date(2026, 12, 15),
        listing_date=date(2026, 12, 17), price_low=190, price_high=200, lot_size=75,
        issue_size_cr=500, fresh_cr=400, ofs_cr=100, shares_pre=90_000_000, shares_post=100_000_000,
        reserved_shares={"qib_ex_anchor": 1_000_000, "nii": 750_000, "bnii": 500_000, "snii": 250_000, "retail": 1_750_000},
        max_allottees={"retail": 23_333, "snii": 250, "bnii": 500},
        min_app={"retail": 75, "snii": 1050, "bnii": 5025},
        brlms=["Kotak Mahindra Capital Company Limited"], registrar="KFin Technologies Limited",
        fy_labels=["FY24", "FY25", "FY26"], revenue=[600, 750, 950], pat=[60, 78, 100], ebitda=[110, 140, 180],
        net_worth=[400, 480, 600], borrowing=[100, 90, 80], roe=18.0, roce=21.0, debt_equity=0.13, ebitda_margin=19,
        promoter_pre=90.0, promoter_post=68.0,
        objects=[{"text": "Funding capital expenditure for expansion of the Pune plant", "amount_cr": 300},
                 {"text": "General corporate purposes", "amount_cr": 80}],
        peers=[{"name": "Peer A", "pe": 30, "pb": 5, "ronw": 15}, {"name": "Peer B", "pe": 26, "pb": 4, "ronw": 14},
               {"name": "Peer C", "pe": 34, "pb": 6, "ronw": 18}],
        ocf=[50, 70, 95], pledged=False,
        litigation={"against_company": {"criminal": 0, "tax": 2, "regulatory": 0, "sebi_disciplinary": 0},
                    "against_promoters": {"criminal": 0, "tax": 0, "regulatory": 0, "sebi_disciplinary": 0}},
        rpt_pct=4.0, top_customers={"n": 10, "pct": 35.0}, receivable_days=[60, 58, 55], inventory=[80, 95, 115],
        subscription={"qib": 120.0, "nii": 60.0, "bnii": 70.0, "snii": 45.0, "retail": 15.0, "total": 70.0},
        anchors=[{"name": "SBI SMALL CAP FUND", "group": "SBI MUTUAL FUND", "amount_cr": 60},
                 {"name": "HDFC MANUFACTURING FUND", "group": "HDFC MUTUAL FUND", "amount_cr": 40},
                 {"name": "XYZ OPPORTUNITIES", "group": "XYZ", "amount_cr": 20}],
        gmp={"investorgain": {"value": 70, "pct": 35.0, "updated": "14-Dec 18:00",
                              "history": [["2026-12-14", 70], ["2026-12-13", 66], ["2026-12-12", 62], ["2026-12-11", 58],
                                          ["2026-12-10", 55], ["2026-12-09", 50]]},
             "ipowatch": {"value": 68, "pct": 34.0, "updated": "14 Dec 2026", "history": []}},
    )
    for k, v in kw.items():
        setattr(ipo, k, v)
    return ipo


GOOD_CTX = {"indices": {"nifty": {"last": 26000, "chg_1w_pct": 1.2, "chg_30d_pct": 3.1},
                        "smallcap": {"last": 18000, "chg_1w_pct": 0.5, "chg_30d_pct": 2.0},
                        "vix": {"last": 13.0, "chg_1w_pct": -2, "chg_30d_pct": -3}},
            "recent": {"n": 10, "avg_gain": 14.0, "positive_pct": 80.0, "names": []}}

BRLM_STATS = {"kotak mahindra": {"n": 12, "avg_gain": 15.0, "below_pct": 16.7}}
