"""
╔══════════════════════════════════════════════════════════════════╗
║  📰 NEWS & WEATHER BOT — Bot 8                                   ║
║  Live weather | News by category/country | Daily digest          ║
║  Subscriptions | Multi-language | Admin panel                    ║
╚══════════════════════════════════════════════════════════════════╝
Env vars:
  BOT_TOKEN        — from BotFather
  OWNER_IDS        — comma-separated admin IDs
  OPENWEATHER_KEY  — OpenWeatherMap API key (free tier)
  NEWS_API_KEY     — NewsAPI.org key (free tier)
  WEBHOOK_URL      — (optional) for production
"""
import asyncio
import logging
import os
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from telegram import (
    Update, InlineKeyboardButton, InlineKeyboardMarkup, BotCommand
)
from telegram.ext import (
    Application, CommandHandler, MessageHandler, CallbackQueryHandler,
    filters, ContextTypes
)
from aiohttp import web
import aiosqlite

from shared.i18n import get_text, LANGUAGES, get_language_keyboard
from shared.db.database import Database
from shared.security.security import RateLimiter, validator
from shared.admin.admin_panel import attach_admin_handlers

logging.basicConfig(
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    level=logging.INFO,
    handlers=[logging.StreamHandler(), logging.FileHandler("news_bot.log")]
)
logger = logging.getLogger(__name__)

BOT_TOKEN       = os.environ["BOT_TOKEN"]
OWNER_IDS       = [int(x) for x in os.environ.get("OWNER_IDS", "0").split(",") if x.strip()]
OPENWEATHER_KEY = os.environ.get("OPENWEATHER_KEY", "")
NEWS_API_KEY    = os.environ.get("NEWS_API_KEY", "")
WEBHOOK_URL     = os.environ.get("WEBHOOK_URL", "")
PORT            = int(os.environ.get("PORT", 10000))
WEBHOOK_PATH    = "/webhook"

db = Database("news_bot.db")
rl = RateLimiter(max_calls=10, period=60)

NEWS_CATEGORIES = {
    "general":       "🌐 General",
    "technology":    "💻 Technology",
    "business":      "💼 Business",
    "sports":        "⚽ Sports",
    "entertainment": "🎬 Entertainment",
    "health":        "💊 Health",
    "science":       "🔬 Science",
}

NEWS_COUNTRIES = {
    "us": "🇺🇸 USA",
    "gb": "🇬🇧 UK",
    "pk": "🇵🇰 Pakistan",
    "in": "🇮🇳 India",
    "sa": "🇸🇦 Saudi Arabia",
    "ae": "🇦🇪 UAE",
    "cn": "🇨🇳 China",
    "ru": "🇷🇺 Russia",
    "de": "🇩🇪 Germany",
    "fr": "🇫🇷 France",
}

def main_keyboard(lang: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("🌤️ Weather",      callback_data="nw_weather"),
            InlineKeyboardButton("📰 Top News",     callback_data="nw_news"),
        ],
        [
            InlineKeyboardButton("🗂️ By Category",  callback_data="nw_category"),
            InlineKeyboardButton("🌍 By Country",   callback_data="nw_country"),
        ],
        [
            InlineKeyboardButton("🔔 Subscribe",    callback_data="nw_subscribe"),
            InlineKeyboardButton("📋 My Subs",      callback_data="nw_mysubs"),
        ],
        [
            InlineKeyboardButton("🌐 Language",     callback_data="nw_lang"),
            InlineKeyboardButton("❓ Help",          callback_data="nw_help"),
        ],
    ])

def category_keyboard() -> InlineKeyboardMarkup:
    buttons = []
    items = list(NEWS_CATEGORIES.items())
    for i in range(0, len(items), 2):
        row = [InlineKeyboardButton(label, callback_data=f"nwcat_{code}")
               for code, label in items[i:i+2]]
        buttons.append(row)
    buttons.append([InlineKeyboardButton("⬅️ Back", callback_data="nw_menu")])
    return InlineKeyboardMarkup(buttons)

def country_keyboard() -> InlineKeyboardMarkup:
    buttons = []
    items = list(NEWS_COUNTRIES.items())
    for i in range(0, len(items), 2):
        row = [InlineKeyboardButton(label, callback_data=f"nwcountry_{code}")
               for code, label in items[i:i+2]]
        buttons.append(row)
    buttons.append([InlineKeyboardButton("⬅️ Back", callback_data="nw_menu")])
    return InlineKeyboardMarkup(buttons)

