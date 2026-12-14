"""chittorgarh.com: issue structure, financials, KPIs, shareholding, quotas, anchors, peers, live subscription.

Used as the fundamentals source and as the fallback for live subscription when NSE is blocked.
"""

from __future__ import annotations

import re

from bs4 import BeautifulSoup

from ..fetch import Fetcher
from ..models import norm_name

SRC = "chittorgarh"


def num(s) -> float | None:
    if s is None:
        return None
    m = re.search(r"-?\d[\d,]*(?:\.\d+)?", str(s).replace("−", "-"))
    if not m:
        return None
    try:
        return float(m.group(0).replace(",", ""))
    except ValueError:
        return None


def tables(page: str) -> list[list[list[str]]]:
    soup = BeautifulSoup(page, "html.parser")
    out = []
    for tb in soup.find_all("table"):
        rows = [[c.get_text(" ", strip=True) for c in tr.find_all(["th", "td"])] for tr in tb.find_all("tr")]
        out.append([r for r in rows if r])
    return out


def _find(tbls, first_cell: str):
    for t in tbls:
        if t and t[0] and t[0][0].strip().lower().startswith(first_cell.lower()):
            return t
    return None


def _kv(t) -> dict:
    return {r[0]: r[1] for r in (t or []) if len(r) >= 2}


def parse_list(page: str) -> dict[str, dict]:
    """Report page -> {normalised name: {slug, id, name}}."""
    out = {}
    for m in re.finditer(r'href=\\?"(?:https://www\.chittorgarh\.com)?/ipo/([a-z0-9-]+)/(\d+)/\\?"[^>]*>([^<]+)<', page):
        slug, iid, name = m.group(1), m.group(2), m.group(3)
        out.setdefault(norm_name(name), {"slug": slug, "id": iid, "name": name.strip()})
    return out


