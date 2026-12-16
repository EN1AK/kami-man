"""Group commands and scheduled delivery of Yu-Gi-Oh OCG card announcements."""
import asyncio
from pathlib import Path

import httpx
from nonebot import get_bot, get_driver, logger, on_command
from nonebot.adapters.onebot.v11 import GroupMessageEvent, Message
from nonebot.params import CommandArg
from nonebot_plugin_apscheduler import scheduler

from services.ygo_card_news import CardNewsStore, deliver_card_news, translate_cards
from services.ygo_card_news_sources import Announcement, X_ACCOUNTS, fetch_konami, fetch_x

store = CardNewsStore(Path(__file__).resolve().parents[1] / "data/ygo_card_news.sqlite3")
subscription = on_command("新卡订阅", priority=4, block=True)


@subscription.handle()
async def configure(event: GroupMessageEvent, args: Message = CommandArg()):
    action = args.extract_plain_text().strip() or "状态"
    group_id = event.group_id
    if action == "状态":
        status = "已开启" if store.enabled(group_id) else "未开启"
        await subscription.finish(f"本群游戏王 OCG 新卡订阅{status}。用「新卡订阅 开启」或「新卡订阅 关闭」管理。")
    if action not in {"开启", "关闭"}:
        await subscription.finish("用「新卡订阅 开启」「新卡订阅 关闭」或「新卡订阅 状态」。")
    if event.sender.role not in {"owner", "admin"} and str(event.user_id) not in get_driver().config.superusers:
        await subscription.finish("只有本群管理员或 bot 管理员可以修改订阅。")
    store.set_enabled(group_id, action == "开启")
    if action == "开启":
        await subscription.finish("本群已订阅游戏王 OCG 新卡。每 10 分钟检查 Konami 官网和官方 X，首次检查只登记已有消息。")
    await subscription.finish("本群已关闭游戏王 OCG 新卡订阅。")


async def discover(client, source, fetch):
    try:
        posts = await fetch()
        store.ingest(source, posts)
    except (httpx.HTTPError, ValueError) as exc:
        logger.warning("OCG new-card source {} failed ({})", source, type(exc).__name__)


async def konami_cards(client):
    products = await fetch_konami(client)
    return [
        Announcement("konami", f"{slug}/{filename}", title, url, (image,))
        for slug, title, url, images in products for filename, image in images.items()
    ]


@scheduler.scheduled_job("interval", minutes=10, id="ygo_card_news", max_instances=1, coalesce=True)
async def poll_card_news():
    if not store.has_subscribers():
        return
    try:
        bot = get_bot()
    except ValueError:
        return
    async with httpx.AsyncClient(timeout=15, follow_redirects=False) as client:
        await asyncio.gather(
            discover(client, "konami", lambda: konami_cards(client)),
            *(discover(client, f"x:{account}", lambda account=account: fetch_x(client, account))
              for account in X_ACCOUNTS),
        )
    await deliver_card_news(store, bot, translate_cards)
