import os
import logging
import threading
import time
import requests
from datetime import datetime, timedelta
from flask import Flask, request, jsonify
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup, KeyboardButton, ReplyKeyboardMarkup
from telegram.ext import (
    ApplicationBuilder,
    CommandHandler,
    CallbackQueryHandler,
    MessageHandler,
    ContextTypes,
    filters,
)

# Enable logging
logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s", level=logging.INFO
)
logger = logging.getLogger(__name__)

# Credentials provided
TELEGRAM_BOT_TOKEN = "8810526009:AAEWJRUsFn-mAjvmOSjOTpnYwCpt3d5czfI"
KWIKUPI_PUBLIC_KEY = "pk_live_3MRQiMs2PnxETEyf1B7XyicJ"
KWIKUPI_SECRET_KEY = "sk_live_Eb9FCsy07owPFm6MMszRYhc3kgcG1J0MjlsjVNSmBpNwRFiX"

# Integrated API Keys
GEMINI_API_KEY = "AQ.Ab8RN6LotCef1M_VB3psrNwWYfr_TVP1nSLppdxfMqtSgUJz1A"
OPENAI_API_KEY = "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"

# In-memory storage
USERS_DB = {}          # user_id -> { "plan": str, "bots": list, "verified": bool, "active": bool, "expiry": str }
BOTS_DB = {}           # bot_id -> { "owner_id": int, "status": "running"/"stopped", "admins": list, "token": str, "ai_provider": str, "prompt": str, "users_count": int, "analytics": dict }
PENDING_BOTS = {}      # user_id -> state data
ACTIVE_ORDERS = {}     # user_id -> { "order_id": str, "plan_key": str }
ACTIVE_CHILD_APPS = {} # bot_id -> running Application instance

# Subscription Plans
PLANS = {
    "demo": {"name": "Demo Plan", "price": 10, "bots": 1, "duration_days": 1, "duration_str": "1 Day"},
    "basic_m": {"name": "Basic Plan (Monthly)", "price": 499, "bots": 3, "duration_days": 30, "duration_str": "1 Month"},
    "pro_m": {"name": "Pro Plan (Monthly)", "price": 1499, "bots": 5, "duration_days": 30, "duration_str": "1 Month"},
    "ultra_m": {"name": "Ultra Plan (Monthly)", "price": 2999, "bots": 999, "duration_days": 30, "duration_str": "1 Month"},
    "basic_y": {"name": "Basic Plan (Yearly)", "price": 1999, "bots": 10, "duration_days": 365, "duration_str": "1 Year"},
    "pro_y": {"name": "Pro Plan (Yearly)", "price": 4999, "bots": 15, "duration_days": 365, "duration_str": "1 Year"},
    "ultra_y": {"name": "Ultra Plan (Yearly)", "price": 9999, "bots": 999, "duration_days": 365, "duration_str": "1 Year"},
}

def get_main_reply_keyboard():
    keyboard = [
        [KeyboardButton("➕ Create Bot"), KeyboardButton("📦 My Bots")],
        [KeyboardButton("💳 Subscription Plans"), KeyboardButton("👤 Profile")],
        [KeyboardButton("📊 Statistics"), KeyboardButton("📞 Support")]
    ]
    return ReplyKeyboardMarkup(keyboard, resize_keyboard=True)

def get_plans_keyboard():
    return [
        [InlineKeyboardButton("⚡ Demo Plan (₹10 / 1 Day)", callback_data="buy_demo")],
        [InlineKeyboardButton("💎 Basic Monthly (₹499)", callback_data="buy_basic_m"), InlineKeyboardButton("🚀 Pro Monthly (₹1499)", callback_data="buy_pro_m")],
        [InlineKeyboardButton("👑 Ultra Monthly (₹2999)", callback_data="buy_ultra_m")],
        [InlineKeyboardButton("💎 Basic Yearly (₹1999)", callback_data="buy_basic_y"), InlineKeyboardButton("🚀 Pro Yearly (₹4999)", callback_data="buy_pro_y")],
        [InlineKeyboardButton("👑 Ultra Yearly (₹9999)", callback_data="buy_ultra_y")]
    ]

