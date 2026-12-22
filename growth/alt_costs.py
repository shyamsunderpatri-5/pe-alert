"""TEST-ONLY: the momentum portfolio (top 20 / top 30 by 12-1 momentum, quarterly rebalance) AFTER costs and tax.

Uses the rows saved by growth.alt_backtest (alt_backtest_rows_IN.jsonl). Nothing is sent to users except ONE Telegram
summary when run with --send, and growth alerts stay off.

Model (stated so the numbers can be judged):
- Equal weight at purchase. Each quarter the names that left the top N are sold and the proceeds (after tax) are split
  equally across the new names; names that stay are left alone (no trimming / top-up), so turnover is low.
- Costs: 0.1% STT + 0.1% other charges = 0.2% of traded value on every buy and every sell. No slippage / impact.
- Tax, paid out of the portfolio when a sale realises it, per fiscal year (Apr-Mar): STCG (held <= 1 year) 20%; LTCG 12.5%
  above Rs 1.25 lakh a year. A short-term loss offsets short- and long-term gains of that year, a long-term loss only
  long-term gains; losses are NOT carried forward (slightly pessimistic). Cost basis = purchase value incl. buy cost.
- The portfolio is liquidated at the end (sell costs + tax), so the net figures are after exit.
- Marks are month-end; drawdown / worst 12 months use the net equity (tax is paid when realised, no deferred-tax accrual).
- Benchmarks are price indices (no dividends), like the strategy prices: Nifty 500, and Nifty200 Momentum 30 where NSE's
  index file has it (from Aug 2020). Index after-tax = 12.5% LTCG above the exemption at exit, no costs.
"""

from __future__ import annotations

import csv
import io
import json
import logging
import sys
import time
import urllib.error
import urllib.request
from datetime import date, timedelta

from .alt_backtest import _month_end
from .config import data_path

logger = logging.getLogger("growth.alt_costs")
COST = 0.002
STCG, LTCG, EXEMPT = 0.20, 0.125, 125_000
MOM30_FROM = date(2020, 8, 31)       # NSE's index file carries Nifty200 Momentum 30 from about Aug 2020
MOM30_NAME = "nifty200 momentum 30"


def fiscal_year(d: date) -> int:
    return d.year if d.month >= 4 else d.year - 1


def _tax(st: float, lt: float) -> float:
    if st < 0:
        lt, st = lt + st, 0.0
    lt = max(lt, 0.0)
    return STCG * st + LTCG * max(0.0, lt - EXEMPT)


class Book:
    def __init__(self, capital: float, costs: bool, tax: bool, slip: float = 0.0):
        self.cash, self.costs, self.tax, self.slip = capital, costs, tax, slip
        self.pos: dict[str, dict] = {}
        self.gains: dict[int, list[float]] = {}     # fiscal year -> [short-term, long-term] realised so far
        self.turnover = []

    def _c(self) -> float:
        return COST + self.slip if self.costs else 0.0

    def sell(self, sym: str, d: date) -> None:
        p = self.pos.pop(sym)
        proceeds = p["value"] * (1 - self._c())
        gain = proceeds - p["basis"]
        g = self.gains.setdefault(fiscal_year(d), [0.0, 0.0])
        before = _tax(*g) if self.tax else 0.0
        g[1 if (d - p["entry"]).days > 365 else 0] += gain
        self.cash += proceeds - ((_tax(*g) - before) if self.tax else 0.0)

    def buy(self, sym: str, amount: float, d: date) -> None:
        self.pos[sym] = {"value": amount * (1 - self._c()), "basis": amount, "entry": d}

    def value(self) -> float:
        return self.cash + sum(p["value"] for p in self.pos.values())


