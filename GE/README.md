# Gold Price Alert Program (GE)

A lightweight Python tool that watches the 22K gold price in India daily and sends you a Telegram message on the optimal day to buy your monthly ₹22,000 gold allocation.

> **⚠️ Alerts Only:** This program only sends notifications. It **never** buys gold, places orders, or moves money.

---

## 📌 Buy Rules (current, see the docstring of `gold_alert.py`)

Price: official IBJA AM 22K rate, compared with its 30-day average. Two buys a month (₹11,000 + ₹11,000):

1. **Buy 1 (1st–15th):** 22K ≤ 30-day average × (1 − 3%); otherwise a deadline buy on the 15th.
2. **Buy 2 (after Buy 1, by the 28th):** 22K ≤ Buy 1 × (1 − 1%), or the 3%-below-average rule while not above
   Buy 1; otherwise a deadline buy on the 28th.

**Messages — only for a buy situation** (no daily status, start-of-month or month-end messages):

* a buy instruction (dip or deadline);
* gold **enters the buy zone** (≥ 3% below the 30-day average) or the **strong buy zone** (≥ 5%), moves from buy to
  strong, or is **still in the zone 7 days** after the last zone message (reminder);
* one short **"buy zone ended"** note when it leaves;
* "no official rate today" only on a deadline day; a warning if last month's buys never got a rate.

The shared channel gets the market-only part of the zone messages (entered / stronger / reminder / ended), nothing
daily. On Sundays `heartbeat.py` sends "Gold/PE bot running — no buy signal this week" unless a buy alert went out.

> **💡 Spot Rate vs Jeweller Rate:** This program uses international spot reference rates converted to INR. Actual jeweller or digital gold rates may differ slightly due to local GST (3%), hallmarking, and making charges.

---

## 🪙 Price Sources (100% Free, No API Keys)

- **Gold Spot Price (USD/oz):** `https://api.gold-api.com/price/XAU`
- **USD to INR Exchange Rate:** `https://open.er-api.com/v6/latest/USD`
- **Formula:**
  - $1\text{ troy oz} = 31.1035\text{ grams}$
  - $24\text{K price (INR/g)} = \frac{\text{USD/oz} \times \text{USDINR}}{31.1035}$
  - $22\text{K price (INR/g)} = 24\text{K price} \times 0.916$
- **Sanity checks:** null/0/non-numeric/absurd values (XAU outside $500–$20,000, USDINR outside 50–200, 22K outside ₹1,000–₹1,00,000/g) or a >15% one-day move (`MAX_DAILY_MOVE_PCT`) are rejected *before* any state change, so bad data can never fake a dip.
- **Failure Resilience:** Automatically retries 3 times (`RETRY_GAP_SECONDS`, default 5 minutes apart). If still failing, sends the Telegram notice *"Gold price check failed today, will try again tomorrow"* and exits non-zero. If a Telegram message fails to send, state is **not** saved so the next run retries.
- **Timezone:** all dates use a fixed IST (UTC+05:30) offset, identical on Windows and UTC Linux/GitHub Actions; the daemon schedule also runs at `CHECK_TIME` IST regardless of host timezone.

---

## 🚀 Quick Setup

### 1. Install Dependencies

```bash
cd GE
pip install -r requirements.txt
```

### 2. Configure Telegram & Settings

Copy `.env.example` to `.env`:

```bash
cp .env.example .env
```

Edit `.env` with your values:

```env
TELEGRAM_BOT_TOKEN=your_bot_token_here
TELEGRAM_CHAT_ID=your_chat_id_here
MONTHLY_AMOUNT=22000
BELOW_AVG_PCT=3.0
AVG_DAYS=30
DEADLINE_DAY=28
CHECK_TIME=18:30
```

#### How to get Telegram Bot Token & Chat ID:
1. Open Telegram, search for `@BotFather`, and start a chat.
2. Send `/newbot`, follow the prompts to choose a name and username.
3. Copy the HTTP API token into `TELEGRAM_BOT_TOKEN`.
4. Open your new bot in Telegram and press **Start** (or send `/start`).
5. Search for `@userinfobot` in Telegram and click **Start** — it will immediately tell you your numeric `Id`. Copy it into `TELEGRAM_CHAT_ID`.
   *(Or open `https://api.telegram.org/bot<YOUR_TOKEN>/getUpdates` in a browser to find `chat.id`).*