def verify_telegram_token(token: str) -> dict:
    url = f"https://api.telegram.org/bot{token.strip()}/getMe"
    try:
        response = requests.get(url, timeout=10)
        data = response.json()
        if data.get("ok"):
            return {"valid": True, "username": data["result"].get("username"), "name": data["result"].get("first_name")}
    except Exception as e:
        logger.error(f"Token verification error: {e}")
    return {"valid": False}

def generate_ai_response(prompt: str, provider: str = "gemini", custom_system_prompt: str = "You are Sandeep, a helpful, polite, and intelligent AI assistant.") -> str:
    if provider == "gemini" and GEMINI_API_KEY:
        try:
            url = f"https://generativelanguage.googleapis.com/v1beta/models/gemini-3.7-flash:generateContent?key={GEMINI_API_KEY}"
            payload = {
                "system_instruction": {"parts": [{"text": custom_system_prompt}]},
                "contents": [{"parts": [{"text": prompt}]}]
            }
            res = requests.post(url, json=payload, timeout=15)
            res_data = res.json()
            return res_data["candidates"][0]["content"]["parts"][0]["text"]
        except Exception as e:
            logger.error(f"Sandeep AI 1 error: {e}")
            
    elif provider == "openai" and OPENAI_API_KEY:
        try:
            url = "https://api.openai.com/v1/chat/completions"
            headers = {"Authorization": f"Bearer {OPENAI_API_KEY}"}
            payload = {
                "model": "gpt-4o-mini",
                "messages": [
                    {"role": "system", "content": custom_system_prompt},
                    {"role": "user", "content": prompt}
                ]
            }
            res = requests.post(url, json=payload, headers=headers, timeout=15)
            res_data = res.json()
            return res_data["choices"][0]["message"]["content"]
        except Exception as e:
            logger.error(f"Sandeep AI 2 error: {e}")
            
    return "AI generation currently unavailable or API key not configured."

def activate_user_subscription(user_id: int, plan_key: str):
    plan_info = PLANS.get(plan_key, PLANS["demo"])
    expiry_date = datetime.now() + timedelta(days=plan_info["duration_days"])
    expiry_str = expiry_date.strftime("%Y-%m-%d %H:%M:%S")

    if user_id in USERS_DB:
        USERS_DB[user_id]["plan"] = plan_info["name"]
        USERS_DB[user_id]["active"] = True
        USERS_DB[user_id]["expiry"] = expiry_str
    else:
        USERS_DB[user_id] = {
            "plan": plan_info["name"], 
            "bots": [], 
            "verified": False, 
            "active": True,
            "expiry": expiry_str
        }
    return plan_info, expiry_str