def parse_ipo_page(page: str) -> dict:
    t = tables(page)
    out: dict = {}

    size = _kv(_find(t, "Total Issue Size"))
    for label, key in (("Total Issue Size", "issue_size_cr"), ("Fresh Issue", "fresh_cr"), ("Offer for Sale", "ofs_cr")):
        m = re.search(r"₹\s*([\d,\.]+)\s*Cr", size.get(label, ""))
        if m:
            out[key] = float(m.group(1).replace(",", ""))
    if "Offer for Sale" not in size and "Fresh Issue" in size:
        out.setdefault("ofs_cr", 0.0)
    if "Fresh Issue" not in size and "Offer for Sale" in size:
        out.setdefault("fresh_cr", 0.0)
    if size.get("Share Holding Pre Issue"):
        out["shares_pre"] = int(num(size["Share Holding Pre Issue"]))
    if size.get("Share Holding Post Issue"):
        out["shares_post"] = int(num(size["Share Holding Post Issue"]))

    det = _kv(_find(t, "IPO Date"))
    if det.get("Lot Size"):
        out["lot_size"] = int(num(det["Lot Size"]))
    nums = re.findall(r"₹\s*([\d,\.]+)", det.get("Price Band", "") or det.get("Issue Price", ""))
    if nums:
        vals = [float(x.replace(",", "")) for x in nums]
        out["price_low"], out["price_high"] = min(vals), max(vals)

    res = _find(t, "Investor Category")
    if res:
        q, sh, mx = {}, {}, {}
        for r in res[1:]:
            label = r[0].replace("−", "").replace("-", " ").strip().lower()
            key = ("qib_ex_anchor" if "ex" in label and "qib" in label else "anchor" if "anchor" in label
                   else "qib" if label.startswith("qib") else "bnii" if "bnii" in label else "snii" if "snii" in label
                   else "nii" if label.startswith("nii") else "retail" if label.startswith("retail")
                   else "employee" if label.startswith("employee") else "shareholder" if "shareholder" in label
                   else None)
            if not key or len(r) < 3:
                continue
            sh[key], q[key] = num(r[1]), num(r[2])
            if len(r) > 3 and num(r[3]):
                mx[key] = int(num(r[3]))
        out["quota_pct"], out["reserved_shares"], out["max_allottees"] = q, sh, mx

    lots = _find(t, "Application")
    if lots:
        ma = {}
        for r in lots[1:]:
            lab = r[0].lower()
            if "(min)" in lab and len(r) >= 3:
                key = "retail" if lab.startswith("retail") else "snii" if "s-hni" in lab else "bnii" if "b-hni" in lab else None
                if key:
                    ma[key] = int(num(r[2]))
        out["min_app"] = ma

    anc = _kv(_find(t, "Bid Date"))
    if anc.get("Anchor Portion (₹ Cr.)"):
        out["anchor_cr"] = num(anc["Anchor Portion (₹ Cr.)"])
    for k, v in anc.items():
        if "30 Days" in k:
            out["anchor_lockin_30"] = v
        elif "90 Days" in k:
            out["anchor_lockin_90"] = v

    fin = _find(t, "Period Ended")
    if fin:
        hdr = fin[0]
        fy_cols = [i for i, h in enumerate(hdr) if i > 0 and h.strip().startswith("31 Mar")]
        fy_cols.sort(key=lambda i: hdr[i][-4:])  # oldest -> newest
        rows = {r[0].strip().lower(): r for r in fin[1:]}

        def series(label):
            r = rows.get(label)
            return [num(r[i]) for i in fy_cols] if r else []

        out["fy_labels"] = ["FY" + hdr[i][-2:] for i in fy_cols]
        out["revenue"] = series("revenue") or series("total income")
        out["revenue_is_total_income"] = not rows.get("revenue")
        out["pat"] = series("profit after tax")
        out["ebitda"] = series("ebitda")
        out["net_worth"] = series("net worth")
        out["borrowing"] = series("total borrowing")

    kpi = _find(t, "KPI")
    if kpi:
        hdr = kpi[0]
        col = next((i for i, h in enumerate(hdr) if h.startswith("Mar 31")), len(hdr) - 1)
        vals = {r[0].strip().lower(): num(r[col]) for r in kpi[1:] if len(r) > col}
        out["roe"] = vals.get("roe")
        out["roce"] = vals.get("roce")
        out["debt_equity"] = vals.get("debt/equity")
        out["ebitda_margin"] = vals.get("ebitda margin")

    shp = _find(t, "Category")
    for tb in t:
        if tb and tb[0][:3] == ["Category", "Pre IPO", "Post IPO"]:
            shp = tb
    if shp and shp[0][:2] == ["Category", "Pre IPO"]:
        for r in shp[1:]:
            if r[0].lower().startswith("promoter") and len(r) >= 3:
                out["promoter_pre"], out["promoter_post"] = num(r[1]), num(r[2])

    obj = _find(t, "#")
    if obj and len(obj[0]) >= 3 and "object" in obj[0][1].lower():
        out["objects"] = [{"text": r[1], "amount_cr": num(r[2])} for r in obj[1:] if len(r) >= 3 and r[1].lower() != "total"]

    rhp = re.search(r'https://nsearchives\.nseindia\.com/content/ipo/RHP_[A-Z0-9]+\.zip', page)
    if rhp:
        out["rhp_url"] = rhp.group(0)
    return out


def parse_subscription_page(page: str) -> dict:
    t = tables(page)
    out: dict = {}
    sub = next((x for x in t if x and x[0] and x[0][0] == "Category" and len(x[0]) > 1 and x[0][1].startswith("Subscription")), None)
    if sub:
        times = {}
        for r in sub[1:]:
            lab = r[0].lower()
            key = ("qib" if lab.startswith("qib") else "bnii" if lab.startswith("bnii") else "snii" if lab.startswith("snii")
                   else "nii" if lab.startswith("nii") else "retail" if lab.startswith("retail")
                   else "employee" if lab.startswith("employee") else "total" if lab.startswith("total") else None)
            if key and num(r[1]) is not None:
                times[key] = num(r[1])
        out["subscription"] = times
    day = _find(t, "Date")
    if day and len(day[0]) > 3:
        hdr = [h.lower() for h in day[0]]
        out["sub_daywise"] = [dict(zip(hdr, r)) for r in day[1:]]
    apps = next((x for x in t if x and any("application" in c.lower() for c in x[0])), None)
    if apps:
        hdr = [h.lower() for h in apps[0]]
        ci = next((i for i, h in enumerate(hdr) if "application" in h), None)
        a = {}
        for r in apps[1:]:
            lab = r[0].lower()
            key = ("retail" if lab.startswith("retail") else "bnii" if lab.startswith("bnii") else "snii" if lab.startswith("snii") else None)
            if key and ci is not None and ci < len(r) and num(r[ci]):
                a[key] = int(num(r[ci]))
        out["applications"] = a
    anchors = next((x for x in t if x and len(x[0]) >= 5 and x[0][1] == "Anchor" and "Group" in x[0][2]), None)
    if anchors:
        out["anchors"] = [{"name": r[1], "group": r[2], "amount_cr": num(r[4])} for r in anchors[1:] if len(r) >= 5]
    return out


