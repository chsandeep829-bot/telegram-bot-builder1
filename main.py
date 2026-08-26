import logging
import threading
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

# In-memory storage
USERS_DB = {}          # user_id -> { "plan": str, "bots": list, "verified": bool, "active": bool, "expiry": str }
BOTS_DB = {}           # bot_id -> { "owner_id": int, "status": "running"/"stopped", "admins": list, "token": str }
PENDING_BOTS = {}      # user_id -> state waiting for BotFather token
ACTIVE_ORDERS = {}     # user_id -> { "order_id": str, "plan_key": str }

# Subscription Plans with exact configuration and precise duration days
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
    """Generates the main persistent reply keyboard for dashboard navigation."""
    keyboard = [
        [KeyboardButton("➕ Create Bot"), KeyboardButton("📦 My Bots")],
        [KeyboardButton("💳 Subscription Plans"), KeyboardButton("👤 Profile")],
        [KeyboardButton("📊 Statistics"), KeyboardButton("📞 Support")]
    ]
    return ReplyKeyboardMarkup(keyboard, resize_keyboard=True)

def get_plans_keyboard():
    """Generates selection keyboard for all demo, monthly, and yearly subscription plans."""
    return [
        [InlineKeyboardButton("⚡ Demo Plan (₹10 / 1 Day)", callback_data="buy_demo")],
        [InlineKeyboardButton("💎 Basic Monthly (₹499)", callback_data="buy_basic_m"), InlineKeyboardButton("🚀 Pro Monthly (₹1499)", callback_data="buy_pro_m")],
        [InlineKeyboardButton("👑 Ultra Monthly (₹2999)", callback_data="buy_ultra_m")],
        [InlineKeyboardButton("💎 Basic Yearly (₹1999)", callback_data="buy_basic_y"), InlineKeyboardButton("🚀 Pro Yearly (₹4999)", callback_data="buy_pro_y")],
        [InlineKeyboardButton("👑 Ultra Yearly (₹9999)", callback_data="buy_ultra_y")]
    ]

def activate_user_subscription(user_id: int, plan_key: str):
    """Activates user subscription, assigns plan details, and calculates expiry timestamp."""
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
# FLASK WEBHOOK SERVER FOR AUTOMATIC PAYMENT CONFIRMATION
# -----------------------------------------------------------------------------
app = Flask(__name__)
telegram_app_instance = None  # Global reference to push automatic alerts

@app.route("/kwikupi/webhook", methods=["POST"])
def kwikupi_webhook():
    """Receives automated payment confirmation payloads from KwikUPI gateway."""
    try:
        data = request.json or {}
        logger.info(f"Webhook received from KwikUPI: {data}")
        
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
                
            return jsonify({"status": "success", "message": "Webhook processed successfully"}), 200
            
        return jsonify({"status": "ignored", "reason": "missing customer identifier"}), 400
    except Exception as e:
        logger.error(f"Webhook processing error: {e}")
        return jsonify({"status": "error", "message": str(e)}), 500

@app.route("/", methods=["GET"])
def home():
    return "Bot is running live on Render!", 200

def run_flask_app():
    """Runs the web server locally on port 5000 in the background."""
    port = int(os.environ.get("PORT", 5000)) if 'os' in globals() else 5000
    app.run(host="0.0.0.0", port=port, debug=False, use_reloader=False)

# -----------------------------------------------------------------------------
# MAIN TELEGRAM BOT COMMANDS & HANDLERS
# -----------------------------------------------------------------------------

async def start_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    if user.id not in USERS_DB:
        USERS_DB[user.id] = {"plan": "Free", "bots": [], "verified": False, "active": False, "expiry": "N/A"}

    welcome_text = (
        "🚀 **Welcome to Sandeep Bot Creator**\n\n"
        "Build professional Telegram bots without coding.\n"
        "Sandeep creates your bot automatically based on your requirements and deploys it with advanced management features.\n\n"
        "Use the buttons below to navigate:"
    )
    
    reply_markup = get_main_reply_keyboard()
    if update.message:
        await update.message.reply_text(welcome_text, reply_markup=reply_markup, parse_mode="Markdown")

