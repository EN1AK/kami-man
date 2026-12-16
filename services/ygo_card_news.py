"""Persistent, opt-in OCG announcement delivery for QQ groups."""
import base64
import json
import sqlite3
from contextlib import contextmanager
from dataclasses import asdict
from io import BytesIO
from pathlib import Path

import httpx
from nonebot import logger
from nonebot.adapters.onebot.v11 import Message, MessageSegment
from PIL import Image, ImageEnhance

from services.card_translation import CardImageError, download_image_data, translate_image_data
from services.onebot_forward import make_forward_node
from services.ygo_card_news_sources import Announcement, allowed_image


class CardNewsStore:
    def __init__(self, path: Path):
        self.path = path

    @contextmanager
    def connect(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(self.path, timeout=5)
        try:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS subscribers (group_id INTEGER PRIMARY KEY);
                CREATE TABLE IF NOT EXISTS sources (name TEXT PRIMARY KEY);
                CREATE TABLE IF NOT EXISTS seen (
                    id TEXT PRIMARY KEY
                );
                CREATE TABLE IF NOT EXISTS news (
                    id TEXT PRIMARY KEY, payload TEXT NOT NULL, translations TEXT
                );
                CREATE TABLE IF NOT EXISTS delivery (
                    news_id TEXT NOT NULL, group_id INTEGER NOT NULL,
                    PRIMARY KEY (news_id, group_id)
                );
            """)
            with db:
                yield db
        finally:
            db.close()

    def enabled(self, group_id):
        with self.connect() as db:
            return db.execute("SELECT 1 FROM subscribers WHERE group_id=?", (group_id,)).fetchone() is not None

    def set_enabled(self, group_id, enabled):
        with self.connect() as db:
            if enabled:
                db.execute("INSERT OR IGNORE INTO subscribers VALUES (?)", (group_id,))
            else:
                db.execute("DELETE FROM subscribers WHERE group_id=?", (group_id,))
                db.execute("DELETE FROM delivery WHERE group_id=?", (group_id,))
                if not db.execute("SELECT 1 FROM subscribers LIMIT 1").fetchone():
                    db.execute("DELETE FROM sources")

    def has_subscribers(self):
        with self.connect() as db:
            return db.execute("SELECT 1 FROM subscribers LIMIT 1").fetchone() is not None

    def ingest(self, source, announcements, *, batch_size=None):
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if not db.execute("SELECT 1 FROM subscribers LIMIT 1").fetchone():
                return
            first_poll = db.execute("INSERT OR IGNORE INTO sources VALUES (?)", (source,)).rowcount
            new = {}
            for item in announcements:
                unseen = db.execute("INSERT OR IGNORE INTO seen VALUES (?)", (item.id,)).rowcount
                if not first_poll and unseen:
                    new.setdefault((item.url, item.title), []).append(item)
            # Changes to the same product page share a single forwarded record.
            for items in new.values():
                size = batch_size or len(items)
                for offset in range(0, len(items), size):
                    batch = items[offset:offset + size]
                    first = batch[0]
                    item = Announcement(
                        first.source, first.key, first.title, first.url,
                        tuple(dict.fromkeys(image for post in batch for image in post.images)),
                        tuple(card for post in batch for card in post.card_details),
                    )
                    db.execute("INSERT INTO news VALUES (?, ?, NULL)", (item.id, json.dumps(asdict(item))))
                    db.execute("INSERT INTO delivery SELECT ?, group_id FROM subscribers", (item.id,))

    def pending(self):
        with self.connect() as db:
            rows = db.execute("""
                SELECT news.payload, news.translations
                FROM news WHERE EXISTS (SELECT 1 FROM delivery WHERE news_id=news.id)
                ORDER BY news.rowid LIMIT 4
            """).fetchall()
        return [(Announcement(**json.loads(payload)), json.loads(data) if data else None)
                for payload, data in rows]

    def groups_for(self, news_id):
        with self.connect() as db:
            return [row[0] for row in db.execute("SELECT group_id FROM delivery WHERE news_id=?", (news_id,))]

    def save_translations(self, news_id, translations):
        with self.connect() as db:
            db.execute("UPDATE news SET translations=? WHERE id=?", (json.dumps(translations), news_id))

    def finish_attempt(self, news_id):
        with self.connect() as db:
            # Rotate undelivered items behind fresh news. Keep IDs in seen.
            db.execute("""
                UPDATE news SET rowid=(SELECT MAX(rowid) + 1 FROM news)
                WHERE id=? AND EXISTS (SELECT 1 FROM delivery WHERE news_id=news.id)
            """, (news_id,))
            db.execute("DELETE FROM news WHERE id=? AND NOT EXISTS "
                       "(SELECT 1 FROM delivery WHERE news_id=news.id)", (news_id,))

    def delivered(self, news_id, group_id):
        with self.connect() as db:
            db.execute("DELETE FROM delivery WHERE news_id=? AND group_id=?", (news_id, group_id))


def enlarge_small_card(image_data):
    """Give the vision model more pixels for small official card previews."""
    raw = base64.b64decode(image_data.partition(",")[2])
    with Image.open(BytesIO(raw)) as image:
        width, height = image.size
        if not 0.58 <= width / height <= 0.78 or width >= 480:
            return image_data
        enlarged = image.convert("RGB").resize(
            (800, round(800 * height / width)), Image.Resampling.LANCZOS,
        )
        buffer = BytesIO()
        ImageEnhance.Sharpness(enlarged).enhance(1.3).save(buffer, "PNG")
    return "data:image/png;base64," + base64.b64encode(buffer.getvalue()).decode("ascii")


async def translate_cards(announcement):
    translated = []
    for url in announcement.images:
        if not allowed_image(url):
            continue
        try:
            image_data = await download_image_data(url)
            result = await translate_image_data(enlarge_small_card(image_data))
        except CardImageError:
            translated.append((url, "原帖没有可完整辨认的单张卡文，详见来源。"))
        except (httpx.HTTPError, OSError, ValueError):
            translated.append((url, "本次自动翻译失败，详见原图和来源。"))
        else:
            translated.append((url, result.translation))
    return translated


def announcement_messages(announcement, cards, game_label):
    heading = Message(MessageSegment.text(f"{game_label} 新卡消息\n{announcement.title}\n{announcement.url}"))
    messages = [heading]
    for index, (url, text) in enumerate(cards, 1):
        message = Message(MessageSegment.image(url))
        message += MessageSegment.text(f"第 {index} 张\n{text}")
        messages.append(message)
    return messages


async def deliver_card_news(store, bot, translate, *, game_label="游戏王 OCG"):
    for announcement, cards in store.pending():
        if cards is None:
            try:
                cards = await translate(announcement)
            except Exception as exc:
                logger.warning("{} news translation failed ({})", game_label, type(exc).__name__)
                store.finish_attempt(announcement.id)
                continue
            store.save_translations(announcement.id, cards)
        messages = announcement_messages(announcement, cards, game_label)
        # Avoid QQ light-app rendering for single-card posts.
        if len(cards) <= 1:
            body = messages[0]
            if cards:
                body += MessageSegment.text("\n")
                body += messages[1]
            api, payload = "send_group_msg", {"message": body}
        else:
            nodes = [make_forward_node(int(bot.self_id), f"神人 · {game_label}新卡", msg)
                     for msg in messages]
            api, payload = "send_group_forward_msg", {"messages": nodes}
        for group_id in store.groups_for(announcement.id):
            try:
                await bot.call_api(api, group_id=group_id, **payload)
            except Exception as exc:
                logger.warning("{} new-card delivery failed for group {} ({})",
                               game_label, group_id, type(exc).__name__)
            else:
                store.delivered(announcement.id, group_id)
        store.finish_attempt(announcement.id)
