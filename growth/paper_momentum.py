"""PAPER momentum portfolio (virtual money, no orders). Rules fixed as stress-tested (alt_stress "both", top 30):

- Universe on the rebalance date: the backtest's screen and hard filters (alt_backtest.screen_row / hard_filters) plus
  median traded value >= Rs 5 Cr and market cap >= Rs 2,000 Cr. Top 30 by 12-1 momentum.
- Rebalance on the backtest's dates (last day of Feb / May / Aug / Nov). Names that stay are left alone; names that
  left are sold and the cash is split equally across the new names (alt_costs.Book, as tested).
- Net of 0.2% costs + 0.5% slippage per side and STCG / LTCG on realised gains. Marked every trading day against the
  Nifty 500 and Nifty200 Momentum 30 (price indices).

Two portfolios side by side: "original" (the tested rules) and "clean" (same rules, but each rebalance skips stocks
on ASM/GSM or trade-to-trade (BE/BZ) and takes the next names until 30).

The job (cron, mornings) brings prices up to yesterday, rebalances when a date has passed, marks the new days and
sends Telegram (private chat only): one message per rebalance, one performance line per month. The first run starts
the portfolio at the last close. State: PAPER_STATE_FILE (read by /momentum).

    python -m growth.paper_momentum [--dry-run]     # dry run: nothing is sent, the state file is not written
"""

from __future__ import annotations

import html
import json
import logging
import os
import sys
import traceback
from datetime import date, timedelta
from pathlib import Path

from . import alt_backtest, alt_costs, alt_stress, metrics, pipeline, pit_universe, store, validate
from .config import data_path, load_config, now_ist
from .fetch import FetchError, GrowthFetcher
from .sources import nse

logger = logging.getLogger("growth.paper")
LABEL = "📝 PAPER PORTFOLIO — not a recommendation"
N, CAPITAL, SLIP = alt_stress.N, alt_stress.CAPITAL, 0.005
BOTH = dict(alt_stress.FLOORS)["both"]
MOM30 = "Nifty200 Momentum 30"
MAX_FETCH_FAILURES = 10


def state_file() -> Path:
    return Path(os.getenv("PAPER_STATE_FILE") or data_path("paper_momentum.json"))


def load_state() -> dict | None:
    p = state_file()
    return json.loads(p.read_text(encoding="utf-8")) if p.is_file() else None


def save_state(st: dict) -> None:
    p = state_file()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(st), encoding="utf-8")
    tmp.replace(p)


def next_rebalance(cfg: dict, after: date) -> date:
    ends = [date(y + (mo == 12), mo % 12 + 1, 1) - timedelta(days=1)
            for y in (after.year, after.year + 1) for mo in sorted(cfg["backtest"]["rebalance_months"])]
    return next(d for d in ends if d > after)


def _lists(f: GrowthFetcher, cfg: dict) -> dict:
    """NSE lists with every series the price files hold (BE / BZ trade-to-trade too), not only the live scanner's EQ."""
    every = {**cfg["universe"]["IN"], "series": list(nse.EQ_SERIES)}
    return pipeline.lists_in(f, {**cfg, "universe": {**cfg["universe"], "IN": every}})


# -- warning tags (information only: the picking rules never read them) ---------------------------------------------
TAG_KEY = ("⚠️T2T = trade-to-trade (BE/BZ), ⚠️ASM/GSM = exchange surveillance, ⚠️data = filing-data warning. "
           "Information only.")


def tag(st: dict, f: GrowthFetcher, cfg: dict) -> None:
    """st["tags"] = {held symbol: warnings}. A list that cannot be fetched is reported, never fails the job."""
    try:
        lists = _lists(f, cfg)
    except FetchError as exc:
        logger.warning("tags: NSE list unavailable: %s", exc)
        lists = {"companies": [], "surveillance": None}
    series = {c["symbol"]: c["series"] for c in lists["companies"]}
    surv = lists["surveillance"]
    out = {}
    for s in {*st["pos"], *st["clean"]["pos"]}:
        t = []
        if series.get(s) in ("BE", "BZ"):
            t.append("⚠️T2T")
        if surv and s in surv:
            t.append("⚠️ASM/GSM")
        if validate.blocking((store.load_facts("IN", s) or {}).get("checks") or []):
            t.append("⚠️data")
        out[s] = " ".join(t)
    st["tags"], st["tags_missing"] = out, [n for n, miss in (("T2T", not series), ("ASM/GSM", surv is None)) if miss]


def _tagged(st: dict, sym: str) -> str:
    return f"{html.escape(sym)} {st.get('tags', {}).get(sym, '')}".rstrip()


def _tag_lines(st: dict) -> list[str]:
    missing = st.get("tags_missing")
    return ["", TAG_KEY] + ([f"Not checked (NSE list unavailable): {', '.join(missing)}"] if missing else [])