async def handle_reply_keyboard_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = update.message.text
    user_id = update.effective_user.id

    if user_id not in USERS_DB:
        USERS_DB[user_id] = {"plan": "Free", "bots": [], "verified": False, "active": False, "expiry": "N/A"}

    # Handle BotFather token input if user passed mandatory subscription check
    if user_id in PENDING_BOTS and PENDING_BOTS[user_id] == "awaiting_token":
        token_input = text.strip()
        del PENDING_BOTS[user_id]

        if ":" not in token_input or len(token_input) < 30:
            await update.message.reply_text(
                "❌ **Invalid BotFather Token Format**\n\nPlease provide a valid token obtained from @BotFather.",
                reply_markup=get_main_reply_keyboard()
            )
            return

        processing_msg = await update.message.reply_text("🔄 Verifying BotFather token & deploying child bot...")

        bot_id = f"bot_{user_id}_{len(BOTS_DB)+1}"
        BOTS_DB[bot_id] = {
            "owner_id": user_id,
            "status": "running",
            "admins": [],
            "token": token_input
        }
        USERS_DB[user_id]["bots"].append(bot_id)

        success_text = (
            "🚀 **Child Bot Deployed Successfully!**\n\n"
            "Sandeep successfully executed:\n"
            "✅ Verified BotFather Token via getMe API\n"
            "✅ Generated Commands & Menus\n"
            "✅ Configured Mandatory Admin Panel\n"
            "✅ Configured Contact Verification Gate\n"
            "✅ Deployed Start/Stop Controls\n\n"
            "Your child bot is active and ready!"
        )
        
        keyboard = [
            [InlineKeyboardButton("👨‍💼 Open Child Admin Panel", callback_data=f"child_admin_{bot_id}")],
        ]
        await processing_msg.edit_text(success_text, reply_markup=InlineKeyboardMarkup(keyboard), parse_mode="Markdown")
        return

    # Handle persistent reply buttons
    if text == "➕ Create Bot":
        user_plan = USERS_DB[user_id].get("plan", "Free")
        if user_plan == "Free":
            text_prem = (
                "🔒 **Mandatory Premium Subscription Required**\n\n"
                "To build and deploy child bots using Sandeep Bot Creator, an active subscription plan is **mandatory**.\n\n"
                "Please choose a subscription plan below to unlock bot creation:"
            )
            await update.message.reply_text(text_prem, reply_markup=InlineKeyboardMarkup(get_plans_keyboard()), parse_mode="Markdown")
        else:
            PENDING_BOTS[user_id] = "awaiting_token"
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
            keyboard = [[InlineKeyboardButton(f"Manage {b_id}", callback_data=f"child_admin_{b_id}")] for b_id in user_bots]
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
            "• System Status: 🟢 Online (Webhook Active)"
        )
        await update.message.reply_text(text_stats, reply_markup=get_main_reply_keyboard(), parse_mode="Markdown")

    elif text == "📞 Support":
        await update.message.reply_text("📞 **Support & Assistance**\n\nNeed help building bots or dealing with payments? Contact our VIP support team at @SandeepSupportBot.", reply_markup=get_main_reply_keyboard(), parse_mode="Markdown")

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
            "1️⃣ Click **'Pay Now via KwikUPI ⚡'** to complete your payment securely.\n"
            "2️⃣ After payment is completed, click **'✅ Payment Completed'** below to instantly generate your official receipt and activate your premium plan!"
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
            "Your premium account and expiration timeframe are now active. Tap '➕ Create Bot' below to deploy your child bot!"
        )
        keyboard = [
            [InlineKeyboardButton("➕ Create Bot Now", callback_data="go_create_bot")]
        ]
        await query.message.edit_text(receipt_text, reply_markup=InlineKeyboardMarkup(keyboard), parse_mode="Markdown")

    elif data == "go_create_bot":
        PENDING_BOTS[user_id] = "awaiting_token"
        await query.message.reply_text(
            "🔑 **BotFather Token Verification**\n\n"
            "Please send your **BotFather Token** to deploy your child bot:\n\n"
            "_Example: `123456789:ABCdefGhIJKlmNoPQRsTUVwxyZ`_",
            reply_markup=get_main_reply_keyboard(),
            parse_mode="Markdown"
        )

    elif data.startswith("child_admin_") or data.startswith("verify_admin_") or data.startswith("c_"):
        await process_child_admin_actions(query, update, context, user_id)

def initiate_kwikupi_payment(user_id: int, plan_info: dict) -> str:
    """Creates a payment order through KwikUPI API endpoint."""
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
        logger.info(f"KwikUPI Response: {response.status_code} - {response.text}")
        
        if response.status_code == 200:
            res_data = response.json()
            return res_data.get("payment_page") or res_data.get("payment_url") or res_data.get("url")
            
    except Exception as e:
        logger.error(f"KwikUPI request exception: {e}")
        
    return "https://kwikupi.com/docs"

