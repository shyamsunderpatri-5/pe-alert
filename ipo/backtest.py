"""Backtest + calibration over the last 2–3 years of mainboard IPOs.

Dataset: investorgain GMP tracker (last GMP, listing open/close) + NSE consolidated final-day subscription and BRLMs.
Output: a report and a PROPOSED calibration. Nothing is applied until the user approves it (--approve-calibration / /ipo approve).
"""

from __future__ import annotations

import json
import logging
import shutil
from datetime import date, timedelta
from statistics import mean, median

from . import rules
from .config import data_path
from .models import norm_name
from .state import verdict_gmp_log
from .fetch import Fetcher, FetchError
from .scoring import bucket_label
from .sources import investorgain, nse

logger = logging.getLogger("ipo.backtest")


def _row_key(r: dict) -> str:
    return f"{r.get('symbol') or r['name']}|{r['listing_date']}"


def close_day(listing: date) -> date:
    """Bidding close day under T+3: three weekdays before listing (exchange holidays ignored — may be a day off)."""
    d, n = listing, 0
    while n < 3:
        d -= timedelta(days=1)
        if d.weekday() < 5:
            n += 1
    return d


def gmp_timing(trend: list[list], listing_iso: str, issue: float) -> dict:
    """From the dated GMP history: GMP at bidding close (what the 2:30 PM verdict sees), the evening before
    listing, and on listing day itself (the tracker's 'last GMP' — may include listing-morning information)."""
    close_iso = close_day(date.fromisoformat(listing_iso)).isoformat()
    at_close = next((g for d, g in trend if d <= close_iso), None)       # trend is newest first
    eve = next((g for d, g in trend if d < listing_iso), None)
    on_day = next((g for d, g in trend if d == listing_iso), None)
    pct = (lambda g: round(g / issue * 100, 2) if g is not None and issue else None)
    return {"gmp_timing": True, "gmp_close": at_close, "gmp_close_pct": pct(at_close), "gmp_eve": eve,
            "gmp_eve_pct": pct(eve), "gmp_listing_day": on_day, "close_day": close_iso}


def _timing(f: Fetcher, cfg: dict, r: dict) -> dict:
    if not r.get("gmp_path"):
        return {"gmp_timing": True}
    try:
        trend = investorgain.trend(f, cfg, r["gmp_path"], date.fromisoformat(r["listing_date"]), ttl="nse_history")
    except FetchError:
        return {"gmp_timing": True}
    return gmp_timing(trend, r["listing_date"], r["issue_price"])


def build_dataset(f: Fetcher, cfg: dict, today: date, years: int = 3) -> list[dict]:
    """One IPO at a time, each finished row appended to a checkpoint file (JSONL) at once.

    A crash, a kill or a reboot loses at most the IPO being fetched: the next run skips every row already in the
    checkpoint (a later line for the same IPO replaces an earlier one). Only the small list of IPOs to do and the
    finished rows are held in memory.
    """
    ckpt = data_path("backtest_progress.jsonl")
    done: dict[str, dict] = {}
    if ckpt.is_file():
        for line in ckpt.read_text(encoding="utf-8").splitlines():
            try:
                r = json.loads(line)
                done[r["_key"]] = r
            except (ValueError, KeyError):
                continue  # a half-written last line from a crash
    todo: list[dict] = []
    upgrade: list[dict] = []  # rows saved before the dated GMP history was collected
    for y in range(today.year - years + 1, today.year + 1):
        ttl = "investorgain" if y == today.year else "nse_history"
        try:
            rows = investorgain.tracker(f, cfg, y, ttl)
        except FetchError as exc:
            logger.warning("tracker %s unavailable: %s", y, exc)
            continue
        for r in rows:
            if not (r["board"] == "mainboard" and r["listing_open"] and r["issue_price"]
                    and date.fromisoformat(r["listing_date"]) < today):
                continue
            k = _row_key(r)
            if k not in done:
                todo.append(r)
            elif not done[k].get("gmp_timing"):
                upgrade.append({**done[k], "gmp_path": r.get("gmp_path")})
        del rows
    logger.info("backtest dataset: %d done before, %d to fetch, %d to add GMP history", len(done), len(todo), len(upgrade))
    with open(ckpt, "a", encoding="utf-8") as out:
        for i, r in enumerate(upgrade, 1):
            rec = {**r, **_timing(f, cfg, r)}
            out.write(json.dumps(rec, ensure_ascii=False) + "\n")
            out.flush()
            done[rec["_key"]] = rec
            if i % 25 == 0 or i == len(upgrade):
                logger.info("backtest GMP history: %d/%d", i, len(upgrade))
        for i, r in enumerate(todo, 1):
            rec = {**r, "_key": _row_key(r),
                   "gmp_pct": round(r["last_gmp"] / r["issue_price"] * 100, 2) if r["last_gmp"] is not None else None,
                   "listing_gain": round((r["listing_open"] / r["issue_price"] - 1) * 100, 2),
                   "close_gain": round((r["listing_close"] / r["issue_price"] - 1) * 100, 2) if r["listing_close"] else None,
                   "brlms": []}
            if r["symbol"]:
                try:
                    cat = nse.category(f, cfg, r["symbol"], ttl="nse_history")
                    for k in ("qib", "nii", "bnii", "snii", "retail", "total"):
                        rec[k] = cat["times"].get(k)
                except FetchError:
                    pass
                try:
                    rec["brlms"] = nse.detail(f, cfg, r["symbol"], "EQ", ttl="nse_history").get("brlms", [])
                except FetchError:
                    pass
            rec.update(_timing(f, cfg, r))
            out.write(json.dumps(rec, ensure_ascii=False) + "\n")
            out.flush()
            done[rec["_key"]] = rec
            if i % 25 == 0 or i == len(todo):
                logger.info("backtest dataset: %d/%d fetched (%d total)", i, len(todo), len(done))
    rows = list(done.values())
    data_path("backtest_dataset.json").write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
    return rows


