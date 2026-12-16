"""Official Riftbound card gallery and preview posts."""
import asyncio
import json
import re
from dataclasses import replace
from urllib.parse import urlsplit

import httpx
from bs4 import BeautifulSoup

from services.card_translation import CardImageError, download_image_data, translate_image_data
from services.riftbound_api import readable_text
from services.ygo_card_news import enlarge_small_card
from services.ygo_card_news_sources import Announcement, fetch_x, get_html
from services.ygo_rag_agent_api import YgoRagAgentSettings
from services.ygo_rag_translation_api import YgoRagTranslationSettings, translate_with_ygo_rag

BASE = "https://playriftbound.com"
X_ACCOUNT = "playriftbound"
HAS_CHINESE = re.compile(r"[\u3400-\u9fff]")
REVEAL = re.compile(
    r"(?:sneak peek|first look|reveals?|previews?|spoilers?).{0,160}\bcards?\b|"
    r"\bcards?\b.{0,100}(?:are here|reveal|preview)", re.I | re.S,
)


def gallery_url(locale):
    return f"{BASE}/{locale}/card-gallery/"


def gallery_image(url):
    parts = urlsplit(url)
    return parts.scheme == "https" and parts.netloc == "cmsassets.rgpub.io" and "/game_data_live/" in parts.path


async def gallery_items(client, locale):
    page = await get_html(client, gallery_url(locale))
    script = page.select_one("#__NEXT_DATA__")
    if script is None:
        raise ValueError("Official Riftbound card gallery data missing")
    data = json.loads(script.get_text())
    try:
        blades = data["props"]["pageProps"]["page"]["blades"]
        cards = next(blade["cards"]["items"] for blade in blades
                     if isinstance(blade.get("cards"), dict) and blade["cards"].get("items"))
    except (KeyError, StopIteration, TypeError) as exc:
        raise ValueError("Official Riftbound gallery format changed") from exc
    return {item["id"]: item for item in cards if item.get("id")}


def card_detail(card):
    effect_html = ((card.get("text") or {}).get("richText") or {}).get("body") or ""
    effect = BeautifulSoup(effect_html, "html.parser").get_text("\n", strip=True)
    # Plain snippets may carry icon tokens in their text or in an image alt.
    return {"name": card["name"], "code": card.get("publicCode") or card["id"],
            "effect": readable_text(effect)}


async def fetch_gallery(client):
    english, chinese = await asyncio.gather(
        gallery_items(client, "en-us"), gallery_items(client, "zh-cn"), return_exceptions=True,
    )
    if isinstance(english, BaseException):
        raise english
    if isinstance(chinese, BaseException):
        chinese = {}
    posts = []
    for ident, en in sorted(english.items(), key=lambda item: (item[1]["set"]["value"]["id"], item[1]["collectorNumber"], item[0])):
        cn = chinese.get(ident)
        detail = card_detail(en)
        page_url = gallery_url("en-us")
        image = en["cardImage"]["url"]
        if cn and HAS_CHINESE.search(cn.get("name", "")):
            local = card_detail(cn)
            if (not detail["effect"] or HAS_CHINESE.search(local["effect"])) and gallery_image(cn["cardImage"]["url"]):
                detail.update(local)
                detail["official_chinese"] = True
                page_url = gallery_url("zh-cn")
        if not gallery_image(image):
            continue
        detail["image"] = image
        set_label = (cn or en)["set"]["value"]["label"]
        posts.append(Announcement("rift-gallery", ident, f"{set_label} · 官方卡牌图鉴",
                                  page_url, (image,), (detail,)))
    if not posts:
        raise ValueError("No cards in official Riftbound gallery")
    return posts


async def fetch_rift_x(client):
    return await fetch_x(client, X_ACCOUNT, is_reveal=lambda title: bool(REVEAL.search(title)))


def text_settings():
    settings = YgoRagTranslationSettings.from_env()
    # Keep text and card-image translation on the same configured RAG service.
    base = YgoRagAgentSettings.from_env().api_url.rsplit("/", 1)[0]
    return replace(settings, api_url=base + "/translate", source_lang="en", target_lang="zh-CN")


async def rift_translations(announcement):
    semaphore = asyncio.Semaphore(2)

    async def translate_gallery_card(detail):
        original = f'{detail["name"]}\n卡号：{detail["code"]}'
        if detail["effect"]:
            original += "\n" + detail["effect"]
        if detail.get("official_chinese"):
            return detail["image"], original + "\n（官方中文卡文）"
        async with semaphore:
            try:
                result = await translate_with_ygo_rag(original, text_settings())
            except (httpx.HTTPError, ValueError):
                return detail["image"], original + "\n（暂未取得中文翻译）"
        return detail["image"], result.translation + "\n（按官方英文卡文机器翻译）"

    async def translate_preview(url):
        parts = urlsplit(url)
        if parts.scheme != "https" or parts.netloc != "pbs.twimg.com" or not parts.path.startswith("/media/"):
            return None
        async with semaphore:
            try:
                data = await download_image_data(url)
                result = await translate_image_data(enlarge_small_card(data), game="riftbound")
            except CardImageError:
                return url, "预览图里的完整卡文无法辨认，详见来源。"
            except (httpx.HTTPError, OSError, ValueError):
                return url, "本次自动翻译失败，详见原图和来源。"
        return url, result.translation

    if announcement.card_details:
        return await asyncio.gather(*(translate_gallery_card(card) for card in announcement.card_details))
    results = await asyncio.gather(*(translate_preview(url) for url in announcement.images))
    return [result for result in results if result is not None]