def not_clean(f: GrowthFetcher, cfg: dict) -> set[str]:
    """Symbols the "clean" portfolio skips today: BE / BZ series or on ASM / GSM. No list, no rebalance (retried
    next run): an unfiltered list must never be taken for the clean one."""
    lists = _lists(f, cfg)
    if not lists["surveillance"]:
        raise RuntimeError("ASM/GSM list unavailable: rebalance postponed to the next run")
    return lists["surveillance"] | {c["symbol"] for c in lists["companies"] if c["series"] in ("BE", "BZ")}


# -- selection ----------------------------------------------------------------------------------------------------
def select(f: GrowthFetcher, cfg: dict, d: date, today: date, budget: pipeline.Budget,
           skip: set[str] = frozenset()) -> list[str]:
    """Top N of the "both" universe on d. Stocks are tried in momentum order, so filings are refreshed only for the
    ones that can make the list."""
    lists = _lists(f, cfg)
    comps = {c["symbol"]: c for c in lists["companies"]}
    ranked = []
    for sym in comps:
        px = store.load_prices("IN", sym, d)
        if not pit_universe.screen_on(px, d, cfg):
            continue
        mom = alt_backtest.momentum_12_1(store.load_prices("IN", sym, d, adjusted=True), d)
        if mom is not None:
            ranked.append((mom, sym))
    ranked.sort(key=lambda x: (-x[0], x[1]))
    manual, picks, failures = pipeline.load_manual(), [], 0
    for _mom, sym in ranked:
        if len(picks) == N:
            break
        if sym in skip:
            continue
        if not budget.ok(reserve=400):
            raise RuntimeError(f"selection stopped: {budget.stopped}")
        try:
            facts = pipeline.refresh_in(f, cfg, comps[sym], lists["sectors"].get(sym), today, budget, pit=True)
        except FetchError as exc:
            facts = store.load_facts("IN", sym)
            if "404" not in str(exc):
                failures += 1
                logger.warning("filings %s: %s", sym, exc)
            if failures > MAX_FETCH_FAILURES:
                raise RuntimeError(f"selection stopped: {failures} filing fetches failed") from exc
        if not pit_universe.usable(facts) or facts.get("status") in ("excluded", "new"):
            continue
        row = alt_backtest.screen_row(facts, d, manual, cfg)
        if not row:
            continue
        v, m = row
        if alt_backtest.hard_filters(v, m) and BOTH({"liq": m.get("liquidity"), "mcap": m.get("mcap")}):
            picks.append(sym)
    if not picks:
        raise RuntimeError(f"no eligible stock on {d} ({len(ranked)} screened)")
    return picks


# -- portfolio ----------------------------------------------------------------------------------------------------
def _ratio(sym: str, entry: str, d: date) -> float:
    """Split/bonus-adjusted price change from the entry date to d (a stock that stopped trading keeps its last)."""
    adj = store.load_prices("IN", sym, d, adjusted=True)
    p0, p1 = alt_backtest._px_at(adj, date.fromisoformat(entry)), alt_backtest._px_at(adj, d)
    return p1 / p0 if p0 and p1 else 1.0


def _book(st: dict, d: date) -> alt_costs.Book:
    b = alt_costs.Book(st["cash"], True, True, SLIP)
    b.gains = {int(k): list(v) for k, v in st["gains"].items()}
    for s, p in st["pos"].items():
        b.pos[s] = {"value": p["base"] * _ratio(s, p["entry"], d), "basis": p["basis"],
                    "entry": date.fromisoformat(p["entry"])}
    return b


def value(st: dict, d: date) -> float:
    return _book(st, d).value()


def rebalance(st: dict, picks: list[str], d: date) -> tuple[list[str], list[str]]:
    """Apply the tested trade rule at d's closes. Returns (bought, sold)."""
    b = _book(st, d)
    top = set(picks)
    out = sorted(s for s in b.pos if s not in top)
    for s in out:
        b.sell(s, d)
    new = [s for s in picks if s not in b.pos]
    pos = {s: st["pos"][s] for s in b.pos}
    if new and b.cash > 0:
        each = b.cash / len(new)
        for s in new:
            b.buy(s, each, d)
            pos[s] = {"base": b.pos[s]["value"], "basis": each, "entry": d.isoformat()}
        b.cash = 0.0
    st.update({"pos": pos, "cash": b.cash, "gains": {str(k): v for k, v in b.gains.items()},
               "last_rebalance": d.isoformat()})
    return new, out


# -- benchmarks / marks --------------------------------------------------------------------------------------------
def _mom30_close(f: GrowthFetcher, cfg: dict, d: date) -> float | None:
    try:
        t = f.get(cfg["sources"]["nse"]["index_close"].format(dmy=d.strftime("%d%m%Y")), nse.SRC, "filings")
    except FetchError:
        return None
    return nse.parse_index_close(t, MOM30)