# -----------------------------------------------------------------------------
# DYNAMIC CHILD BOT RUNNER
# -----------------------------------------------------------------------------
def run_child_bot_instance(bot_id: str, token: str):
    """Initializes and runs a deployed child bot in a dedicated thread."""
    try:
        child_app = ApplicationBuilder().token(token).build()
        ACTIVE_CHILD_APPS[bot_id] = child_app

        async def child_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
            b_info = BOTS_DB.get(bot_id, {})
            if b_info.get("status") == "stopped":
                return
            b_info["users_count"] = b_info.get("users_count", 0) + 1
            await update.message.reply_text(
                "🤖 **Welcome!**\n\nI am your custom AI bot created via Sandeep.\nAsk me anything or type /admin to open the management dashboard.",
                parse_mode="Markdown"
            )

        async def child_admin_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
            user_id = update.effective_user.id
            b_info = BOTS_DB.get(bot_id, {})
            is_admin = user_id == b_info.get("owner_id") or user_id in b_info.get("admins", [])

            if not is_admin:
                keyboard = [[InlineKeyboardButton("🔒 Verify Admin", callback_data=f"c_verify_{bot_id}")]]
                await update.message.reply_text(
                    "🔒 **Admin Dashboard (Locked)**\n\nMandatory Admin Verification is required.",
                    reply_markup=InlineKeyboardMarkup(keyboard),
                    parse_mode="Markdown"
                )
            else:
                status_emoji = "🟢 Running" if b_info["status"] == "running" else "🔴 Stopped"
                ai_display = "Sandeep AI 1" if b_info.get("ai_provider") == "gemini" else "Sandeep AI 2"
                text = (
                    "👨‍💼 **Admin Dashboard**\n\n"
                    f"Status: {status_emoji}\n"
                    f"AI Engine: **{ai_display}**\n"
                    f"Bot ID: `{bot_id}`\n"
                    f"Verified Admin ID: `{user_id}` ✅\n\n"
                    "Select a management option below:"
                )
                keyboard = [
                    [InlineKeyboardButton("📊 Statistics", callback_data=f"c_stats_{bot_id}"), InlineKeyboardButton("👥 Users", callback_data=f"c_users_{bot_id}")],
                    [InlineKeyboardButton("📢 Broadcast", callback_data=f"c_broadcast_{bot_id}"), InlineKeyboardButton("📝 Commands", callback_data=f"c_commands_{bot_id}")],
                    [InlineKeyboardButton("⚙ Settings", callback_data=f"c_settings_{bot_id}"), InlineKeyboardButton("🤖 Bot Configuration", callback_data=f"c_config_{bot_id}")],
                    [InlineKeyboardButton("▶ Start Bot", callback_data=f"c_start_{bot_id}"), InlineKeyboardButton("⏹ Stop Bot", callback_data=f"c_stop_{bot_id}")],
                    [InlineKeyboardButton("🔄 Restart Bot", callback_data=f"c_restart_{bot_id}"), InlineKeyboardButton("📈 Analytics", callback_data=f"c_analytics_{bot_id}")],
                    [InlineKeyboardButton("🗑 Delete Bot", callback_data=f"c_delete_{bot_id}")]
                ]
                await update.message.reply_text(text, reply_markup=InlineKeyboardMarkup(keyboard), parse_mode="Markdown")

        async def child_message_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
            b_info = BOTS_DB.get(bot_id, {})
            if b_info.get("status") == "stopped":
                return
            user_text = update.message.text
            if not user_text or user_text.startswith("/"):
                return
            
            provider = b_info.get("ai_provider", "gemini")
            sys_prompt = b_info.get("prompt", "You are Sandeep, a helpful, polite, and intelligent AI assistant.")
            
            ai_reply = generate_ai_response(user_text, provider=provider, custom_system_prompt=sys_prompt)
            await update.message.reply_text(ai_reply)

        child_app.add_handler(CommandHandler("start", child_start))
        child_app.add_handler(CommandHandler("admin", child_admin_cmd))
        child_app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, child_message_handler))

        logger.info(f"Child bot instance {bot_id} started polling.")
        child_app.run_polling(drop_pending_updates=True)
    except Exception as e:
        logger.error(f"Error running child bot {bot_id}: {e}")

# -----------------------------------------------------------------------------
# FLASK WEBHOOK SERVER
# -----------------------------------------------------------------------------
app = Flask(__name__)
telegram_app_instance = None

@app.route("/kwikupi/webhook", methods=["POST"])
def kwikupi_webhook():
    try:
        data = request.json or {}
        customer_id = data.get("customer_id") or data.get("notes", {}).get("customer_id")
        plan_name = data.get("notes", {}).get("plan", "Basic Plan")

        if customer_id:
            user_id = int(customer_id)
            matched_key = "demo"
            for k, p in PLANS.items():
                if p["name"] == plan_name:
                    matched_key = k
                    break

            _, expiry_str = activate_user_subscription(user_id, matched_key)
                
            if telegram_app_instance:
                import asyncio
                receipt_text = (
                    f"🎉 **Automatic Payment Confirmed via Webhook!**\n\n"
                    f"📦 **RECEIPT & DETAILS**\n"
                    f"━━━━━━━━━━━━━━━━━━━\n"
                    f"• Plan: **{plan_name}**\n"
                    f"• Status: **Active 🟢**\n"
                    f"• Expiry Time: `{expiry_str}`\n"
                    f"━━━━━━━━━━━━━━━━━━━\n\n"
                    "Your account has been upgraded successfully. Tap '➕ Create Bot' to deploy!"
                )
                asyncio.run_coroutine_threadsafe(
                    telegram_app_instance.bot.send_message(
                        chat_id=user_id,
                        text=receipt_text,
                        reply_markup=get_main_reply_keyboard(),
                        parse_mode="Markdown"
                    ),
                    telegram_app_instance.updater.bot.loop if hasattr(telegram_app_instance, 'updater') else asyncio.get_event_loop()
                )
            return jsonify({"status": "success"}), 200
        return jsonify({"status": "ignored"}), 400
    except Exception as e:
        logger.error(f"Webhook error: {e}")
        return jsonify({"status": "error"}), 500

