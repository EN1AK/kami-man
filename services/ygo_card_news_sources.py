"""Discover OCG card announcements on Konami and the official X accounts."""
import re
from dataclasses import dataclass
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit

import httpx
from bs4 import BeautifulSoup

KONAMI = "https://www.yugioh-card.com/japan/"
X_ACCOUNTS = ("YuGiOh_OCG_INFO", "yu_gi_oh_jp")
IMAGE_HOSTS = frozenset({"img.yugioh-card.com", "pbs.twimg.com"})
REVEAL = re.compile(r"新規カード|新カード|新テーマ|新規収録|◤[^◢]+◢\s*(?:を\s*)?収録")
NOT_REVEAL = re.compile(r"ラッシュデュエル|CARDニュース\(RD\)|カード誕生日|カードプロテクター")


@dataclass(frozen=True)
class Announcement:
    source: str
    key: str
    title: str
    url: str
    images: tuple[str, ...]
    card_details: tuple[dict, ...] = ()

    @property
    def id(self):
        return f"{self.source}:{self.key}"


def allowed_image(url):
    parts = urlsplit(url)
    return parts.scheme == "https" and parts.netloc.lower() in IMAGE_HOSTS


async def get_html(client, url):
    response = await client.get(url)
    response.raise_for_status()
    return BeautifulSoup(response.content, "html.parser")


def is_ocg_reveal(title):
    return not NOT_REVEAL.search(title) and bool(REVEAL.search(title))


async def fetch_x(client, account, *, is_reveal=is_ocg_reveal):
    url = f"https://x.com/{account}"
    page = await get_html(client, url)
    articles = page.select("article")
    if not articles:
        raise ValueError("Official X timeline unavailable")
    posts = []
    for article in articles:
        status = next(
            (link["href"] for link in article.select('a[href*="/status/"]')
             if re.fullmatch(rf"/{account}/status/\d+", link["href"], re.I)),
            None,
        )
        body = article.select_one("[data-testid=tweetText], div[lang]")
        if not status or body is None:
            continue
        title = body.get_text(" ", strip=True)
        if not is_reveal(title):
            continue
        images = []
        for image in article.select('img[src*="pbs.twimg.com/media/"]'):
            src = image["src"]
            if allowed_image(src):
                parts = urlsplit(src)
                params = dict(parse_qsl(parts.query))
                params["name"] = "orig"
                images.append(parts._replace(query=urlencode(params)).geturl())
        if images:
            posts.append(Announcement(f"x:{account}", status.rsplit("/", 1)[-1], title,
                                      urljoin(url, status), tuple(dict.fromkeys(images))))
    return list(reversed(posts))


async def fetch_konami(client):
    homepage = await get_html(client, KONAMI)
    products = []
    for link in homepage.select(".carousel-banner a[href]"):
        path = link["href"]
        if re.fullmatch(r"products/[a-z0-9]+/", path) and path not in products:
            products.append(path)
    if not products:
        raise ValueError("Konami product list unavailable")

    posts = []
    for path in products:
        url = urljoin(KONAMI, path)
        page = await get_html(client, url)
        slug = path.split("/")[1]
        card_file = re.compile(rf"images/{slug}[a-z]?\d{{2,4}}(?:[a-z0-9-]*)\.(?:jpg|png|webp)", re.I)
        candidates = {}
        for image in page.select("img[src]"):
            parts = urlsplit(image["src"])
            if not parts.netloc and card_file.fullmatch(parts.path):
                media = urlsplit(urljoin(url, image["src"]))._replace(netloc="img.yugioh-card.com").geturl()
                candidates[parts.path] = media
        title = page.title.get_text(" ", strip=True).split("|", 1)[0] if page.title else slug
        if candidates:
            posts.append((slug, title, url, candidates))
    return posts
