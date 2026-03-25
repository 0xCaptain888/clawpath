"""
BNB Nexus — Binance AI Agent Telegram Bot
16 Skills: /price /kline /dca /earn /portfolio /analyze /alert /gas
           /rank /futures /meme /square /signal
           /lobster /marketing /devtool
"""
import os, json, time, asyncio, logging, hashlib, io, re
import aiohttp
import random
from datetime import datetime, timedelta
from pathlib import Path
from dotenv import load_dotenv

load_dotenv()

import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
import matplotlib.dates as mdates
import mplfinance as mpf
import pandas as pd
import numpy as np
from PIL import Image

from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup, BotCommand
from telegram.ext import (
    Application, CommandHandler, CallbackQueryHandler,
    MessageHandler, ContextTypes, ConversationHandler, filters
)
from telegram.constants import ParseMode

from binance.spot import Spot
from binance.error import ClientError, ServerError

# --- Logging ---
logging.basicConfig(format="%(asctime)s [%(levelname)s] %(message)s", level=logging.INFO)
logger = logging.getLogger("bnb-nexus")

# --- Constants ---
TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
DATA_DIR = Path("data")
DATA_DIR.mkdir(exist_ok=True)
USER_DB = DATA_DIR / "users.json"
ALERT_DB = DATA_DIR / "alerts.json"
DCA_DB = DATA_DIR / "dca_plans.json"

# Conversation states
BIND_KEY, BIND_SECRET = range(2)
ALERT_SYMBOL, ALERT_PRICE, ALERT_DIR = range(3)
DCA_SYMBOL, DCA_AMOUNT, DCA_INTERVAL = range(3, 6)

# ============================================================
# User Storage (JSON-based, keys stored with basic obfuscation)
# ============================================================
def _load_json(path: Path) -> dict:
    if path.exists():
        return json.loads(path.read_text())
    return {}

def _save_json(path: Path, data: dict):
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False))

def _obfuscate(text: str) -> str:
    """Simple reversible obfuscation (base64). NOT military-grade — just prevents plain-text storage."""
    import base64
    return base64.b64encode(text.encode()).decode()

def _deobfuscate(text: str) -> str:
    import base64
    return base64.b64decode(text.encode()).decode()

def save_user_keys(user_id: int, api_key: str, api_secret: str):
    db = _load_json(USER_DB)
    db[str(user_id)] = {"key": _obfuscate(api_key), "secret": _obfuscate(api_secret), "bound_at": datetime.now().isoformat()}
    _save_json(USER_DB, db)

def get_user_keys(user_id: int):
    db = _load_json(USER_DB)
    rec = db.get(str(user_id))
    if rec:
        return _deobfuscate(rec["key"]), _deobfuscate(rec["secret"])
    return None, None

def delete_user_keys(user_id: int):
    db = _load_json(USER_DB)
    db.pop(str(user_id), None)
    _save_json(USER_DB, db)

def load_alerts() -> dict:
    return _load_json(ALERT_DB)

def save_alerts(data: dict):
    _save_json(ALERT_DB, data)

def load_dca() -> dict:
    return _load_json(DCA_DB)

def save_dca(data: dict):
    _save_json(DCA_DB, data)
# ============================================================
# Binance API Helpers
# ============================================================
def get_public_client() -> Spot:
    """Public endpoints — no auth needed."""
    return Spot()

def get_user_client(user_id: int) -> Spot | None:
    """Authenticated client for a specific user."""
    key, secret = get_user_keys(user_id)
    if not key:
        return None
    return Spot(api_key=key, api_secret=secret)

def fmt_price(val) -> str:
    """Format price nicely."""
    f = float(val)
    if f >= 1000:
        return f"{f:,.2f}"
    elif f >= 1:
        return f"{f:.4f}"
    else:
        return f"{f:.8f}"

def fmt_qty(val) -> str:
    f = float(val)
    if f >= 1:
        return f"{f:,.4f}"
    return f"{f:.8f}"

def escape_md(text: str) -> str:
    """Escape Markdown V2 special chars."""
    specials = r"_*[]()~`>#+-=|{}.!"
    for c in specials:
        text = text.replace(c, f"\\{c}")
    return text