async def cmd_start(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    await db.upsert_user(user.id, user.username, user.first_name, user.last_name)
    lang = await db.get_user_language(user.id)
    text = (
        f"📰 *News & Weather Bot*\n\n"
        f"{get_text('welcome', lang, name=user.first_name)}\n\n"
        f"Stay informed with:\n"
        f"• 🌤️ Live weather for any city\n"
        f"• 📰 Top news from around the world\n"
        f"• 🗂️ News by category (Tech, Sports, etc.)\n"
        f"• 🌍 News by country\n"
        f"• 🔔 Daily digest subscriptions\n\n"
        f"_Type a city name for weather, or choose from the menu!_"
    )
    await update.message.reply_text(text, parse_mode="Markdown",
                                    reply_markup=main_keyboard(lang))

async def cmd_help(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    lang = await db.get_user_language(user.id)
    text = (
        f"📖 *{get_text('help_title', lang)}*\n\n"
        f"*Commands:*\n"
        f"/start — Main menu\n"
        f"/weather [city] — Get weather\n"
        f"/news — Top headlines\n"
        f"/subscribe — Subscribe to daily digest\n"
        f"/unsubscribe — Cancel subscription\n"
        f"/language — Change language\n"
        f"/admin — Admin panel\n\n"
        f"*Quick weather:*\n"
        f"Just type a city name: `London`, `Karachi`, `Dubai`\n\n"
        f"*API Keys needed:*\n"
        f"• Weather: OpenWeatherMap (free)\n"
        f"• News: NewsAPI.org (free)"
    )
    await update.message.reply_text(text, parse_mode="Markdown")

async def cmd_weather(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    lang = await db.get_user_language(user.id)
    args = ctx.args
    if args:
        city = " ".join(args)
        await _get_weather(update.message, city, lang)
    else:
        ctx.user_data["nw_mode"] = "weather"
        await update.message.reply_text(
            "🌤️ Type a city name to get weather:",
            reply_markup=InlineKeyboardMarkup([[
                InlineKeyboardButton("⬅️ Back", callback_data="nw_menu")
            ]])
        )

async def cmd_news(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    lang = await db.get_user_language(user.id)
    await _get_news(update.message, "general", "us", lang)

async def cmd_language(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        get_text("choose_language", "en"),
        reply_markup=get_language_keyboard()
    )

async def _get_weather(message, city: str, lang: str):
    if not OPENWEATHER_KEY:
        await message.reply_text(
            "⚠️ *Weather requires OpenWeatherMap API key.*\n\n"
            "Set `OPENWEATHER_KEY` env var.\n"
            "Get free key at: https://openweathermap.org/api",
            parse_mode="Markdown"
        )
        return

    try:
        import aiohttp
        async with aiohttp.ClientSession() as session:
            async with session.get(
                f"https://api.openweathermap.org/data/2.5/weather",
                params={"q": city, "appid": OPENWEATHER_KEY, "units": "metric"}
            ) as r:
                if r.status == 404:
                    await message.reply_text(f"❌ City '{city}' not found.")
                    return
                data = await r.json()

        temp     = data["main"]["temp"]
        feels    = data["main"]["feels_like"]
        humidity = data["main"]["humidity"]
        desc     = data["weather"][0]["description"].title()
        wind     = data["wind"]["speed"]
        country  = data["sys"]["country"]
        icon_map = {
            "Clear": "☀️", "Clouds": "☁️", "Rain": "🌧️",
            "Snow": "❄️", "Thunderstorm": "⛈️", "Drizzle": "🌦️",
            "Mist": "🌫️", "Fog": "🌫️",
        }
        main_weather = data["weather"][0]["main"]
        icon = icon_map.get(main_weather, "🌡️")

        await message.reply_text(
            f"{icon} *Weather in {city.title()}, {country}*\n\n"
            f"🌡️ Temperature: `{temp:.1f}°C` (feels like `{feels:.1f}°C`)\n"
            f"💧 Humidity: `{humidity}%`\n"
            f"💨 Wind: `{wind} m/s`\n"
            f"📝 Condition: {desc}\n\n"
            f"🕐 Updated: {datetime.now().strftime('%H:%M UTC')}",
            parse_mode="Markdown"
        )
    except Exception as e:
        await message.reply_text(f"❌ Weather error: {str(e)[:100]}")

async def _get_news(message, category: str, country: str, lang: str, count: int = 5):
    if not NEWS_API_KEY:
        # Fallback: show sample news
        await message.reply_text(
            "⚠️ *News requires NewsAPI key.*\n\n"
            "Set `NEWS_API_KEY` env var.\n"
            "Get free key at: https://newsapi.org\n\n"
            "📰 *Sample Headlines:*\n"
            "• Technology advances in AI continue to accelerate\n"
            "• Global markets show mixed signals today\n"
            "• Scientists discover new species in deep ocean\n"
            "• Sports: Major championship results announced",
            parse_mode="Markdown"
        )
        return

    try:
        import aiohttp
        cat_label = NEWS_CATEGORIES.get(category, "General")
        async with aiohttp.ClientSession() as session:
            async with session.get(
                "https://newsapi.org/v2/top-headlines",
                params={
                    "category": category,
                    "country":  country,
                    "pageSize": count,
                    "apiKey":   NEWS_API_KEY,
                }
            ) as r:
                data = await r.json()

        articles = data.get("articles", [])
        if not articles:
            await message.reply_text(f"📰 No news found for {cat_label}.")
            return

        lines = [f"📰 *Top {cat_label} News*\n"]
        for i, art in enumerate(articles[:5], 1):
            title  = art.get("title", "No title")[:80]
            source = art.get("source", {}).get("name", "Unknown")
            url    = art.get("url", "")
            lines.append(f"{i}. [{title}]({url})\n   📡 _{source}_\n")

        await message.reply_text(
            "\n".join(lines),
            parse_mode="Markdown",
            disable_web_page_preview=True
        )
    except Exception as e:
        await message.reply_text(f"❌ News error: {str(e)[:100]}")

async def callback_handler(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    user  = query.from_user
    lang  = await db.get_user_language(user.id)
    data  = query.data

    if data == "nw_lang":
        await query.message.edit_text(
            get_text("choose_language", lang),
            reply_markup=get_language_keyboard()
        )
    elif data.startswith("lang_"):
        new_lang = data[5:]
        if validator.is_valid_language(new_lang):
            await db.set_user_language(user.id, new_lang)
            await query.message.edit_text(
                get_text("language_set", new_lang),
                reply_markup=main_keyboard(new_lang)
            )
    elif data == "nw_menu":
        await query.message.edit_text(
            "📰 *News & Weather Bot*",
            parse_mode="Markdown",
            reply_markup=main_keyboard(lang)
        )
    elif data == "nw_weather":
        ctx.user_data["nw_mode"] = "weather"
        await query.message.edit_text(
            "🌤️ *Weather*\n\nType a city name:",
            parse_mode="Markdown",
            reply_markup=InlineKeyboardMarkup([[
                InlineKeyboardButton("⬅️ Back", callback_data="nw_menu")
            ]])
        )
    elif data == "nw_news":
        await _get_news(query.message, "general", "us", lang)
    elif data == "nw_category":
        await query.message.edit_text(
            "🗂️ *Choose News Category:*",
            parse_mode="Markdown",
            reply_markup=category_keyboard()
        )
    elif data == "nw_country":
        await query.message.edit_text(
            "🌍 *Choose Country:*",
            parse_mode="Markdown",
            reply_markup=country_keyboard()
        )
    elif data.startswith("nwcat_"):
        cat = data[6:]
        await _get_news(query.message, cat, "us", lang)
    elif data.startswith("nwcountry_"):
        country = data[10:]
        await _get_news(query.message, "general", country, lang)
    elif data == "nw_subscribe":
        await _subscribe(query, ctx, user.id, lang)
    elif data == "nw_mysubs":
        await _show_subscriptions(query.message, user.id, lang)
    elif data == "nw_help":
        await query.message.edit_text(
            "📖 Type a city for weather, or choose news from the menu!",
            reply_markup=main_keyboard(lang)
        )

async def _subscribe(query, ctx, user_id: int, lang: str):
    async with aiosqlite.connect("news_bot.db") as dbc:
        await dbc.execute("""
            INSERT OR REPLACE INTO subscriptions (user_id, active)
            VALUES (?, 1)
        """, (user_id,))
        await dbc.commit()
    await query.message.edit_text(
        "🔔 *Subscribed to Daily Digest!*\n\n"
        "You'll receive top news every morning at 8:00 AM.\n\n"
        "Use /unsubscribe to cancel.",
        parse_mode="Markdown",
        reply_markup=main_keyboard(lang)
    )

async def _show_subscriptions(message, user_id: int, lang: str):
    async with aiosqlite.connect("news_bot.db") as dbc:
        async with dbc.execute(
            "SELECT active FROM subscriptions WHERE user_id=?", (user_id,)
        ) as cur:
            row = await cur.fetchone()

    status = "🟢 Active" if (row and row[0]) else "🔴 Not subscribed"
    await message.reply_text(
        f"📋 *Your Subscriptions*\n\n"
        f"Daily Digest: {status}",
        parse_mode="Markdown",
        reply_markup=main_keyboard(lang)
    )

async def handle_text(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    lang = await db.get_user_language(user.id)
    text = update.message.text.strip()

    if ctx.user_data.get("nw_mode") == "weather":
        ctx.user_data.pop("nw_mode")
        await _get_weather(update.message, text, lang)
        return

    # Auto-detect city names (simple heuristic)
    if len(text.split()) <= 3 and text.replace(" ", "").isalpha():
        await _get_weather(update.message, text, lang)
    else:
        await update.message.reply_text(
            "📰 Use the menu or type a city name for weather:",
            reply_markup=main_keyboard(lang)
        )


async def init_news_tables():
    async with aiosqlite.connect("news_bot.db") as dbc:
        await dbc.execute("""
            CREATE TABLE IF NOT EXISTS subscriptions (
                user_id    INTEGER PRIMARY KEY,
                active     INTEGER DEFAULT 1,
                categories TEXT DEFAULT 'general',
                created_at TEXT DEFAULT (datetime('now'))
            )
        """)
        await dbc.commit()


async def health_handler(request):
    return web.Response(text='{"status":"alive","bot":"news-weather"}',
                        content_type="application/json")

async def webhook_handler(request, application):
    from telegram import Update
    data   = await request.json()
    update = Update.de_json(data, application.bot)
    await application.process_update(update)
    return web.Response(text="OK")


async def main():
    await db.init()
    await init_news_tables()

    app = Application.builder().token(BOT_TOKEN).build()

    await app.bot.set_my_commands([
        BotCommand("start",       "📰 Welcome & main menu"),
        BotCommand("weather",     "🌤️ Get weather"),
        BotCommand("news",        "📰 Top headlines"),
        BotCommand("subscribe",   "🔔 Subscribe to daily digest"),
        BotCommand("unsubscribe", "🔕 Cancel subscription"),
        BotCommand("language",    "🌐 Change language"),
        BotCommand("help",        "📖 Help guide"),
        BotCommand("admin",       "⚙️ Admin panel"),
    ])

    app.add_handler(CommandHandler("start",       cmd_start))
    app.add_handler(CommandHandler("help",        cmd_help))
    app.add_handler(CommandHandler("weather",     cmd_weather))
    app.add_handler(CommandHandler("news",        cmd_news))
    app.add_handler(CommandHandler("language",    cmd_language))
    app.add_handler(CallbackQueryHandler(callback_handler))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_text))

    attach_admin_handlers(app, db, OWNER_IDS, "News & Weather Bot")

    logger.info("📰 News & Weather Bot starting...")

    if WEBHOOK_URL:
        await app.initialize(); await app.start()
        await app.bot.set_webhook(
            url=WEBHOOK_URL.rstrip("/") + WEBHOOK_PATH,
            allowed_updates=Update.ALL_TYPES, drop_pending_updates=True
        )
        web_app = web.Application()
        web_app.router.add_get("/health", health_handler)
        web_app.router.add_get("/",       health_handler)
        web_app.router.add_post(WEBHOOK_PATH, lambda r: webhook_handler(r, app))
        runner = web.AppRunner(web_app)
        await runner.setup()
        await web.TCPSite(runner, "0.0.0.0", PORT).start()
        try:
            await asyncio.Event().wait()
        finally:
            await app.stop(); await app.shutdown(); await runner.cleanup()
    else:
        await app.bot.delete_webhook(drop_pending_updates=True)
        await app.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    asyncio.run(main())
