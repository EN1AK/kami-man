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