def _stats(gains: list[float]) -> dict:
    losses = [g for g in gains if g <= 0]
    return {"n": len(gains), "hit_rate": round(100 * sum(g > 0 for g in gains) / len(gains), 1),
            "avg_gain": round(mean(gains), 2), "median_gain": round(median(gains), 2), "worst": round(min(gains), 2),
            "best": round(max(gains), 2), "avg_loss_pct": round(mean(losses), 2) if losses else None}


def _rank(xs: list[float]) -> list[float]:
    order = sorted(range(len(xs)), key=lambda i: xs[i])
    ranks = [0.0] * len(xs)
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and xs[order[j + 1]] == xs[order[i]]:
            j += 1
        for k in range(i, j + 1):
            ranks[order[k]] = (i + j) / 2 + 1
        i = j + 1
    return ranks


def spearman(xs: list[float], ys: list[float]) -> float | None:
    if len(xs) < 5:
        return None
    rx, ry = _rank(xs), _rank(ys)
    mx, my = mean(rx), mean(ry)
    num = sum((a - mx) * (b - my) for a, b in zip(rx, ry))
    den = (sum((a - mx) ** 2 for a in rx) * sum((b - my) ** 2 for b in ry)) ** 0.5
    return round(num / den, 3) if den else None


def _quantile(xs: list[float], q: float) -> float:
    s = sorted(xs)
    pos = (len(s) - 1) * q
    lo, hi = int(pos), min(int(pos) + 1, len(s) - 1)
    return s[lo] + (s[hi] - s[lo]) * (pos - lo)


def _vt_gmp(r: dict, logged: dict) -> tuple[float | None, str | None]:
    """GMP as seen at the 2:30 PM verdict: our own log when we have it, else the history's close-day value."""
    own = logged.get(r.get("symbol") or "") or logged.get(norm_name(r["name"]))
    if own and own.get("pct") is not None:
        return own["pct"], "logged"
    if r.get("gmp_close_pct") is not None:
        return r["gmp_close_pct"], "history"
    if r.get("gmp_eve_pct") is not None:  # free history shows only the last 3 days: the evening before listing
        return r["gmp_eve_pct"], "eve"
    return None, None


def _edges_labels(edges: list[float]) -> list[str]:
    return [bucket_label((lo + hi) / 2 if hi < 1000 else lo, edges) for lo, hi in zip(edges, edges[1:])]


