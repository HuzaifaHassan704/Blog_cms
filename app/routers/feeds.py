"""RSS 2.0 feed, Atom feed, sitemap.xml and robots.txt."""

import re
from datetime import UTC, datetime
from email.utils import format_datetime
from xml.sax.saxutils import escape, quoteattr

from fastapi import APIRouter, Depends
from fastapi.responses import PlainTextResponse, Response
from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload, selectinload

from app.config import get_settings
from app.database import get_db
from app.models import Category, Post, Tag, User, live_clause, post_tags
from app.utils import utcnow

router = APIRouter()

FEED_LIMIT = 20
_BAD_XML_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")


def _base() -> str:
    return get_settings().base_url.rstrip("/")


def _text(value: str) -> str:
    return escape(_BAD_XML_CHARS.sub("", value))


def _absolute_html(html: str) -> str:
    """Feed readers need absolute image URLs."""
    return html.replace('src="/uploads/', f'src="{_base()}/uploads/')


def _rfc822(value: datetime) -> str:
    return format_datetime(value.replace(tzinfo=UTC))


def _rfc3339(value: datetime) -> str:
    return value.strftime("%Y-%m-%dT%H:%M:%SZ")


def _recent_posts(db: Session) -> list[Post]:
    return list(
        db.scalars(
            select(Post)
            .options(selectinload(Post.tags), joinedload(Post.author), joinedload(Post.category))
            .where(live_clause(utcnow()))
            .order_by(Post.publish_at.desc(), Post.id.desc())
            .limit(FEED_LIMIT)
        ).all()
    )


@router.get("/rss.xml")
def rss(db: Session = Depends(get_db)):
    s, base = get_settings(), _base()
    posts = _recent_posts(db)
    updated = posts[0].publish_at if posts else utcnow()
    items = []
    for p in posts:
        url = f"{base}/post/{p.slug}"
        categories = "".join(f"<category>{_text(t.name)}</category>" for t in p.tags)
        items.append(
            f"<item><title>{_text(p.title)}</title><link>{_text(url)}</link>"
            f'<guid isPermaLink="true">{_text(url)}</guid>'
            f"<pubDate>{_rfc822(p.publish_at)}</pubDate>"
            f"<dc:creator>{_text(p.author.display_name)}</dc:creator>{categories}"
            f"<description>{_text(p.summary)}</description>"
            f"<content:encoded>{_text(_absolute_html(p.body))}</content:encoded></item>"
        )
    xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<rss version="2.0" xmlns:content="http://purl.org/rss/1.0/modules/content/" '
        'xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:atom="http://www.w3.org/2005/Atom">'
        f"<channel><title>{_text(s.site_name)}</title><link>{_text(base)}/</link>"
        f"<description>{_text(s.site_tagline)}</description><language>en</language>"
        f"<lastBuildDate>{_rfc822(updated)}</lastBuildDate>"
        f'<atom:link href="{_text(base)}/rss.xml" rel="self" type="application/rss+xml"/>'
        f"{''.join(items)}</channel></rss>"
    )
    return Response(xml, media_type="application/rss+xml; charset=utf-8")


@router.get("/atom.xml")
def atom(db: Session = Depends(get_db)):
    s, base = get_settings(), _base()
    posts = _recent_posts(db)
    updated = max((p.updated_at for p in posts), default=utcnow()) if posts else utcnow()
    entries = []
    for p in posts:
        url = f"{base}/post/{p.slug}"
        categories = "".join(f"<category term={quoteattr(t.slug)} label={quoteattr(t.name)}/>" for t in p.tags)
        entries.append(
            f"<entry><title>{_text(p.title)}</title><link href={quoteattr(url)}/>"
            f"<id>{_text(url)}</id><published>{_rfc3339(p.publish_at)}</published>"
            f"<updated>{_rfc3339(max(p.updated_at, p.publish_at))}</updated>"
            f"<author><name>{_text(p.author.display_name)}</name></author>{categories}"
            f"<summary>{_text(p.summary)}</summary>"
            f'<content type="html">{_text(_absolute_html(p.body))}</content></entry>'
        )
    xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<feed xmlns="http://www.w3.org/2005/Atom">'
        f"<title>{_text(s.site_name)}</title><subtitle>{_text(s.site_tagline)}</subtitle>"
        f'<link href={quoteattr(base + "/")}/><link rel="self" href={quoteattr(base + "/atom.xml")}/>'
        f"<id>{_text(base)}/</id><updated>{_rfc3339(updated)}</updated>{''.join(entries)}</feed>"
    )
    return Response(xml, media_type="application/atom+xml; charset=utf-8")


@router.get("/sitemap.xml")
def sitemap(db: Session = Depends(get_db)):
    base, now = _base(), utcnow()
    urls: list[tuple[str, str | None]] = [(f"{base}/", None)]
    posts = db.scalars(select(Post).where(live_clause(now)).order_by(Post.publish_at.desc())).all()
    urls += [(f"{base}/post/{p.slug}", max(p.updated_at, p.publish_at).strftime("%Y-%m-%d")) for p in posts]
    live_ids = select(Post.id).where(live_clause(now))
    for category in db.scalars(
        select(Category)
        .where(Category.id.in_(select(Post.category_id).where(live_clause(now))))
        .order_by(Category.slug)
    ):
        urls.append((f"{base}/category/{category.slug}", None))
    for tag in db.scalars(
        select(Tag)
        .where(Tag.id.in_(select(post_tags.c.tag_id).where(post_tags.c.post_id.in_(live_ids))))
        .order_by(Tag.slug)
    ):
        urls.append((f"{base}/tag/{tag.slug}", None))
    for author in db.scalars(
        select(User)
        .where(User.is_active.is_(True), User.id.in_(select(Post.author_id).where(live_clause(now))))
        .order_by(User.username)
    ):
        urls.append((f"{base}/author/{author.username}", None))
    body = "".join(
        f"<url><loc>{_text(loc)}</loc>{f'<lastmod>{mod}</lastmod>' if mod else ''}</url>" for loc, mod in urls
    )
    xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        f'<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{body}</urlset>'
    )
    return Response(xml, media_type="application/xml; charset=utf-8")


@router.get("/robots.txt")
def robots():
    base = _base()
    return PlainTextResponse(f"User-agent: *\nDisallow: /admin\n\nSitemap: {base}/sitemap.xml\n")
