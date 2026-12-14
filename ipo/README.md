# IPO Analysis

Tracks Indian mainboard IPOs (SME with `include_sme: true`), runs 29 rule checks, scores each IPO, predicts the
listing outcome, and sends alerts to your **private** Telegram chat (`TELEGRAM_CHAT_ID`) through the existing gold
sender. It never applies for IPOs.

> Not investment advice. Based on historical patterns; can be wrong.

## Run

```bash
python -m ipo.ipo_alert                       # scheduled run (cron, every 15 min on weekdays)
python -m ipo.ipo_alert --night               # night job (01:30): parse new RHPs, build monthly calibration
python -m ipo.ipo_alert --dry-run             # same, printed, nothing marked as sent
python -m ipo.ipo_alert --preview             # final-verdict / new-IPO message for every tracked IPO, now
python -m ipo.ipo_alert --report lalbaba      # full rule-by-rule report
python -m ipo.ipo_alert --calibrate           # backtest + PROPOSED calibration (never applied)
python -m ipo.ipo_alert --approve-calibration # apply the latest proposal (or /ipo approve in Telegram)
python -m ipo.ipo_alert --weekly              # weekly accuracy summary now
python -m ipo.ipo_alert --now 2026-12-14T14:35 --dry-run   # pretend time (testing the schedule)
```

Data (cache, raw snapshots, GMP history, sent alerts, predictions, calibration) lives in `IPO_DATA_DIR`
(`~/data/ipo` on the server, `ipo/data/` locally, git-ignored).

## Alerts (IST, NSE trading days only — NSE holiday calendar)

| When | Alert |
|---|---|
| 6 PM, last trading day before the open (or 9 AM+ if found late) | 🆕 New IPO: fundamentals, valuation, quality score |
| 4 PM each bidding day except the last | 📊 Subscription + GMP update |
| **2:30 PM final day** | **FINAL VERDICT** — scores, P(list above issue), expected price, 1-lot chance, EV |
| 4:15 PM final day | ⏰ Last call with the latest QIB/NII numbers (bidding closes 5 PM) |
| 6 PM allotment day | 🎟 Registrar link |
| 9 AM listing day | 🔔 Latest GMP, expected open, exit plan |
| 6:30 PM listing day | 📈 Actual vs prediction (stored for accuracy tracking) |
| Last trading day of the week, 6:30 PM | 🗓 Weekly accuracy summary |
| 1st trading day of the month, 7 PM | 🧪 Calibration proposal (needs `/ipo approve`) |

Each alert is sent once (`sent.json`). Telegram commands: `/ipo list`, `/ipo <name>`, `/ipo accuracy`,
`/ipo gmp <name> <value>` (manual GMP, used only when every GMP source fails, shown as "manual"), `/ipo approve`.

## Data sources

| Source | Used for | Notes |
|---|---|---|
| NSE (official) | IPO list, lot, BRLMs, registrar, RHP, consolidated live subscription by category, holidays, Nifty/VIX, past final subscription | needs NSE cookies; if blocked, live subscription falls back to chittorgarh |
| chittorgarh.com | financials, KPIs, shareholding, quotas, max allottees, anchors, peers, objects | fundamentals source |
| investorgain.com | live GMP, daily GMP trend, GMP-vs-listing tracker (backtest + listing results) | GMP source 1 |
| ipowatch.in | live GMP | GMP source 2 |
| ipocentral.in | GMP history, revenue | optional; returned HTTP 403 to automated clients on 2026-12-14 |
| RHP PDF (NSE archive) | operating cash flow, pledge, litigation, related-party %, customer concentration, receivables | best-effort text extraction; parsed once per IPO by the night job, never during daytime runs |

Every fetch checks robots.txt, waits 2 s between requests to a host, times out, retries (except on HTTP 403, which is
respected), and caches. A failed source makes its fields N/A and lowers confidence — numbers are never invented.
Kostak / subject-to-sauda rates are not published by these sources and show as N/A.

## Scores

* **Listing-gain score** (R18, R20–R29): QIB, NII/bHNI, retail, total subscription, GMP, GMP trend, GMP after haircut,
  market mood, recent listings, lead-manager record.
* **Long-term quality score** (R1–R17, R19): issue structure, financials, valuation, governance.
* Weights, thresholds and the verdict bands are in `ipo_config.yaml`. A 50–60 listing score is ⚪ NEUTRAL.
* P(list above issue) comes only from an **approved** backtest bucket with n ≥ 20; otherwise N/A and Low confidence.


## Timing and the server

* Daytime runs stop downloading after 5 minutes (`limits` in the config) and are killed at 7 min 20 s by `run.sh`.
  The 2:30 PM verdict and 4:15 PM last call refetch only live subscription + GMP (everything else from cache), so
  they go out within 10 minutes of the slot.
* The night job (`run.sh ipo-night`, 01:30) parses each new IPO's RHP once and builds the monthly calibration
  proposal. It sends nothing.
* gold, PE and IPO share `/tmp/jobs.lock`: gold and PE wait for a running IPO job (at most 8 min) and then run;
  they are never skipped because of it.

## GMP choice

Sources that give a time are preferred. A source that gives only a date (ipowatch) is shown as "time unknown" and
is used when it is from the same day as the timestamped one. Among the sources used: one → it, two → the lower,
three or more → the median. The haircut (default 25%) is applied to that value. The GMP used by each 2:30 PM
verdict is logged to `verdict_gmp.jsonl`; calibration uses it (or the GMP history at bidding close), never the
tracker's last GMP, which can include listing-morning information.
