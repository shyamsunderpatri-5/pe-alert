"""Synthetic (made-up) companies and prices for the growth-scanner tests. No real market data is used."""

from __future__ import annotations

from datetime import date, timedelta

from growth import store

AS_OF = date(2026, 12, 15)


def quarter_ends(n: int, last: date = date(2026, 9, 30)) -> list[date]:
    out, y, m = [], last.year, last.month
    for _ in range(n):
        d = (date(y + (m == 12), m % 12 + 1, 1) - timedelta(days=1))
        out.append(d)
        m -= 3
        if m <= 0:
            m += 12
            y -= 1
    return sorted(out)


def company(q_growth: float = 0.08, n_q: int = 16, base_rev: float = 100e7, margin: float = 0.12,
            gm: float = 0.45, gm_step: float = 0.002, debt: float = 50e7, shares: float = 5e8,
            share_growth_q: float = 0.0, promoter: float = 55.0, pledged: bool = False, inst_step: float = 0.4,
            events: list | None = None, sector: str = "Capital Goods", symbol: str = "GROWCO",
            market: str = "IN", lag_days: int = 45, loss: bool = False) -> dict:
    """A company whose quarterly revenue grows `q_growth` per quarter (0.08 ≈ 36% YoY)."""
    ends = quarter_ends(n_q)
    periods, balance = [], []
    for i, e in enumerate(ends):
        rev = base_rev * (1 + q_growth) ** i
        g = gm + gm_step * i
        pat = rev * (margin + 0.002 * i) * (-1 if loss else 1)
        ebit = pat * 1.4 if not loss else pat * 0.9
        filed = (e + timedelta(days=lag_days)).isoformat()
        periods.append({"start": (e - timedelta(days=89)).isoformat(), "end": e.isoformat(), "months": 3,
                        "filed": filed, "basis": "consolidated", "revenue": rev, "gross_profit": rev * g,
                        "ebit": ebit, "ebitda": ebit + rev * 0.03, "pat": pat, "interest": rev * 0.01, "da": rev * 0.03,
                        "ocf": None, "capex": None})
        sh = shares * (1 + share_growth_q) ** (i - n_q + 1)
        balance.append({"date": e.isoformat(), "filed": filed, "equity": 400e7 * (1.06 ** i), "debt": debt,
                        "cash": 100e7, "receivables": rev * 0.9, "inventory": rev * 0.6, "shares": sh})
    # fiscal years (Apr-Mar): annual records from the 4 quarters of each FY
    for fy_end in [e for e in ends if e.month == 3]:
        qs = [p for p in periods if fy_end - timedelta(days=360) < date.fromisoformat(p["end"]) <= fy_end]
        if len(qs) < 4:
            continue
        rev = sum(p["revenue"] for p in qs)
        pat = sum(p["pat"] for p in qs)
        periods.append({"start": (fy_end - timedelta(days=364)).isoformat(), "end": fy_end.isoformat(), "months": 12,
                        "filed": (fy_end + timedelta(days=50)).isoformat(), "basis": "consolidated",
                        "revenue": rev, "gross_profit": sum(p["gross_profit"] for p in qs),
                        "ebit": sum(p["ebit"] for p in qs), "ebitda": sum(p["ebitda"] for p in qs), "pat": pat,
                        "interest": sum(p["interest"] for p in qs), "da": sum(p["da"] for p in qs),
                        "ocf": abs(pat) * (1.0 if not loss else -1.0), "capex": rev * 0.05})
    # an extra FY before the quarterly history so a 3-yr CAGR exists
    first_fy = min(date.fromisoformat(p["end"]) for p in periods if p["months"] == 12)
    early = first_fy - timedelta(days=365)
    rev0 = base_rev * 4 * (1 + q_growth) ** -6
    periods.append({"start": (early - timedelta(days=364)).isoformat(), "end": early.isoformat(), "months": 12,
                    "filed": (early + timedelta(days=50)).isoformat(), "basis": "consolidated", "revenue": rev0,
                    "pat": rev0 * margin, "gross_profit": rev0 * gm, "ebit": rev0 * margin * 1.4, "ebitda": None,
                    "interest": None, "da": None, "ocf": rev0 * margin, "capex": rev0 * 0.05})
    holdings = []
    for i, e in enumerate(ends[-6:]):
        holdings.append({"date": e.isoformat(), "filed": (e + timedelta(days=20)).isoformat(), "promoter": promoter,
                         "pledged": pledged, "mf": 5 + inst_step * i, "fii": 4 + inst_step * i,
                         "inst_pct": 9 + 2 * inst_step * i})
    return {"market": market, "symbol": symbol, "name": f"{symbol.title()} Ltd", "sector": sector,
            "listed": "2019-05-10", "exchange": "NSE" if market == "IN" else "NASDAQ",
            "periods": periods, "balance": balance, "holdings": holdings, "insider": [],
            "events": events or [], "order_book": [], "parsed": [], "status": "full",
            "checked": AS_OF.isoformat(), "events_checked": AS_OF.isoformat()}


def write_prices(market: str, symbol: str, days: int = 420, start_px: float = 100.0, daily: float = 0.0012,
                 value: float = 5e8, end: date = AS_OF, index_daily: float = 0.0004) -> None:
    """Synthetic daily closes (weekdays) for `symbol` and the index, written in one go."""
    sym_lines, idx_lines, day_lines = [], [], []
    have = store.done_days(market)
    d, k = end - timedelta(days=days), 0
    while d < end:
        if d.weekday() < 5:
            iso = d.isoformat()
            sym_lines.append(f"{iso},{start_px * (1 + daily) ** k:.4f},{value:.0f}\n")
            if iso not in have:
                idx_lines.append(f"{iso},{1000 * (1 + index_daily) ** k:.4f},0\n")
                day_lines.append(iso + "\n")
            k += 1
        d += timedelta(days=1)
    with open(store.price_file(market, symbol), "a", encoding="utf-8") as fh:
        fh.writelines(sym_lines)
    with open(store.price_file(market, "^INDEX"), "a", encoding="utf-8") as fh:
        fh.writelines(idx_lines)
    from growth.config import data_path
    with open(data_path("prices", market, "_days.txt"), "a", encoding="utf-8") as fh:
        fh.writelines(day_lines)


def ctx_for(sector: str = "Capital Goods", median: float = 18.0, n: int = 8, gm: float = 35.0) -> dict:
    return {"sector_growth": {sector: {"median": median, "n": n}}, "sector_gm": {sector: {"median": gm, "n": n}},
            "sector_ev_sales": {sector: {"median": 4.0, "n": n}},
            "rs_rank": {"IN:GROWCO": {"r6": 85.0, "r12": 90.0}, "US:GROWCO": {"r6": 85.0, "r12": 90.0}}}