def parse_peers(page: str) -> list[dict]:
    t = tables(page)
    peer = _find(t, "Company Name")
    if not peer:
        return []
    hdr = [h.lower() for h in peer[0]]

    def col(name):
        return next((i for i, h in enumerate(hdr) if h.startswith(name)), None)

    pe_i, pb_i, ronw_i = col("p/e"), col("p/bv"), col("ronw")
    out = []
    for r in peer[2:]:  # row 1 is the issuer itself
        out.append({"name": r[0], "pe": num(r[pe_i]) if pe_i is not None and pe_i < len(r) else None,
                    "pb": num(r[pb_i]) if pb_i is not None and pb_i < len(r) else None,
                    "ronw": num(r[ronw_i]) if ronw_i is not None and ronw_i < len(r) else None})
    return out


def parse_boa(page: str) -> dict:
    """Basis-of-allotment page: 'No. of applications'. Category columns are often paywalled; the total is public.
    Columns: label, QIB ex-anchor, anchor, total QIB, bNII, sNII, total NII, retail, employees, total."""
    for t in tables(page):
        for r in t:
            if r and r[0].lower().startswith("no. of applications"):
                cells = [num(x) for x in r[1:]]
                out = {}
                if len(cells) >= 9:
                    for i, k in ((3, "bnii"), (4, "snii"), (6, "retail"), (8, "total")):
                        if cells[i]:
                            out[k] = int(cells[i])
                elif cells and cells[-1]:
                    out["total"] = int(cells[-1])
                return out
    return {}


# -- network wrappers -------------------------------------------------------
def ipo_index(f: Fetcher, cfg: dict, include_sme: bool) -> dict[str, dict]:
    """Current IPOs from the list pages, merged with every slug/id seen before (the list drops an IPO once it closes)."""
    import json

    from ..config import data_path

    u = cfg["sources"]["chittorgarh"]
    known_file = data_path("chittorgarh_ids.json")
    known = json.loads(known_file.read_text(encoding="utf-8")) if known_file.is_file() else {}
    idx = parse_list(f.get(u["mainboard_list"], SRC, "chittorgarh"))
    if include_sme:
        for k, v in parse_list(f.get(u["sme_list"], SRC, "chittorgarh")).items():
            idx.setdefault(k, v)
    known.update(idx)
    known_file.write_text(json.dumps(known, indent=1, ensure_ascii=False), encoding="utf-8")
    return known


def ipo_page(f: Fetcher, cfg: dict, slug: str, iid: str) -> dict:
    return parse_ipo_page(f.get(cfg["sources"]["chittorgarh"]["ipo"].format(slug=slug, id=iid), SRC, "chittorgarh_static"))


def subscription_page(f: Fetcher, cfg: dict, slug: str, iid: str) -> dict:
    return parse_subscription_page(f.get(cfg["sources"]["chittorgarh"]["subscription"].format(slug=slug, id=iid), SRC, "chittorgarh"))


def peers(f: Fetcher, cfg: dict, slug: str, iid: str) -> list[dict]:
    return parse_peers(f.get(cfg["sources"]["chittorgarh"]["peers"].format(slug=slug, id=iid), SRC, "chittorgarh_static"))


def boa(f: Fetcher, cfg: dict, slug: str, iid: str) -> dict:
    return parse_boa(f.get(cfg["sources"]["chittorgarh"]["boa"].format(slug=slug, id=iid), SRC, "chittorgarh"))
