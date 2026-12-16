"""QQ group subscriptions for Riftbound card reveals."""
import asyncio
from pathlib import Path

import httpx
from nonebot import get_bot, get_driver, logger, on_command
from nonebot.adapters.onebot.v11 import GroupMessageEvent, Message
from nonebot.params import CommandArg
from nonebot_plugin_apscheduler import scheduler

from services.riftbound_card_news import fetch_gallery, fetch_rift_x, rift_translations
from services.ygo_card_news import CardNewsStore, deliver_card_news

store = CardNewsStore(Path(__file__).resolve().parents[1] / "data/riftbound_card_news.sqlite3")
subscription = on_command("符文新卡订阅", priority=4, block=True)


@subscription.handle()
async def configure(event: GroupMessageEvent, args: Message = CommandArg()):
    action = args.extract_plain_text().strip() or "状态"
    group = event.group_id
    if action == "状态":
        status = "已开启" if store.enabled(group) else "未开启"
        await subscription.finish(f"本群符文战场新卡订阅{status}。用「符文新卡订阅 开启」或「符文新卡订阅 关闭」管理。")
    if action not in {"开启", "关闭"}:
        await subscription.finish("用「符文新卡订阅 开启」「符文新卡订阅 关闭」或「符文新卡订阅 状态」。")
    if event.sender.role not in {"owner", "admin"} and str(event.user_id) not in get_driver().config.superusers:
        await subscription.finish("只有本群管理员或 bot 管理员可以修改订阅。")
    store.set_enabled(group, action == "开启")
    if action == "开启":
        await subscription.finish("本群已订阅符文战场新卡。每 10 分钟检查官方图鉴和官方 X，首次只登记已有消息。")
    await subscription.finish("本群已关闭符文战场新卡订阅。")


async def discover(client, source, fetch):
    try:
        store.ingest(source, await fetch(client), batch_size=12)
    except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
        logger.warning("Riftbound card source {} failed ({})", source, type(exc).__name__)


@scheduler.scheduled_job("interval", minutes=10, id="riftbound_card_news", max_instances=1, coalesce=True)
async def poll_card_news():
    if not store.has_subscribers():
        return
    try:
        bot = get_bot()
    except ValueError:
        return
    async with httpx.AsyncClient(timeout=20, follow_redirects=False) as client:
        await asyncio.gather(
            discover(client, "rift-gallery", fetch_gallery),
            discover(client, "x:playriftbound", fetch_rift_x),
        )
    await deliver_card_news(store, bot, rift_translations, game_label="符文战场")
