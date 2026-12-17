# Telegram Bot Setup

TeleOps works immediately in simulator mode without a Telegram token. To connect a live Telegram bot, configure the environment variables below.

## 1. Create a Bot Token

1. Open `@BotFather` in Telegram and run `/newbot`.
2. Copy the bot token into `TELEGRAM_BOT_TOKEN`.
3. Generate a random webhook secret string and set `TELEGRAM_WEBHOOK_SECRET`.
4. Add your numeric Telegram admin user or group IDs (comma-separated) to `TELEGRAM_ADMIN_CHAT_IDS` if you want inline Approve and Reject buttons forwarded to operators inside Telegram.

## 2. Run Locally with Long Polling

```bash
python -m venv .venv
source .venv/bin/activate  # On Windows: .venv\Scripts\Activate.ps1
pip install -r requirements.txt
python -m teleops.bot
```

Supported bot commands:
- `/start`: Introduces the support desk and prints quick examples.
- `/order <ORD-ID>`: Looks up the verified order record and returns courier, tracking code, and ETA.
- Any natural-language English or Romanian order request triggers the FSM pipeline.

## 3. Connect Webhook Mode (Vercel or Public HTTPS)

Register the webhook URL with Telegram so updates route to `POST /api/telegram/webhook`:

```bash
curl -X POST "https://api.telegram.org/bot${TELEGRAM_BOT_TOKEN}/setWebhook" \
  -H "Content-Type: application/json" \
  -d '{
    "url": "https://your-vercel-domain.vercel.app/api/telegram/webhook",
    "secret_token": "'"${TELEGRAM_WEBHOOK_SECRET}"'"
  }'
```

The endpoint verifies `X-Telegram-Bot-Api-Secret-Token` with constant-time comparison (`hmac.compare_digest`) and deduplicates repeated `update_id` deliveries.
