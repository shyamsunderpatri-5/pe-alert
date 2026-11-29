# PE Alert — Daily Market PE Monitor

A serverless daily automated job that checks the Nifty 500 PE ratio against its 5-year historical median every trading morning, and alerts you via Telegram **only when the market PE is down compared to historical baseline**.

## How it works

1. **GitHub Actions** runs automatically every trading night (**Monday–Friday at 11:30 PM IST / 18:00 UTC**, cron `0 18 * * 1-5`), evaluating that day's market close.
2. **data_source.py** fetches genuine live PE history directly from `niftyindices.com`.
3. **evaluator.py** checks freshness (data must be ≤3 trading days old, IST), drops NaN/duplicate/non-positive PE rows, enforces a hard `>= 2021-04-01` consolidated-PE floor, calculates the 5Y median, and computes `discount % = (median − current) / median × 100`.
4. **Alerting:** BUY alerts fire only when discount ≥ `margin_pct` (7%), with a 3-day cooldown; Deep Value (≥15%) and deeper dips (≥1.5% below last alerted PE) bypass the cooldown. With `daily_update: true` a status message is sent on other days.
5. **Never silent on failure:** HTTP 403/timeouts, NSE schema changes, truncated data, or stale PE dates always send an explicit `PE alert job FAILED` message (Telegram falls back to plain text if Markdown is rejected) and fail the GitHub run. If every channel fails, the run fails and alert state is not recorded.
6. A **state commit** persists alert state; it is skipped when unchanged and retries `pull --rebase` + push up to 5 times, failing the job loudly instead of silently dropping state.

## Valuation Tiers & Strategy

| Tier | Valuation vs 5Y Median | Suggested Action |
|---|---|---|
| 🟢 **Deep Value** | **≥15% discount** (PE < ~20.0) | Aggressive lump-sum top-up |
| 🟡 **Mild Value** | **7% to 15% discount** | 1x top-up over normal SIP |
| ⚪ **Fair Value** | **0% to 7% discount** | Continue normal SIP, no lump sum |
| 🔴 **Expensive** | **Above median** | Continue normal SIP only, avoid lump sum |

> **⚠️ The 5-Year Rule:** Prior to April 1, 2021, NSE calculated Index PE using **Standalone Earnings** (which spiked to 38–42). On April 1, 2021, NSE switched to **Consolidated Earnings**. Setting `window_years` > 5 corrupts the median with inflated historical figures. The codebase strictly enforces `window_years <= 5`.

## Quick start

```bash
# Install dependencies
pip install -r requirements.txt

# Run test suite (88 tests, incl. GE gold-alert tests)
pytest tests/ -v

# Dry run with live market data (no notification credentials required)
python dry_run.py

# Test email delivery (prompts or reads .env)
python test_email.py

# Live production run (sends notification)
export TELEGRAM_TOKEN=...
export TELEGRAM_CHAT_ID=...
cd src && python main.py
```

## GitHub setup & Security

1. Push this repo to GitHub (Private recommended).
2. Go to **Settings → Secrets and variables → Actions** and add:
   - `TELEGRAM_TOKEN` / `TELEGRAM_CHAT_ID` (for Telegram)
   - `WA_PHONE_NUMBER_ID` / `WA_TOKEN` / `WA_TO` (for WhatsApp)
   - `EMAIL_*` vars (for email)
3. Go to **Settings → Actions → General → Workflow permissions** and ensure **Read and write permissions** is selected (allows the runner to commit alert state).
4. **Security note:** Never commit tokens or Chat IDs in code, commits, or issue discussions. Revoke any test tokens via `@BotFather` before entering them in GitHub Secrets.
5. Enable the workflow. Use **Actions → Daily Market PE Alert → Run workflow** for a manual test run.
6. **Local Development Tip:** Always run `git pull --rebase` on your local machine before making edits and pushing new commits.

## Configuration

Edit [`config.yaml`](config.yaml) to change:

| Setting | Default | Notes |
|---|---|---|
| `index_name` | NIFTY 500 | Canonical casing mapped automatically |
| `baseline.method` | median | Median resists outlier rally/crash skew |
| `baseline.window_years` | 5 | Max 5 years (preserves consolidated PE purity) |
| `trigger.margin_pct` | 7.0 | Minimum discount to fire alert (7% filters recovery noise, catches meaningful dips only) |
| `cooldown.monthly_cooldown` | false | Removed calendar-month restriction (alerts fire whenever market is in a dip) |
| `cooldown.cooldown_days` | 3 | Re-alert reminder every 3 days during an ongoing dip |
| `cooldown.upgrade_on_deep_value` | true | Bypasses cooldown immediately when market drops into Deep Value (≥15% discount) |
| `notify.channels` | [telegram, email] | `telegram`, `whatsapp`, `email` |
| `notify.daily_update` | true | Daily PE status on every trading day; set `false` (and `send_status_when_no_alert: false`) for quiet mode. Errors are ALWAYS alerted |

## Strategy 2 Execution Rules (Capital Deployment)

When you receive a **🟢 PE BUY ALERT**:

1. **Small Accumulated Pool (₹10,000 – ₹15,000):**
   * Deploy **100%** on the alert day.
2. **Large Accumulated Pool (₹30,000 – ₹50,000+):**
   * **🟡 Mild Value (7% to 15% discount):** Deploy **50%** now (Tranche 1). Keep **50%** in reserve in your bank.
   * **🟢 Deep Value (≥15% discount):** Deploy the **remaining 50% reserve** now at peak bargain valuation!
3. **Execution Notes:**
   * Place orders on Coin/Groww/MFCentral on the **next trading day before 2:00 PM IST** for same-day closing NAV.
   * Only deploy capital intended for a 5+ year holding horizon.
