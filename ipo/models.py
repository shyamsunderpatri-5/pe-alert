"""Data shapes for the IPO module. Every unknown value stays None (shown as N/A) — numbers are never invented."""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from datetime import date


def norm_name(name: str) -> str:
    """'Lalbaba Engineering Ltd. IPO' -> 'lalbaba engineering' (matching key across sources)."""
    s = (name or "").lower()
    s = re.sub(r"<[^>]+>", " ", s)
    s = re.sub(r"\b(limited|ltd|ipo|the|india|pvt|private|co|company|corporation|corp)\b\.?", " ", s)
    s = re.sub(r"[^a-z0-9]+", " ", s)
    return " ".join(s.split())


def ipo_key(name: str) -> str:
    return norm_name(name).replace(" ", "-")


@dataclass
class IPO:
    name: str
    symbol: str | None = None
    board: str = "mainboard"                    # mainboard | sme
    open_date: date | None = None
    close_date: date | None = None
    allotment_date: date | None = None
    listing_date: date | None = None
    price_low: float | None = None
    price_high: float | None = None
    lot_size: int | None = None
    issue_size_cr: float | None = None
    fresh_cr: float | None = None
    ofs_cr: float | None = None
    shares_pre: int | None = None
    shares_post: int | None = None
    quota_pct: dict = field(default_factory=dict)       # qib, anchor, qib_ex_anchor, nii, bnii, snii, retail, employee
    reserved_shares: dict = field(default_factory=dict)  # same keys -> shares
    max_allottees: dict = field(default_factory=dict)    # retail, snii, bnii
    min_app: dict = field(default_factory=dict)          # retail, snii, bnii -> shares in the minimum application
    brlms: list = field(default_factory=list)
    registrar: str | None = None
    rhp_url: str | None = None
    # fundamentals (₹ crore, oldest -> newest full financial years)
    fy_labels: list = field(default_factory=list)
    revenue: list = field(default_factory=list)
    pat: list = field(default_factory=list)
    ebitda: list = field(default_factory=list)
    net_worth: list = field(default_factory=list)
    borrowing: list = field(default_factory=list)
    roe: float | None = None
    roce: float | None = None
    debt_equity: float | None = None
    ebitda_margin: float | None = None
    promoter_pre: float | None = None
    promoter_post: float | None = None
    objects: list = field(default_factory=list)          # [{text, amount_cr}]
    peers: list = field(default_factory=list)            # [{name, pe, pb, ronw}]
    # RHP extracts (None = not found)
    ocf: list = field(default_factory=list)              # ₹ crore, oldest -> newest FY
    pledged: bool | None = None
    litigation: dict = field(default_factory=dict)       # {against_company: {...}, against_promoters: {...}}
    rpt_pct: float | None = None
    top_customers: dict = field(default_factory=dict)    # {n: 10, pct: 53.56}
    receivable_days: list = field(default_factory=list)  # oldest -> newest
    inventory: list = field(default_factory=list)        # ₹ crore oldest -> newest
    # demand
    subscription: dict = field(default_factory=dict)     # qib, nii, bnii, snii, retail, employee, total (times)
    sub_source: str | None = None
    sub_updated: str | None = None
    sub_daywise: list = field(default_factory=list)      # [{day, qib, nii, retail, total}]
    applications: dict = field(default_factory=dict)     # retail, snii, bnii -> count (if published)
    anchors: list = field(default_factory=list)          # [{name, group, amount_cr}]
    anchor_cr: float | None = None
    anchor_lockin_30: str | None = None
    anchor_lockin_90: str | None = None
    # grey market
    gmp: dict = field(default_factory=dict)              # source -> {value, pct, updated, history: [[iso_date, value]]}
    kostak: float | None = None
    sauda: float | None = None
    # bookkeeping
    ids: dict = field(default_factory=dict)              # chittorgarh {slug,id}, investorgain path, ipocentral url
    sources: dict = field(default_factory=dict)          # field group -> source used
    missing: list = field(default_factory=list)          # field groups that are N/A

    @property
    def key(self) -> str:
        return ipo_key(self.name)

    @property
    def issue_price(self) -> float | None:
        return self.price_high

    def status(self, today: date) -> str:
        if self.open_date and today < self.open_date:
            return "upcoming"
        if self.close_date and today <= self.close_date:
            return "open"
        if self.listing_date and today >= self.listing_date:
            return "listed"
        return "closed"

    def to_json(self) -> dict:
        d = asdict(self)
        for k, v in d.items():
            if isinstance(v, date):
                d[k] = v.isoformat()
        return d

    @classmethod
    def from_json(cls, d: dict) -> "IPO":
        d = dict(d)
        for k in ("open_date", "close_date", "allotment_date", "listing_date"):
            if d.get(k):
                d[k] = date.fromisoformat(d[k])
        known = cls.__dataclass_fields__
        return cls(**{k: v for k, v in d.items() if k in known})


@dataclass
class RuleResult:
    rid: str            # "R1".."R29"
    name: str
    status: str         # PASS | WARN | FAIL | NA
    score: float        # 0..1 share of the rule's points (ignored when NA)
    detail: str
    red_flag: bool = False

    @property
    def icon(self) -> str:
        return {"PASS": "✅", "WARN": "⚠️", "FAIL": "❌", "NA": "➖"}[self.status]