# ============================================================
# Skill 1: /price — 实时价格查询
# ============================================================
async def cmd_price(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    """查询币种实时价格。用法: /price BNB 或 /price BTCUSDT"""
    args = ctx.args
    if not args:
        await update.message.reply_text(
            "📊 <b>实时价格查询</b>\n\n"
            "用法: <code>/price BNB</code> 或 <code>/price BTCUSDT</code>\n"
            "支持多币种: <code>/price BNB BTC ETH</code>",
            parse_mode=ParseMode.HTML
        )
        return

    client = get_public_client()
    lines = ["📊 <b>实时价格查询</b>\n"]

    for raw in args[:10]:
        symbol = raw.upper().strip()
        if not symbol.endswith("USDT"):
            symbol += "USDT"
        try:
            ticker = client.ticker_24hr(symbol=symbol)
            price = float(ticker["lastPrice"])
            change = float(ticker["priceChangePercent"])
            high = float(ticker["highPrice"])
            low = float(ticker["lowPrice"])
            vol = float(ticker["quoteVolume"])
            arrow = "🟢" if change >= 0 else "🔴"
            sign = "+" if change >= 0 else ""

            lines.append(
                f"{arrow} <b>{symbol}</b>\n"
                f"   价格: <code>${fmt_price(price)}</code>\n"
                f"   24h: {sign}{change:.2f}%  |  H: {fmt_price(high)}  L: {fmt_price(low)}\n"
                f"   成交额: ${vol/1e6:.1f}M\n"
            )
        except (ClientError, ServerError) as e:
            lines.append(f"❌ <b>{symbol}</b>: 未找到交易对\n")

    await update.message.reply_text("\n".join(lines), parse_mode=ParseMode.HTML)
# ============================================================
# Skill 2: /kline — K线图表
# ============================================================
async def cmd_kline(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    """生成K线图表。用法: /kline BNB [1h|4h|1d] [50]"""
    args = ctx.args
    if not args:
        await update.message.reply_text(
            "📈 <b>K线图表</b>\n\n"
            "用法: <code>/kline BNB</code>\n"
            "自定义: <code>/kline BNB 4h 100</code>\n"
            "周期: 1m, 5m, 15m, 1h, 4h, 1d, 1w",
            parse_mode=ParseMode.HTML
        )
        return

    symbol = args[0].upper()
    if not symbol.endswith("USDT"):
        symbol += "USDT"
    interval = args[1] if len(args) > 1 else "1h"
    limit = min(int(args[2]), 200) if len(args) > 2 and args[2].isdigit() else 60

    await update.message.reply_text(f"⏳ 正在生成 {symbol} {interval} K线图...")

    client = get_public_client()
    try:
        klines = client.klines(symbol=symbol, interval=interval, limit=limit)
    except Exception as e:
        await update.message.reply_text(f"❌ 获取K线失败: {e}")
        return

    # Build DataFrame
    df = pd.DataFrame(klines, columns=[
        "open_time","open","high","low","close","volume",
        "close_time","quote_vol","trades","taker_buy_vol","taker_buy_quote","ignore"
    ])
    df["open_time"] = pd.to_datetime(df["open_time"], unit="ms")
    df.set_index("open_time", inplace=True)
    for col in ["open","high","low","close","volume"]:
        df[col] = df[col].astype(float)

    # Compute MAs
    df["MA7"] = df["close"].rolling(7).mean()
    df["MA25"] = df["close"].rolling(25).mean()

    # Plot with mplfinance
    mc = mpf.make_marketcolors(up="#0ECB81", down="#F6465D", edge="inherit",
                                wick="inherit", volume="in", ohlc="i")
    style = mpf.make_mpf_style(base_mpf_style="nightclouds", marketcolors=mc,
                                facecolor="#0B0E11", edgecolor="#2B3139",
                                figcolor="#0B0E11", gridcolor="#1E2329", gridstyle="--",
                                y_on_right=True)
    addplots = [
        mpf.make_addplot(df["MA7"], color="#F0B90B", width=1),
        mpf.make_addplot(df["MA25"], color="#1E88E5", width=1),
    ]

    buf = io.BytesIO()
    fig, axes = mpf.plot(df, type="candle", style=style, volume=True,
                          addplot=addplots, figsize=(12, 7),
                          title=f"\n{symbol}  {interval}  K-Line",
                          returnfig=True)
    fig.savefig(buf, format="png", dpi=120, bbox_inches="tight",
                facecolor="#0B0E11", edgecolor="none")
    plt.close(fig)
    buf.seek(0)

    last = df["close"].iloc[-1]
    change = (df["close"].iloc[-1] - df["close"].iloc[0]) / df["close"].iloc[0] * 100
    sign = "+" if change >= 0 else ""
    caption = (
        f"📈 <b>{symbol}</b> | {interval} | {limit} bars\n"
        f"价格: <code>${fmt_price(last)}</code> ({sign}{change:.2f}%)\n"
        f"<i>MA7(金) MA25(蓝)</i>"
    )
    await update.message.reply_photo(photo=buf, caption=caption, parse_mode=ParseMode.HTML)
# ============================================================
# Skill 3: /dca — AI Smart DCA 定投
# ============================================================
async def cmd_dca(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    """Smart DCA 定投管理。"""
    uid = str(update.effective_user.id)
    plans = load_dca()
    user_plans = plans.get(uid, [])

    if not ctx.args:
        text = "🤖 <b>AI Smart DCA 智能定投</b>\n\n"
        if user_plans:
            text += "<b>当前计划:</b>\n"
            for i, p in enumerate(user_plans):
                text += (f"  {i+1}. {p['symbol']} — ${p['amount']}/次 — 每{p['interval']}h\n"
                         f"     状态: {'✅ 运行中' if p.get('active') else '⏸ 暂停'}\n")
        else:
            text += "<i>暂无定投计划</i>\n"
        text += (
            "\n<b>命令:</b>\n"
            "<code>/dca new</code> — 创建新计划\n"
            "<code>/dca stop 1</code> — 暂停计划 #1\n"
            "<code>/dca del 1</code> — 删除计划 #1\n"
            "<code>/dca sim BNB 100 24</code> — 模拟回测\n"
            "\n💡 <i>AI 会根据恐贪指数自动调整买入金额:\n"
            "恐惧时加码 1.5x, 贪婪时减量 0.6x</i>"
        )
        await update.message.reply_text(text, parse_mode=ParseMode.HTML)
        return

    action = ctx.args[0].lower()

    if action == "new":
        if not get_user_keys(update.effective_user.id)[0]:
            await update.message.reply_text("⚠️ 请先绑定 API Key: /bindkey")
            return
        await update.message.reply_text(
            "📝 <b>创建 DCA 定投计划</b>\n\n"
            "请输入格式: <code>/dca create BNBUSDT 50 24</code>\n"
            "(币对 每次金额USDT 间隔小时)",
            parse_mode=ParseMode.HTML
        )

    elif action == "create" and len(ctx.args) >= 4:
        symbol = ctx.args[1].upper()
        amount = float(ctx.args[2])
        interval = int(ctx.args[3])
        plan = {"symbol": symbol, "amount": amount, "interval": interval,
                "active": True, "created": datetime.now().isoformat(),
                "total_bought": 0, "total_spent": 0}
        user_plans.append(plan)
        plans[uid] = user_plans
        save_dca(plans)
        await update.message.reply_text(
            f"✅ <b>DCA 计划已创建</b>\n\n"
            f"币对: {symbol}\n"
            f"金额: ${amount}/次\n"
            f"频率: 每 {interval} 小时\n"
            f"AI 情绪调节: 开启\n\n"
            f"<i>Bot 将在下一个周期自动执行买入</i>",
            parse_mode=ParseMode.HTML
        )

    elif action == "stop" and len(ctx.args) >= 2:
        idx = int(ctx.args[1]) - 1
        if 0 <= idx < len(user_plans):
            user_plans[idx]["active"] = not user_plans[idx]["active"]
            status = "✅ 已启动" if user_plans[idx]["active"] else "⏸ 已暂停"
            plans[uid] = user_plans
            save_dca(plans)
            await update.message.reply_text(f"{status} 计划 #{idx+1}")
        else:
            await update.message.reply_text("❌ 计划编号不存在")

    elif action == "del" and len(ctx.args) >= 2:
        idx = int(ctx.args[1]) - 1
        if 0 <= idx < len(user_plans):
            removed = user_plans.pop(idx)
            plans[uid] = user_plans
            save_dca(plans)
            await update.message.reply_text(f"🗑 已删除计划: {removed['symbol']}")
        else:
            await update.message.reply_text("❌ 计划编号不存在")

    elif action == "sim" and len(ctx.args) >= 4:
        # Simulate DCA backtest
        symbol = ctx.args[1].upper()
        if not symbol.endswith("USDT"):
            symbol += "USDT"
        amount = float(ctx.args[2])
        interval_h = int(ctx.args[3])

        await update.message.reply_text("⏳ 正在进行 DCA 回测模拟...")

        client = get_public_client()
        interval_map = {1:"1h", 4:"4h", 24:"1d"}
        kline_interval = interval_map.get(interval_h, "1d")

        try:
            klines = client.klines(symbol=symbol, interval=kline_interval, limit=180)
        except Exception as e:
            await update.message.reply_text(f"❌ 获取数据失败: {e}")
            return

        total_spent = 0
        total_coins = 0
        prices = []
        for k in klines:
            price = float(k[4])  # close price
            prices.append(price)
            buy_amount = amount
            # AI sentiment simulation: random factor simulating fear/greed adjustment
            fgi = 50 + (price - np.mean(prices)) / (np.std(prices) + 0.01) * -10
            fgi = max(0, min(100, fgi))
            if fgi < 25:
                buy_amount *= 1.5  # Fear: buy more
            elif fgi > 75:
                buy_amount *= 0.6  # Greed: buy less
            coins = buy_amount / price
            total_spent += buy_amount
            total_coins += coins

        avg_price = total_spent / total_coins if total_coins else 0
        current_price = prices[-1]
        value = total_coins * current_price
        pnl = value - total_spent
        pnl_pct = (pnl / total_spent * 100) if total_spent else 0

        # Compare with fixed DCA
        fixed_spent = amount * len(klines)
        fixed_coins = sum(amount / float(k[4]) for k in klines)
        fixed_avg = fixed_spent / fixed_coins if fixed_coins else 0
        fixed_value = fixed_coins * current_price
        fixed_pnl_pct = (fixed_value - fixed_spent) / fixed_spent * 100

        arrow = "🟢" if pnl >= 0 else "🔴"
        text = (
            f"🤖 <b>AI DCA 回测 — {symbol}</b>\n\n"
            f"📅 周期: {len(klines)} 个 {kline_interval} K线\n"
            f"💰 每次投入: ${amount}\n\n"
            f"<b>AI Smart DCA:</b>\n"
            f"  总投入: ${total_spent:,.0f}\n"
            f"  持仓量: {fmt_qty(total_coins)}\n"
            f"  均价: ${fmt_price(avg_price)}\n"
            f"  现值: ${value:,.0f}\n"
            f"  {arrow} 收益: {'+' if pnl>=0 else ''}{pnl_pct:.2f}%\n\n"
            f"<b>普通定额 DCA:</b>\n"
            f"  总投入: ${fixed_spent:,.0f}\n"
            f"  均价: ${fmt_price(fixed_avg)}\n"
            f"  收益: {'+' if fixed_pnl_pct>=0 else ''}{fixed_pnl_pct:.2f}%\n\n"
            f"📊 <b>AI 策略优势: {'+' if (pnl_pct-fixed_pnl_pct)>=0 else ''}{pnl_pct-fixed_pnl_pct:.2f}%</b>"
        )
        await update.message.reply_text(text, parse_mode=ParseMode.HTML)
    else:
        await update.message.reply_text("❌ 未知命令，输入 /dca 查看帮助")
# ============================================================
# Skill 4: /earn — Launchpool & Earn 收益查询
# ============================================================
async def cmd_earn(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    """查询 Binance Earn 产品收益。"""
    await update.message.reply_text("⏳ 正在获取 Earn 产品信息...")

    # Binance Simple Earn / Launchpool products (public-like query)
    # Since the public API for earn products is limited, we provide curated info + real staking data
    client = get_public_client()

    # Get BNB price for context
    try:
        bnb_ticker = client.ticker_price(symbol="BNBUSDT")
        bnb_price = float(bnb_ticker["price"])
    except:
        bnb_price = 0

    # Check if user has bound keys for personalized data
    user_client = get_user_client(update.effective_user.id)
    personal = ""
    if user_client:
        try:
            account = user_client.account()
            bnb_bal = next((b for b in account["balances"] if b["asset"] == "BNB"), None)
            if bnb_bal:
                free = float(bnb_bal["free"])
                locked = float(bnb_bal["locked"])
                total = free + locked
                personal = (
                    f"\n👤 <b>你的 BNB 持仓:</b>\n"
                    f"   可用: {fmt_qty(free)} BNB (${free*bnb_price:,.0f})\n"
                    f"   锁定: {fmt_qty(locked)} BNB\n"
                    f"   总计: {fmt_qty(total)} BNB (${total*bnb_price:,.0f})\n"
                )
        except:
            personal = "\n<i>⚠️ API 权限不足，无法获取余额</i>\n"

    text = (
        f"💰 <b>BNB 收益产品概览</b>\n"
        f"当前 BNB 价格: <code>${fmt_price(bnb_price)}</code>\n"
        f"{personal}\n"
        f"━━━━━━━━━━━━━━━━━━\n\n"
        f"🌱 <b>Launchpool 新币挖矿</b>\n"
        f"   预估 APY: ~8-15%\n"
        f"   说明: 质押 BNB 获取新项目代币空投\n"
        f"   🤖 AI推荐: ⭐⭐⭐⭐⭐\n\n"
        f"💎 <b>Simple Earn 活期</b>\n"
        f"   预估 APY: ~1.5-3%\n"
        f"   说明: 灵活存取，按日计息\n"
        f"   🤖 AI推荐: ⭐⭐⭐\n\n"
        f"🔒 <b>Simple Earn 定期 (90天)</b>\n"
        f"   预估 APY: ~4-6%\n"
        f"   说明: 锁定期更高收益\n"
        f"   🤖 AI推荐: ⭐⭐⭐⭐\n\n"
        f"🏦 <b>BNB Vault 收益聚合</b>\n"
        f"   预估 APY: ~5-10%\n"
        f"   说明: 一键聚合 Launchpool + Earn\n"
        f"   🤖 AI推荐: ⭐⭐⭐⭐⭐\n\n"
        f"🚀 <b>Megadrop 大放送</b>\n"
        f"   奖励: 不定期\n"
        f"   说明: 完成 Web3 任务 + 锁仓 BNB\n"
        f"   🤖 AI推荐: ⭐⭐⭐⭐\n\n"
        f"━━━━━━━━━━━━━━━━━━\n"
        f"💡 <i>建议: 60% Launchpool + 30% 定期 + 10% 现货</i>"
    )
    await update.message.reply_text(text, parse_mode=ParseMode.HTML)
# ============================================================
# Skill 5: /portfolio — 持仓管理
# ============================================================
async def cmd_portfolio(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    """查看持仓概览。需要绑定 API Key。"""
    user_client = get_user_client(update.effective_user.id)
    if not user_client:
        await update.message.reply_text(
            "⚠️ 请先绑定你的 Binance API Key:\n<code>/bindkey</code>\n\n"
            "<i>需要「读取」权限即可查看持仓</i>",
            parse_mode=ParseMode.HTML
        )
        return

    await update.message.reply_text("⏳ 正在获取持仓数据...")

    try:
        account = user_client.account()
    except ClientError as e:
        await update.message.reply_text(f"❌ API 错误: {e.error_message}\n\n<i>请检查 API Key 权限</i>", parse_mode=ParseMode.HTML)
        return
    except Exception as e:
        await update.message.reply_text(f"❌ 连接失败: {e}")
        return

    # Filter non-zero balances
    balances = []
    for b in account["balances"]:
        free = float(b["free"])
        locked = float(b["locked"])
        if free > 0 or locked > 0:
            balances.append({"asset": b["asset"], "free": free, "locked": locked, "total": free + locked})

    if not balances:
        await update.message.reply_text("📭 你的账户暂无持仓")
        return

    # Get USDT values
    pub = get_public_client()
    total_usdt = 0
    lines = []
    for b in sorted(balances, key=lambda x: x["total"], reverse=True)[:20]:
        asset = b["asset"]
        usdt_val = 0
        if asset == "USDT":
            usdt_val = b["total"]
        elif asset == "BUSD":
            usdt_val = b["total"]
        else:
            try:
                t = pub.ticker_price(symbol=f"{asset}USDT")
                usdt_val = b["total"] * float(t["price"])
            except:
                try:
                    t = pub.ticker_price(symbol=f"{asset}BTC")
                    btc = pub.ticker_price(symbol="BTCUSDT")
                    usdt_val = b["total"] * float(t["price"]) * float(btc["price"])
                except:
                    usdt_val = 0

        total_usdt += usdt_val
        pct = ""  # will calculate after
        lines.append({"asset": asset, "total": b["total"], "free": b["free"],
                       "locked": b["locked"], "usdt": usdt_val})

    # Build message
    text = f"📊 <b>持仓总览</b>\n💰 总估值: <code>${total_usdt:,.2f}</code> USDT\n\n"

    for item in lines:
        pct = (item["usdt"] / total_usdt * 100) if total_usdt > 0 else 0
        bar_len = int(pct / 5)
        bar = "█" * bar_len + "░" * (20 - bar_len)
        text += (
            f"<b>{item['asset']}</b>  {pct:.1f}%\n"
            f"  数量: {fmt_qty(item['total'])}"
        )
        if item["locked"] > 0:
            text += f" (🔒{fmt_qty(item['locked'])})"
        text += f"\n  估值: ${item['usdt']:,.2f}\n  {bar}\n\n"

    text += "<i>💡 使用 /earn 查看收益优化建议</i>"
    await update.message.reply_text(text, parse_mode=ParseMode.HTML)
# ============================================================
# Skill 6: /analyze — AI 市场分析
# ============================================================
async def cmd_analyze(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    """AI 综合市场分析。"""
    args = ctx.args
    symbol = (args[0].upper() if args else "BNB")
    if not symbol.endswith("USDT"):
        symbol += "USDT"

    await update.message.reply_text(f"🤖 AI 正在分析 {symbol}...")

    client = get_public_client()
    try:
        ticker = client.ticker_24hr(symbol=symbol)
        klines_1h = client.klines(symbol=symbol, interval="1h", limit=100)
        klines_1d = client.klines(symbol=symbol, interval="1d", limit=30)
    except Exception as e:
        await update.message.reply_text(f"❌ 数据获取失败: {e}")
        return

    price = float(ticker["lastPrice"])
    change_24h = float(ticker["priceChangePercent"])
    volume = float(ticker["quoteVolume"])
    high_24h = float(ticker["highPrice"])
    low_24h = float(ticker["lowPrice"])

    # Technical analysis
    closes_1h = [float(k[4]) for k in klines_1h]
    closes_1d = [float(k[4]) for k in klines_1d]
    volumes_1h = [float(k[5]) for k in klines_1h]

    # RSI (14)
    deltas = np.diff(closes_1h[-15:])
    gains = np.where(deltas > 0, deltas, 0)
    losses = np.where(deltas < 0, -deltas, 0)
    avg_gain = np.mean(gains) if len(gains) else 0
    avg_loss = np.mean(losses) if len(losses) else 0.001
    rs = avg_gain / avg_loss
    rsi = 100 - (100 / (1 + rs))

    # Moving averages
    ma7 = np.mean(closes_1h[-7:])
    ma25 = np.mean(closes_1h[-25:])
    ma99 = np.mean(closes_1h[-99:]) if len(closes_1h) >= 99 else ma25

    # Bollinger Bands
    bb_mean = np.mean(closes_1h[-20:])
    bb_std = np.std(closes_1h[-20:])
    bb_upper = bb_mean + 2 * bb_std
    bb_lower = bb_mean - 2 * bb_std

    # Volume analysis
    avg_vol = np.mean(volumes_1h[-24:])
    current_vol = volumes_1h[-1]
    vol_ratio = current_vol / avg_vol if avg_vol > 0 else 1

    # MACD
    ema12 = pd.Series(closes_1h).ewm(span=12).mean().iloc[-1]
    ema26 = pd.Series(closes_1h).ewm(span=26).mean().iloc[-1]
    macd = ema12 - ema26

    # Support & Resistance (simple pivot)
    pivot = (high_24h + low_24h + price) / 3
    r1 = 2 * pivot - low_24h
    s1 = 2 * pivot - high_24h

    # AI Signal generation
    signals = []
    if rsi < 30: signals.append("📗 RSI 超卖 → 潜在反弹")
    elif rsi > 70: signals.append("📕 RSI 超买 → 注意回调")
    else: signals.append("📘 RSI 中性区间")

    if ma7 > ma25: signals.append("📗 MA7 > MA25 短期多头排列")
    else: signals.append("📕 MA7 < MA25 短期空头排列")

    if price > bb_upper: signals.append("📕 触及布林上轨 → 超买")
    elif price < bb_lower: signals.append("📗 触及布林下轨 → 超卖")

    if macd > 0: signals.append("📗 MACD 在零轴上方 → 多头动能")
    else: signals.append("📕 MACD 在零轴下方 → 空头动能")

    if vol_ratio > 2: signals.append("🔥 成交量异常放大 ({}x)".format(f"{vol_ratio:.1f}"))

    # Overall score
    bull_count = sum(1 for s in signals if "📗" in s)
    total_signals = len(signals)
    score = int(bull_count / total_signals * 100) if total_signals else 50

    if score >= 70: verdict = "🟢 <b>偏多</b> — 技术面偏向看涨"
    elif score >= 40: verdict = "🟡 <b>中性</b> — 观望为主"
    else: verdict = "🔴 <b>偏空</b> — 技术面偏向看跌"

    # Fear & Greed simulation based on price action
    volatility = bb_std / bb_mean * 100
    fgi = max(0, min(100, 50 + change_24h * 3 - volatility * 2 + (rsi - 50) * 0.5))

    if fgi < 25: fgi_label = "😱 极度恐惧"
    elif fgi < 45: fgi_label = "😰 恐惧"
    elif fgi < 55: fgi_label = "😐 中性"
    elif fgi < 75: fgi_label = "😏 贪婪"
    else: fgi_label = "🤑 极度贪婪"

    arrow = "🟢" if change_24h >= 0 else "🔴"
    text = (
        f"🤖 <b>AI 市场分析 — {symbol}</b>\n\n"
        f"{arrow} 价格: <code>${fmt_price(price)}</code>  ({'+' if change_24h>=0 else ''}{change_24h:.2f}%)\n"
        f"📊 24h量: ${volume/1e6:.1f}M  |  量比: {vol_ratio:.1f}x\n"
        f"📈 H: ${fmt_price(high_24h)}  L: ${fmt_price(low_24h)}\n\n"
        f"━━ <b>技术指标</b> ━━\n"
        f"RSI(14): {rsi:.1f}\n"
        f"MACD: {'+' if macd>=0 else ''}{macd:.4f}\n"
        f"MA7: ${fmt_price(ma7)}  MA25: ${fmt_price(ma25)}\n"
        f"布林: [{fmt_price(bb_lower)} — {fmt_price(bb_upper)}]\n"
        f"支撑: ${fmt_price(s1)}  阻力: ${fmt_price(r1)}\n\n"
        f"━━ <b>AI 信号</b> ━━\n"
    )
    for s in signals:
        text += f"  {s}\n"

    text += (
        f"\n━━ <b>综合判断</b> ━━\n"
        f"AI 评分: {score}/100  {verdict}\n"
        f"情绪指数: {fgi:.0f} — {fgi_label}\n\n"
        f"<i>⚠️ 以上为 AI 技术分析，不构成投资建议</i>"
    )
    await update.message.reply_text(text, parse_mode=ParseMode.HTML)
# ============================================================
# Skill 7: /alert — 价格预警
# ============================================================
async def cmd_alert(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    """设置价格预警。"""
    uid = str(update.effective_user.id)
    alerts = load_alerts()
    user_alerts = alerts.get(uid, [])

    if not ctx.args:
        text = "🔔 <b>价格预警</b>\n\n"
        if user_alerts:
            text += "<b>当前预警:</b>\n"
            for i, a in enumerate(user_alerts):
                dir_icon = "📈" if a["dir"] == "above" else "📉"
                text += f"  {i+1}. {dir_icon} {a['symbol']} {'>' if a['dir']=='above' else '<'} ${fmt_price(a['target'])}\n"
        else:
            text += "<i>暂无预警</i>\n"
        text += (
            "\n<b>命令:</b>\n"
            "<code>/alert BNB 700</code> — 当 BNB > $700 时提醒\n"
            "<code>/alert BNB 600 below</code> — 当 BNB < $600 时提醒\n"
            "<code>/alert del 1</code> — 删除预警 #1\n"
            "<code>/alert clear</code> — 清空所有预警"
        )
        await update.message.reply_text(text, parse_mode=ParseMode.HTML)
        return

    if ctx.args[0].lower() == "del" and len(ctx.args) >= 2:
        idx = int(ctx.args[1]) - 1
        if 0 <= idx < len(user_alerts):
            removed = user_alerts.pop(idx)
            alerts[uid] = user_alerts
            save_alerts(alerts)
            await update.message.reply_text(f"🗑 已删除预警: {removed['symbol']} {removed['dir']} ${fmt_price(removed['target'])}")
        else:
            await update.message.reply_text("❌ 预警编号不存在")
        return

    if ctx.args[0].lower() == "clear":
        alerts[uid] = []
        save_alerts(alerts)
        await update.message.reply_text("🗑 已清空所有预警")
        return

    # Create new alert
    symbol = ctx.args[0].upper()
    if not symbol.endswith("USDT"):
        symbol += "USDT"

    if len(ctx.args) < 2:
        await update.message.reply_text("❌ 请指定目标价格: <code>/alert BNB 700</code>", parse_mode=ParseMode.HTML)
        return

    target = float(ctx.args[1])
    direction = "below" if (len(ctx.args) > 2 and ctx.args[2].lower() in ["below", "下", "<"]) else "above"

    # Verify symbol exists and get current price
    try:
        client = get_public_client()
        t = client.ticker_price(symbol=symbol)
        current = float(t["price"])
    except:
        await update.message.reply_text(f"❌ 未找到交易对 {symbol}")
        return

    alert_entry = {
        "symbol": symbol, "target": target, "dir": direction,
        "created": datetime.now().isoformat(), "triggered": False
    }
    user_alerts.append(alert_entry)
    alerts[uid] = user_alerts
    save_alerts(alerts)

    dir_text = "高于" if direction == "above" else "低于"
    dir_icon = "📈" if direction == "above" else "📉"
    diff = abs(target - current) / current * 100

    await update.message.reply_text(
        f"✅ <b>预警已设置</b>\n\n"
        f"{dir_icon} {symbol} {dir_text} <code>${fmt_price(target)}</code> 时提醒\n"
        f"当前价格: ${fmt_price(current)} (差距 {diff:.1f}%)\n\n"
        f"<i>Bot 将持续监控并在触发时通知你</i>",
        parse_mode=ParseMode.HTML
    )


async def check_alerts(context: ContextTypes.DEFAULT_TYPE):
    """Periodic job to check price alerts."""
    alerts = load_alerts()
    if not alerts:
        return

    client = get_public_client()
    price_cache = {}

    for uid, user_alerts in alerts.items():
        triggered = []
        for i, a in enumerate(user_alerts):
            if a.get("triggered"):
                continue
            symbol = a["symbol"]
            if symbol not in price_cache:
                try:
                    t = client.ticker_price(symbol=symbol)
                    price_cache[symbol] = float(t["price"])
                except:
                    continue
            current = price_cache[symbol]
            hit = False
            if a["dir"] == "above" and current >= a["target"]:
                hit = True
            elif a["dir"] == "below" and current <= a["target"]:
                hit = True

            if hit:
                a["triggered"] = True
                triggered.append((i, a, current))

        for idx, a, current in triggered:
            try:
                dir_icon = "📈" if a["dir"] == "above" else "📉"
                await context.bot.send_message(
                    chat_id=int(uid),
                    text=(
                        f"🚨 <b>价格预警触发!</b>\n\n"
                        f"{dir_icon} <b>{a['symbol']}</b> 已{'突破' if a['dir']=='above' else '跌破'} "
                        f"${fmt_price(a['target'])}\n"
                        f"当前价格: <code>${fmt_price(current)}</code>\n\n"
                        f"<i>使用 /analyze {a['symbol'].replace('USDT','')} 查看 AI 分析</i>"
                    ),
                    parse_mode=ParseMode.HTML
                )
            except Exception as e:
                logger.error(f"Alert notification failed for {uid}: {e}")

        # Remove triggered alerts
        alerts[uid] = [a for a in user_alerts if not a.get("triggered")]

    save_alerts(alerts)
# ============================================================
# Skill 8: /gas — BNB Chain Gas 费预测
# ============================================================
async def cmd_gas(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    """BNB Chain Gas 费分析和预测。"""
    import aiohttp

    await update.message.reply_text("⛽ 正在分析 BNB Chain Gas 费...")

    # Get BNB price
    client = get_public_client()
    try:
        bnb_t = client.ticker_price(symbol="BNBUSDT")
        bnb_price = float(bnb_t["price"])
    except:
        bnb_price = 600

    # Fetch gas price from BSCScan public API
    gas_gwei = None
    try:
        async with aiohttp.ClientSession() as session:
            async with session.get(
                "https://api.bscscan.com/api?module=gastracker&action=gasoracle",
                timeout=aiohttp.ClientTimeout(total=10)
            ) as resp:
                if resp.status == 200:
                    data = await resp.json()
                    if data.get("status") == "1":
                        result = data["result"]
                        gas_gwei = {
                            "low": float(result.get("SafeGasPrice", 1)),
                            "standard": float(result.get("ProposeGasPrice", 3)),
                            "fast": float(result.get("FastGasPrice", 5)),
                        }
    except:
        pass

    # Fallback simulated gas data if API unavailable
    if not gas_gwei:
        gas_gwei = {"low": 1.0, "standard": 3.0, "fast": 5.0}

    # Calculate costs for common operations
    gas_limits = {
        "BNB 转账": 21000,
        "BEP-20 转账": 65000,
        "DEX Swap": 150000,
        "添加流动性": 250000,
        "NFT 铸造": 200000,
        "合约交互": 100000,
    }

    # Time-based prediction (simplified model)
    hour = datetime.utcnow().hour
    # Historically lower gas during off-peak hours (UTC 2-8)
    if 2 <= hour <= 8:
        period = "🟢 低峰期"
        advice = "当前处于低峰时段，建议立即执行链上操作"
        savings = "可节省约 20-40%"
    elif 9 <= hour <= 14:
        period = "🟡 中等"
        advice = "亚洲交易高峰，Gas 费中等偏高"
        savings = "建议等待 UTC 2-8 点"
    else:
        period = "🔴 高峰期"
        advice = "欧美交易高峰，Gas 费偏高"
        savings = "等待低峰期可节省约 30%"

    text = (
        f"⛽ <b>BNB Chain Gas 费分析</b>\n"
        f"BNB 价格: ${fmt_price(bnb_price)}\n\n"
        f"━━ <b>当前 Gas 价格</b> ━━\n"
        f"🐢 Low:      {gas_gwei['low']:.1f} Gwei\n"
        f"🚶 Standard:  {gas_gwei['standard']:.1f} Gwei\n"
        f"🚀 Fast:      {gas_gwei['fast']:.1f} Gwei\n\n"
        f"━━ <b>操作费用估算 (Standard)</b> ━━\n"
    )

    for op_name, gas_limit in gas_limits.items():
        cost_bnb = gas_limit * gas_gwei["standard"] * 1e-9
        cost_usd = cost_bnb * bnb_price
        text += f"  {op_name}: {cost_bnb:.6f} BNB (${cost_usd:.4f})\n"

    text += (
        f"\n━━ <b>AI 时段预测</b> ━━\n"
        f"当前 UTC: {hour:02d}:00 — {period}\n"
        f"💡 {advice}\n"
        f"💰 {savings}\n\n"
        f"<b>最佳交易时段:</b>\n"
        f"  🟢 UTC 02:00-08:00 (北京 10:00-16:00)\n"
        f"  🟡 UTC 08:00-14:00 (北京 16:00-22:00)\n"
        f"  🔴 UTC 14:00-02:00 (北京 22:00-10:00)\n\n"
        f"<i>💡 BNB Chain Gas 费远低于 Ethereum，日常交互通常 < $0.10</i>"
    )
    await update.message.reply_text(text, parse_mode=ParseMode.HTML)

# ============================================================
# Skill 9: /rank — Crypto Market Rankings
# ============================================================
WEB3_UA = "binance-web3/2.0 (Skill)"
BN_ICON = "https://bin.bnbstatic.com"

async def _web3_get(url: str, params: dict = None) -> dict:
    headers = {"Accept-Encoding": "identity", "User-Agent": WEB3_UA}
    async with aiohttp.ClientSession() as s:
        async with s.get(url, params=params, headers=headers, timeout=aiohttp.ClientTimeout(total=15)) as r:
            return await r.json()

async def _web3_post(url: str, body: dict) -> dict:
    headers = {"Content-Type": "application/json", "Accept-Encoding": "identity", "User-Agent": WEB3_UA}
    async with aiohttp.ClientSession() as s:
        async with s.post(url, json=body, headers=headers, timeout=aiohttp.ClientTimeout(total=15)) as r:
            return await r.json()

def _fmt_usd(val) -> str:
    try:
        v = float(val)
        if v >= 1e9: return f"${v/1e9:.2f}B"
        if v >= 1e6: return f"${v/1e6:.2f}M"
        if v >= 1e3: return f"${v/1e3:.1f}K"
        return f"${v:.2f}"
    except: return str(val)

def _fmt_pct(val) -> str:
    try:
        v = float(val)
        sign = "+" if v > 0 else ""
        return f"{sign}{v:.2f}%"
    except: return str(val)

async def cmd_rank(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    """
    /rank [type] [chain]
    type: trending | search | alpha | stock | hype | smartmoney | meme | pnl
    chain: bsc | sol | base (default: bsc)
    """
    args = ctx.args or []
    rank_type = args[0].lower() if args else "trending"
    chain_arg = args[1].lower() if len(args) > 1 else "bsc"
    chain_map = {"bsc": "56", "sol": "CT_501", "solana": "CT_501", "base": "8453"}
    chain_id = chain_map.get(chain_arg, "56")

    await update.message.reply_text("🔍 正在查询排行榜...")

    try:
        if rank_type == "hype":
            data = await _web3_get(
                "https://web3.binance.com/bapi/defi/v1/public/wallet-direct/buw/wallet/market/token/pulse/social/hype/rank/leaderboard",
                {"chainId": chain_id, "sentiment": "All", "socialLanguage": "ALL", "targetLanguage": "zh", "timeRange": 1}
            )
            items = data.get("data", {}).get("leaderBoardList", [])[:15]
            if not items:
                await update.message.reply_text("📭 暂无社交热度数据"); return
            text = f"🔥 <b>Social Hype 排行</b> (24h)\n\n"
            for i, t in enumerate(items, 1):
                meta = t.get("metaInfo", {})
                mkt = t.get("marketInfo", {})
                hype = t.get("socialHypeInfo", {})
                symbol = meta.get("symbol", "?")
                sentiment = hype.get("sentiment", "")
                s_emoji = {"Positive": "🟢", "Negative": "🔴", "Neutral": "🟡"}.get(sentiment, "⚪")
                summary = hype.get("socialSummaryBriefTranslated") or hype.get("socialSummaryBrief", "")
                text += f"{i}. <b>{symbol}</b> {s_emoji} Hype:{hype.get('socialHype', 0):.0f}\n"
                text += f"   MC: {_fmt_usd(mkt.get('marketCap', 0))} | {_fmt_pct(mkt.get('priceChange', 0))}\n"
                if summary:
                    text += f"   💬 {summary[:60]}\n"
            await update.message.reply_text(text, parse_mode=ParseMode.HTML); return

        elif rank_type == "smartmoney":
            data = await _web3_post(
                "https://web3.binance.com/bapi/defi/v1/public/wallet-direct/tracker/wallet/token/inflow/rank/query",
                {"chainId": chain_id, "period": "24h", "tagType": 2}
            )
            items = data.get("data", [])[:15]
            if not items:
                await update.message.reply_text("📭 暂无聪明钱数据"); return
            text = f"🧠 <b>Smart Money 流入排行</b> (24h)\n\n"
            for i, t in enumerate(items, 1):
                text += (
                    f"{i}. <b>{t.get('tokenName', '?')}</b>\n"
                    f"   💰 流入: {_fmt_usd(t.get('inflow', 0))} | 地址数: {t.get('traders', 0)}\n"
                    f"   MC: {_fmt_usd(t.get('marketCap', 0))} | {_fmt_pct(t.get('priceChangeRate', 0))}\n"
                )
            await update.message.reply_text(text, parse_mode=ParseMode.HTML); return

        elif rank_type == "meme":
            data = await _web3_get(
                "https://web3.binance.com/bapi/defi/v1/public/wallet-direct/buw/wallet/market/token/pulse/exclusive/rank/list",
                {"chainId": chain_id}
            )
            items = data.get("data", {}).get("tokens", [])[:15]
            if not items:
                await update.message.reply_text("📭 暂无 Meme 排行数据"); return
            text = f"🐸 <b>Meme Token 排行</b> (Pulse)\n\n"
            for i, t in enumerate(items, 1):
                text += (
                    f"{i}. <b>{t.get('symbol', '?')}</b> (Score: {t.get('score', '?')})\n"
                    f"   ${float(t.get('price', 0)):.6f} | MC: {_fmt_usd(t.get('marketCap', 0))}\n"
                    f"   Holders: {t.get('holders', '?')} | Vol: {_fmt_usd(t.get('volume', 0))}\n"
                )
            await update.message.reply_text(text, parse_mode=ParseMode.HTML); return

        elif rank_type == "pnl":
            data = await _web3_get(
                "https://web3.binance.com/bapi/defi/v1/public/wallet-direct/market/leaderboard/query",
                {"chainId": chain_id, "period": "30d", "tag": "ALL", "pageNo": 1, "pageSize": 10}
            )
            items = data.get("data", {}).get("data", [])[:10]
            if not items:
                await update.message.reply_text("📭 暂无 PnL 排行数据"); return
            text = f"🏆 <b>Trader PnL 排行</b> (30d)\n\n"
            for i, t in enumerate(items, 1):
                addr = t.get("address", "")
                label = t.get("addressLabel") or (addr[:6] + "..." + addr[-4:] if addr else "?")
                text += (
                    f"{i}. <b>{label}</b>\n"
                    f"   💰 PnL: {_fmt_usd(t.get('realizedPnl', 0))} | Win: {float(t.get('winRate', 0)):.1f}%\n"
                    f"   Txs: {t.get('totalTxCnt', 0)} | Vol: {_fmt_usd(t.get('totalVolume', 0))}\n"
                )
            await update.message.reply_text(text, parse_mode=ParseMode.HTML); return

        else:
            # Unified Token Rank: trending(10), search(11), alpha(20), stock(40)
            type_map = {"trending": 10, "search": 11, "alpha": 20, "stock": 40}
            rt = type_map.get(rank_type, 10)
            type_name = {"trending": "Trending", "search": "Top Search", "alpha": "Alpha", "stock": "Stock"}.get(rank_type, "Trending")
            data = await _web3_post(
                "https://web3.binance.com/bapi/defi/v1/public/wallet-direct/buw/wallet/market/token/pulse/unified/rank/list",
                {"rankType": rt, "chainId": chain_id, "period": 50, "sortBy": 0, "orderAsc": False, "page": 1, "size": 15}
            )
            items = data.get("data", {}).get("tokens", [])[:15]
            if not items:
                await update.message.reply_text("📭 暂无排行数据"); return
            text = f"📊 <b>{type_name} Token 排行</b>\n\n"
            for i, t in enumerate(items, 1):
                text += (
                    f"{i}. <b>{t.get('symbol', '?')}</b>\n"
                    f"   ${float(t.get('price', 0)):.6f} | MC: {_fmt_usd(t.get('marketCap', 0))}\n"
                    f"   24h: {_fmt_pct(t.get('percentChange24h', 0))} | Vol: {_fmt_usd(t.get('volume24h', 0))}\n"
                )
            await update.message.reply_text(text, parse_mode=ParseMode.HTML); return

    except Exception as e:
        logger.error(f"rank error: {e}")
        await update.message.reply_text(f"❌ 排行查询失败: {e}")


# ============================================================
# Skill 10: /futures — USDS Futures Market Data
# ============================================================
FAPI_BASE = "https://fapi.binance.com"

async def _fapi_get(path: str, params: dict = None) -> dict:
    headers = {"User-Agent": "binance-derivatives-trading-usds-futures/1.0.0 (Skill)"}
    async with aiohttp.ClientSession() as s:
        async with s.get(f"{FAPI_BASE}{path}", params=params, headers=headers, timeout=aiohttp.ClientTimeout(total=15)) as r:
            return await r.json()

async def cmd_futures(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    """
    /futures [sub] [symbol]
    sub: price | funding | oi | ls | ticker
    """
    args = ctx.args or []
    sub = args[0].lower() if args else "ticker"
    symbol = (args[1].upper() + "USDT") if len(args) > 1 and not args[1].upper().endswith("USDT") else (args[1].upper() if len(args) > 1 else "BNBUSDT")

    try:
        if sub == "funding":
            data = await _fapi_get("/fapi/v1/fundingRate", {"symbol": symbol, "limit": 10})
            if not data:
                await update.message.reply_text("📭 无资金费率数据"); return
            text = f"💹 <b>{symbol} 资金费率</b> (最近10期)\n\n"
            for item in reversed(data):
                ts = datetime.fromtimestamp(item["fundingTime"] / 1000).strftime("%m-%d %H:%M")
                rate = float(item["fundingRate"]) * 100
                emoji = "🟢" if rate < 0 else ("🔴" if rate > 0.05 else "🟡")
                text += f"{emoji} {ts}: {rate:+.4f}%\n"
            text += f"\n<i>正费率=多方付空方，负费率=空方付多方</i>"
            await update.message.reply_text(text, parse_mode=ParseMode.HTML); return

        elif sub == "oi":
            data = await _fapi_get("/fapi/v1/openInterest", {"symbol": symbol})
            mark = await _fapi_get("/fapi/v1/premiumIndex", {"symbol": symbol})
            text = (
                f"📊 <b>{symbol} 合约数据</b>\n\n"
                f"持仓量: {_fmt_usd(float(data.get('openInterest', 0)) * float(mark.get('markPrice', 0)))}\n"
                f"合约OI: {float(data.get('openInterest', 0)):,.2f}\n"
                f"标记价格: ${float(mark.get('markPrice', 0)):,.4f}\n"
                f"指数价格: ${float(mark.get('indexPrice', 0)):,.4f}\n"
                f"资金费率: {float(mark.get('lastFundingRate', 0)) * 100:+.4f}%\n"
            )
            await update.message.reply_text(text, parse_mode=ParseMode.HTML); return

        elif sub == "ls":
            data = await _fapi_get("/futures/data/globalLongShortAccountRatio", {"symbol": symbol, "period": "1h", "limit": 10})
            if not data:
                await update.message.reply_text("📭 无多空比数据"); return
            text = f"⚖️ <b>{symbol} 多空比</b> (1h)\n\n"
            for item in reversed(data):
                ts = datetime.fromtimestamp(item["timestamp"] / 1000).strftime("%m-%d %H:%M")
                ratio = float(item["longShortRatio"])
                long_pct = float(item["longAccount"]) * 100
                short_pct = float(item["shortAccount"]) * 100
                bar_l = "█" * int(long_pct / 5)
                bar_s = "█" * int(short_pct / 5)
                text += f"{ts}\n  🟢{long_pct:.1f}% {bar_l}\n  🔴{short_pct:.1f}% {bar_s}\n"
            await update.message.reply_text(text, parse_mode=ParseMode.HTML); return

        elif sub == "price":
            data = await _fapi_get("/fapi/v2/ticker/price", {"symbol": symbol})
            mark = await _fapi_get("/fapi/v1/premiumIndex", {"symbol": symbol})
            t24 = await _fapi_get("/fapi/v1/ticker/24hr", {"symbol": symbol})
            text = (
                f"💹 <b>{symbol} 合约价格</b>\n\n"
                f"最新价: ${float(data.get('price', 0)):,.4f}\n"
                f"标记价: ${float(mark.get('markPrice', 0)):,.4f}\n"
                f"24h涨跌: {float(t24.get('priceChangePercent', 0)):+.2f}%\n"
                f"24h高: ${float(t24.get('highPrice', 0)):,.4f}\n"
                f"24h低: ${float(t24.get('lowPrice', 0)):,.4f}\n"
                f"24h成交量: {_fmt_usd(t24.get('quoteVolume', 0))}\n"
                f"资金费率: {float(mark.get('lastFundingRate', 0)) * 100:+.4f}%\n"
            )
            await update.message.reply_text(text, parse_mode=ParseMode.HTML); return

        else:  # ticker - top futures
            data = await _fapi_get("/fapi/v1/ticker/24hr")
            if isinstance(data, list):
                # Sort by volume, top 15
                data.sort(key=lambda x: float(x.get("quoteVolume", 0)), reverse=True)
                items = data[:15]
                text = "💹 <b>USDS-M Futures Top15 (成交量)</b>\n\n"
                for i, t in enumerate(items, 1):
                    sym = t.get("symbol", "?")
                    pct = float(t.get("priceChangePercent", 0))
                    emoji = "🟢" if pct > 0 else ("🔴" if pct < 0 else "⚪")
                    text += f"{i}. {emoji} <b>{sym}</b> {pct:+.2f}% | Vol: {_fmt_usd(t.get('quoteVolume', 0))}\n"
                await update.message.reply_text(text, parse_mode=ParseMode.HTML); return
            await update.message.reply_text("📭 无数据")

    except Exception as e:
        logger.error(f"futures error: {e}")
        await update.message.reply_text(f"❌ 合约查询失败: {e}")


# ============================================================
# Skill 11: /meme — Meme Rush & Topic Rush
# ============================================================
async def cmd_meme(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    """
    /meme [sub] [chain]
    sub: new | final | migrated | topic_latest | topic_rising | topic_viral
    chain: bsc | sol
    """
    args = ctx.args or []
    sub = args[0].lower() if args else "new"
    chain_arg = args[1].lower() if len(args) > 1 else "sol"
    chain_map = {"bsc": "56", "sol": "CT_501", "solana": "CT_501"}
    chain_id = chain_map.get(chain_arg, "CT_501")

    await update.message.reply_text("🐸 正在查询 Meme Rush...")

    try:
        if sub.startswith("topic"):
            # Topic Rush
            rt_map = {"topic_latest": 10, "topic_rising": 20, "topic_viral": 30, "topic": 10}
            rt = rt_map.get(sub, 10)
            sort_val = 30 if rt == 30 else 10
            data = await _web3_get(
                "https://web3.binance.com/bapi/defi/v1/public/wallet-direct/buw/wallet/market/token/social-rush/rank/list",
                {"chainId": chain_id, "rankType": rt, "sort": sort_val, "asc": "false"}
            )
            items = data.get("data", [])[:10]
            if not items:
                await update.message.reply_text("📭 暂无话题数据"); return
            label = {"topic_latest": "最新", "topic_rising": "上升", "topic_viral": "爆发", "topic": "最新"}.get(sub, "最新")
            text = f"🔥 <b>Topic Rush — {label}话题</b>\n\n"
            for i, t in enumerate(items, 1):
                name = t.get("name", {})
                topic_name = name.get("topicNameCn") or name.get("topicNameEn", "?")
                inflow = _fmt_usd(t.get("topicNetInflow", 0))
                tokens = t.get("tokenSize", 0)
                text += f"{i}. <b>{topic_name}</b>\n   净流入: {inflow} | 代币: {tokens}\n"
                # Show top 3 tokens
                tl = t.get("tokenList", [])[:3]
                for tk in tl:
                    text += f"   • {tk.get('symbol', '?')} MC:{_fmt_usd(tk.get('marketCap', 0))} {_fmt_pct(tk.get('priceChange24h', 0))}\n"
            await update.message.reply_text(text, parse_mode=ParseMode.HTML); return

        else:
            # Meme Rush
            rt_map = {"new": 10, "final": 20, "finalizing": 20, "migrated": 30}
            rt = rt_map.get(sub, 10)
            label = {"new": "新创建", "final": "即将迁移", "finalizing": "即将迁移", "migrated": "已迁移"}.get(sub, "新创建")
            data = await _web3_post(
                "https://web3.binance.com/bapi/defi/v1/public/wallet-direct/buw/wallet/market/token/pulse/rank/list",
                {"chainId": chain_id, "rankType": rt, "limit": 15}
            )
            items = data.get("data", [])[:15]
            if not items:
                await update.message.reply_text("📭 暂无 Meme 数据"); return
            text = f"🐸 <b>Meme Rush — {label}</b>\n\n"
            for i, t in enumerate(items, 1):
                progress = t.get("progress", "?")
                dev_pct = t.get("holdersDevPercent", "?")
                text += (
                    f"{i}. <b>{t.get('symbol', '?')}</b> ({t.get('name', '')})\n"
                    f"   💰 ${float(t.get('price', 0)):.8f} | MC: {_fmt_usd(t.get('marketCap', 0))}\n"
                    f"   📊 Progress: {progress}% | Holders: {t.get('holders', '?')}\n"
                    f"   Dev%: {dev_pct}% | Top10: {t.get('holdersTop10Percent', '?')}%\n"
                )
            await update.message.reply_text(text, parse_mode=ParseMode.HTML); return

    except Exception as e:
        logger.error(f"meme error: {e}")
        await update.message.reply_text(f"❌ Meme 查询失败: {e}")


# ============================================================
# Skill 12: /square — Post to Binance Square
# ============================================================
SQUARE_DB = DATA_DIR / "square_keys.json"

def _get_square_key(uid: int) -> str:
    data = _load_json(SQUARE_DB)
    return data.get(str(uid), {}).get("key", "")

def _save_square_key(uid: int, key: str):
    data = _load_json(SQUARE_DB)
    data[str(uid)] = {"key": key}
    _save_json(SQUARE_DB, data)

async def cmd_square(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    """
    /square bind <api_key> — 绑定 Square OpenAPI Key
    /square <content> — 发布内容到 Binance Square
    """
    args = ctx.args or []
    uid = update.effective_user.id

    if not args:
        await update.message.reply_text(
            "📢 <b>Binance Square 发布</b>\n\n"
            "用法:\n"
            "• <code>/square bind YOUR_API_KEY</code> — 绑定Key\n"
            "• <code>/square Hello World! #BNB #AI建设加密</code> — 发布\n\n"
            "<i>需要 Square OpenAPI Key</i>",
            parse_mode=ParseMode.HTML
        ); return

    if args[0].lower() == "bind" and len(args) > 1:
        key = args[1]
        _save_square_key(uid, key)
        try:
            await update.message.delete()
        except: pass
        masked = key[:5] + "..." + key[-4:] if len(key) > 9 else "***"
        await update.effective_chat.send_message(
            f"✅ Square Key 已绑定: <code>{masked}</code>\n(消息已删除)",
            parse_mode=ParseMode.HTML
        ); return

    # Post content
    sq_key = _get_square_key(uid)
    if not sq_key:
        await update.message.reply_text("❌ 请先绑定 Square Key: <code>/square bind YOUR_KEY</code>", parse_mode=ParseMode.HTML); return

    content = " ".join(args)
    await update.message.reply_text("📤 正在发布到 Binance Square...")

    try:
        headers = {
            "X-Square-OpenAPI-Key": sq_key,
            "Content-Type": "application/json",
            "clienttype": "binanceSkill"
        }
        async with aiohttp.ClientSession() as s:
            async with s.post(
                "https://www.binance.com/bapi/composite/v1/public/pgc/openApi/content/add",
                json={"bodyTextOnly": content},
                headers=headers,
                timeout=aiohttp.ClientTimeout(total=15)
            ) as r:
                data = await r.json()

        code = data.get("code", "")
        if code == "000000":
            post_id = data.get("data", {}).get("id", "")
            url = f"https://www.binance.com/square/post/{post_id}" if post_id else ""
            text = f"✅ <b>发布成功!</b>\n\n"
            if url:
                text += f"🔗 {url}\n"
            text += f"📝 内容: {content[:100]}"
            await update.message.reply_text(text, parse_mode=ParseMode.HTML)
        else:
            err_map = {
                "10005": "需要完成身份验证",
                "20002": "检测到敏感词",
                "20020": "不能发布空内容",
                "220003": "API Key 不存在",
                "220004": "API Key 已过期",
                "220009": "今日发布限额已满",
            }
            msg = err_map.get(code, data.get("message", f"错误码: {code}"))
            await update.message.reply_text(f"❌ 发布失败: {msg}")

    except Exception as e:
        logger.error(f"square error: {e}")
        await update.message.reply_text(f"❌ 发布失败: {e}")


# ============================================================
# Skill 13: /signal — Smart Money Trading Signals
# ============================================================
async def cmd_signal(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    """
    /signal [chain]
    chain: sol | bsc (default: sol)
    """
    args = ctx.args or []
    chain_arg = args[0].lower() if args else "sol"
    chain_map = {"bsc": "56", "sol": "CT_501", "solana": "CT_501"}
    chain_id = chain_map.get(chain_arg, "CT_501")
    chain_name = "Solana" if chain_id == "CT_501" else "BSC"

    await update.message.reply_text("📡 正在获取 Smart Money 信号...")

    try:
        data = await _web3_post(
            "https://web3.binance.com/bapi/defi/v1/public/wallet-direct/buw/wallet/web/signal/smart-money",
            {"smartSignalType": "", "page": 1, "pageSize": 20, "chainId": chain_id}
        )
        items = data.get("data", [])
        if not items:
            await update.message.reply_text("📭 暂无 Smart Money 信号"); return

        # Split active vs others
        active = [s for s in items if s.get("status") == "active"]
        others = [s for s in items if s.get("status") != "active"]

        text = f"📡 <b>Smart Money 信号</b> ({chain_name})\n\n"

        if active:
            text += "━━ <b>🟢 活跃信号</b> ━━\n"
            for s in active[:8]:
                direction = "🟢买入" if s.get("direction") == "buy" else "🔴卖出"
                gain = float(s.get("maxGain", 0))
                gain_emoji = "🚀" if gain > 10 else ("📈" if gain > 0 else "📉")
                trigger_time = datetime.fromtimestamp(s["signalTriggerTime"] / 1000).strftime("%m-%d %H:%M") if s.get("signalTriggerTime") else "?"
                text += (
                    f"\n<b>{s.get('ticker', '?')}</b> {direction}\n"
                    f"  触发价: ${float(s.get('alertPrice', 0)):.6f}\n"
                    f"  现价: ${float(s.get('currentPrice', 0)):.6f}\n"
                    f"  {gain_emoji} 最大涨幅: {gain:+.2f}%\n"
                    f"  🧠 聪明钱: {s.get('smartMoneyCount', 0)}个地址\n"
                    f"  ⏰ {trigger_time}\n"
                )

        if others:
            text += "\n━━ <b>⏳ 历史信号</b> ━━\n"
            for s in others[:5]:
                direction = "买入" if s.get("direction") == "buy" else "卖出"
                gain = float(s.get("maxGain", 0))
                exit_rate = s.get("exitRate", 0)
                text += f"• <b>{s.get('ticker', '?')}</b> {direction} | 涨幅:{gain:+.2f}% | 退出率:{exit_rate}%\n"

        text += f"\n<i>💡 信号仅供参考，不构成投资建议</i>"
        await update.message.reply_text(text, parse_mode=ParseMode.HTML)

    except Exception as e:
        logger.error(f"signal error: {e}")
        await update.message.reply_text(f"❌ 信号查询失败: {e}")


# ============================================================
# Skill 14: /lobster — 龙虾智投 (Lobster Smart Trading)
# Sub-commands: signal, arb, backtest
# ============================================================

def _calc_rsi(closes, period=14):
    deltas = np.diff(closes[-(period+1):])
    gains = np.where(deltas > 0, deltas, 0)
    losses = np.where(deltas < 0, -deltas, 0)
    avg_gain = np.mean(gains) if len(gains) else 0
    avg_loss = np.mean(losses) if len(losses) else 0.001
    rs = avg_gain / avg_loss
    return 100 - (100 / (1 + rs))

def _calc_macd(closes):
    s = pd.Series(closes)
    ema12 = s.ewm(span=12).mean().iloc[-1]
    ema26 = s.ewm(span=26).mean().iloc[-1]
    return ema12 - ema26

def _calc_bollinger(closes, period=20):
    recent = closes[-period:]
    mean = np.mean(recent)
    std = np.std(recent)
    return mean, mean + 2*std, mean - 2*std

async def cmd_lobster(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    """
    /lobster signal [SYMBOL] — 龙虾信号灯（绿/红/黄）
    /lobster arb [SYMBOL]    — 龙虾钳套利仪表盘
    /lobster backtest [SYMBOL] [DAYS] — 龙虾壳层回测
    """
    args = ctx.args or []
    sub = args[0].lower() if args else "signal"

    if sub == "signal":
        await _lobster_signal(update, ctx, args[1:])
    elif sub == "arb":
        await _lobster_arb(update, ctx, args[1:])
    elif sub == "backtest":
        await _lobster_backtest(update, ctx, args[1:])
    else:
        # Treat as symbol for signal
        await _lobster_signal(update, ctx, args)


async def _lobster_signal(update: Update, ctx, args):
    """龙虾信号灯: 多维度综合信号 — 绿/红/黄"""
    symbol = (args[0].upper() if args else "BNB")
    if not symbol.endswith("USDT"):
        symbol += "USDT"

    await update.message.reply_text(f"🦞 龙虾智投正在扫描 {symbol}...")

    client = get_public_client()
    try:
        ticker = client.ticker_24hr(symbol=symbol)
        klines_1h = client.klines(symbol=symbol, interval="1h", limit=100)
        klines_4h = client.klines(symbol=symbol, interval="4h", limit=50)
        klines_1d = client.klines(symbol=symbol, interval="1d", limit=30)
    except Exception as e:
        await update.message.reply_text(f"❌ 数据获取失败: {e}"); return

    price = float(ticker["lastPrice"])
    change_24h = float(ticker["priceChangePercent"])
    volume = float(ticker["quoteVolume"])
    high_24h = float(ticker["highPrice"])
    low_24h = float(ticker["lowPrice"])

    closes_1h = [float(k[4]) for k in klines_1h]
    closes_4h = [float(k[4]) for k in klines_4h]
    closes_1d = [float(k[4]) for k in klines_1d]
    volumes_1h = [float(k[5]) for k in klines_1h]

    # --- Multi-dimensional signals ---
    bull_pts, bear_pts = 0, 0

    # 1. RSI multi-timeframe
    rsi_1h = _calc_rsi(closes_1h)
    rsi_4h = _calc_rsi(closes_4h)
    rsi_1d = _calc_rsi(closes_1d)
    for r in [rsi_1h, rsi_4h, rsi_1d]:
        if r < 30: bull_pts += 2
        elif r < 45: bull_pts += 1
        elif r > 70: bear_pts += 2
        elif r > 55: bear_pts += 1

    # 2. MACD
    macd_1h = _calc_macd(closes_1h)
    macd_4h = _calc_macd(closes_4h)
    if macd_1h > 0: bull_pts += 1
    else: bear_pts += 1
    if macd_4h > 0: bull_pts += 1
    else: bear_pts += 1

    # 3. Bollinger
    bb_mean, bb_upper, bb_lower = _calc_bollinger(closes_1h)
    if price < bb_lower: bull_pts += 2
    elif price > bb_upper: bear_pts += 2
    elif price < bb_mean: bull_pts += 1
    else: bear_pts += 1

    # 4. Moving average alignment
    ma7 = np.mean(closes_1h[-7:])
    ma25 = np.mean(closes_1h[-25:])
    ma99 = np.mean(closes_1h[-99:]) if len(closes_1h) >= 99 else ma25
    if ma7 > ma25 > ma99: bull_pts += 3
    elif ma7 > ma25: bull_pts += 1
    elif ma7 < ma25 < ma99: bear_pts += 3
    elif ma7 < ma25: bear_pts += 1

    # 5. Volume anomaly
    avg_vol = np.mean(volumes_1h[-24:])
    cur_vol = volumes_1h[-1]
    vol_ratio = cur_vol / avg_vol if avg_vol > 0 else 1
    if vol_ratio > 3: bull_pts += 2  # big volume spike
    elif vol_ratio > 1.5: bull_pts += 1
    elif vol_ratio < 0.5: bear_pts += 1

    # 6. Price momentum (last 4h candles)
    if len(closes_1h) >= 4:
        momentum = (closes_1h[-1] - closes_1h[-4]) / closes_1h[-4] * 100
        if momentum > 1: bull_pts += 1
        elif momentum < -1: bear_pts += 1

    # 7. Funding rate (futures)
    funding_signal = ""
    try:
        fr_data = await _fapi_get("/fapi/v1/premiumIndex", {"symbol": symbol})
        funding_rate = float(fr_data.get("lastFundingRate", 0)) * 100
        if funding_rate > 0.05: bear_pts += 1; funding_signal = f"🔴 高正费率({funding_rate:+.4f}%) 多头拥挤"
        elif funding_rate < -0.02: bull_pts += 1; funding_signal = f"🟢 负费率({funding_rate:+.4f}%) 空头过多"
        else: funding_signal = f"⚪ 费率正常({funding_rate:+.4f}%)"
    except:
        funding_signal = "⚪ 费率数据不可用"

    # 8. Smart money flow
    sm_signal = ""
    try:
        sm_data = await _web3_get(
            "https://web3.binance.com/bapi/defi/v1/public/wallet-direct/buw/wallet/market/token/pulse/social/hype/rank/leaderboard",
            {"chainId": "56", "sentiment": "All", "socialLanguage": "ALL", "targetLanguage": "zh", "timeRange": 1}
        )
        hype_list = sm_data.get("data", {}).get("leaderBoardList", [])
        base = symbol.replace("USDT", "")
        for h in hype_list:
            if h.get("metaInfo", {}).get("symbol", "").upper() == base:
                sent = h.get("socialHypeInfo", {}).get("sentiment", "")
                if sent == "Positive": bull_pts += 2; sm_signal = "🟢 社交情绪积极"
                elif sent == "Negative": bear_pts += 2; sm_signal = "🔴 社交情绪消极"
                else: sm_signal = "🟡 社交情绪中性"
                break
        if not sm_signal:
            sm_signal = "⚪ 暂无社交数据"
    except:
        sm_signal = "⚪ 社交数据不可用"

    # --- Lobster Signal Light ---
    total = bull_pts + bear_pts
    if total == 0: total = 1
    bull_pct = bull_pts / total * 100

    if bull_pct >= 65:
        light = "🟢"
        light_cn = "看多"
        light_bar = "🟢" * 5 + "⚪" * 5
    elif bull_pct <= 35:
        light = "🔴"
        light_cn = "看空"
        light_bar = "⚪" * 5 + "🔴" * 5
    else:
        light = "🟡"
        light_cn = "观望"
        light_bar = "⚪" * 2 + "🟡" * 6 + "⚪" * 2

    score = int(bull_pct)

    # Detailed signals
    detail_lines = []
    detail_lines.append(f"RSI 1h:{rsi_1h:.0f} 4h:{rsi_4h:.0f} 1d:{rsi_1d:.0f}")
    detail_lines.append(f"MACD 1h:{'+'if macd_1h>0 else ''}{macd_1h:.4f} 4h:{'+'if macd_4h>0 else ''}{macd_4h:.4f}")
    detail_lines.append(f"MA排列: MA7{'>'if ma7>ma25 else '<'}MA25{'>'if ma25>ma99 else '<'}MA99")
    detail_lines.append(f"布林: [{fmt_price(bb_lower)} — {fmt_price(bb_upper)}]")
    detail_lines.append(f"量比: {vol_ratio:.1f}x {'🔥异常放大' if vol_ratio>2 else ''}")
    detail_lines.append(funding_signal)
    detail_lines.append(sm_signal)

    text = (
        f"🦞 <b>龙虾信号灯 — {symbol}</b>\n\n"
        f"{light} <b>信号: {light_cn}</b>  (评分: {score}/100)\n"
        f"{light_bar}\n\n"
        f"💰 价格: <code>${fmt_price(price)}</code> ({'+' if change_24h>=0 else ''}{change_24h:.2f}%)\n"
        f"📊 24h量: {_fmt_usd(volume)} | H:{fmt_price(high_24h)} L:{fmt_price(low_24h)}\n\n"
        f"━━ <b>多维信号源</b> ━━\n"
    )
    for d in detail_lines:
        text += f"  • {d}\n"

    # Strategy suggestion
    if bull_pct >= 65:
        advice = "💡 多头占优，可考虑分批建仓。关注MA25支撑位。"
    elif bull_pct <= 35:
        advice = "💡 空头占优，建议减仓或观望。注意止损位。"
    else:
        advice = "💡 多空胶着，建议等待明确方向。可设置区间突破提醒。"

    text += f"\n━━ <b>AI 建议</b> ━━\n{advice}\n"
    text += f"\n<i>⚠️ 龙虾智投仅供参考，不构成投资建议\n🦞 #AI建设加密</i>"

    await update.message.reply_text(text, parse_mode=ParseMode.HTML)


async def _lobster_arb(update: Update, ctx, args):
    """龙虾钳套利仪表盘: 现货-合约价差 + 跨交易对三角套利"""
    symbol = (args[0].upper() if args else "BNB")
    if not symbol.endswith("USDT"):
        symbol += "USDT"

    await update.message.reply_text(f"🦞🔧 龙虾钳正在扫描套利机会...")

    client = get_public_client()
    results = []

    # --- 1. Spot vs Futures Basis ---
    try:
        spot_ticker = client.ticker_price(symbol=symbol)
        spot_price = float(spot_ticker["price"])
        futures_data = await _fapi_get("/fapi/v2/ticker/price", {"symbol": symbol})
        futures_price = float(futures_data.get("price", 0))

        if spot_price > 0 and futures_price > 0:
            basis = (futures_price - spot_price) / spot_price * 100
            basis_annual = basis * 365  # rough annualized
            emoji = "🟢" if basis > 0.05 else ("🔴" if basis < -0.05 else "⚪")
            results.append(
                f"━━ <b>现货-合约价差 (Basis)</b> ━━\n"
                f"  现货: ${spot_price:,.4f}\n"
                f"  合约: ${futures_price:,.4f}\n"
                f"  {emoji} 价差: {basis:+.4f}% (年化≈{basis_annual:+.1f}%)\n"
                f"  {'💡 正基差 → 做空合约+做多现货可吃资金费率' if basis > 0.05 else '💡 基差过小，无明显套利空间' if abs(basis) < 0.05 else '💡 负基差 → 反向套利机会'}"
            )

        # Funding rate arb
        fr_data = await _fapi_get("/fapi/v1/premiumIndex", {"symbol": symbol})
        funding_rate = float(fr_data.get("lastFundingRate", 0))
        annual_fr = funding_rate * 3 * 365 * 100  # 3 times per day
        results.append(
            f"\n━━ <b>资金费率套利</b> ━━\n"
            f"  当前费率: {funding_rate*100:+.4f}%\n"
            f"  年化收益: {annual_fr:+.1f}%\n"
            f"  {'🟢 正费率较高 → 做空合约+做多现货 年化可观' if annual_fr > 15 else '⚪ 费率一般，套利空间有限'}"
        )
    except Exception as e:
        results.append(f"❌ Basis 数据获取失败: {e}")

    # --- 2. Cross-pair triangular arbitrage scan ---
    try:
        base = symbol.replace("USDT", "")
        pairs_to_check = [
            (f"{base}USDT", f"{base}BTC", "BTCUSDT"),
            (f"{base}USDT", f"{base}ETH", "ETHUSDT"),
            (f"{base}USDT", f"{base}BNB", "BNBUSDT"),
        ]
        # Filter out self-referencing
        pairs_to_check = [p for p in pairs_to_check if p[1] != f"{base}{base}"]

        tri_results = []
        all_prices = client.ticker_price()
        price_map = {t["symbol"]: float(t["price"]) for t in all_prices}

        for pair_a, pair_b, pair_c in pairs_to_check:
            pa = price_map.get(pair_a)
            pb = price_map.get(pair_b)
            pc = price_map.get(pair_c)
            if pa and pb and pc and pb > 0:
                # Path: USDT → base (buy via pair_a) → quote (sell via pair_b) → USDT (sell via pair_c)
                synthetic = pb * pc
                diff = (synthetic - pa) / pa * 100
                if abs(diff) > 0.05:
                    quote = pair_b.replace(base, "")
                    emoji = "🟢" if diff > 0.1 else "🟡"
                    tri_results.append(f"  {emoji} {base}→{quote}→USDT: {diff:+.3f}%")

        if tri_results:
            results.append(f"\n━━ <b>三角套利扫描</b> ━━")
            results.extend(tri_results)
        else:
            results.append(f"\n━━ <b>三角套利扫描</b> ━━\n  ⚪ 暂未发现显著三角套利机会")
    except Exception as e:
        results.append(f"\n❌ 三角套利扫描失败: {e}")

    # --- 3. Cross-market top basis scanner ---
    try:
        top_symbols = ["BTCUSDT", "ETHUSDT", "BNBUSDT", "SOLUSDT", "DOGEUSDT",
                        "XRPUSDT", "ADAUSDT", "AVAXUSDT", "DOTUSDT", "LINKUSDT"]
        futures_tickers = await _fapi_get("/fapi/v2/ticker/price")
        fp_map = {t["symbol"]: float(t["price"]) for t in futures_tickers} if isinstance(futures_tickers, list) else {}

        basis_list = []
        for sym in top_symbols:
            sp = price_map.get(sym)
            fp = fp_map.get(sym)
            if sp and fp and sp > 0:
                b = (fp - sp) / sp * 100
                basis_list.append((sym.replace("USDT",""), b))

        basis_list.sort(key=lambda x: abs(x[1]), reverse=True)
        if basis_list:
            results.append(f"\n━━ <b>主流币 Basis 排行</b> ━━")
            for sym, b in basis_list[:8]:
                emoji = "🟢" if b > 0.05 else ("🔴" if b < -0.05 else "⚪")
                results.append(f"  {emoji} {sym}: {b:+.4f}%")
    except:
        pass

    text = f"🦞 <b>龙虾钳套利仪表盘 — {symbol}</b>\n\n" + "\n".join(results)
    text += f"\n\n<i>💡 套利需考虑手续费、滑点和执行延迟\n⚠️ 不构成投资建议</i>"
    await update.message.reply_text(text, parse_mode=ParseMode.HTML)


async def _lobster_backtest(update: Update, ctx, args):
    """龙虾壳层回测: 多策略回测 + 多层图可视化"""
    symbol = (args[0].upper() if args else "BNB")
    if not symbol.endswith("USDT"):
        symbol += "USDT"
    days = int(args[1]) if len(args) > 1 and args[1].isdigit() else 30
    days = min(days, 90)

    await update.message.reply_text(f"🦞📊 正在回测 {symbol} ({days}天)...")

    client = get_public_client()
    try:
        limit = min(days * 24, 1000)
        klines = client.klines(symbol=symbol, interval="1h", limit=limit)
    except Exception as e:
        await update.message.reply_text(f"❌ 数据获取失败: {e}"); return

    if len(klines) < 50:
        await update.message.reply_text("❌ 数据不足，请选择更短的回测周期"); return

    closes = [float(k[4]) for k in klines]
    times = [datetime.fromtimestamp(k[0]/1000) for k in klines]
    volumes = [float(k[5]) for k in klines]

    # --- Strategy: MA crossover (7/25) ---
    initial_capital = 10000
    position = 0  # units held
    cash = initial_capital
    equity_curve = []
    trades = []

    ma_short_period = 7
    ma_long_period = 25

    for i in range(ma_long_period, len(closes)):
        ma_s = np.mean(closes[i-ma_short_period:i])
        ma_l = np.mean(closes[i-ma_long_period:i])
        p = closes[i]
        equity = cash + position * p

        prev_ma_s = np.mean(closes[i-1-ma_short_period:i-1])
        prev_ma_l = np.mean(closes[i-1-ma_long_period:i-1])

        # Golden cross → buy
        if prev_ma_s <= prev_ma_l and ma_s > ma_l and position == 0:
            position = cash / p
            cash = 0
            trades.append(("BUY", times[i], p))
        # Death cross → sell
        elif prev_ma_s >= prev_ma_l and ma_s < ma_l and position > 0:
            cash = position * p
            position = 0
            trades.append(("SELL", times[i], p))

        equity_curve.append(equity)

    # Final equity
    final_equity = cash + position * closes[-1]
    total_return = (final_equity - initial_capital) / initial_capital * 100
    buy_hold_return = (closes[-1] - closes[ma_long_period]) / closes[ma_long_period] * 100

    # Calculate drawdown
    peak = initial_capital
    max_dd = 0
    dd_curve = []
    for eq in equity_curve:
        if eq > peak: peak = eq
        dd = (peak - eq) / peak * 100
        dd_curve.append(-dd)
        if dd > max_dd: max_dd = dd

    # Sharpe ratio (annualized, hourly returns)
    returns = np.diff(equity_curve) / equity_curve[:-1] if len(equity_curve) > 1 else [0]
    sharpe = (np.mean(returns) / (np.std(returns) + 1e-10)) * np.sqrt(24 * 365)

    # Win rate
    wins = 0
    total_trades = 0
    for j in range(0, len(trades) - 1, 2):
        if j+1 < len(trades):
            total_trades += 1
            if trades[j+1][2] > trades[j][2]:
                wins += 1
    win_rate = (wins / total_trades * 100) if total_trades > 0 else 0

    # --- Generate multi-layer chart ("lobster shell layers") ---
    fig, axes = plt.subplots(4, 1, figsize=(12, 10), gridspec_kw={"height_ratios": [3, 1.5, 1, 1]})
    fig.patch.set_facecolor('#0B0E11')
    for ax in axes:
        ax.set_facecolor('#1E2329')
        ax.tick_params(colors='#848E9C', labelsize=8)
        for spine in ax.spines.values():
            spine.set_color('#2B3139')

    t_range = times[ma_long_period:]

    # Layer 1: Price + MA + Buy/Sell markers
    ax1 = axes[0]
    ax1.plot(t_range, closes[ma_long_period:], color='#F0B90B', linewidth=1.2, label='Price')
    ma_short_vals = [np.mean(closes[i-ma_short_period:i]) for i in range(ma_long_period, len(closes))]
    ma_long_vals = [np.mean(closes[i-ma_long_period:i]) for i in range(ma_long_period, len(closes))]
    ax1.plot(t_range, ma_short_vals, color='#00C9A7', linewidth=0.8, alpha=0.8, label='MA7')
    ax1.plot(t_range, ma_long_vals, color='#FF6B6B', linewidth=0.8, alpha=0.8, label='MA25')
    for action, t, p in trades:
        if action == "BUY":
            ax1.scatter([t], [p], marker='^', color='#00FF88', s=80, zorder=5)
        else:
            ax1.scatter([t], [p], marker='v', color='#FF4444', s=80, zorder=5)
    ax1.set_title(f'🦞 Lobster Backtest — {symbol} ({days}d)', color='#F0B90B', fontsize=12, fontweight='bold')
    ax1.legend(fontsize=7, facecolor='#1E2329', edgecolor='#2B3139', labelcolor='#848E9C')
    ax1.set_ylabel('Price', color='#848E9C', fontsize=9)

    # Layer 2: Equity curve
    ax2 = axes[1]
    colors_eq = ['#00FF88' if equity_curve[i] >= initial_capital else '#FF4444' for i in range(len(equity_curve))]
    ax2.fill_between(t_range, equity_curve, initial_capital, where=[e >= initial_capital for e in equity_curve], alpha=0.3, color='#00FF88')
    ax2.fill_between(t_range, equity_curve, initial_capital, where=[e < initial_capital for e in equity_curve], alpha=0.3, color='#FF4444')
    ax2.plot(t_range, equity_curve, color='#F0B90B', linewidth=1)
    ax2.axhline(y=initial_capital, color='#848E9C', linestyle='--', linewidth=0.5)
    ax2.set_ylabel('Equity ($)', color='#848E9C', fontsize=9)

    # Layer 3: Drawdown
    ax3 = axes[2]
    ax3.fill_between(t_range, dd_curve, 0, alpha=0.5, color='#FF4444')
    ax3.plot(t_range, dd_curve, color='#FF6B6B', linewidth=0.8)
    ax3.set_ylabel('Drawdown %', color='#848E9C', fontsize=9)

    # Layer 4: Volume
    ax4 = axes[3]
    vol_range = volumes[ma_long_period:]
    vol_colors = ['#00FF88' if closes[ma_long_period+i] >= closes[ma_long_period+i-1] else '#FF4444' for i in range(len(vol_range))]
    ax4.bar(t_range, vol_range, color=vol_colors, alpha=0.6, width=0.03)
    ax4.set_ylabel('Volume', color='#848E9C', fontsize=9)

    for ax in axes:
        ax.xaxis.set_major_formatter(mdates.DateFormatter('%m-%d'))

    plt.tight_layout()
    buf = io.BytesIO()
    fig.savefig(buf, format="png", dpi=130, bbox_inches="tight", facecolor='#0B0E11')
    plt.close(fig)
    buf.seek(0)

    # Summary text
    text = (
        f"🦞 <b>龙虾壳层回测 — {symbol}</b>\n\n"
        f"📅 周期: {days}天 | 策略: MA{ma_short_period}/{ma_long_period} 金叉死叉\n"
        f"💰 初始资金: $10,000\n\n"
        f"━━ <b>回测结果</b> ━━\n"
        f"{'🟢' if total_return > 0 else '🔴'} 策略收益: {total_return:+.2f}%  (${final_equity:,.0f})\n"
        f"{'🟢' if buy_hold_return > 0 else '🔴'} 买入持有: {buy_hold_return:+.2f}%\n"
        f"{'✅ 策略跑赢' if total_return > buy_hold_return else '❌ 策略跑输'} 买入持有 {abs(total_return-buy_hold_return):.2f}%\n\n"
        f"━━ <b>风险指标</b> ━━\n"
        f"📉 最大回撤: {max_dd:.2f}%\n"
        f"📐 夏普比率: {sharpe:.2f}\n"
        f"🎯 胜率: {win_rate:.0f}% ({wins}/{total_trades})\n"
        f"📊 交易次数: {len(trades)}\n\n"
        f"<i>⚠️ 历史回测不代表未来表现\n🦞 #AI建设加密</i>"
    )

    await update.message.reply_photo(photo=buf, caption=text, parse_mode=ParseMode.HTML)


# ============================================================
# Skill 15: /marketing — 龙虾传播局
# Sub-commands: hot, content, campaign
# ============================================================

async def cmd_marketing(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    """
    /marketing hot [chain]     — 龙虾热力榜
    /marketing content [topic] — AI内容生成
    /marketing campaign [name] — 活动管理
    """
    args = ctx.args or []
    sub = args[0].lower() if args else "hot"

    if sub == "hot":
        await _marketing_hot(update, ctx, args[1:])
    elif sub == "content":
        await _marketing_content(update, ctx, args[1:])
    elif sub == "campaign":
        await _marketing_campaign(update, ctx, args[1:])
    else:
        await _marketing_hot(update, ctx, args)


async def _marketing_hot(update: Update, ctx, args):
    """龙虾热力榜: 聚合社交热度 + Trending + Smart Money 生成热力排行"""
    chain_arg = args[0].lower() if args else "bsc"
    chain_map = {"bsc": "56", "sol": "CT_501", "solana": "CT_501"}
    chain_id = chain_map.get(chain_arg, "56")
    chain_name = "BSC" if chain_id == "56" else "Solana"

    await update.message.reply_text(f"🦞🔥 龙虾热力榜生成中...")

    hotlist = []

    # Source 1: Social Hype
    try:
        hype_data = await _web3_get(
            "https://web3.binance.com/bapi/defi/v1/public/wallet-direct/buw/wallet/market/token/pulse/social/hype/rank/leaderboard",
            {"chainId": chain_id, "sentiment": "All", "socialLanguage": "ALL", "targetLanguage": "zh", "timeRange": 1}
        )
        for item in hype_data.get("data", {}).get("leaderBoardList", [])[:10]:
            meta = item.get("metaInfo", {})
            hype_info = item.get("socialHypeInfo", {})
            mkt = item.get("marketInfo", {})
            sym = meta.get("symbol", "?")
            score = float(hype_info.get("socialHype", 0))
            sentiment = hype_info.get("sentiment", "Neutral")
            summary = hype_info.get("socialSummaryBriefTranslated") or hype_info.get("socialSummaryBrief", "")
            existing = next((h for h in hotlist if h["symbol"] == sym), None)
            if existing:
                existing["social_score"] = score
                existing["sentiment"] = sentiment
                existing["summary"] = summary
            else:
                hotlist.append({
                    "symbol": sym, "social_score": score, "sentiment": sentiment,
                    "summary": summary, "trending_score": 0, "sm_inflow": 0,
                    "mc": mkt.get("marketCap", 0), "change": mkt.get("priceChange", 0)
                })
    except: pass

    # Source 2: Trending tokens
    try:
        trend_data = await _web3_post(
            "https://web3.binance.com/bapi/defi/v1/public/wallet-direct/buw/wallet/market/token/pulse/unified/rank/list",
            {"rankType": 10, "chainId": chain_id, "period": 50, "sortBy": 0, "orderAsc": False, "page": 1, "size": 10}
        )
        for idx, item in enumerate(trend_data.get("data", {}).get("tokens", [])[:10]):
            sym = item.get("symbol", "?")
            existing = next((h for h in hotlist if h["symbol"] == sym), None)
            trending_score = 10 - idx  # top = 10 points
            if existing:
                existing["trending_score"] = trending_score
            else:
                hotlist.append({
                    "symbol": sym, "social_score": 0, "sentiment": "Neutral",
                    "summary": "", "trending_score": trending_score, "sm_inflow": 0,
                    "mc": item.get("marketCap", 0), "change": item.get("percentChange24h", 0)
                })
    except: pass

    # Source 3: Smart Money Inflow
    try:
        sm_data = await _web3_post(
            "https://web3.binance.com/bapi/defi/v1/public/wallet-direct/tracker/wallet/token/inflow/rank/query",
            {"chainId": chain_id, "period": "24h", "tagType": 2}
        )
        for item in sm_data.get("data", [])[:10]:
            sym = item.get("tokenName", "?")
            inflow = float(item.get("inflow", 0))
            existing = next((h for h in hotlist if h["symbol"] == sym), None)
            if existing:
                existing["sm_inflow"] = inflow
            else:
                hotlist.append({
                    "symbol": sym, "social_score": 0, "sentiment": "Neutral",
                    "summary": "", "trending_score": 0, "sm_inflow": inflow,
                    "mc": item.get("marketCap", 0), "change": item.get("priceChangeRate", 0)
                })
    except: pass

    if not hotlist:
        await update.message.reply_text("📭 暂无热力数据"); return

    # Calculate composite heat score
    max_social = max((h["social_score"] for h in hotlist), default=1) or 1
    max_inflow = max((abs(h["sm_inflow"]) for h in hotlist), default=1) or 1
    for h in hotlist:
        h["heat"] = (
            (h["social_score"] / max_social) * 40 +
            (h["trending_score"] / 10) * 30 +
            (min(abs(h["sm_inflow"]) / max_inflow, 1)) * 30
        )

    hotlist.sort(key=lambda x: x["heat"], reverse=True)

    text = f"🦞🔥 <b>龙虾热力榜</b> ({chain_name} · 24h)\n\n"
    for i, h in enumerate(hotlist[:15], 1):
        # Heat bar visualization
        heat_blocks = int(h["heat"] / 10)
        heat_bar = "🟧" * heat_blocks + "⬜" * (10 - heat_blocks)
        sent_emoji = {"Positive": "🟢", "Negative": "🔴", "Neutral": "🟡"}.get(h["sentiment"], "⚪")

        text += (
            f"<b>{i}. {h['symbol']}</b> {sent_emoji} 热度:{h['heat']:.0f}\n"
            f"  {heat_bar}\n"
            f"  MC:{_fmt_usd(h['mc'])} | {_fmt_pct(h['change'])}"
        )
        if h["sm_inflow"] != 0:
            text += f" | SM:{_fmt_usd(h['sm_inflow'])}"
        text += "\n"
        if h["summary"]:
            text += f"  💬 {h['summary'][:50]}\n"

    text += f"\n<i>📊 热度 = 社交(40%) + 趋势(30%) + 聪明钱(30%)\n🦞 #AI建设加密</i>"
    await update.message.reply_text(text, parse_mode=ParseMode.HTML)


async def _marketing_content(update: Update, ctx, args):
    """AI内容生成: 根据实时市场数据生成多语言推文/长文"""
    topic = " ".join(args) if args else "BNB"
    symbol = topic.upper().split()[0]
    if not symbol.endswith("USDT"):
        sym_usdt = symbol + "USDT"
    else:
        sym_usdt = symbol
        symbol = symbol.replace("USDT", "")

    await update.message.reply_text(f"🦞✍️ AI 正在生成 {symbol} 营销内容...")

    # Fetch real market data
    client = get_public_client()
    try:
        ticker = client.ticker_24hr(symbol=sym_usdt)
        price = float(ticker["lastPrice"])
        change = float(ticker["priceChangePercent"])
        volume = float(ticker["quoteVolume"])
    except:
        price, change, volume = 0, 0, 0

    # Determine market mood
    if change > 5: mood_cn, mood_en = "强势上涨", "surging"
    elif change > 1: mood_cn, mood_en = "温和上涨", "climbing steadily"
    elif change > -1: mood_cn, mood_en = "横盘整理", "consolidating"
    elif change > -5: mood_cn, mood_en = "温和下跌", "pulling back"
    else: mood_cn, mood_en = "大幅下跌", "dropping sharply"

    arrow = "📈" if change >= 0 else "📉"

    # Generate content variants
    text = f"🦞✍️ <b>龙虾传播局 — {symbol} 内容生成</b>\n\n"

    # Tweet (Chinese)
    text += (
        f"━━ <b>🐦 推文 (中文)</b> ━━\n"
        f"<code>{arrow} #{symbol} 实时播报\n"
        f"价格: ${price:,.2f} ({'+' if change>=0 else ''}{change:.2f}%)\n"
        f"24h成交量: {_fmt_usd(volume)}\n"
        f"市场情绪: {mood_cn}\n\n"
    )
    if change > 2:
        text += f"多头发力💪 {symbol}表现强劲，关注能否持续突破。你的仓位准备好了吗？\n"
    elif change < -2:
        text += f"回调中📉 恐惧时刻或是机会？聪明钱正在悄悄布局...\n"
    else:
        text += f"蓄势待发⚡ {symbol}在关键区间震荡，大行情或将一触即发。\n"
    text += f"\n#AI建设加密 #BNB #Web3 #币安</code>\n\n"

    # Tweet (English)
    text += (
        f"━━ <b>🐦 Tweet (English)</b> ━━\n"
        f"<code>{arrow} #{symbol} Market Update\n"
        f"Price: ${price:,.2f} ({'+' if change>=0 else ''}{change:.2f}%)\n"
        f"24h Volume: {_fmt_usd(volume)}\n"
        f"Trend: {mood_en.title()}\n\n"
    )
    if change > 2:
        text += f"Bulls are in control! {symbol} showing strength. Are you positioned? 🚀\n"
    elif change < -2:
        text += f"Dip alert! Smart money accumulating during fear. Opportunity? 🤔\n"
    else:
        text += f"Coiling up for a big move? {symbol} consolidating at key levels. Stay sharp! ⚡\n"
    text += f"\n#Crypto #Binance #AI #Web3</code>\n\n"

    # Long-form outline
    text += (
        f"━━ <b>📝 长文大纲</b> ━━\n"
        f"<code>标题: {symbol}市场深度分析 — {mood_cn}行情下的策略解读\n\n"
        f"1. 市场现状\n"
        f"   - 当前价格 ${price:,.2f}，24h涨跌 {change:+.2f}%\n"
        f"   - 成交量分析: {_fmt_usd(volume)}\n"
        f"2. 技术面解读\n"
        f"   - 关键支撑/阻力位\n"
        f"   - RSI/MACD趋势判断\n"
        f"3. 链上数据\n"
        f"   - 聪明钱动向\n"
        f"   - 持仓分布变化\n"
        f"4. AI策略建议\n"
        f"   - 龙虾信号灯当前状态\n"
        f"   - 仓位管理建议\n"
        f"5. 风险提示</code>\n\n"
    )

    text += f"<i>💡 使用 /square 可直接发布到 Binance Square\n🦞 #AI建设加密</i>"
    await update.message.reply_text(text, parse_mode=ParseMode.HTML)


CAMPAIGN_DB = DATA_DIR / "campaigns.json"

async def _marketing_campaign(update: Update, ctx, args):
    """活动管理: 创建/查看/分析活动"""
    uid = update.effective_user.id
    sub = args[0].lower() if args else "list"

    campaigns = _load_json(CAMPAIGN_DB)
    user_camps = campaigns.get(str(uid), [])

    if sub == "create" and len(args) >= 2:
        name = " ".join(args[1:])
        new_camp = {
            "id": len(user_camps) + 1,
            "name": name,
            "created": datetime.now().strftime("%Y-%m-%d %H:%M"),
            "status": "active",
            "metrics": {"reach": 0, "engagement": 0, "conversions": 0},
            "tasks": [
                {"task": "设计活动海报", "done": False},
                {"task": "撰写推广文案 (中/英)", "done": False},
                {"task": "设置奖励结构", "done": False},
                {"task": "确定推广渠道", "done": False},
                {"task": "设定KPI目标", "done": False},
                {"task": "上线活动", "done": False},
                {"task": "监控数据 & 优化", "done": False},
            ]
        }
        user_camps.append(new_camp)
        campaigns[str(uid)] = user_camps
        _save_json(CAMPAIGN_DB, campaigns)

        text = (
            f"🦞📋 <b>活动已创建: {name}</b>\n\n"
            f"━━ <b>AI 推荐流程</b> ━━\n"
        )
        for i, t in enumerate(new_camp["tasks"], 1):
            text += f"  {'⬜' if not t['done'] else '✅'} {i}. {t['task']}\n"

        text += (
            f"\n━━ <b>AI 奖励结构建议</b> ━━\n"
            f"  🥇 一等奖: 500 USDT 等值 BNB (1名)\n"
            f"  🥈 二等奖: 200 USDT 等值 BNB (3名)\n"
            f"  🥉 三等奖: 50 USDT 等值 BNB (10名)\n"
            f"  🎁 参与奖: 5 USDT 等值 BNB (前100名)\n\n"
            f"<i>💡 使用 /marketing campaign done {new_camp['id']} [步骤号] 完成步骤</i>"
        )
        await update.message.reply_text(text, parse_mode=ParseMode.HTML)

    elif sub == "done" and len(args) >= 3:
        camp_id = int(args[1]) if args[1].isdigit() else 0
        step = int(args[2]) if args[2].isdigit() else 0
        camp = next((c for c in user_camps if c["id"] == camp_id), None)
        if camp and 1 <= step <= len(camp["tasks"]):
            camp["tasks"][step-1]["done"] = True
            done_count = sum(1 for t in camp["tasks"] if t["done"])
            progress = done_count / len(camp["tasks"]) * 100
            campaigns[str(uid)] = user_camps
            _save_json(CAMPAIGN_DB, campaigns)

            text = f"✅ <b>{camp['name']}</b> — 步骤 {step} 已完成\n"
            text += f"进度: {'█' * int(progress/10)}{'░' * (10-int(progress/10))} {progress:.0f}%\n\n"
            for i, t in enumerate(camp["tasks"], 1):
                text += f"  {'✅' if t['done'] else '⬜'} {i}. {t['task']}\n"
            if progress == 100:
                text += f"\n🎉 活动所有步骤已完成！"
            await update.message.reply_text(text, parse_mode=ParseMode.HTML)
        else:
            await update.message.reply_text("❌ 活动或步骤不存在")

    elif sub == "report" and len(args) >= 2:
        camp_id = int(args[1]) if args[1].isdigit() else 0
        camp = next((c for c in user_camps if c["id"] == camp_id), None)
        if camp:
            done_count = sum(1 for t in camp["tasks"] if t["done"])
            progress = done_count / len(camp["tasks"]) * 100
            text = (
                f"🦞📊 <b>龙虾战报 — {camp['name']}</b>\n\n"
                f"📅 创建: {camp['created']}\n"
                f"📊 状态: {camp['status']}\n"
                f"进度: {'█' * int(progress/10)}{'░' * (10-int(progress/10))} {progress:.0f}%\n\n"
                f"━━ <b>任务清单</b> ━━\n"
            )
            for i, t in enumerate(camp["tasks"], 1):
                text += f"  {'✅' if t['done'] else '⬜'} {i}. {t['task']}\n"
            text += f"\n<i>🦞 #AI建设加密</i>"
            await update.message.reply_text(text, parse_mode=ParseMode.HTML)
        else:
            await update.message.reply_text("❌ 活动不存在")

    else:
        # List all campaigns
        if not user_camps:
            text = (
                f"🦞📋 <b>龙虾传播局 — 活动管理</b>\n\n"
                f"你还没有创建活动。\n\n"
                f"用法:\n"
                f"• <code>/marketing campaign create 活动名称</code> — 创建\n"
                f"• <code>/marketing campaign done ID 步骤号</code> — 完成步骤\n"
                f"• <code>/marketing campaign report ID</code> — 查看战报\n"
            )
        else:
            text = f"🦞📋 <b>龙虾传播局 — 我的活动</b>\n\n"
            for c in user_camps:
                done_count = sum(1 for t in c["tasks"] if t["done"])
                progress = done_count / len(c["tasks"]) * 100
                text += (
                    f"#{c['id']} <b>{c['name']}</b>\n"
                    f"  {'█' * int(progress/10)}{'░' * (10-int(progress/10))} {progress:.0f}% | {c['status']}\n"
                )
        await update.message.reply_text(text, parse_mode=ParseMode.HTML)


# ============================================================
# Skill 16: /devtool — 开发工具
# Sub-commands: health, doc, test
# ============================================================

async def cmd_devtool(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    """
    /devtool health           — API健康监控与智能告警
    /devtool doc [query]      — 智能API文档助手
    /devtool test [endpoint]  — 自动化测试用例生成
    """
    args = ctx.args or []
    sub = args[0].lower() if args else "health"

    if sub == "health":
        await _devtool_health(update, ctx)
    elif sub == "doc":
        await _devtool_doc(update, ctx, args[1:])
    elif sub == "test":
        await _devtool_test(update, ctx, args[1:])
    else:
        await _devtool_health(update, ctx)


async def _devtool_health(update: Update, ctx):
    """API健康监控: 测试多个Binance端点的延迟、可用性，AI分析趋势"""
    await update.message.reply_text("🦞🏥 正在检测 Binance API 健康状态...")

    endpoints = [
        ("Spot /ping", "https://api.binance.com/api/v3/ping", "GET"),
        ("Spot /time", "https://api.binance.com/api/v3/time", "GET"),
        ("Spot /ticker", "https://api.binance.com/api/v3/ticker/price?symbol=BNBUSDT", "GET"),
        ("Spot /depth", "https://api.binance.com/api/v3/depth?symbol=BNBUSDT&limit=5", "GET"),
        ("Spot /klines", "https://api.binance.com/api/v3/klines?symbol=BNBUSDT&interval=1h&limit=5", "GET"),
        ("Futures /ping", "https://fapi.binance.com/fapi/v1/ping", "GET"),
        ("Futures /time", "https://fapi.binance.com/fapi/v1/time", "GET"),
        ("Futures /ticker", "https://fapi.binance.com/fapi/v2/ticker/price?symbol=BNBUSDT", "GET"),
        ("Futures /fundingRate", "https://fapi.binance.com/fapi/v1/fundingRate?symbol=BNBUSDT&limit=1", "GET"),
        ("Web3 /hype", "https://web3.binance.com/bapi/defi/v1/public/wallet-direct/buw/wallet/market/token/pulse/social/hype/rank/leaderboard?chainId=56&sentiment=All&socialLanguage=ALL&targetLanguage=en&timeRange=1", "GET"),
    ]

    results = []
    total_latency = 0
    errors = 0

    async with aiohttp.ClientSession() as session:
        for name, url, method in endpoints:
            try:
                start = time.monotonic()
                async with session.get(url, timeout=aiohttp.ClientTimeout(total=10)) as resp:
                    elapsed = (time.monotonic() - start) * 1000
                    status = resp.status
                    total_latency += elapsed

                    if status == 200:
                        if elapsed < 200:
                            emoji, grade = "🟢", "优秀"
                        elif elapsed < 500:
                            emoji, grade = "🟡", "正常"
                        elif elapsed < 1000:
                            emoji, grade = "🟠", "偏慢"
                        else:
                            emoji, grade = "🔴", "过慢"
                    else:
                        emoji, grade = "🔴", f"HTTP {status}"
                        errors += 1

                    results.append(f"{emoji} <b>{name}</b>: {elapsed:.0f}ms ({grade})")
            except asyncio.TimeoutError:
                errors += 1
                results.append(f"🔴 <b>{name}</b>: 超时 (>10s)")
            except Exception as e:
                errors += 1
                results.append(f"🔴 <b>{name}</b>: 错误 ({str(e)[:30]})")

    avg_latency = total_latency / len(endpoints) if endpoints else 0
    health_pct = (len(endpoints) - errors) / len(endpoints) * 100

    # AI analysis
    if health_pct == 100 and avg_latency < 300:
        ai_verdict = "🟢 API 整体健康，延迟表现优秀。"
        ai_advice = "当前适合执行高频策略和批量请求。"
    elif health_pct >= 80 and avg_latency < 500:
        ai_verdict = "🟡 API 基本正常，部分端点延迟偏高。"
        ai_advice = "建议适当降低请求频率，关注延迟高的端点。"
    elif health_pct >= 60:
        ai_verdict = "🟠 API 存在异常，建议谨慎操作。"
        ai_advice = "部分端点不可用或严重延迟，避免关键交易操作。"
    else:
        ai_verdict = "🔴 API 严重异常，多个端点故障。"
        ai_advice = "建议暂停自动化策略，等待恢复后再操作。"

    text = (
        f"🦞🏥 <b>Binance API 健康报告</b>\n\n"
        f"健康度: {'█' * int(health_pct/10)}{'░' * (10-int(health_pct/10))} {health_pct:.0f}%\n"
        f"平均延迟: {avg_latency:.0f}ms | 错误: {errors}/{len(endpoints)}\n\n"
        f"━━ <b>端点详情</b> ━━\n"
    )
    for r in results:
        text += f"  {r}\n"

    text += (
        f"\n━━ <b>AI 诊断</b> ━━\n"
        f"{ai_verdict}\n"
        f"💡 {ai_advice}\n\n"
        f"━━ <b>优化建议</b> ━━\n"
    )

    if avg_latency > 500:
        text += "  • 🔧 延迟偏高：考虑使用更近的API服务器\n"
        text += "  • 🔧 启用WebSocket减少轮询请求\n"
    if errors > 0:
        text += "  • 🔧 存在失败端点：实现自动重试+退避机制\n"
        text += "  • 🔧 添加备用端点 (api1/api2/api3.binance.com)\n"
    text += "  • 🔧 建议本地缓存不常变的数据 (exchangeInfo)\n"
    text += "  • 🔧 使用连接池复用HTTP连接\n"

    text += f"\n<i>🦞 建议定期检测 | #AI建设加密</i>"
    await update.message.reply_text(text, parse_mode=ParseMode.HTML)


# Binance API doc knowledge base for /devtool doc
_API_DOC_KB = {
    "kline": {
        "title": "K线/蜡烛图数据",
        "endpoint": "GET /api/v3/klines",
        "params": "symbol (必须), interval (必须: 1m/3m/5m/15m/30m/1h/2h/4h/6h/8h/12h/1d/3d/1w/1M), startTime, endTime, limit (默认500, 最大1500)",
        "example": 'client.klines(symbol="BNBUSDT", interval="1h", limit=100)',
        "response": "[openTime, open, high, low, close, volume, closeTime, quoteVolume, trades, takerBuyBase, takerBuyQuote, ignore]",
    },
    "ticker": {
        "title": "24小时行情",
        "endpoint": "GET /api/v3/ticker/24hr",
        "params": "symbol (可选), symbols (可选, JSON数组)",
        "example": 'client.ticker_24hr(symbol="BNBUSDT")',
        "response": "{symbol, priceChange, priceChangePercent, lastPrice, highPrice, lowPrice, volume, quoteVolume, ...}",
    },
    "depth": {
        "title": "订单簿深度",
        "endpoint": "GET /api/v3/depth",
        "params": "symbol (必须), limit (默认100, 可选: 5/10/20/50/100/500/1000/5000)",
        "example": 'client.depth(symbol="BNBUSDT", limit=20)',
        "response": "{lastUpdateId, bids: [[price, qty], ...], asks: [[price, qty], ...]}",
    },
    "account": {
        "title": "账户信息",
        "endpoint": "GET /api/v3/account (需签名)",
        "params": "recvWindow (可选)",
        "example": 'client.account()',
        "response": "{makerCommission, takerCommission, canTrade, balances: [{asset, free, locked}, ...]}",
    },
    "order": {
        "title": "下单",
        "endpoint": "POST /api/v3/order (需签名)",
        "params": "symbol (必须), side (BUY/SELL), type (LIMIT/MARKET/...), quantity, price, timeInForce, ...",
        "example": 'client.new_order(symbol="BNBUSDT", side="BUY", type="MARKET", quantity=0.1)',
        "response": "{symbol, orderId, clientOrderId, transactTime, price, origQty, executedQty, status, ...}",
    },
    "funding": {
        "title": "资金费率",
        "endpoint": "GET /fapi/v1/fundingRate",
        "params": "symbol (可选), startTime, endTime, limit (默认100, 最大1000)",
        "example": 'GET https://fapi.binance.com/fapi/v1/fundingRate?symbol=BNBUSDT&limit=10',
        "response": "[{symbol, fundingRate, fundingTime, markPrice}, ...]",
    },
    "futures": {
        "title": "合约下单",
        "endpoint": "POST /fapi/v1/order (需签名)",
        "params": "symbol (必须), side (BUY/SELL), type, quantity, price, positionSide, leverage, ...",
        "example": 'POST /fapi/v1/order {symbol: "BNBUSDT", side: "BUY", type: "MARKET", quantity: 1}',
        "response": "{orderId, symbol, status, price, origQty, executedQty, type, side, positionSide, ...}",
    },
    "bollinger": {
        "title": "布林带计算 (需自行计算)",
        "endpoint": "GET /api/v3/klines → 自行计算",
        "params": "获取K线close价格，计算20周期SMA和标准差",
        "example": """import numpy as np
from binance.spot import Spot
client = Spot()
klines = client.klines(symbol="BTCUSDT", interval="1d", limit=30)
closes = [float(k[4]) for k in klines]
sma20 = np.mean(closes[-20:])
std20 = np.std(closes[-20:])
upper = sma20 + 2 * std20
lower = sma20 - 2 * std20
print(f"SMA20={sma20:.2f}, Upper={upper:.2f}, Lower={lower:.2f}")""",
        "response": "自行计算结果: SMA20, Upper Band, Lower Band",
    },
    "rsi": {
        "title": "RSI 计算 (需自行计算)",
        "endpoint": "GET /api/v3/klines → 自行计算",
        "params": "获取K线close价格，计算14周期RSI",
        "example": """import numpy as np
from binance.spot import Spot
client = Spot()
klines = client.klines(symbol="BTCUSDT", interval="1h", limit=100)
closes = [float(k[4]) for k in klines]
deltas = np.diff(closes[-15:])
gains = np.where(deltas > 0, deltas, 0)
losses = np.where(deltas < 0, -deltas, 0)
rs = np.mean(gains) / (np.mean(losses) + 1e-10)
rsi = 100 - (100 / (1 + rs))
print(f"RSI(14) = {rsi:.1f}")""",
        "response": "RSI值 0-100: <30超卖, >70超买",
    },
}

async def _devtool_doc(update: Update, ctx, args):
    """智能API文档助手: 根据需求直接生成调用代码"""
    query = " ".join(args).lower() if args else ""

    if not query:
        text = (
            f"🦞📚 <b>智能 API 文档助手</b>\n\n"
            f"告诉我你的需求，我直接生成代码！\n\n"
            f"用法: <code>/devtool doc [关键词]</code>\n\n"
            f"支持的查询:\n"
        )
        for key, doc in _API_DOC_KB.items():
            text += f"  • <code>{key}</code> — {doc['title']}\n"
        text += (
            f"\n示例:\n"
            f"  <code>/devtool doc kline</code>\n"
            f"  <code>/devtool doc bollinger</code>\n"
            f"  <code>/devtool doc order</code>\n"
        )
        await update.message.reply_text(text, parse_mode=ParseMode.HTML); return

    # Search for matching doc
    matched = None
    for key, doc in _API_DOC_KB.items():
        if key in query or any(w in query for w in doc["title"].lower().split()):
            matched = (key, doc)
            break

    # Fuzzy match
    if not matched:
        keyword_map = {
            "蜡烛": "kline", "k线": "kline", "candlestick": "kline",
            "价格": "ticker", "行情": "ticker", "price": "ticker",
            "订单簿": "depth", "盘口": "depth", "orderbook": "depth",
            "账户": "account", "余额": "account", "balance": "account",
            "下单": "order", "买入": "order", "卖出": "order", "trade": "order",
            "费率": "funding", "资金": "funding",
            "合约": "futures", "杠杆": "futures", "leverage": "futures",
            "布林": "bollinger", "boll": "bollinger", "band": "bollinger",
            "rsi": "rsi", "超买": "rsi", "超卖": "rsi",
        }
        for kw, key in keyword_map.items():
            if kw in query:
                matched = (key, _API_DOC_KB[key])
                break

    if not matched:
        await update.message.reply_text(
            f"🔍 未找到匹配的API文档。\n\n"
            f"可用关键词: {', '.join(_API_DOC_KB.keys())}\n"
            f"试试: <code>/devtool doc kline</code>",
            parse_mode=ParseMode.HTML
        ); return

    key, doc = matched
    text = (
        f"🦞📚 <b>{doc['title']}</b>\n\n"
        f"━━ <b>Endpoint</b> ━━\n"
        f"<code>{doc['endpoint']}</code>\n\n"
        f"━━ <b>参数</b> ━━\n"
        f"{doc['params']}\n\n"
        f"━━ <b>代码示例</b> ━━\n"
        f"<code>{doc['example']}</code>\n\n"
        f"━━ <b>响应格式</b> ━━\n"
        f"<code>{doc['response']}</code>\n\n"
        f"<i>💡 使用 binance-connector Python SDK\n"
        f"pip install binance-connector</i>"
    )
    await update.message.reply_text(text, parse_mode=ParseMode.HTML)


async def _devtool_test(update: Update, ctx, args):
    """自动化测试用例生成: 根据端点生成边界值/异常/压测脚本"""
    endpoint = args[0].lower() if args else "kline"

    test_cases = {
        "kline": {
            "name": "K线接口 (GET /api/v3/klines)",
            "tests": [
                ("正常请求", "symbol=BNBUSDT, interval=1h, limit=100", "✅ 200 OK, 返回100条"),
                ("边界: limit=0", "symbol=BNBUSDT, interval=1h, limit=0", "❌ 预期400, limit必须>0"),
                ("边界: limit=1500", "symbol=BNBUSDT, interval=1h, limit=1500", "✅ 200 OK, 返回1500条(最大值)"),
                ("边界: limit=1501", "symbol=BNBUSDT, interval=1h, limit=1501", "❌ 预期400, 超过最大值"),
                ("无效symbol", "symbol=INVALIDPAIR, interval=1h", "❌ 预期400, 无效交易对"),
                ("无效interval", "symbol=BNBUSDT, interval=2m", "❌ 预期400, 不支持的周期"),
                ("缺少symbol", "interval=1h, limit=100", "❌ 预期400, 缺少必须参数"),
                ("startTime > endTime", "symbol=BNBUSDT, interval=1h, startTime=2000, endTime=1000", "❌ 预期400或空结果"),
                ("极远未来时间", "symbol=BNBUSDT, interval=1h, startTime=9999999999999", "✅ 200 OK, 返回空数组"),
                ("并发压测", "50个并发请求 symbol=BNBUSDT", "⚠️ 检查是否触发429限流"),
            ]
        },
        "order": {
            "name": "下单接口 (POST /api/v3/order)",
            "tests": [
                ("MARKET买入", "symbol=BNBUSDT, side=BUY, type=MARKET, quantity=0.1", "✅ 正常成交"),
                ("LIMIT买入", "symbol=BNBUSDT, side=BUY, type=LIMIT, price=100, quantity=0.1, timeInForce=GTC", "✅ 挂单成功"),
                ("数量=0", "symbol=BNBUSDT, side=BUY, type=MARKET, quantity=0", "❌ 预期400, 数量不能为0"),
                ("负数量", "symbol=BNBUSDT, side=BUY, type=MARKET, quantity=-1", "❌ 预期400, 数量不能为负"),
                ("超小数量", "symbol=BNBUSDT, side=BUY, type=MARKET, quantity=0.00001", "❌ 预期400, 低于最小交易量"),
                ("无效side", "symbol=BNBUSDT, side=HOLD, type=MARKET, quantity=0.1", "❌ 预期400, 无效side"),
                ("缺少签名", "symbol=BNBUSDT, side=BUY (无HMAC签名)", "❌ 预期401, 缺少签名"),
                ("过期timestamp", "timestamp=过去5分钟", "❌ 预期400, recvWindow外"),
                ("重复clientOrderId", "发送两次相同newClientOrderId", "❌ 预期400, 重复ID"),
                ("高频下单压测", "100次/秒 下单+撤单", "⚠️ 检查限流响应 & 恢复时间"),
            ]
        },
        "depth": {
            "name": "订单簿 (GET /api/v3/depth)",
            "tests": [
                ("正常请求", "symbol=BNBUSDT, limit=100", "✅ 200 OK"),
                ("limit=5000", "symbol=BNBUSDT, limit=5000", "✅ 200 OK, 最大深度"),
                ("limit=5001", "symbol=BNBUSDT, limit=5001", "❌ 预期400"),
                ("无效symbol", "symbol=FAKE", "❌ 预期400"),
                ("空symbol", "无参数", "❌ 预期400, 缺少symbol"),
                ("并发压测", "100并发请求 limit=5000", "⚠️ 检查限流 (高权重请求)"),
            ]
        },
        "ticker": {
            "name": "行情接口 (GET /api/v3/ticker/24hr)",
            "tests": [
                ("单个symbol", "symbol=BNBUSDT", "✅ 200 OK, 返回单个对象"),
                ("全部symbols", "无参数", "✅ 200 OK, 返回所有交易对"),
                ("无效symbol", "symbol=NOTEXIST", "❌ 预期400"),
                ("symbols数组", 'symbols=["BNBUSDT","BTCUSDT"]', "✅ 200 OK, 返回数组"),
                ("空数组", "symbols=[]", "❌ 预期400"),
                ("响应时间", "测量全量返回的延迟", "⚠️ 应<500ms"),
            ]
        },
    }

    # Fuzzy match
    matched_key = None
    for key in test_cases:
        if key in endpoint or endpoint in key:
            matched_key = key
            break
    if not matched_key:
        matched_key = "kline"  # default

    tc = test_cases[matched_key]
    text = (
        f"🦞🧪 <b>自动化测试用例 — {tc['name']}</b>\n\n"
        f"━━ <b>测试矩阵</b> ━━\n\n"
    )
    for i, (name, params, expected) in enumerate(tc["tests"], 1):
        text += (
            f"<b>Case {i}: {name}</b>\n"
            f"  📋 参数: <code>{params}</code>\n"
            f"  🎯 预期: {expected}\n\n"
        )

    # Generate Python test script
    text += (
        f"━━ <b>Python 测试脚本</b> ━━\n"
        f"<code>"
        f"import asyncio, aiohttp, time\n\n"
        f"BASE = 'https://api.binance.com'\n\n"
        f"async def test_{matched_key}_normal():\n"
        f"    async with aiohttp.ClientSession() as s:\n"
        f"        t0 = time.monotonic()\n"
        f"        async with s.get(f'{{BASE}}/api/v3/{matched_key}',\n"
        f"            params={{'symbol':'BNBUSDT'}}) as r:\n"
        f"            latency = (time.monotonic()-t0)*1000\n"
        f"            assert r.status == 200\n"
        f"            print(f'OK {{latency:.0f}}ms')\n\n"
        f"async def test_{matched_key}_invalid():\n"
        f"    async with aiohttp.ClientSession() as s:\n"
        f"        async with s.get(f'{{BASE}}/api/v3/{matched_key}',\n"
        f"            params={{'symbol':'INVALID'}}) as r:\n"
        f"            assert r.status == 400\n"
        f"            print('Invalid symbol rejected OK')\n\n"
        f"async def test_{matched_key}_concurrent(n=50):\n"
        f"    async with aiohttp.ClientSession() as s:\n"
        f"        tasks = [s.get(f'{{BASE}}/api/v3/{matched_key}',\n"
        f"            params={{'symbol':'BNBUSDT'}}) for _ in range(n)]\n"
        f"        results = await asyncio.gather(*tasks)\n"
        f"        codes = [r.status for r in results]\n"
        f"        print(f'200:{{codes.count(200)}} 429:{{codes.count(429)}}')\n\n"
        f"asyncio.run(test_{matched_key}_normal())\n"
        f"</code>\n\n"
    )

    text += (
        f"可用端点: {', '.join(test_cases.keys())}\n"
        f"<i>💡 Testnet: https://testnet.binance.vision\n🦞 #AI建设加密</i>"
    )
    await update.message.reply_text(text, parse_mode=ParseMode.HTML)


# ============================================================
# Core Handlers: /start, /help, /bindkey, /unbind
# ============================================================
async def cmd_start(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    name = update.effective_user.first_name or "Trader"
    bound = "✅ 已绑定" if get_user_keys(uid)[0] else "❌ 未绑定"

    text = (
        f"⚡ <b>BNB NEXUS — AI Agent for Binance</b>\n\n"
        f"你好 {name}! 我是你的 Binance AI 智能助手。\n"
        f"API 状态: {bound}\n\n"
        f"━━ <b>16 大技能</b> ━━\n\n"
        f"📊 /price — 实时价格查询\n"
        f"📈 /kline — K线图表生成\n"
        f"🤖 /dca — AI Smart DCA 定投\n"
        f"💰 /earn — 收益产品查询\n"
        f"📋 /portfolio — 持仓管理\n"
        f"🧠 /analyze — AI 市场分析\n"
        f"🔔 /alert — 价格预警\n"
        f"⛽ /gas — Gas 费预测\n"
        f"🏆 /rank — 代币排行榜\n"
        f"💹 /futures — 合约市场数据\n"
        f"🐸 /meme — Meme Rush\n"
        f"📢 /square — 发布到 Square\n"
        f"📡 /signal — 聪明钱信号\n"
        f"🦞 /lobster — 龙虾智投\n"
        f"📣 /marketing — 龙虾传播局\n"
        f"🔧 /devtool — 开发工具箱\n\n"
        f"━━ <b>设置</b> ━━\n"
        f"🔑 /bindkey — 绑定 Binance API\n"
        f"🗑 /unbind — 解绑 API\n"
        f"❓ /help — 详细帮助\n\n"
        f"<i>🏄 用 AI 建设加密，与币安一起逐浪 Web3\n"
        f"#AI建设加密</i>"
    )

    keyboard = [
        [InlineKeyboardButton("📊 查价格", callback_data="quick_price"),
         InlineKeyboardButton("🧠 AI分析", callback_data="quick_analyze")],
        [InlineKeyboardButton("📈 K线图", callback_data="quick_kline"),
         InlineKeyboardButton("💰 Earn产品", callback_data="quick_earn")],
        [InlineKeyboardButton("🏆 排行榜", callback_data="quick_rank"),
         InlineKeyboardButton("📡 聪明钱", callback_data="quick_signal")],
        [InlineKeyboardButton("🐸 Meme", callback_data="quick_meme"),
         InlineKeyboardButton("💹 合约", callback_data="quick_futures")],
        [InlineKeyboardButton("🦞 龙虾智投", callback_data="quick_lobster"),
         InlineKeyboardButton("📣 传播局", callback_data="quick_marketing")],
        [InlineKeyboardButton("🔧 开发工具", callback_data="quick_devtool"),
         InlineKeyboardButton("⛽ Gas费", callback_data="quick_gas")],
        [InlineKeyboardButton("🔑 绑定API", callback_data="quick_bind")],
    ]
    await update.message.reply_text(text, parse_mode=ParseMode.HTML,
                                     reply_markup=InlineKeyboardMarkup(keyboard))


async def cmd_help(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    text = (
        "📖 <b>BNB Nexus 使用指南</b>\n\n"
        "<b>1. 📊 /price</b> — 实时价格\n"
        "   <code>/price BNB</code> — 查询 BNB 价格\n"
        "   <code>/price BTC ETH SOL</code> — 批量查询\n\n"
        "<b>2. 📈 /kline</b> — K线图表\n"
        "   <code>/kline BNB</code> — 默认 1h 60根\n"
        "   <code>/kline BNB 4h 100</code> — 4小时 100根\n"
        "   周期: 1m 5m 15m 1h 4h 1d 1w\n\n"
        "<b>3. 🤖 /dca</b> — 智能定投\n"
        "   <code>/dca</code> — 查看当前计划\n"
        "   <code>/dca create BNBUSDT 50 24</code> — 创建\n"
        "   <code>/dca sim BNB 100 24</code> — 回测模拟\n\n"
        "<b>4. 💰 /earn</b> — 收益产品\n"
        "   查看 Launchpool/Earn/Vault 产品和 APY\n\n"
        "<b>5. 📋 /portfolio</b> — 持仓管理\n"
        "   查看所有资产余额和估值 (需绑定API)\n\n"
        "<b>6. 🧠 /analyze</b> — AI分析\n"
        "   <code>/analyze BNB</code> — RSI/MACD/布林/信号\n\n"
        "<b>7. 🔔 /alert</b> — 价格预警\n"
        "   <code>/alert BNB 700</code> — 突破 700 提醒\n"
        "   <code>/alert BNB 600 below</code> — 跌破 600 提醒\n\n"
        "<b>8. ⛽ /gas</b> — Gas费预测\n"
        "   BNB Chain Gas 费实时查询和时段建议\n\n"
        "<b>9. 🏆 /rank</b> — 代币排行榜\n"
        "   <code>/rank trending</code> — 热门代币\n"
        "   <code>/rank hype bsc</code> — 社交热度\n"
        "   <code>/rank smartmoney sol</code> — 聪明钱流入\n"
        "   <code>/rank meme bsc</code> — Meme排行\n"
        "   <code>/rank pnl sol</code> — Trader PnL排行\n"
        "   类型: trending/search/alpha/stock/hype/smartmoney/meme/pnl\n\n"
        "<b>10. 💹 /futures</b> — 合约市场数据\n"
        "   <code>/futures ticker</code> — Top15合约成交量\n"
        "   <code>/futures price BNB</code> — 合约价格\n"
        "   <code>/futures funding BNB</code> — 资金费率\n"
        "   <code>/futures oi BNB</code> — 持仓量\n"
        "   <code>/futures ls BNB</code> — 多空比\n\n"
        "<b>11. 🐸 /meme</b> — Meme Rush\n"
        "   <code>/meme new sol</code> — 新创建 Meme\n"
        "   <code>/meme final sol</code> — 即将迁移\n"
        "   <code>/meme migrated bsc</code> — 已迁移\n"
        "   <code>/meme topic_viral sol</code> — 爆发话题\n\n"
        "<b>12. 📢 /square</b> — Binance Square\n"
        "   <code>/square bind KEY</code> — 绑定Key\n"
        "   <code>/square 你的内容 #BNB</code> — 发布\n\n"
        "<b>13. 📡 /signal</b> — 聪明钱信号\n"
        "   <code>/signal sol</code> — Solana 信号\n"
        "   <code>/signal bsc</code> — BSC 信号\n\n"
        "<b>14. 🦞 /lobster</b> — 龙虾智投\n"
        "   <code>/lobster signal BNB</code> — 龙虾信号灯\n"
        "   <code>/lobster arb BNB</code> — 套利仪表盘\n"
        "   <code>/lobster backtest BNB 30</code> — 壳层回测\n\n"
        "<b>15. 📣 /marketing</b> — 龙虾传播局\n"
        "   <code>/marketing hot bsc</code> — 龙虾热力榜\n"
        "   <code>/marketing content BNB</code> — AI内容生成\n"
        "   <code>/marketing campaign create 名称</code> — 创建活动\n\n"
        "<b>16. 🔧 /devtool</b> — 开发工具箱\n"
        "   <code>/devtool health</code> — API健康监控\n"
        "   <code>/devtool doc kline</code> — 智能文档助手\n"
        "   <code>/devtool test order</code> — 测试用例生成\n\n"
        "━━━━━━━━━━━━━━━━━━\n"
        "🔑 <b>绑定 API Key:</b>\n"
        "   <code>/bindkey</code> — 按引导操作\n"
        "   需要权限: Enable Reading (读取即可)\n"
        "   ⚠️ <b>请勿开启提现权限</b>"
    )
    await update.message.reply_text(text, parse_mode=ParseMode.HTML)


async def cmd_bindkey(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    """Start API key binding flow."""
    existing = get_user_keys(update.effective_user.id)[0]
    if existing:
        keyboard = [[
            InlineKeyboardButton("🔄 重新绑定", callback_data="rebind_yes"),
            InlineKeyboardButton("❌ 取消", callback_data="rebind_no"),
        ]]
        await update.message.reply_text(
            "⚠️ 你已绑定 API Key。重新绑定会覆盖原有配置。",
            reply_markup=InlineKeyboardMarkup(keyboard)
        )
        return BIND_KEY

    await update.message.reply_text(
        "🔑 <b>绑定 Binance API Key</b>\n\n"
        "请发送你的 <b>API Key</b>:\n\n"
        "<i>⚠️ 安全提示:\n"
        "• 仅需开启「读取」权限\n"
        "• 如需 DCA 自动交易，额外开启「现货交易」\n"
        "• 切勿开启「提现」权限\n"
        "• 建议设置 IP 白名单</i>\n\n"
        "发送 /cancel 取消操作",
        parse_mode=ParseMode.HTML
    )
    return BIND_KEY


async def bind_receive_key(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    """Receive API Key."""
    key = update.message.text.strip()
    # Delete the user's message containing the key for security
    try:
        await update.message.delete()
    except:
        pass

    if len(key) < 20:
        await update.message.reply_text("❌ API Key 格式不正确，请重新输入:")
        return BIND_KEY

    ctx.user_data["api_key"] = key
    await update.effective_chat.send_message(
        "✅ API Key 已接收 (消息已删除)\n\n"
        "现在请发送你的 <b>API Secret</b>:",
        parse_mode=ParseMode.HTML
    )
    return BIND_SECRET


async def bind_receive_secret(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    """Receive API Secret and verify."""
    secret = update.message.text.strip()
    try:
        await update.message.delete()
    except:
        pass

    key = ctx.user_data.get("api_key", "")
    if not key:
        await update.effective_chat.send_message("❌ 流程错误，请重新开始: /bindkey")
        return ConversationHandler.END

    # Verify the keys work
    await update.effective_chat.send_message("⏳ 正在验证 API Key...")
    try:
        test_client = Spot(api_key=key, api_secret=secret)
        info = test_client.account()
        # Success
        save_user_keys(update.effective_user.id, key, secret)
        bal_count = sum(1 for b in info["balances"] if float(b["free"]) > 0 or float(b["locked"]) > 0)
        await update.effective_chat.send_message(
            f"✅ <b>API 绑定成功!</b>\n\n"
            f"账户类型: {'现货' if info.get('canTrade') else '只读'}\n"
            f"持仓币种: {bal_count}\n"
            f"交易权限: {'✅' if info.get('canTrade') else '❌'}\n\n"
            f"现在可以使用 /portfolio 查看持仓了!",
            parse_mode=ParseMode.HTML
        )
    except ClientError as e:
        await update.effective_chat.send_message(
            f"❌ API 验证失败:\n<code>{e.error_message}</code>\n\n"
            f"请检查 Key 和 Secret 是否正确，然后重试 /bindkey",
            parse_mode=ParseMode.HTML
        )
    except Exception as e:
        await update.effective_chat.send_message(f"❌ 连接失败: {e}\n\n请稍后重试 /bindkey")

    ctx.user_data.pop("api_key", None)
    return ConversationHandler.END


async def bind_cancel(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    ctx.user_data.pop("api_key", None)
    await update.message.reply_text("❌ 绑定已取消")
    return ConversationHandler.END


async def cmd_unbind(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if get_user_keys(update.effective_user.id)[0]:
        delete_user_keys(update.effective_user.id)
        await update.message.reply_text("✅ API Key 已解绑并删除")
    else:
        await update.message.reply_text("ℹ️ 你还没有绑定 API Key")


async def callback_handler(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    """Handle inline keyboard callbacks."""
    query = update.callback_query
    await query.answer()
    data = query.data

    if data == "quick_price":
        await query.message.reply_text("📊 输入 <code>/price BNB</code> 查询价格", parse_mode=ParseMode.HTML)
    elif data == "quick_analyze":
        ctx.args = ["BNB"]
        update_fake = Update(update.update_id, message=query.message)
        await cmd_analyze(update, ctx)
    elif data == "quick_kline":
        await query.message.reply_text("📈 输入 <code>/kline BNB 4h</code> 生成K线", parse_mode=ParseMode.HTML)
    elif data == "quick_earn":
        update_fake = Update(update.update_id, message=query.message)
        await cmd_earn(update, ctx)
    elif data == "quick_gas":
        update_fake = Update(update.update_id, message=query.message)
        await cmd_gas(update, ctx)
    elif data == "quick_bind":
        await query.message.reply_text("🔑 使用 /bindkey 命令开始绑定")
    elif data == "quick_rank":
        ctx.args = ["trending"]
        await cmd_rank(update, ctx)
    elif data == "quick_signal":
        ctx.args = ["sol"]
        await cmd_signal(update, ctx)
    elif data == "quick_meme":
        ctx.args = ["new", "sol"]
        await cmd_meme(update, ctx)
    elif data == "quick_futures":
        ctx.args = ["ticker"]
        await cmd_futures(update, ctx)
    elif data == "quick_lobster":
        ctx.args = ["signal", "BNB"]
        await cmd_lobster(update, ctx)
    elif data == "quick_marketing":
        ctx.args = ["hot"]
        await cmd_marketing(update, ctx)
    elif data == "quick_devtool":
        ctx.args = ["health"]
        await cmd_devtool(update, ctx)
    elif data == "rebind_yes":
        await query.message.reply_text(
            "🔑 请发送新的 <b>API Key</b>:\n\n发送 /cancel 取消",
            parse_mode=ParseMode.HTML
        )
    elif data == "rebind_no":
        await query.message.reply_text("✅ 已取消")
# ============================================================
# Main Entry Point
# ============================================================
async def post_init(app: Application):
    """Set bot commands menu."""
    commands = [
        BotCommand("start", "启动 BNB Nexus"),
        BotCommand("price", "📊 实时价格查询"),
        BotCommand("kline", "📈 K线图表"),
        BotCommand("dca", "🤖 AI Smart DCA 定投"),
        BotCommand("earn", "💰 收益产品查询"),
        BotCommand("portfolio", "📋 持仓管理"),
        BotCommand("analyze", "🧠 AI 市场分析"),
        BotCommand("alert", "🔔 价格预警"),
        BotCommand("gas", "⛽ Gas 费预测"),
        BotCommand("rank", "🏆 代币排行榜"),
        BotCommand("futures", "💹 合约市场数据"),
        BotCommand("meme", "🐸 Meme Rush"),
        BotCommand("square", "📢 发布到 Square"),
        BotCommand("signal", "📡 聪明钱信号"),
        BotCommand("lobster", "🦞 龙虾智投"),
        BotCommand("marketing", "📣 龙虾传播局"),
        BotCommand("devtool", "🔧 开发工具箱"),
        BotCommand("bindkey", "🔑 绑定 API Key"),
        BotCommand("unbind", "🗑 解绑 API Key"),
        BotCommand("help", "📖 使用帮助"),
    ]
    await app.bot.set_my_commands(commands)
    logger.info("Bot commands menu set ✓")


def main():
    if not TOKEN:
        logger.error("TELEGRAM_BOT_TOKEN not set!")
        return

    logger.info("Starting BNB Nexus Bot...")

    app = Application.builder().token(TOKEN).post_init(post_init).build()

    # Conversation handler for /bindkey
    bind_conv = ConversationHandler(
        entry_points=[CommandHandler("bindkey", cmd_bindkey)],
        states={
            BIND_KEY: [MessageHandler(filters.TEXT & ~filters.COMMAND, bind_receive_key)],
            BIND_SECRET: [MessageHandler(filters.TEXT & ~filters.COMMAND, bind_receive_secret)],
        },
        fallbacks=[CommandHandler("cancel", bind_cancel)],
    )

    # Register handlers
    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("help", cmd_help))
    app.add_handler(bind_conv)
    app.add_handler(CommandHandler("unbind", cmd_unbind))
    app.add_handler(CommandHandler("price", cmd_price))
    app.add_handler(CommandHandler("kline", cmd_kline))
    app.add_handler(CommandHandler("dca", cmd_dca))
    app.add_handler(CommandHandler("earn", cmd_earn))
    app.add_handler(CommandHandler("portfolio", cmd_portfolio))
    app.add_handler(CommandHandler("analyze", cmd_analyze))
    app.add_handler(CommandHandler("alert", cmd_alert))
    app.add_handler(CommandHandler("gas", cmd_gas))
    app.add_handler(CommandHandler("rank", cmd_rank))
    app.add_handler(CommandHandler("futures", cmd_futures))
    app.add_handler(CommandHandler("meme", cmd_meme))
    app.add_handler(CommandHandler("square", cmd_square))
    app.add_handler(CommandHandler("signal", cmd_signal))
    app.add_handler(CommandHandler("lobster", cmd_lobster))
    app.add_handler(CommandHandler("marketing", cmd_marketing))
    app.add_handler(CommandHandler("devtool", cmd_devtool))
    app.add_handler(CallbackQueryHandler(callback_handler))

    # Periodic job: check price alerts every 30 seconds
    app.job_queue.run_repeating(check_alerts, interval=30, first=10)

    logger.info("BNB Nexus Bot is running! Press Ctrl+C to stop.")
    app.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
