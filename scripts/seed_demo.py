"""Fill an empty blog with sample content (categories, tags, posts, comments, a subscriber).

    python -m scripts.seed_demo

It only runs when there are no posts yet, so it is safe to run twice.
"""

from datetime import timedelta

from sqlalchemy import select

from app.database import SessionLocal
from app.models import Category, Comment, CommentStatus, Post, PostStatus, Role, Subscriber, Tag, User
from app.security import hash_password
from app.utils import slugify, utcnow

POSTS = [
    (
        "Welcome to the blog",
        "Announcements",
        ["welcome", "meta"],
        14,
        PostStatus.PUBLISHED,
        "<p>This is a small blog with a full content-management back office. Everything you see was written in the "
        "rich-text editor.</p><h2>What you can do here</h2><ul><li>Write posts and save them as drafts</li>"
        "<li>Publish immediately or schedule for later</li><li>Organise posts with categories and tags</li>"
        '<li>Moderate reader comments</li></ul><p>Sign in at <a href="/admin">/admin</a> to try it.</p>',
    ),
    (
        "Why scheduling posts is worth it",
        "Writing",
        ["workflow", "tips"],
        9,
        PostStatus.PUBLISHED,
        "<p>Writing and publishing are two different jobs. Draft when you have energy, schedule for when your "
        "readers are awake.</p><blockquote>Consistency beats intensity.</blockquote>"
        "<p>A scheduled post stays private until its time arrives, then goes live by itself "
        "and subscribers get an e-mail.</p>",
    ),
    (
        "Five habits of calm writers",
        "Writing",
        ["tips", "habits"],
        6,
        PostStatus.PUBLISHED,
        "<h2>1. Write small</h2><p>Short sessions add up.</p><h2>2. Edit later</h2><p>Draft first, judge second.</p>"
        "<h2>3. Read aloud</h2><p>Your ear catches what your eye forgives.</p><h2>4. Keep a list of ideas</h2>"
        "<p>Never start from a blank page.</p><h2>5. Publish</h2><p>Unpublished writing helps nobody.</p>",
    ),
    (
        "A tour of the comment queue",
        "Announcements",
        ["meta", "community"],
        3,
        PostStatus.PUBLISHED,
        "<p>Every comment waits in a moderation queue until an administrator approves it.</p>"
        "<table><thead><tr><th>Action</th><th>Result</th></tr></thead><tbody>"
        "<tr><td>Approve</td><td>Shown under the post</td></tr><tr><td>Spam</td><td>Hidden, kept for review</td></tr>"
        "<tr><td>Delete</td><td>Gone for good</td></tr></tbody></table>",
    ),
    (
        "Notes on reading feeds",
        "Tools",
        ["rss", "tools"],
        1,
        PostStatus.PUBLISHED,
        "<p>RSS and Atom feeds let people follow this blog from any feed reader, no account needed. "
        'Find them at <a href="/rss.xml">/rss.xml</a> and <a href="/atom.xml">/atom.xml</a>.</p>',
    ),
    (
        "Coming soon: a year in review",
        "Writing",
        ["tips"],
        -2,
        PostStatus.SCHEDULED,
        "<p>This post is scheduled and not visible to readers yet.</p>",
    ),
    ("Unfinished thoughts on tooling", "Tools", ["tools"], 0, PostStatus.DRAFT, "<p>Just an outline so far...</p>"),
]


def seed() -> bool:
    with SessionLocal() as db:
        if db.scalar(select(Post.id).limit(1)):
            return False
        author = db.scalar(select(User).where(User.role == Role.ADMIN).order_by(User.id))
        if author is None:
            author = User(
                username="admin", email="admin@example.com", display_name="Site Admin",
                password_hash=hash_password("StrongPass123"), role=Role.ADMIN,
            )  # fmt: skip
            db.add(author)
            db.flush()
        if not author.bio:
            author.bio = "I write about writing, tools and keeping a blog going."

        categories: dict[str, Category] = {}
        tags: dict[str, Tag] = {}
        now = utcnow()
        first_post = None
        for title, category_name, tag_names, days_ago, status, body in POSTS:
            category = categories.get(category_name) or db.scalar(
                select(Category).where(Category.name == category_name)
            )
            if category is None:
                category = Category(name=category_name, slug=slugify(category_name))
                db.add(category)
                db.flush()
            categories[category_name] = category
            post_tags = []
            for name in tag_names:
                tag = tags.get(name) or db.scalar(select(Tag).where(Tag.slug == slugify(name)))
                if tag is None:
                    tag = Tag(name=name, slug=slugify(name))
                    db.add(tag)
                    db.flush()
                tags[name] = tag
                post_tags.append(tag)
            publish_at = None if status == PostStatus.DRAFT else now - timedelta(days=days_ago, hours=2)
            post = Post(
                title=title, slug=slugify(title), body=body, status=status, publish_at=publish_at,
                author_id=author.id, category_id=category.id, tags=post_tags,
                notified_at=publish_at,  # never e-mail anyone about sample posts
            )  # fmt: skip
            db.add(post)
            db.flush()
            first_post = first_post or post

        db.add_all(
            [
                Comment(post_id=first_post.id, name="Priya", email="priya@example.com",
                        body="Love the clean design. Looking forward to more posts!", status=CommentStatus.APPROVED),
                Comment(post_id=first_post.id, name="Marco", email="marco@example.com",
                        body="Is there an RSS feed?", status=CommentStatus.APPROVED),
                Comment(post_id=first_post.id, name="Sam", email="sam@example.com",
                        body="Waiting in the moderation queue.", status=CommentStatus.PENDING),
                Subscriber(email="reader@example.com", token="demo-subscriber-token-0000000000000000", confirmed=True),
            ]
        )  # fmt: skip
        db.commit()
        return True


if __name__ == "__main__":
    print("Sample content added." if seed() else "The blog already has posts, nothing changed.")
