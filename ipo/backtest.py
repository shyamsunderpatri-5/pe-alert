"""Backtest + calibration over the last 2–3 years of mainboard IPOs.

Dataset: investorgain GMP tracker (last GMP, listing open/close) + NSE consolidated final-day subscription and BRLMs.
Output: a report and a PROPOSED calibration. Nothing is applied until the user approves it (--approve-calibration / /ipo approve).
"""

from __future__ import annotations

import json
import logging
import shutil
from datetime import date
from statistics import mean, median

from . import rules
from .config import data_path
from .fetch import Fetcher, FetchError
from .scoring import bucket_label
from .sources import investorgain, nse

logger = logging.getLogger("ipo.backtest")


def _row_key(r: dict) -> str:
    return f"{r.get('symbol') or r['name']}|{r['listing_date']}"


def build_dataset(f: Fetcher, cfg: dict, today: date, years: int = 3) -> list[dict]:
    """One IPO at a time, each finished row appended to a checkpoint file (JSONL) at once.

    A crash, a kill or a reboot loses at most the IPO being fetched: the next run skips every row already in the
    checkpoint. Only the small list of IPOs to do and the finished rows are held in memory.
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
    for y in range(today.year - years + 1, today.year + 1):
        ttl = "investorgain" if y == today.year else "nse_history"
        try:
            rows = investorgain.tracker(f, cfg, y, ttl)
        except FetchError as exc:
            logger.warning("tracker %s unavailable: %s", y, exc)
            continue
        todo += [r for r in rows if r["board"] == "mainboard" and r["listing_open"] and r["issue_price"]
                 and date.fromisoformat(r["listing_date"]) < today and _row_key(r) not in done]
        del rows
    logger.info("backtest dataset: %d done before, %d to fetch", len(done), len(todo))
    with open(ckpt, "a", encoding="utf-8") as out:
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


def calibrate(rows: list[dict], cfg: dict, today: date) -> dict:
    p = cfg["prediction"]
    nmin = p["min_bucket_n"]
    buckets: dict = {"qib": {}, "gmp": {}, "joint": {}}
    groups: dict = {"qib": {}, "gmp": {}, "joint": {}}
    for r in rows:
        g = r["listing_gain"]
        qb = bucket_label(r["qib"], p["qib_buckets"]) if r.get("qib") is not None else None
        gb = bucket_label(r["gmp_pct"], p["gmp_buckets"]) if r.get("gmp_pct") is not None else None
        if qb:
            groups["qib"].setdefault(qb, []).append(g)
        if gb:
            groups["gmp"].setdefault(gb, []).append(g)
        if qb and gb:
            groups["joint"].setdefault(f"{qb}|{gb}", []).append(g)
    for kind, grp in groups.items():
        for k, gains in grp.items():
            buckets[kind][k] = {**_stats(gains), "used": len(gains) >= nmin}

    # GMP haircut: how much of the last GMP actually showed up at the listing open
    ratios = [r["listing_gain"] / r["gmp_pct"] for r in rows if r.get("gmp_pct") and r["gmp_pct"] >= 5]
    haircut = None
    if len(ratios) >= nmin:
        haircut = {"base": round(1 - median(ratios), 3), "low": round(1 - _quantile(ratios, 0.25), 3),
                   "high": round(1 - _quantile(ratios, 0.75), 3), "n": len(ratios)}

    corr = {}
    for sig in ("qib", "nii", "retail", "total", "gmp_pct"):
        pairs = [(r[sig], r["listing_gain"]) for r in rows if r.get(sig) is not None]
        corr[sig] = {"rho": spearman([a for a, _ in pairs], [b for _, b in pairs]), "n": len(pairs)}

    # Proposed listing weights: default weight scaled by how strongly the signal tracked listing return.
    sig_rule = {"qib": "R20", "nii": "R21", "retail": "R22", "total": "R23", "gmp_pct": "R24"}
    cur = dict(cfg["weights"]["listing"])
    rhos = {sig_rule[s]: abs(v["rho"]) for s, v in corr.items() if v["rho"] is not None and v["n"] >= nmin}
    proposed = dict(cur)
    if rhos:
        avg = mean(rhos.values()) or 1
        for rid, rho in rhos.items():
            proposed[rid] = round(min(4.0, max(0.25, cur[rid] * rho / avg)), 2)
        if "R24" in rhos:
            proposed["R26"] = round(min(4.0, max(0.25, cur["R26"] * rhos["R24"] / avg)), 2)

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
           "all_buckets": buckets, "haircut": haircut, "correlations": corr,
           "weights": {"listing": proposed}, "current_weights": {"listing": cur},
           "not_measured": ["issue P/E vs peers (no free history of peer P/E at IPO time)",
                            "GMP trend (no daily GMP history for past IPOs)", "market mood at IPO time"]}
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
    for kind, title in (("qib", "By final-day QIB subscription (x)"), ("gmp", "By last GMP before listing (% of issue)"),
                        ("joint", "By QIB × GMP")):
        L += ["", f"## {title}", "", "| bucket | n | above issue | avg gain | median | worst | used |", "|---|---|---|---|---|---|---|"]
        for k, s in sorted(cal["all_buckets"][kind].items(), key=lambda kv: kv[0]):
            L.append(f"| {k} | {s['n']} | {s['hit_rate']}% | {s['avg_gain']}% | {s['median_gain']}% | {s['worst']}% | "
                     f"{'yes' if s['used'] else f'no (n<{nmin})'} |")
    h = cal.get("haircut")
    L += ["", "## GMP haircut (listing gain ÷ last GMP, IPOs with GMP ≥ 5%)", ""]
    if h:
        L.append(f"n={h['n']}: base haircut {h['base'] * 100:.0f}% (median), range {h['high'] * 100:.0f}% (75th pct) "
                 f"to {h['low'] * 100:.0f}% (25th pct). Default in use until approved: {cfg['prediction']['default_haircut'] * 100:.0f}%.")
    else:
        L.append(f"Not enough IPOs (need {nmin}); default haircut stays.")
    L += ["", "## Signal vs listing return (Spearman rank correlation)", "", "| signal | rho | n |", "|---|---|---|"]
    for s, v in cal["correlations"].items():
        L.append(f"| {s} | {v['rho'] if v['rho'] is not None else 'N/A'} | {v['n']} |")
    L += ["", "## Listing-score weights", "", "| rule | current | proposed |", "|---|---|---|"]
    for rid, w in cal["current_weights"]["listing"].items():
        L.append(f"| {rid} | {w} | {cal['weights']['listing'].get(rid, w)} |")
    L += ["", "Not measured: " + "; ".join(cal["not_measured"]) + ".", "",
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
