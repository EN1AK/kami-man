"""Resolve only the image messages selected from this conversation."""
import asyncio
import re
import time
from nonebot import logger
from nonebot.adapters.onebot.v11 import Message, MessageSegment
from services.card_translation import load_chat_image

private_images = {}
IMAGE_REFERENCE = re.compile(
    r"图片|截图|表情包|(?:这|那|哪|上|下|前|后)(?:一)?张(?:图)?|"
    r"(?:发|看|贴|传)(?:的|了|过)?(?:那|这)?(?:张)?图"
)


def remember_private(key, event):
    now = time.monotonic()
    private_images[key] = [(t, mid) for t, mid in private_images.get(key, [])
                           if now-t < 1800 and mid != event.message_id][-2:] + [(now, event.message_id)]


async def resolve_history_images(bot, event, rows, target, *, private_key=None, current_image=False):
    group = getattr(event, "group_id", None)
    by_id = {r["id"]: r for r in rows if "id" in r}
    chain = []
    cursor = target
    while cursor in by_id and cursor not in chain:
        chain.append(cursor)
        cursor = by_id[cursor].get("reply_to")
    text = event.get_plaintext() if hasattr(event, "get_plaintext") else ""
    allow_recent = not current_image and bool(IMAGE_REFERENCE.search(text))
    candidates = []
    for row in rows:
        mid = row.pop("_image_mid", None)
        if mid is None or current_image and str(mid) == str(event.message_id):
            continue
        ref = row["id"]
        if ref in chain or allow_recent:
            candidates.append((chain.index(ref) if ref in chain else 999, ref, mid))
    if private_key and allow_recent:
        now = time.monotonic()
        candidates = [(999, "此前私聊", mid) for t, mid in private_images.get(private_key, [])
                      if now-t < 1800 and mid != event.message_id]
    selected = sorted(reversed(candidates), key=lambda x:x[0])[:2]
    async def read(item):
        _, label, mid = item
        try:
            msg = await bot.call_api("get_msg", message_id=int(mid))
            if group is not None:
                if str(msg.get("group_id")) != str(group):return []
            elif msg.get("message_type") != "private" or str(msg.get("sender",{}).get("user_id")) != str(event.user_id):
                return []
            raw = msg["message"]
            if isinstance(raw, list):
                segments = (MessageSegment(seg["type"],seg.get("data",{})) if isinstance(seg,dict) else seg for seg in raw)
            else:
                segments = Message(raw)
            images = [seg for seg in segments if seg.type == "image"]
            result = []
            for image in images[:2]:
                result.append({"label":label,"data":await load_chat_image(bot,image)})
            return result
        except Exception as exc:
            logger.warning("History image unavailable mid={} error={}",mid,type(exc).__name__)
            return []
    async def bounded(item):
        try:return await asyncio.wait_for(read(item),8)
        except asyncio.TimeoutError:
            logger.warning("History image timed out mid={}",item[2])
            return []
    batches = await asyncio.gather(*(bounded(item) for item in selected))
    return [pic for batch in batches for pic in batch][:2]