def mark(st: dict, f: GrowthFetcher, cfg: dict, d: date) -> None:
    ix = store.load_prices("IN", pipeline.INDEX, d)
    m = {"date": d.isoformat(), "value": value(st, d), "clean": value(st["clean"], d), "n500": alt_backtest._px_at(ix, d),
         "m30": _mom30_close(f, cfg, d)}
    st["marks"] = [x for x in st["marks"] if x["date"] != m["date"]] + [m]


# -- messages ------------------------------------------------------------------------------------------------------
def _pct(x: float | None) -> str:
    return "n/a" if x is None else f"{x:+.1f}%"


def _ret(marks: list[dict], key: str, base: float | None = None) -> float | None:
    """Return over `marks` of one series, from `base` (default: its first value)."""
    v = [x[key] for x in marks if x.get(key)]
    base = base or (v[0] if v else None)
    return (v[-1] / base - 1) * 100 if v and base else None


def _line(marks: list[dict], base: float | None) -> str:
    """original vs clean vs the two indices over `marks` (portfolios from `base`, default the first value)."""
    return (f"original {_pct(_ret(marks, 'value', base))} | clean {_pct(_ret(marks, 'clean', base))} | "
            f"Nifty 500 {_pct(_ret(marks, 'n500'))} | {MOM30} {_pct(_ret(marks, 'm30'))}")


def _since_start(st: dict) -> str:
    return f"Since {st['start']}: {_line(st['marks'], CAPITAL)}"


def worst_drawdown(marks: list[dict], key: str = "value") -> float:
    peak, worst = float(CAPITAL), 0.0
    for x in marks:
        peak = max(peak, x[key])
        worst = min(worst, x[key] / peak - 1)
    return worst * 100


def _names_block(st: dict, title: str, picks: list[str], new: list[str], out: list[str], first: bool) -> list[str]:
    lines = ["", title, *[f"{i}. {_tagged(st, s)}" + (" 🆕" if s in new and not first else "")
                          for i, s in enumerate(picks, 1)]]
    if not first:
        lines += [f"In ({len(new)}): {html.escape(', '.join(new)) or 'none'}",
                  f"Out ({len(out)}): {html.escape(', '.join(out)) or 'none'}"]
    return lines


def rebalance_message(st: dict, original: tuple, clean: tuple, d: date, first: bool) -> str:
    """original / clean: (picks, bought, sold)."""
    lines = [LABEL, f"{'Start' if first else 'Rebalance'} — closes of {d}",
             f"Virtual value: original ₹{value(st, d):,.0f} | clean ₹{value(st['clean'], d):,.0f}"]
    lines += _names_block(st, f"ORIGINAL — top {len(original[0])} by 12-1 momentum:", *original, first)
    lines += _names_block(st, f"CLEAN — top {len(clean[0])}, skipping ASM/GSM and T2T:", *clean, first)
    lines += _tag_lines(st)
    return "\n".join(lines)


def monthly_message(st: dict, month: str) -> str:
    mk = [x for x in st["marks"] if x["date"][:7] <= month]
    before = [x for x in mk if x["date"][:7] < month]
    span = before[-1:] + [x for x in mk if x["date"][:7] == month]
    return "\n".join([LABEL, f"{month}: {_line(span, None if before else CAPITAL)}", _since_start({**st, "marks": mk})])


def _holdings(st: dict, title: str, pos: dict) -> list[str]:
    held = []
    for s, p in pos.items():
        cur = p.get("now")
        held.append((None if cur is None else (cur / p["basis"] - 1) * 100, s, p["entry"]))
    held.sort(key=lambda x: -(x[0] or 0))
    return ["", f"{title} ({len(held)}), return since bought, after buy costs:",
            *[f"{_tagged(st, s)} {_pct(r)} (since {e})" for r, s, e in held]]


def status(st: dict | None) -> str:
    """/momentum reply."""
    if not st or not st.get("marks"):
        return f"{LABEL}\nNot started yet."
    last = st["marks"][-1]
    lines = [LABEL, f"As of {last['date']}: original ₹{last['value']:,.0f} | clean ₹{last['clean']:,.0f} "
             f"(start ₹{CAPITAL:,.0f} each)", _since_start(st),
             f"Worst drawdown so far: original {worst_drawdown(st['marks']):.1f}% | "
             f"clean {worst_drawdown(st['marks'], 'clean'):.1f}%",
             f"Next rebalance: {st['next_rebalance']}"]
    lines += _holdings(st, "ORIGINAL", st["pos"])
    lines += _holdings(st, "CLEAN (no ASM/GSM or T2T at rebalance)", st["clean"]["pos"])
    lines += _tag_lines(st)
    lines += ["", "Net of costs, 0.5% slippage and tax on realised gains; indices are price only."]
    return "\n".join(lines)