def simulate(rows: list[dict], n: int, capital: float, costs: bool, tax: bool, slip: float = 0.0, pred=None) -> dict:
    """slip: extra fraction per side on top of COST; pred: extra eligibility filter on a row. Returns {"marks": [(date, equity)], "turnover": avg share of names replaced per rebalance}."""
    by: dict[str, dict[str, dict]] = {}
    for r in rows:
        by.setdefault(r["date"], {})[r["symbol"]] = r
    dates = sorted(by)
    b = Book(capital, costs, tax, slip)
    marks: list[tuple[date, float]] = []
    for i, ds in enumerate(dates):
        d = date.fromisoformat(ds)
        rs = by[ds]
        pool = sorted((r for r in rs.values() if r["hard_ok"] and r["mom"] is not None and (pred is None or pred(r))), key=lambda r: -r["mom"])
        top = {r["symbol"] for r in pool[:n]}
        if i == 0:
            marks.append((d, b.value()))
        out = [s for s in b.pos if s not in top]
        for s in out:
            b.sell(s, d)
        new = [s for s in top if s not in b.pos]
        if b.pos or out:
            b.turnover.append(len(out) / max(len(out) + len(b.pos), 1))
        if new and b.cash > 0:
            each = b.cash / len(new)
            for s in new:
                b.buy(s, each, d)
            b.cash = 0.0 if b.cash > 0 else b.cash
        # month-end marks until the next as-of date
        last = {s: 1.0 for s in b.pos}
        base = {s: p["value"] for s, p in b.pos.items()}
        for k in (1, 2, 3):
            for s, p in b.pos.items():
                rel = rs[s]["path"][k - 1][0] if s in rs else None
                if rel:
                    last[s] = rel
                p["value"] = base[s] * last[s]
            marks.append((_month_end(d, k), b.value()))
    end = marks[-1][0]
    for s in list(b.pos):          # final liquidation: sell costs + tax
        b.sell(s, end)
    marks[-1] = (end, b.value())
    return {"marks": marks, "turnover": sum(b.turnover) / len(b.turnover) if b.turnover else 0.0}


def metrics(marks: list[tuple[date, float]], start: date | None = None) -> dict:
    ms = [(d, v) for d, v in marks if start is None or d >= start]
    v = [x for _d, x in ms]
    yrs = (len(ms) - 1) / 12
    peak, mdd = v[0], 0.0
    for x in v:
        peak = max(peak, x)
        mdd = min(mdd, x / peak - 1)
    w12 = min((v[i + 12] / v[i] - 1 for i in range(len(v) - 12)), default=None)
    return {"cagr": ((v[-1] / v[0]) ** (1 / yrs) - 1) * 100 if yrs > 0 and v[0] > 0 else None, "mdd": mdd * 100,
            "w12": None if w12 is None else w12 * 100, "years": yrs}


def index_marks(rows: list[dict], capital: float) -> list[tuple[date, float]]:
    """Nifty 500 month-end marks from the rows' index paths (monthly, same grid as the strategy)."""
    by: dict[str, float] = {}
    for r in rows:
        if r["date"] not in by and all(p[1] for p in r["path"]):
            by[r["date"]] = [p[1] for p in r["path"]]
    dates = sorted(by)
    eq, out = capital, [(date.fromisoformat(dates[0]), capital)]
    for ds in dates:
        d = date.fromisoformat(ds)
        for k in (1, 2, 3):
            out.append((_month_end(d, k), eq * by[ds][k - 1]))
        eq = eq * by[ds][2]
    return out


def index_after_tax(marks: list[tuple[date, float]], capital: float) -> list[tuple[date, float]]:
    out = list(marks)
    gain = out[-1][1] - capital
    out[-1] = (out[-1][0], out[-1][1] - (LTCG * max(0.0, gain - EXEMPT) if gain > 0 else 0.0))
    return out


# -- Nifty200 Momentum 30 from NSE's daily index file ------------------------------------------------------------
def _fetch_close(d: date) -> float | None:
    url = f"https://nsearchives.nseindia.com/content/indices/ind_close_all_{d:%d%m%Y}.csv"
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        raw = urllib.request.urlopen(req, timeout=25).read().decode("utf-8", "replace")
    except (urllib.error.URLError, OSError):
        return None
    for row in csv.reader(io.StringIO(raw)):
        if row and row[0].strip().lower() == MOM30_NAME and len(row) > 5:
            try:
                return float(row[5])
            except ValueError:
                return None
    return None


def mom30_marks(mark_dates: list[date]) -> dict[str, float]:
    p = data_path("index_mom30_marks.json")
    cache = json.loads(p.read_text(encoding="utf-8")) if p.is_file() else {}
    for t in mark_dates:
        if t < MOM30_FROM or t.isoformat() in cache:
            continue
        for back in range(7):               # month-end may be a holiday: last close on or before
            v = _fetch_close(t - timedelta(days=back))
            time.sleep(0.4)
            if v:
                cache[t.isoformat()] = v
                break
        p.write_text(json.dumps(cache), encoding="utf-8")
    return cache


