import xml.etree.ElementTree as ET
from datetime import timedelta

from app.models import PostStatus
from app.utils import utcnow
from tests.conftest import make_category, make_post, make_tag

ATOM = "{http://www.w3.org/2005/Atom}"
CONTENT = "{http://purl.org/rss/1.0/modules/content/}"


def parse(response):
    assert response.status_code == 200
    return ET.fromstring(response.content)  # raises if the XML is not well-formed


def seed(db, admin):
    category = make_category(db, "News")
    tag = make_tag(db, "python")
    live = make_post(
        db, admin, "Live Post", category_id=category.id, body='<p>Hi</p><img src="/uploads/x.png">', excerpt="Short"
    )
    live.tags = [tag]
    make_post(db, admin, "Draft Post", status=PostStatus.DRAFT)
    make_post(db, admin, "Future Post", status=PostStatus.SCHEDULED, publish_at=utcnow() + timedelta(days=3))
    db.commit()


def test_rss_lists_only_live_posts_with_absolute_urls(client, db, admin):
    seed(db, admin)
    response = client.get("/rss.xml")
    assert response.headers["content-type"].startswith("application/rss+xml")
    root = parse(response)
    items = root.findall("./channel/item")
    assert [i.findtext("title") for i in items] == ["Live Post"]
    item = items[0]
    assert item.findtext("link") == "https://blog.test/post/live-post"
    assert item.findtext("guid") == "https://blog.test/post/live-post"
    assert item.findtext("description") == "Short"
    assert item.findtext("category") == "python"
    assert 'src="https://blog.test/uploads/x.png"' in item.findtext(f"{CONTENT}encoded")
    assert root.findtext("./channel/title") == "Test Blog"
    assert "GMT" in item.findtext("pubDate") or "+0000" in item.findtext("pubDate")


def test_atom_feed(client, db, admin):
    seed(db, admin)
    response = client.get("/atom.xml")
    assert response.headers["content-type"].startswith("application/atom+xml")
    root = parse(response)
    entries = root.findall(f"{ATOM}entry")
    assert [e.findtext(f"{ATOM}title") for e in entries] == ["Live Post"]
    entry = entries[0]
    assert entry.find(f"{ATOM}link").get("href") == "https://blog.test/post/live-post"
    assert entry.findtext(f"{ATOM}author/{ATOM}name") == "Ada Admin"
    assert entry.findtext(f"{ATOM}published").endswith("Z")
    assert entry.find(f"{ATOM}content").get("type") == "html"
    assert root.findtext(f"{ATOM}updated").endswith("Z")


def test_empty_feeds_are_still_valid_xml(client):
    assert parse(client.get("/rss.xml")).find("channel") is not None
    assert parse(client.get("/atom.xml")).tag == f"{ATOM}feed"


def test_special_characters_and_control_characters_are_escaped(client, db, admin):
    make_post(db, admin, 'Tom & Jerry <3 "quotes"', slug="tom", body="<p>bad\x0bchar &amp; more</p>")
    rss = parse(client.get("/rss.xml"))
    assert rss.find("./channel/item/title").text == 'Tom & Jerry <3 "quotes"'
    atom = parse(client.get("/atom.xml"))
    assert atom.find(f"{ATOM}entry/{ATOM}title").text == 'Tom & Jerry <3 "quotes"'


def test_feed_is_limited_to_twenty_newest(client, db, admin):
    for i in range(25):
        make_post(db, admin, f"P{i:02d}", publish_at=utcnow() - timedelta(hours=i + 1))
    titles = [i.findtext("title") for i in parse(client.get("/rss.xml")).findall("./channel/item")]
    assert len(titles) == 20 and titles[0] == "P00"


def test_sitemap_has_public_urls_only(client, db, admin):
    seed(db, admin)
    ns = {"s": "http://www.sitemaps.org/schemas/sitemap/0.9"}
    root = parse(client.get("/sitemap.xml"))
    locs = [u.findtext("s:loc", namespaces=ns) for u in root.findall("s:url", ns)]
    assert "https://blog.test/" in locs
    assert "https://blog.test/post/live-post" in locs
    assert "https://blog.test/category/news" in locs
    assert "https://blog.test/tag/python" in locs
    assert "https://blog.test/author/admin" in locs
    assert not any("draft-post" in loc or "future-post" in loc for loc in locs)
    post_entry = next(u for u in root.findall("s:url", ns) if u.findtext("s:loc", namespaces=ns).endswith("live-post"))
    assert len(post_entry.findtext("s:lastmod", namespaces=ns)) == 10  # YYYY-MM-DD


def test_robots_txt(client):
    text = client.get("/robots.txt").text
    assert "Disallow: /admin" in text
    assert "Sitemap: https://blog.test/sitemap.xml" in text