def _haircut(pairs: list[tuple[float, float]], nmin: int) -> dict | None:
    ratios = [gain / g for g, gain in pairs if g is not None and g >= 5]
    if len(ratios) < nmin:
        return {"n": len(ratios)} if ratios else None
    return {"base": round(1 - median(ratios), 3), "low": round(1 - _quantile(ratios, 0.25), 3),
            "high": round(1 - _quantile(ratios, 0.75), 3), "n": len(ratios)}


def calibrate(rows: list[dict], cfg: dict, today: date) -> dict:
    p = cfg["prediction"]
    nmin = p["min_bucket_n"]
    logged = verdict_gmp_log()
    for r in rows:
        r["gmp_vt_pct"], r["gmp_vt_src"] = _vt_gmp(r, logged)
    qlabels, glabels = _edges_labels(p["qib_buckets"]), _edges_labels(p["gmp_buckets"])
    groups: dict = {"qib": {k: [] for k in qlabels}, "gmp": {k: [] for k in glabels},
                    "joint": {f"{q}|{g}": [] for q in qlabels for g in glabels}}
    for r in rows:
        g = r["listing_gain"]
        qb = bucket_label(r["qib"], p["qib_buckets"]) if r.get("qib") is not None else None
        gb = bucket_label(r["gmp_vt_pct"], p["gmp_buckets"]) if r.get("gmp_vt_pct") is not None else None
        if qb:
            groups["qib"][qb].append(g)
        if gb:
            groups["gmp"][gb].append(g)
        if qb and gb:
            groups["joint"][f"{qb}|{gb}"].append(g)
    buckets: dict = {"qib": {}, "gmp": {}, "joint": {}}
    for kind, grp in groups.items():
        for k, gains in grp.items():
            buckets[kind][k] = {**_stats(gains), "used": len(gains) >= nmin} if gains else {"n": 0, "used": False}

    # GMP haircut: how much of the verdict-time GMP showed up at the listing open
    haircut = _haircut([(r["gmp_vt_pct"], r["listing_gain"]) for r in rows], nmin)
    if haircut and "base" not in haircut:
        haircut = None
    haircut_last = _haircut([(r.get("gmp_pct"), r["listing_gain"]) for r in rows], nmin)

    # Look-ahead check: does the tracker's "last GMP" (dated listing day) differ from the evening before?
    both = [r for r in rows if r.get("gmp_listing_day") is not None and r.get("gmp_eve") is not None]
    moved = [r for r in both if r["gmp_listing_day"] != r["gmp_eve"]]
    lookahead = {"n": len(both), "changed": len(moved),
                 "tracker_is_listing_day_value": sum(1 for r in rows if r.get("gmp_listing_day") is not None
                                                     and r.get("last_gmp") == r["gmp_listing_day"]),
                 "with_listing_day_value": sum(1 for r in rows if r.get("gmp_listing_day") is not None),
                 "avg_abs_move_pct": round(mean(abs(r["gmp_listing_day"] - r["gmp_eve"]) / r["issue_price"] * 100
                                                for r in moved), 2) if moved else 0.0,
                 "examples": [f"{r['name']} ₹{r['gmp_eve']:g}→₹{r['gmp_listing_day']:g}" for r in moved[:5]]}

    corr = {}
    for sig in ("qib", "nii", "retail", "total", "gmp_vt_pct", "gmp_pct"):
        pairs = [(r[sig], r["listing_gain"]) for r in rows if r.get(sig) is not None]
        corr[sig] = {"rho": spearman([a for a, _ in pairs], [b for _, b in pairs]), "n": len(pairs)}

    # Proposed listing weights: default weight scaled by how strongly the signal tracked listing return.
    # GMP uses the verdict-time value (the last GMP may contain listing-morning information).
    sig_rule = {"qib": "R20", "nii": "R21", "retail": "R22", "total": "R23", "gmp_vt_pct": "R24"}
    cur = dict(cfg["weights"]["listing"])
    rhos = {sig_rule[s]: abs(v["rho"]) for s, v in corr.items() if s in sig_rule and v["rho"] is not None and v["n"] >= nmin}
    proposed = dict(cur)
    if rhos:
        avg = mean(rhos.values()) or 1
        for rid, rho in rhos.items():
            proposed[rid] = round(min(4.0, max(0.25, cur[rid] * rho / avg)), 2)
        if "R24" in rhos:
            proposed["R26"] = round(min(4.0, max(0.25, cur["R26"] * rhos["R24"] / avg)), 2)

    by_year = {}
    for y in sorted({r["listing_date"][:4] for r in rows}):
        yr = [r for r in rows if r["listing_date"][:4] == y]
        h = _haircut([(r["gmp_vt_pct"], r["listing_gain"]) for r in yr], nmin)
        by_year[y] = {**_stats([r["listing_gain"] for r in yr]),
                      "with_qib": sum(r.get("qib") is not None for r in yr),
                      "with_vt_gmp": sum(r["gmp_vt_pct"] is not None for r in yr), "haircut": h}

    # BRLM track record (data, used by rule R18)
    brlm: dict = {}
    for r in rows:
        for b in r.get("brlms") or []:
            brlm.setdefault(rules.brlm_key(b), []).append(r["listing_gain"])
    brlm_stats = {k: {"n": len(v), "avg_gain": round(mean(v), 2), "below_pct": round(100 * sum(x < 0 for x in v) / len(v), 1)}
                  for k, v in brlm.items()}
    data_path("brlm_stats.json").write_text(json.dumps(brlm_stats, indent=1), encoding="utf-8")

    all_gains = [r["listing_gain"] for r in rows]
    cal = {"date": today.isoformat(), "n": len(rows), "overall": _stats(all_gains) if all_gains else {},
           "buckets": {k: {kk: vv for kk, vv in v.items() if vv["used"]} for k, v in buckets.items()},
           "all_buckets": buckets, "haircut": haircut, "haircut_last_gmp": haircut_last, "correlations": corr,
           "by_year": by_year, "lookahead": lookahead,
           "gmp_basis": {"logged": sum(r["gmp_vt_src"] == "logged" for r in rows),
                         "history": sum(r["gmp_vt_src"] == "history" for r in rows),
                         "eve": sum(r["gmp_vt_src"] == "eve" for r in rows),
                         "none": sum(r["gmp_vt_src"] is None for r in rows)},
           "weights": {"listing": proposed}, "current_weights": {"listing": cur},
           "not_measured": ["issue P/E vs peers (no free history of peer P/E at IPO time)", "market mood at IPO time"]}
    data_path("calibration", "proposed_calibration.json").write_text(json.dumps(cal, indent=1), encoding="utf-8")
    report = render_report(cal, cfg)
    data_path("calibration", f"report_{today.isoformat()}.md").write_text(report, encoding="utf-8")
    return cal