# -- report ---------------------------------------------------------------------------------------------------------
def _f(x: float | None, pct: bool = True) -> str:
    return "n/a" if x is None else (f"{x:+.1f}%" if pct else f"{x:.1f}")


def run(rows: list[dict]) -> tuple[str, str]:
    """(full report, short Telegram summary)."""
    caps = (1_000_000, 10_000_000)
    base = index_marks(rows, 1.0)
    cache = mom30_marks([d for d, _v in base])
    mom30 = [(d, cache[d.isoformat()]) for d, _v in base if d.isoformat() in cache]
    full_start = base[0][0]
    out = [f"TEST-ONLY momentum portfolio after costs and tax. Rows: {len({r['date'] for r in rows})} quarterly "
           f"rebalances {base[0][0]}..{base[-1][0]} (month-end marks). Costs 0.2%/side, STCG 20%, LTCG 12.5% above "
           f"Rs 1.25 lakh, liquidated at the end.", ""]
    short = ["Momentum top-N after costs+tax (TEST-ONLY, alerts stay off)"]
    for label, start in (("FULL PERIOD", full_start), ("SINCE AUG 2020 (Nifty200 Momentum 30 exists)", MOM30_FROM)):
        yrs = metrics(base, start)["years"]
        out.append(f"== {label}: {start}..{base[-1][0]} ({yrs:.1f} yrs) ==")
        short.append(f"{label.split(' (')[0].title()} ({yrs:.1f}y): net CAGR / worst DD / worst 12m")
        for capital in caps:
            tag = f"Rs {capital / 100000:.0f} lakh" if capital < 10_000_000 else "Rs 1 crore"
            for n in (20, 30):
                g = metrics(simulate(rows, n, capital, False, False)["marks"], start)
                c = metrics(simulate(rows, n, capital, True, False)["marks"], start)
                sim = simulate(rows, n, capital, True, True)
                t = metrics(sim["marks"], start)
                out.append(f"  top {n}, {tag}: gross CAGR {_f(g['cagr'])} | after costs {_f(c['cagr'])} | NET (costs+tax) "
                           f"{_f(t['cagr'])}, worst drawdown {_f(t['mdd'])}, worst 12m {_f(t['w12'])}, turnover "
                           f"{sim['turnover'] * 100:.0f}% of names/quarter")
                short.append(f" top{n} {tag}: {_f(t['cagr'])} / {_f(t['mdd'])} / {_f(t['w12'])}")
        nb = metrics(base, start)
        nbt = metrics(index_after_tax(index_marks(rows, 1_000_000), 1_000_000), start)
        out.append(f"  Nifty 500 (price): CAGR {_f(nb['cagr'])}, worst drawdown {_f(nb['mdd'])}, worst 12m {_f(nb['w12'])}; "
                   f"after exit LTCG (Rs 10 lakh) CAGR {_f(nbt['cagr'])}")
        short.append(f" Nifty 500: {_f(nb['cagr'])} / {_f(nb['mdd'])} / {_f(nb['w12'])}")
        if start == MOM30_FROM:
            m = [(d, v) for d, v in mom30 if d >= start]
            if len(m) >= 13:
                mm = metrics(m)
                out.append(f"  Nifty200 Momentum 30 (price): CAGR {_f(mm['cagr'])}, worst drawdown {_f(mm['mdd'])}, "
                           f"worst 12m {_f(mm['w12'])} ({len(m)} month-end marks)")
                short.append(f" Nifty200 Mom30: {_f(mm['cagr'])} / {_f(mm['mdd'])} / {_f(mm['w12'])}")
            else:
                out.append("  Nifty200 Momentum 30: NSE data not available")
                short.append(" Nifty200 Mom30: no data")
        else:
            out.append("  Nifty200 Momentum 30: not in NSE's index file before Aug 2020")
        out.append("")
    short.append("No slippage/impact modelled (small caps), price indices without dividends. Full text: alt_costs_report.txt on the VM.")
    return "\n".join(out), "\n".join(short)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    rows = [json.loads(line) for line in open(data_path("alt_backtest_rows_IN.jsonl"), encoding="utf-8")]
    text, short = run(rows)
    data_path("alt_costs_report.txt").write_text(text, encoding="utf-8")
    print(text)
    if "--send" in sys.argv:
        from . import growth_job
        growth_job.send(short, "alt_costs_summary", False)


if __name__ == "__main__":
    main()