---

## 🧪 How to Test

You can verify the entire alert pipeline in seconds without waiting for real price changes:

### 1. Run the Full Unit Test Suite

```bash
python gold_alert.py --test
```
This runs 12 built-in checks with synthetic prices (plus 36 more in `pytest tests/test_gold_alert.py`), including:
- ✅ Test 1: Start-of-month greeting on the 1st
- ✅ Test 2: Dip buy alert (1.5% below Month High)
- ✅ Test 3: One-day fall buy alert (1.0% below Yesterday)
- ✅ Test 4: Deadline alert on the 28th
- ✅ Test 5: Month-end summary on the last day
- ✅ Test 6–9: Deeper-dip, deadline reminder, daily status
- ✅ Test 10: Same-day re-run idempotency
- ✅ Test 11: Feb 28 deadline + summary
- ✅ Test 12: Invalid price rejection

### 2. Simulate a Dip Alert

```bash
python gold_alert.py --simulate-dip
```
Simulates a 2% drop from current month's high and generates the exact buy alert message.

### 3. Live Dry Run

```bash
python gold_alert.py --dry-run
```
Fetches real-time gold spot rates, calculates live 24K and 22K prices, and shows what the program would do without altering state or sending Telegram spam.

---

## 🏃 How to Run Daily

### Option A: Running Service (Daemon)
Keep the program running continuously. It will wake up every day at `18:30 IST` (or your configured `CHECK_TIME`), evaluate prices, and send alerts:

```bash
python gold_alert.py
```

### Option B: Windows Task Scheduler or Cron (Recommended)
Run it once daily at 18:30 IST using `--check-now`:

```bash
python gold_alert.py --check-now
```

#### On Windows Task Scheduler:
1. Open **Task Scheduler** → **Create Basic Task**.
2. Trigger: **Daily** at **6:30 PM**.
3. Action: **Start a program**.
   - Program/script: `python` (or full path to `python.exe`)
   - Arguments: `gold_alert.py --check-now`
   - Start in: `C:\Users\shyam\Drive D\Selvo World\PE\GE`

---

## 📱 Message Format Examples

- **Start of Month:**
  > Gold watch started for November 2026. Price today: 22K ₹11,120/g. I will alert you if it falls 1.5% below this month's highest price. If no dip comes, I will alert you on the 28th.

- **Buy Alert (Dip / Fall):**
  > BUY ALERT: Gold 22K is ₹10,950/g today, down 1.5% from this month's high of ₹11,120/g. Time to invest your ₹22,000.

- **Deadline Alert (28th):**
  > BUY TODAY: No dip came this month. Today is the 28th. Invest your ₹22,000 today at 22K ₹11,120/g.

- **Month Summary (sent on the 1st of the next month):**
  > Gold month over: November 2026. High ₹11,250/g, Low ₹10,950/g. First buy alert sent at ₹10,950/g.


---

## 🔭 Market Watch (Khazana + live gold + GOLDBEES)

`market_watch.py` runs every 15 minutes from cron (`run.sh watch`) and appends one row to
`~/data/market_watch.jsonl`: the Khazana Jewellery 22K/24K rate (public page
`khazanajewellery.com/gold-rate.html`, GST included), the live XAU/USD-INR price and the shop rate it
implies (spot 22K × 1.15 import duty × 1.03 GST), the official India rate (latest IBJA AM/PM, home page only)
and that rate + 3% GST, the India retail rate most sites quote (Goodreturns city page, `RETAIL_CITY`,
default hyderabad — it matched Khazana exactly on 4 Dec 2026), the gaps between Khazana and each, and
the GOLDBEES ETF price.
It sends **no** Telegram messages; it collects data to learn when Khazana changes its rate.

- Report: `python market_watch.py --report [--days 7]` (rate changes with times, change hours, gap stats).
- The daily gold alert and the `/gold` bot reply also show the live Khazana rate (grams per shop
  payment are computed at Khazana's rate) and the GOLDBEES quote. If either site is down, that line is left out.