def render_report(cal: dict, cfg: dict) -> str:
    nmin = cfg["prediction"]["min_bucket_n"]
    L = [f"# IPO backtest calibration — {cal['date']}", "",
         f"Mainboard IPOs with listing data: **{cal['n']}**"]
    o = cal.get("overall") or {}
    if o:
        L.append(f"Overall: {o['hit_rate']}% listed above issue, avg listing gain {o['avg_gain']}%, "
                 f"median {o['median_gain']}%, worst {o['worst']}%")
    gb = cal.get("gmp_basis")
    if gb:
        L.append(f"GMP used (no listing-morning information): {gb['logged']} from our own 2:30 PM verdict log, "
                 f"{gb['history']} at bidding close from the dated GMP history, {gb.get('eve', 0)} from the evening "
                 f"before listing, {gb['none']} without GMP.")
        if gb.get("eve"):
            L.append("Free GMP history shows only the last 3 days of each IPO (the full history is a paid product), "
                     "so most past IPOs use the evening-before-listing GMP. That is 2–3 days later than the 2:30 PM "
                     "verdict, so the haircut below is likely somewhat too small for verdict-time GMP. Our own log "
                     "replaces it as live verdicts accumulate.")
    L += ["", "## By year", "", "| year | n | n with QIB | n with GMP | above issue | avg gain | median | worst | haircut (n) |",
          "|---|---|---|---|---|---|---|---|---|"]
    for y, s in (cal.get("by_year") or {}).items():
        h = s.get("haircut") or {}
        hc = f"{h['base'] * 100:.0f}% ({h['n']})" if "base" in h else f"too few ({h.get('n', 0)})"
        L.append(f"| {y} | {s['n']} | {s['with_qib']} | {s['with_vt_gmp']} | {s['hit_rate']}% | {s['avg_gain']}% | "
                 f"{s['median_gain']}% | {s['worst']}% | {hc} |")
    for kind, title in (("qib", "By final-day QIB subscription (x)"), ("gmp", "By verdict-time GMP, else the evening before listing (% of issue)"),
                        ("joint", "By QIB × GMP (all combinations, including empty ones)")):
        L += ["", f"## {title}", "", "| bucket | n | above issue | avg gain | median | worst | used |", "|---|---|---|---|---|---|---|"]
        for k, s in cal["all_buckets"][kind].items():
            if not s["n"]:
                L.append(f"| {k} | 0 | – | – | – | – | no (n<{nmin}) |")
                continue
            L.append(f"| {k} | {s['n']} | {s['hit_rate']}% | {s['avg_gain']}% | {s['median_gain']}% | {s['worst']}% | "
                     f"{'yes' if s['used'] else f'no (n<{nmin})'} |")
    h, hl = cal.get("haircut"), cal.get("haircut_last_gmp") or {}
    L += ["", "## GMP haircut (listing gain ÷ GMP used above, IPOs with GMP ≥ 5%)", ""]
    if h:
        L.append(f"n={h['n']}: base haircut {h['base'] * 100:.0f}% (median), range {h['high'] * 100:.0f}% (75th pct) "
                 f"to {h['low'] * 100:.0f}% (25th pct). Default in use until approved: {cfg['prediction']['default_haircut'] * 100:.0f}%.")
    else:
        L.append(f"Not enough IPOs (need {nmin}); default haircut stays.")
    if "base" in hl:
        L.append(f"For comparison, measured on the tracker's last GMP: {hl['base'] * 100:.0f}% (n={hl['n']}) — "
                 "not used, see the look-ahead check below.")
    la = cal.get("lookahead")
    if la:
        L += ["", "## Look-ahead check: was the historical 'last GMP' updated on listing morning?", "",
              f"- The tracker's last GMP equals the value dated **listing day** for {la['tracker_is_listing_day_value']} "
              f"of {la['with_listing_day_value']} IPOs that have a listing-day entry.",
              f"- In {la['changed']} of {la['n']} IPOs ({(100 * la['changed'] / la['n']) if la['n'] else 0:.0f}%) the "
              f"listing-day GMP differs from the evening before (average move {la['avg_abs_move_pct']}% of issue price)"
              + (f", e.g. {', '.join(la['examples'])}." if la["examples"] else "."),
              "- The listing-day entry has no time, so it may include the pre-open price (9:00–9:45 AM). It is treated "
              "as possible look-ahead: buckets, haircut and weights above never use it."]
    L += ["", "## Signal vs listing return (Spearman rank correlation)", "", "| signal | rho | n |", "|---|---|---|"]
    names = {"gmp_vt_pct": "gmp, verdict-time/eve (used)", "gmp_pct": "last gmp (look-ahead, not used)"}
    for s, v in cal["correlations"].items():
        L.append(f"| {names.get(s, s)} | {v['rho'] if v['rho'] is not None else 'N/A'} | {v['n']} |")
    L += ["", "## Listing-score weights", "", "| rule | current | proposed |", "|---|---|---|"]
    for rid, w in cal["current_weights"]["listing"].items():
        L.append(f"| {rid} | {w} | {cal['weights']['listing'].get(rid, w)} |")
    L += ["", "Not measured: " + "; ".join(cal["not_measured"]) + ".",
          "Close day is taken as 3 weekdays before listing (T+3); exchange holidays are ignored, so a few IPOs use a "
          "GMP one day early.", "",
          "**Nothing above is applied yet.** Approve with `python -m ipo.ipo_alert --approve-calibration` or `/ipo approve`."]
    return "\n".join(L)