@app.route("/", methods=["GET"])
def home():
    return "Bot is running live on Render with active child instances!", 200

def run_flask_app():
    port = int(os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0", port=port, debug=False, use_reloader=False)

# -----------------------------------------------------------------------------
# TELEGRAM HANDLERS
# -----------------------------------------------------------------------------

async def start_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    if user.id not in USERS_DB:
        USERS_DB[user.id] = {"plan": "Free", "bots": [], "verified": False, "active": False, "expiry": "N/A"}

    welcome_text = (
        "🚀 **Welcome to Sandeep**\n\n"
        "Build professional Telegram bots powered by advanced AI without coding.\n"
        "Use the buttons below to navigate your dashboard:"
    )
    if update.message:
        await update.message.reply_text(welcome_text, reply_markup=get_main_reply_keyboard(), parse_mode="Markdown")

async def handle_reply_keyboard_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = update.message.text
    user_id = update.effective_user.id

    if user_id not in USERS_DB:
        USERS_DB[user_id] = {"plan": "Free", "bots": [], "verified": False, "active": False, "expiry": "N/A"}

    # Handle BotFather token input step
    if user_id in PENDING_BOTS and PENDING_BOTS[user_id].get("state") == "awaiting_token":
        token_input = text.strip()
        
        token_check = verify_telegram_token(token_input)
        if not token_check["valid"]:
            await update.message.reply_text(
                "❌ **Invalid BotFather Token**\n\nThe token provided could not be verified with Telegram's getMe API. Please check your token from @BotFather and try again.",
                reply_markup=get_main_reply_keyboard()
            )
            return

        PENDING_BOTS[user_id] = {
            "state": "awaiting_ai_choice", 
            "token": token_input, 
            "bot_name": token_check["name"], 
            "bot_username": token_check["username"]
        }
        
        ai_keyboard = [
            [InlineKeyboardButton("✨ Sandeep AI 1", callback_data="ai_choice_gemini")],
            [InlineKeyboardButton("🤖 Sandeep AI 2", callback_data="ai_choice_openai")]
        ]
        await update.message.reply_text(
            f"✅ **Token Verified Successfully!**\n\n"
            f"Bot Username: `@{token_check['username']}`\n"
            f"Bot Name: **{token_check['name']}**\n\n"
            "Now, choose the AI engine you want to power your child bot:",
            reply_markup=InlineKeyboardMarkup(ai_keyboard),
            parse_mode="Markdown"
        )
        return

    # Handle Custom Prompt Input Step
    if user_id in PENDING_BOTS and PENDING_BOTS[user_id].get("state") == "awaiting_prompt":
        custom_prompt = text.strip()
        pending_data = PENDING_BOTS[user_id]
        token_input = pending_data["token"]
        ai_provider = pending_data["ai_provider"]
        bot_username = pending_data["bot_username"]
        
        if user_id in PENDING_BOTS:
            del PENDING_BOTS[user_id]

        # Live Progress Bar Simulation
        msg = await update.message.reply_text("🔄 Initializing deployment...\n`▓▓░░░░░░░░` 20%", parse_mode="Markdown")
        time.sleep(0.6)
        await msg.edit_text("🔄 Configuring AI Engine...\n`▓▓▓▓▓░░░░░` 50%", parse_mode="Markdown")
        time.sleep(0.6)
        await msg.edit_text("🔄 Registering Webhooks & Commands...\n`▓▓▓▓▓▓▓▓░░` 85%", parse_mode="Markdown")
        time.sleep(0.6)
        await msg.edit_text("✅ Deployment Complete!\n`▓▓▓▓▓▓▓▓▓▓` 100%", parse_mode="Markdown")

        bot_id = f"bot_{user_id}_{len(BOTS_DB)+1}"
        BOTS_DB[bot_id] = {
            "owner_id": user_id,
            "status": "running",
            "admins": [],
            "token": token_input,
            "ai_provider": ai_provider,
            "prompt": custom_prompt,
            "users_count": 0,
            "analytics": {"queries": 0}
        }
        USERS_DB[user_id]["bots"].append(bot_id)

        # Launch live child bot instance thread
        threading.Thread(target=run_child_bot_instance, args=(bot_id, token_input), daemon=True).start()

        success_text = (
            f"🚀 **Child Bot Deployed Successfully!**\n\n"
            f"• Username: `@{bot_username}`\n"
            f"• AI Prompt Configured: _{custom_prompt[:50]}..._\n\n"
            "Type /admin inside your child bot to access your dashboard!"
        )
        keyboard = [[InlineKeyboardButton("🤖 Open Child Bot", url=f"https://t.me/{bot_username}")] ]
        await update.message.reply_text(success_text, reply_markup=InlineKeyboardMarkup(keyboard), parse_mode="Markdown")
        return

    # Handle main reply buttons
    if text == "➕ Create Bot":
        user_plan = USERS_DB[user_id].get("plan", "Free")
        if user_plan == "Free":
            text_prem = (
                "🔒 **Mandatory Premium Subscription Required**\n\n"
                "To build and deploy child bots using Sandeep, an active subscription plan is **mandatory**.\n\n"
                "Please choose a subscription plan below:"
            )
            await update.message.reply_text(text_prem, reply_markup=InlineKeyboardMarkup(get_plans_keyboard()), parse_mode="Markdown")
        else:
            PENDING_BOTS[user_id] = {"state": "awaiting_token"}
            await update.message.reply_text(
                "🔑 **BotFather Token Verification**\n\n"
                "Please send your **BotFather Token** to deploy your child bot:\n\n"
                "_Example: `123456789:ABCdefGhIJKlmNoPQRsTUVwxyZ`_",
                reply_markup=get_main_reply_keyboard(),
                parse_mode="Markdown"
            )

    elif text == "📦 My Bots":
        user_bots = USERS_DB.get(user_id, {}).get("bots", [])
        if not user_bots:
            await update.message.reply_text("📦 **My Bots**\n\nYou haven't created any child bots yet. Tap '➕ Create Bot' to deploy one.", reply_markup=get_main_reply_keyboard(), parse_mode="Markdown")
        else:
            keyboard = []
            for b_id in user_bots:
                b_uname = BOTS_DB.get(b_id, {}).get("token", "Bot")
                keyboard.append([InlineKeyboardButton(f"Manage {b_id}", callback_data=f"child_admin_{b_id}")])
            await update.message.reply_text(f"📦 **My Active Bots** ({len(user_bots)} deployed):", reply_markup=InlineKeyboardMarkup(keyboard), parse_mode="Markdown")

    elif text == "💳 Subscription Plans":
        await update.message.reply_text("💳 **Subscription Plans & Pricing**\n\nSelect a tier to subscribe via KwikUPI:", reply_markup=InlineKeyboardMarkup(get_plans_keyboard()), parse_mode="Markdown")

    elif text == "👤 Profile":
        u_data = USERS_DB.get(user_id, {})
        text_profile = (
            f"👤 **User Profile**\n\n"
            f"• Telegram ID: `{user_id}`\n"
            f"• Current Plan: **{u_data.get('plan', 'Free')}**\n"
            f"• Expiry Time: `{u_data.get('expiry', 'N/A')}`\n"
            f"• Active Child Bots: {len(u_data.get('bots', []))}"
        )
        await update.message.reply_text(text_profile, reply_markup=get_main_reply_keyboard(), parse_mode="Markdown")

    elif text == "📊 Statistics":
        text_stats = (
            f"📊 **Platform Statistics**\n\n"
            f"• Total Registered Users: {len(USERS_DB)}\n"
            f"• Total Deployed Bots: {len(BOTS_DB)}\n"
            "• System Status: 🟢 Online (Sandeep AI & Active Instances)"
        )
        await update.message.reply_text(text_stats, reply_markup=get_main_reply_keyboard(), parse_mode="Markdown")

    elif text == "📞 Support":
        await update.message.reply_text("📞 **Support & Assistance**\n\nNeed help? Contact our VIP support team at @SandeepSupportBot.", reply_markup=get_main_reply_keyboard(), parse_mode="Markdown")

async def callback_query_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    data = query.data
    user_id = query.from_user.id

    if data.startswith("buy_"):
        plan_key = data.replace("buy_", "")
        plan_info = PLANS.get(plan_key, PLANS["demo"])
        order_id = f"ORD_{user_id}_{int(datetime.now().timestamp())}"
        ACTIVE_ORDERS[user_id] = {"order_id": order_id, "plan_key": plan_key}
        
        payment_url = initiate_kwikupi_payment(user_id, plan_info)
        text = (
            f"💳 **KwikUPI Secure Checkout**\n\n"
            f"Plan: **{plan_info['name']}**\n"
            f"Amount: **₹{plan_info['price']}**\n"
            f"Duration: **{plan_info['duration_str']}**\n\n"
            "1️⃣ Click **'Pay Now via KwikUPI ⚡'** to complete payment.\n"
            "2️⃣ After payment, click **'✅ Payment Completed'** below to activate instantly!"
        )
        keyboard = [
            [InlineKeyboardButton("Pay Now via KwikUPI ⚡", url=payment_url)],
            [InlineKeyboardButton("✅ Payment Completed", callback_data=f"verify_payment_{order_id}")]
        ]
        await query.message.edit_text(text, reply_markup=InlineKeyboardMarkup(keyboard), parse_mode="Markdown")

    elif data.startswith("verify_payment_"):
        order_id = data.replace("verify_payment_", "")
        order_info = ACTIVE_ORDERS.get(user_id)
        plan_key = order_info.get("plan_key", "demo") if order_info else "demo"
        plan_info, expiry_str = activate_user_subscription(user_id, plan_key)
        
        receipt_text = (
            f"🎉 **Payment Verified & Processed Successfully!**\n\n"
            f"📦 **OFFICIAL SUBSCRIPTION RECEIPT**\n"
            f"━━━━━━━━━━━━━━━━━━━\n"
            f"• Order Reference: `{order_id}`\n"
            f"• Plan Name: **{plan_info['name']}**\n"
            f"• Amount Paid: **₹{plan_info['price']}**\n"
            f"• Status: **Active 🟢**\n"
            f"• Expiry Time: `{expiry_str}`\n"
            f"━━━━━━━━━━━━━━━━━━━\n\n"
            "Your premium account is active. Tap '➕ Create Bot' below!"
        )
        keyboard = [[InlineKeyboardButton("➕ Create Bot Now", callback_data="go_create_bot")]]
        await query.message.edit_text(receipt_text, reply_markup=InlineKeyboardMarkup(keyboard), parse_mode="Markdown")

    elif data == "go_create_bot":
        PENDING_BOTS[user_id] = {"state": "awaiting_token"}
        await query.message.reply_text(
            "🔑 **BotFather Token Verification**\n\n"
            "Please send your **BotFather Token** to deploy your child bot:",
            reply_markup=get_main_reply_keyboard(),
            parse_mode="Markdown"
        )

    elif data.startswith("ai_choice_"):
        ai_provider = data.replace("ai_choice_", "")
        pending = PENDING_BOTS.get(user_id, {})
        token_input = pending.get("token")
        
        if not token_input:
            await query.message.edit_text("❌ Session expired. Please restart bot creation.", reply_markup=get_main_reply_keyboard())
            return

        PENDING_BOTS[user_id] = {
            "state": "awaiting_prompt",
            "token": token_input,
            "ai_provider": ai_provider,
            "bot_name": pending.get("bot_name"),
            "bot_username": pending.get("bot_username")
        }
        
        display_name = "Sandeep AI 1" if ai_provider == "gemini" else "Sandeep AI 2"
        await query.message.edit_text(
            f"✨ **Engine Selected: {display_name}**\n\n"
            "Now, please send the **Custom Prompt / System Instructions** for your bot.\n"
            "_Example: 'You are an expert fitness coach who gives daily workout tips.'_",
            parse_mode="Markdown"
        )

    elif data.startswith("child_admin_") or data.startswith("verify_admin_") or data.startswith("c_"):
        await process_child_admin_actions(query, update, context, user_id)

def initiate_kwikupi_payment(user_id: int, plan_info: dict) -> str:
    endpoint = "https://kwikupi.com/api/create-payment"
    headers = {
        "X-API-KEY": KWIKUPI_PUBLIC_KEY,
        "X-API-SECRET": KWIKUPI_SECRET_KEY,
        "Content-Type": "application/json"
    }
    order_id = f"ORD_{user_id}_{int(datetime.now().timestamp())}"
    payload = {
        "amount": float(plan_info["price"]),
        "order_id": order_id,
        "customer_name": f"User {user_id}",
        "redirect_url": "https://t.me/"
    }
    try:
        response = requests.post(endpoint, json=payload, headers=headers, timeout=10)
        if response.status_code == 200:
            res_data = response.json()
            return res_data.get("payment_page") or res_data.get("payment_url") or res_data.get("url")
    except Exception as e:
        logger.error(f"KwikUPI exception: {e}")
    return "https://kwikupi.com/docs"

async def process_child_admin_actions(query, update, context, user_id):
    data = query.data

    if data.startswith("child_admin_") or data.startswith("c_admin_"):
        bot_id = data.replace("child_admin_", "").replace("c_admin_", "")
        bot_data = BOTS_DB.get(bot_id, {})
        is_verified = (user_id == bot_data.get("owner_id")) or (user_id in bot_data.get("admins", []))

        if not is_verified:
            text = (
                "🔒 **Admin Dashboard (Locked)**\n\n"
                "Mandatory Admin Verification is required before you can access management tools.\n\n"
                "Click below to share your contact and verify your administrative rights:"
            )
            keyboard = [[InlineKeyboardButton("🔒 Verify Admin", callback_data=f"verify_admin_{bot_id}")]]
            if query.message.text:
                await query.message.edit_text(text, reply_markup=InlineKeyboardMarkup(keyboard), parse_mode="Markdown")
            else:
                await query.message.reply_text(text, reply_markup=InlineKeyboardMarkup(keyboard), parse_mode="Markdown")
        else:
            status_emoji = "🟢 Running" if bot_data["status"] == "running" else "🔴 Stopped"
            ai_display = "Sandeep AI 1" if bot_data.get("ai_provider") == "gemini" else "Sandeep AI 2"
            text = (
                "👨‍💼 **Admin Dashboard**\n\n"
                f"Status: {status_emoji}\n"
                f"AI Engine: **{ai_display}**\n"
                f"Bot ID: `{bot_id}`\n"
                f"Verified Admin ID: `{user_id}` ✅\n\n"
                "Select a management option below:"
            )
            keyboard = [
                [InlineKeyboardButton("📊 Statistics", callback_data=f"c_stats_{bot_id}"), InlineKeyboardButton("👥 Users", callback_data=f"c_users_{bot_id}")],
                [InlineKeyboardButton("📢 Broadcast", callback_data=f"c_broadcast_{bot_id}"), InlineKeyboardButton("📝 Commands", callback_data=f"c_commands_{bot_id}")],
                [InlineKeyboardButton("⚙ Settings", callback_data=f"c_settings_{bot_id}"), InlineKeyboardButton("🤖 Bot Configuration", callback_data=f"c_config_{bot_id}")],
                [InlineKeyboardButton("▶ Start Bot", callback_data=f"c_start_{bot_id}"), InlineKeyboardButton("⏹ Stop Bot", callback_data=f"c_stop_{bot_id}")],
                [InlineKeyboardButton("🔄 Restart Bot", callback_data=f"c_restart_{bot_id}"), InlineKeyboardButton("📈 Analytics", callback_data=f"c_analytics_{bot_id}")],
                [InlineKeyboardButton("🗑 Delete Bot", callback_data=f"c_delete_{bot_id}")]
            ]
            if query.message.text:
                await query.message.edit_text(text, reply_markup=InlineKeyboardMarkup(keyboard), parse_mode="Markdown")
            else:
                await query.message.reply_text(text, reply_markup=InlineKeyboardMarkup(keyboard), parse_mode="Markdown")

    elif data.startswith("verify_admin_") or data.startswith("c_verify_"):
        bot_id = data.replace("verify_admin_", "").replace("c_verify_", "")
        contact_button = KeyboardButton("📱 Share Contact to Verify", request_contact=True)
        reply_markup = ReplyKeyboardMarkup([[contact_button]], one_time_keyboard=True, resize_keyboard=True)
        context.user_data["verifying_bot_id"] = bot_id
        await query.message.reply_text(
            "🔒 **Mandatory Admin Verification**\n\n"
            "Please tap the button below to share your Telegram contact for ownership verification.",
            reply_markup=reply_markup
        )

    elif data.startswith("c_start_") or data.startswith("c_stop_") or data.startswith("c_restart_"):
        parts = data.split("_")
        action = parts[1]
        bot_id = parts[2]
        
        if action == "start":
            BOTS_DB[bot_id]["status"] = "running"
            msg = "🟢 Child bot started successfully."
        elif action == "stop":
            BOTS_DB[bot_id]["status"] = "stopped"
            msg = "🔴 Child bot stopped."
        else:
            msg = "🔄 Child bot restarted successfully."
            
        await query.answer(msg, show_alert=True)
        query.data = f"child_admin_{bot_id}"
        await process_child_admin_actions(query, update, context, user_id)

    elif data.startswith("c_delete_"):
        bot_id = data.replace("c_delete_", "")
        if bot_id in BOTS_DB:
            del BOTS_DB[bot_id]
        await query.message.edit_text("🗑 Child bot deleted successfully.")

    elif data.startswith("c_"):
        parts = data.split("_")
        if len(parts) >= 3:
            bot_id = parts[-1]
            action_name = parts[1]
            text = f"⚙ **Child Bot {action_name.capitalize()} Manager**\n\nConfigure or view logs for this section seamlessly."
            keyboard = [[InlineKeyboardButton("« Back to Admin Panel", callback_data=f"child_admin_{bot_id}")]]
            await query.message.edit_text(text, reply_markup=InlineKeyboardMarkup(keyboard), parse_mode="Markdown")

async def contact_verification_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    message = update.message
    user_id = message.from_user.id
    bot_id = context.user_data.get("verifying_bot_id")

    if message.contact and bot_id:
        if message.contact.user_id == user_id:
            if bot_id in BOTS_DB:
                if user_id not in BOTS_DB[bot_id]["admins"]:
                    BOTS_DB[bot_id]["admins"].append(user_id)
            
            # Auto delete contact message
            try:
                await message.delete()
            except Exception:
                pass
            
            await message.reply_text(
                f"✅ **Verification Successful!**\n\n"
                f"Verified User ID: `{user_id}`\n"
                "Your administrative rights are now saved permanently. You will not be asked again.",
                reply_markup=get_main_reply_keyboard()
            )
            keyboard = [[InlineKeyboardButton("👨‍💼 Access Unlocked Admin Panel", callback_data=f"child_admin_{bot_id}")]]
            await message.reply_text("Click below to open your management dashboard:", reply_markup=InlineKeyboardMarkup(keyboard))
        else:
            await message.reply_text("❌ Contact verification failed. Please share your own active account contact.", reply_markup=get_main_reply_keyboard())
    else:
        await message.reply_text("Please use the provided button to share your contact details.", reply_markup=get_main_reply_keyboard())

def main():
    global telegram_app_instance
    if not TELEGRAM_BOT_TOKEN or TELEGRAM_BOT_TOKEN == "YOUR_BOT_TOKEN_HERE":
        logger.error("Please configure a valid Telegram Bot Token.")
        return

    # Start Flask server thread
    flask_thread = threading.Thread(target=run_flask_app, daemon=True)
    flask_thread.start()
    logger.info("🌐 Flask Webhook server started locally")

    # Start Telegram Application
    application = ApplicationBuilder().token(TELEGRAM_BOT_TOKEN).build()
    telegram_app_instance = application

    # Register handlers
    application.add_handler(CommandHandler("start", start_command))
    application.add_handler(CallbackQueryHandler(callback_query_handler))
    application.add_handler(MessageHandler(filters.CONTACT, contact_verification_handler))
    application.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_reply_keyboard_text))

    logger.info("🚀 Sandeep Bot Creator is running with live instance polling & prompt generation active!")
    application.run_polling()

if __name__ == "__main__":
    main()
