from services.ygo_card_news import CardNewsStore
from services.ygo_card_news_sources import Announcement


def test_failed_news_rotate_without_redelivering_to_successful_groups(tmp_path):
    store = CardNewsStore(tmp_path / "news.sqlite3")
    for group in (1, 2):
        store.set_enabled(group, True)
    posts = [Announcement("test", str(i), str(i), f"https://example.org/{i}", ()) for i in range(6)]
    store.ingest("test", posts[:1])
    assert not store.pending()
    store.ingest("test", posts)
    for item, _ in store.pending():
        store.delivered(item.id, 1)
        store.finish_attempt(item.id)
        assert store.groups_for(item.id) == [2]
    assert store.pending()[0][0].id == posts[-1].id
    for group in (1, 2):
        store.delivered(posts[-1].id, group)
    store.finish_attempt(posts[-1].id)
    store.ingest("test", posts)
    assert not store.groups_for(posts[-1].id)


def test_news_preview_and_cached_translation(tmp_path, monkeypatch):
    import asyncio
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from services import ygo_card_news as news

    store = CardNewsStore(tmp_path / "news.sqlite3")
    store.set_enabled(1, True)
    post = Announcement("x:YuGiOh_OCG_INFO", "1", "本日公開！", "https://example.org", ())
    store.ingest(post.source, [])
    store.ingest(post.source, [post])
    store.save_translations(post.id, [["https://example.org/card.jpg", "中文卡文"]])
    translate = AsyncMock(return_value=SimpleNamespace(translation="今天公开！"))
    monkeypatch.setattr(news, "translate_with_ygo_rag", translate)
    bot = SimpleNamespace(self_id=123, call_api=AsyncMock(side_effect=[RuntimeError(), {}]))
    cards = AsyncMock()
    for _ in range(2):
        asyncio.run(news.deliver_card_news(store, bot, cards))
    translate.assert_awaited_once()
    assert translate.await_args.args[1].source_lang == "ja"
    cards.assert_not_awaited()
    assert not store.pending()
    args, payload = bot.call_api.await_args
    assert args == ("send_group_forward_msg",)
    assert payload["news"] == [{"text": "今天公开！"}, {"text": "中文卡文"}]
    heading, card = payload["messages"]
    text = heading["data"]["content"].extract_plain_text()
    assert all(part in text for part in ("今天公开！", post.title, post.url))
    assert card["data"]["content"][0].type == "image"