def approve() -> dict:
    src = data_path("calibration", "proposed_calibration.json")
    if not src.is_file():
        raise FileNotFoundError("No proposed calibration yet — run python -m ipo.ipo_alert --calibrate first")
    shutil.copyfile(src, data_path("approved_calibration.json"))
    return json.loads(src.read_text(encoding="utf-8"))


def brlm_stats() -> dict:
    p = data_path("brlm_stats.json")
    return json.loads(p.read_text(encoding="utf-8")) if p.is_file() else {}


# -- verdict buckets (shown with a confidence interval in STRONG APPLY / APPLY alerts) --------------------------
def _wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    """95% Wilson score interval (%) for k successes out of n: honest for small n and for 0% / 100%."""
    p = k / n
    d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d
    h = z * (p * (1 - p) / n + z * z / (4 * n * n)) ** 0.5 / d
    return 100 * max(0.0, c - h), 100 * min(1.0, c + h)


def verdict_stats(rows: list[dict], cfg: dict, today: date) -> dict:
    """Past mainboard IPOs sorted into the STRONG APPLY and APPLY buckets with the information of the 2:30 PM
    verdict: our own logged QIB and GMP when we have them, else the close-day GMP / final QIB (later than 2:30 PM:
    counted in `late_share`). The listing score cannot be rebuilt for past IPOs, so STRONG APPLY uses its QIB and
    haircut-GMP conditions only."""
    logged = verdict_gmp_log()
    hc = rules.haircut(cfg)["base"]
    v = cfg["verdict"]
    s, ap = v["strong_apply"], v.get("apply")
    buckets: dict[str, list] = {"STRONG APPLY": [], "APPLY": []}
    for r in rows:
        gain = r.get("listing_gain_pct")
        if gain is None:
            continue
        g, src = _vt_gmp(r, logged)
        own = logged.get(r.get("symbol") or "") or logged.get(norm_name(r["name"])) or {}
        q = (own.get("subscription") or {}).get("qib")
        q_logged = q is not None
        if q is None:
            q = r.get("qib")
        if g is None or q is None:
            continue
        adj = g * (1 - hc)
        if q >= s["qib_min"] and adj >= s["haircut_gmp_min"]:
            k = "STRONG APPLY"
        elif ap and q >= ap["qib_min"] and ap["haircut_gmp_min"] <= adj < ap.get("haircut_gmp_max", float("inf")):
            k = "APPLY"
        else:
            continue
        buckets[k].append((gain, src == "eve" or not q_logged, str(r.get("listing_date") or "")[:4]))
    out: dict = {"built": today.isoformat(), "haircut": hc,
                 "note": "past IPOs have no listing score: STRONG APPLY = QIB and haircut-GMP conditions only"}
    for k, xs in buckets.items():
        if not xs:
            out[k] = {"n": 0}
            continue
        gains = [x[0] for x in xs]
        n, above = len(gains), sum(x > 0 for x in gains)
        lo, hi = _wilson(above, n)
        yrs = sorted({x[2] for x in xs if x[2]})
        out[k] = {"n": n, "above_pct": round(100 * above / n, 1), "ci_low": round(lo, 1), "ci_high": round(hi, 1),
                  "avg": round(mean(gains), 2), "median": round(median(gains), 2), "worst": round(min(gains), 2),
                  "years": (f"{yrs[0]}–{yrs[-1][2:]}" if len(yrs) > 1 else (yrs[0] if yrs else "")),
                  "late_share": round(sum(x[1] for x in xs) / n, 2)}
    data_path("calibration").mkdir(parents=True, exist_ok=True)
    data_path("calibration", "verdict_stats.json").write_text(json.dumps(out, indent=1), encoding="utf-8")
    return out


def load_verdict_stats() -> dict:
    p = data_path("calibration", "verdict_stats.json")
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def stats_for(verdict: str, cfg: dict, today: date, max_age_days: int = 7) -> dict | None:
    """The bucket stats for an alert. Built from the stored backtest dataset right here when the saved file is
    missing, older than max_age_days or lacks the bucket (it used to be built only by the night job, so the first
    APPLY alert after a deploy said 'not available yet')."""
    vs = load_verdict_stats()
    built = vs.get("built") or ""
    fresh = built and (today - date.fromisoformat(built)).days <= max_age_days
    if not fresh or verdict not in vs:
        try:
            vs = refresh_verdict_stats(cfg, today) or vs
        except Exception as exc:  # never block an alert on the backtest
            logger.warning("verdict backtest could not be built: %s", exc)
    return vs.get(verdict)


def refresh_verdict_stats(cfg: dict, today: date) -> dict | None:
    """Rebuild the bucket stats from the stored backtest dataset (cheap; run nightly)."""
    p = data_path("backtest_dataset.json")
    if not p.is_file():
        return None
    return verdict_stats(json.loads(p.read_text(encoding="utf-8")), cfg, today)
