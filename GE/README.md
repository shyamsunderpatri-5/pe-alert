# Gold Price Alert Program (GE)

A lightweight Python tool that reminds you on two fixed days a month to buy your ₹22,000 gold allocation, with the
official IBJA rate and its 30-day average for information.

> **⚠️ Alerts Only:** This program only sends notifications. It **never** buys gold, places orders, or moves money.

---

## 📌 Buy Rules (current, see the docstring of `gold_alert.py`)

Two fixed buys a month (₹11,000 + ₹11,000), switched from dip-buying on 2026-12-15 (a 12-year GOLDBEES backtest
found the dip rule only 0.05% cheaper than fixed dates):

1. **Buy 1 on the 15th** (`BUY1_DAY`).
2. **Buy 2 on the 28th** (`BUY2_DAY`).

A weekend or IBJA holiday moves the reminder **forward** to the next day IBJA publishes a rate. The reminder shows
22K, 24K and the 30-day average of the official AM rate for information only.

**Messages:**

* the buy reminder on those two days;
* a buy from last month that never got a rate ("invest that today as well");
* errors ("Gold rate check failed").

The shared channel gets a market-only "planned buy day" post on the same days.

**`GOLD_BUY_REMINDERS=0`** (e.g. with an automatic gold-ETF SIP): no reminders, no shared post, no missed-buy or
no-rate notices — only the "Gold rate check failed" error alert.

> **💡 Spot Rate vs Jeweller Rate:** This program uses international spot reference rates converted to INR. Actual jeweller or digital gold rates may differ slightly due to local GST (3%), hallmarking, and making charges.

---

## 🪙 Price Sources (100% Free, No API Keys)

- **Gold Spot Price (USD/oz):** `https://api.gold-api.com/price/XAU`
- **USD to INR Exchange Rate:** `https://open.er-api.com/v6/latest/USD`
- **Formula:**
  - $1\text{ troy oz} = 31.1035\text{ grams}$
  - $24\text{K price (INR/g)} = \frac{\text{USD/oz} \times \text{USDINR}}{31.1035}$
  - $22\text{K price (INR/g)} = 24\text{K price} \times 0.916$
- **Sanity checks:** null/0/non-numeric/absurd values (XAU outside $500–$20,000, USDINR outside 50–200, 22K outside ₹1,000–₹1,00,000/g) or a >15% one-day move (`MAX_DAILY_MOVE_PCT`) are rejected *before* any state change, so bad data never reaches a message.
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
BUY_AMOUNTS=11000,11000
BUY1_DAY=15
BUY2_DAY=28
AVG_DAYS=30
GOLD_BUY_REMINDERS=1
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
This runs the gold regression tests in `tests/test_gold_alert.py` (fixed dates, holidays, reminders off, idempotency, rollover).

### 2. Show a Sample Reminder

```bash
python gold_alert.py --simulate-reminder
```
Prints the reminder the 15th would send (fake price; nothing sent or saved).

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

## 📱 Message Format Example

> 🗓️ GOLD BUY 1 of 2 TODAY — ₹11,000 (fixed date: the 15th)
> For info: 22K ₹12,500/g · 30-day average ₹12,650/g (today 1.2% below)
> Decision: ✅ BUY TODAY — GOLDBEES before 3:30 PM, or pay ₹11,000 to the shop.

---