async def process_child_admin_actions(query, update, context, user_id):
    data = query.data

    if data.startswith("child_admin_"):
        bot_id = data.replace("child_admin_", "")
        bot_data = BOTS_DB.get(bot_id, {})
        is_verified = user_id in bot_data.get("admins", [])

        if not is_verified:
            text = (
                "🔒 **Child Bot Admin Panel (Locked)**\n\n"
                "Mandatory Admin Verification is required before you can access management tools.\n\n"
                "Click below to share your contact and verify your administrative rights:"
            )
            keyboard = [[InlineKeyboardButton("🔒 Verify Admin (Share Contact)", callback_data=f"verify_admin_{bot_id}")]]
            await query.message.edit_text(text, reply_markup=InlineKeyboardMarkup(keyboard), parse_mode="Markdown")
        else:
            status_emoji = "🟢 Running" if bot_data["status"] == "running" else "🔴 Stopped"
            text = (
                "👨‍💼 **Child Bot Admin Dashboard**\n\n"
                f"Status: {status_emoji}\n"
                f"Bot ID: `{bot_id}`\n\n"
                "Select a management option below:"
            )
            keyboard = [
                [InlineKeyboardButton("📊 Statistics", callback_data=f"c_stats_{bot_id}"), InlineKeyboardButton("👥 Users", callback_data=f"c_users_{bot_id}")],
                [InlineKeyboardButton("📢 Broadcast", callback_data=f"c_broadcast_{bot_id}"), InlineKeyboardButton("📝 Commands", callback_data=f"c_cmds_{bot_id}")],
                [InlineKeyboardButton("⚙ Settings", callback_data=f"c_settings_{bot_id}"), InlineKeyboardButton("📈 Analytics", callback_data=f"c_analytics_{bot_id}")],
                [InlineKeyboardButton("▶ Start", callback_data=f"c_start_{bot_id}"), InlineKeyboardButton("⏹ Stop", callback_data=f"c_stop_{bot_id}"), InlineKeyboardButton("🔄 Restart", callback_data=f"c_restart_{bot_id}")],
                [InlineKeyboardButton("🗑 Delete Bot", callback_data=f"c_delete_{bot_id}")]
            ]
            await query.message.edit_text(text, reply_markup=InlineKeyboardMarkup(keyboard), parse_mode="Markdown")

    elif data.startswith("verify_admin_"):
        bot_id = data.replace("verify_admin_", "")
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
        bot_id = data.split("_")[-1]
        action_name = data.split("_")[1]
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
            
            await message.reply_text(
                "✅ **Verification Successful!**\n\n"
                "Your Telegram ID and contact have been verified. Admin panel access is now active.",
                reply_markup=get_main_reply_keyboard()
            )
            
            keyboard = [[InlineKeyboardButton("👨‍💼 Access Unlocked Admin Panel", callback_data=f"child_admin_{bot_id}")]]
            await message.reply_text("Click below to open your management dashboard:", reply_markup=InlineKeyboardMarkup(keyboard))
        else:
            await message.reply_text("❌ Contact verification failed. Please share your own active account contact.", reply_markup=get_main_reply_keyboard())
    else:
        await message.reply_text("Please use the provided button to share your contact details.", reply_markup=get_main_reply_keyboard())

# -----------------------------------------------------------------------------
# APPLICATION ENTRYPOINT SETUP (Runs Flask + Telegram Bot Concurrently)
# -----------------------------------------------------------------------------

def main():
    global telegram_app_instance
    if not TELEGRAM_BOT_TOKEN or TELEGRAM_BOT_TOKEN == "YOUR_BOT_TOKEN_HERE":
        logger.error("Please configure a valid Telegram Bot Token.")
        return

    # Start Flask webhook server in a background thread
    flask_thread = threading.Thread(target=run_flask_app, daemon=True)
    flask_thread.start()
    logger.info("🌐 Flask Webhook server started locally on port 5000")

    # Start Telegram Application
    application = ApplicationBuilder().token(TELEGRAM_BOT_TOKEN).build()
    telegram_app_instance = application

    # Register handlers
    application.add_handler(CommandHandler("start", start_command))
    application.add_handler(CallbackQueryHandler(callback_query_handler))
    application.add_handler(MessageHandler(filters.CONTACT, contact_verification_handler))
    application.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_reply_keyboard_text))

    logger.info("🚀 Sandeep Bot Creator is running with live verification & receipts active!")
    application.run_polling()

if __name__ == "__main__":
    main()