# -- job -----------------------------------------------------------------------------------------------------------
def _complete_to(d: date) -> bool:
    """Every weekday of the 10 days up to d is stored (or a known holiday): no gap before a rebalance."""
    done = store.done_days("IN")
    days = (d - timedelta(days=k) for k in range(10))
    return all(x.isoformat() in done for x in days if x.weekday() < 5)


def advance(st: dict | None, f: GrowthFetcher, cfg: dict, today: date, budget: pipeline.Budget) -> dict:
    """Start the portfolio, or bring it up to the last stored day: rebalances due, daily marks, messages queued."""
    days = [d for d in store.trading_days("IN") if d < today.isoformat()]
    if not days:
        raise RuntimeError("no stored prices")
    last = date.fromisoformat(days[-1])
    if (today - last).days > 6:
        raise RuntimeError(f"prices are stale (last day {last})")

    def do_rebalance(d: date, first: bool = False) -> None:
        if not _complete_to(d):
            raise RuntimeError(f"price days missing before {d}")
        skip = not_clean(f, cfg)
        picks = select(f, cfg, d, today, budget)
        new, out = rebalance(st, picks, d)
        cpicks = select(f, cfg, d, today, budget, skip=skip)
        cnew, cout = rebalance(st["clean"], cpicks, d)
        st["next_rebalance"] = next_rebalance(cfg, d).isoformat()
        tag(st, f, cfg)
        st["outbox"].append([f"paper_rebalance_{d}", rebalance_message(st, (picks, new, out), (cpicks, cnew, cout), d, first)])

    if st is None:
        st = {"start": last.isoformat(), "cash": float(CAPITAL), "gains": {}, "pos": {}, "marks": [], "outbox": [],
              "clean": {"cash": float(CAPITAL), "gains": {}, "pos": {}},
              "month_done": (last.replace(day=1) - timedelta(days=1)).strftime("%Y-%m")}
        do_rebalance(last, first=True)
        mark(st, f, cfg, last)
        if not (st["marks"][0]["n500"] and st["marks"][0]["m30"]):
            raise RuntimeError(f"index closes missing on {last}")
    else:
        done = st["marks"][-1]["date"]
        for d in (date.fromisoformat(x) for x in days if x > done):
            while date.fromisoformat(st["next_rebalance"]) < d:
                do_rebalance(date.fromisoformat(st["next_rebalance"]))
            if st["next_rebalance"] == d.isoformat():
                do_rebalance(d)
            mark(st, f, cfg, d)
        due = date.fromisoformat(st["next_rebalance"])
        if due < today:                     # the date fell on a weekend / holiday after the last trading day
            do_rebalance(due)
            mark(st, f, cfg, last)
    tag(st, f, cfg)
    for book in (st, st["clean"]):
        for s, p in book["pos"].items():
            p["now"] = p["base"] * _ratio(s, p["entry"], last)
    prev = [x["date"][:7] for x in st["marks"] if x["date"][:7] < today.strftime("%Y-%m")]
    if prev and prev[-1] > st["month_done"]:
        st["outbox"].append([f"paper_month_{prev[-1]}", monthly_message(st, prev[-1])])
        st["month_done"] = prev[-1]
    return st


def run(dry_run: bool) -> None:
    from . import growth_job
    cfg, today = load_config(), now_ist().date()
    budget = pipeline.Budget(5000, cfg["limits"]["memory_soft_mb"])
    f = GrowthFetcher(cfg, data_path("cache", "x").parent)
    f.deadline = budget.end
    short = {**cfg, "limits": {**cfg["limits"], "price_backfill_days_in": 45}}
    print("prices:", pipeline.update_prices_in(f, short, today, budget))
    print("corporate actions:", pipeline.update_corp_actions(f, cfg, today, budget, start=today - timedelta(days=62)))
    st = advance(load_state(), f, cfg, today, budget)
    if not dry_run:
        save_state(st)
    for msg_id, text in list(st["outbox"]):
        if growth_job.send(text, msg_id, dry_run) and not dry_run:
            st["outbox"] = [m for m in st["outbox"] if m[0] != msg_id]
            save_state(st)
    if dry_run:
        print(f"\n----- /momentum -----\n{status(st)}")


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    dry = "--dry-run" in (sys.argv[1:] if argv is None else argv)
    try:
        run(dry)
    except Exception as exc:
        traceback.print_exc()
        from . import growth_job
        growth_job.send(f"{LABEL}\n⚠️ Paper portfolio job FAILED: {html.escape(f'{type(exc).__name__}: {exc}')[:300]}",
                        "paper_failed", dry)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
