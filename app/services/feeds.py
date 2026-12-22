from __future__ import annotations

import asyncio
import html
import logging
import re
import sqlite3
import time
import unicodedata
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import date, datetime
from typing import TYPE_CHECKING

import httpx

from app.core.config import settings
from app.utils.flags import DataFlag, Severity

if TYPE_CHECKING:
    pass

logger = logging.getLogger(__name__)


class FeedsError(Exception):
    """Base for all FeedsService failures. Callers can `except FeedsError:` as catch-all."""


class FeedsConfigError(FeedsError):
    """Raised when the service cannot be constructed (e.g. missing/invalid config)."""


@dataclass(frozen=True)
class FeedsArticle:
    """A single news item from a financial feed.

    ``content`` holds the feed excerpt/snippet unless full text was fetched.
    ``date`` is the raw publish date string as published by the site.
    ``site`` is the source domain the item came from.
    """

    title: str | None
    content: str | None
    url: str | None
    date: str | None = None
    publisher: str | None = None
    site: str | None = None


@dataclass(frozen=True)
class FeedsResult:
    articles: list[FeedsArticle]
    error: DataFlag | None


# Candidate feed URLs per site, tried in order (RSS first, then wp-json).
# These are best-effort guesses; the service degrades per-site on failure and
# never fights bot walls (see FEEDS_CLOUDFLARE_BLOCKED).
DEFAULT_SITE_FEEDS: dict[str, list[str]] = {
    "exame.com": [
        "https://exame.com/feed/",
        "https://exame.com/wp-json/wp/v2/posts",
    ],
    "infomoney.com.br": [
        "https://www.infomoney.com.br/wp-json/wp/v2/posts",
        "https://www.infomoney.com.br/feed/",
    ],
    "moneytimes.com.br": [
        "https://www.moneytimes.com.br/rss/",
        "https://www.moneytimes.com.br/feed/",
    ],
    "seudinheiro.com": [
        "https://seudinheiro.com/feed/",
    ],
    "braziljournal.com": [
        "https://braziljournal.com/feed/",
    ],
    "cnnbrasil.com.br": [
        "https://www.cnnbrasil.com.br/feed/",
    ],
}

# Company-name keywords matched (case-insensitive) against feed title/content.
# Stored in NFC (precomposed) form to match real Portuguese web content;
# haystack is also normalized to NFC before comparison in _matches_query.
# Escape sequences used so accents survive regardless of file encoding.
DEFAULT_COMPANY_KEYWORDS: dict[str, list[str]] = {
    "PETR4": [unicodedata.normalize("NFC", "petrobras")],
    "VALE3": [unicodedata.normalize("NFC", "vale")],
    "ITUB4": [
        unicodedata.normalize("NFC", "itau"),
        unicodedata.normalize("NFC", "ita\u00fa"),
        unicodedata.normalize("NFC", "ita\u00fab"),
        unicodedata.normalize("NFC", "itu\u00e3o"),
        unicodedata.normalize("NFC", "ita\u00fanibanco"),
    ],
}

_HEADERS = {"User-Agent": "FinAgent/1.0 (+feeds fallback)"}


def _strip_tags(text: str | None) -> str | None:
    """Crude HTML-to-text conversion; good enough for feed excerpts."""
    if text is None:
        return None
    text = re.sub(r"<[^>]+>", " ", text)
    text = html.unescape(text)
    text = re.sub(r"\s+", " ", text).strip()
    return text or None


def _parse_date(raw: str | None) -> date | None:
    """Best-effort parse of a publish date into a ``date``."""
    if not raw:
        return None
    raw = raw.strip()
    # ISO-ish: 2026-12-21T10:00:00 or 2026-12-21
    for fmt in ("%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M:%S%z", "%Y-%m-%d"):
        try:
            return datetime.strptime(raw, fmt).date()
        except ValueError:
            continue
    # RFC-2822: Mon, 21 Dec 2026 10:00:00 GMT
    try:
        parsed = datetime.strptime(raw, "%a, %d %b %Y %H:%M:%S %Z")
        return parsed.date()
    except ValueError:
        pass
    try:
        parsed = datetime.strptime(raw, "%a, %d %b %Y %H:%M:%S %z")
        return parsed.date()
    except ValueError:
        pass
    return None


def _find_text(element: ET.Element, tag: str) -> str | None:
    """Return the text of a child element, tolerant of XML namespaces.

    Real feeds declare namespaces (e.g. ``dc:creator``, ``content:encoded``),
    so match by local name when the qualified tag isn't found directly.
    """
    node = element.find(tag)
    if node is not None and node.text:
        return node.text.strip()
    # Fallback: match by local name (strip {namespace} or prefix:)
    target = tag.split(":")[-1].split("}")[-1]
    for child in element:
        local = child.tag.split("}")[-1]
        if local == target and child.text:
            return child.text.strip()
    return None


def _parse_rss_items(xml_text: str, site: str) -> list[dict]:
    """Parse an RSS 2.0 feed into a list of item dicts."""
    items: list[dict] = []
    root = ET.fromstring(xml_text)
    for item in root.findall(".//item"):
        title = _find_text(item, "title")
        content = _find_text(item, "description") or _find_text(item, "content:encoded")
        url = _find_text(item, "link")
        date = _find_text(item, "pubDate")
        publisher = _find_text(item, "dc:creator") or _find_text(item, "author")
        items.append(
            {
                "title": title,
                "content": _strip_tags(content),
                "url": url,
                "date": date,
                "publisher": publisher,
                "site": site,
            }
        )
    return items


def _parse_wp_json_items(json_text: str, site: str) -> list[dict]:
    """Parse a WordPress wp-json /posts response into item dicts."""
    import json

    items: list[dict] = []
    try:
        data = json.loads(json_text)
    except (ValueError, TypeError):
        return items
    if not isinstance(data, list):
        return items
    for post in data:
        if not isinstance(post, dict):
            continue
        title_obj = post.get("title") or {}
        content_obj = post.get("content") or {}
        items.append(
            {
                "title": (
                    title_obj.get("rendered")
                    if isinstance(title_obj, dict)
                    else None
                ),
                "content": _strip_tags(
                    content_obj.get("rendered")
                    if isinstance(content_obj, dict)
                    else None
                ),
                "url": post.get("link"),
                "date": post.get("date"),
                "publisher": post.get("author_name") or site,
                "site": site,
            }
        )
    return items


class FeedsService:
    """Feeds fallback service.

    Polls RSS / wp-json feeds of Brazilian financial sites hourly, stores items
    in SQLite, and matches tickers/company names locally. Full text is fetched
    only for matched hits; Cloudflare-blocked sites are degraded with a flag
    and never fought.

    Mirrors the TinySearch service result shape and DataFlag discipline:
    ``search`` never raises for transport/API errors; failures are returned as
    a ``FeedsResult`` with ``articles=[]`` and a DataFlag error
    (source="feeds"). The fallback decision (when to use feeds vs TinySearch)
    stays with the caller.
    """

    def __init__(
        self,
        db_path: str | None = None,
        sites: list[str] | None = None,
        site_feeds: dict[str, list[str]] | None = None,
        timeout: float | None = None,
        cloudflare_blocked: list[str] | None = None,
        tickers: list[str] | None = None,
        company_keywords: dict[str, list[str]] | None = None,
    ) -> None:
        self.db_path = (
            db_path if db_path is not None else settings.FEEDS_DB_PATH
        )
        self.sites = sites if sites is not None else list(settings.FEEDS_SITES)
        self.site_feeds = (
            site_feeds if site_feeds is not None else dict(DEFAULT_SITE_FEEDS)
        )
        self.timeout = (
            timeout if timeout is not None else settings.FEEDS_REQUEST_TIMEOUT_S
        )
        self.cloudflare_blocked = set(
            cloudflare_blocked
            if cloudflare_blocked is not None
            else settings.FEEDS_CLOUDFLARE_BLOCKED
        )
        self.tickers = set(tickers if tickers is not None else settings.FEEDS_TICKERS)
        self.company_keywords = (
            company_keywords
            if company_keywords is not None
            else dict(DEFAULT_COMPANY_KEYWORDS)
        )

        self._ensure_db()

    # ------------------------------------------------------------------ DB

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def _ensure_db(self) -> None:
        import os

        parent = os.path.dirname(self.db_path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS feed_items (
                    url TEXT PRIMARY KEY,
                    title TEXT,
                    content TEXT,
                    date TEXT,
                    publisher TEXT,
                    site TEXT,
                    fetched_at TEXT
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_feed_items_site ON feed_items(site)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_feed_items_date ON feed_items(date)"
            )
            conn.commit()

    def _upsert_items(self, items: list[dict]) -> int:
        """Insert or replace feed items. Returns number of rows written."""
        now = datetime.now().isoformat()
        with self._connect() as conn:
            for item in items:
                if not item.get("url"):
                    continue
                # Normalize date to ISO format so SQL date comparison works
                raw_date = item.get("date")
                parsed_date = _parse_date(raw_date) if raw_date else None
                date_iso = parsed_date.isoformat() if parsed_date else None
                conn.execute(
                    """
                    INSERT INTO feed_items (url, title, content, date, publisher, site, fetched_at)
                    VALUES (:url, :title, :content, :date, :publisher, :site, :fetched_at)
                    ON CONFLICT(url) DO UPDATE SET
                        title=excluded.title,
                        content=excluded.content,
                        date=excluded.date,
                        publisher=excluded.publisher,
                        site=excluded.site,
                        fetched_at=excluded.fetched_at
                    """,
                    {
                        "url": item["url"],
                        "title": item.get("title"),
                        "content": item.get("content"),
                        "date": date_iso,
                        "publisher": item.get("publisher"),
                        "site": item.get("site"),
                        "fetched_at": now,
                    },
                )
            conn.commit()
        return len(items)

    def _load_items(
        self,
        after_date: str | None = None,
        limit: int = 200,
    ) -> list[dict]:
        """Load stored feed items, newest first, optionally filtered by date.

        Dates are stored in ISO format (normalized on upsert), so the
        ``after_date`` filter is pushed into SQL rather than applied in Python
        over a fixed window. Items older than the 200-row window are still
        reachable when ``after_date`` selects them.
        """
        after_iso = None
        if after_date:
            parsed = _parse_date(after_date)
            after_iso = parsed.isoformat() if parsed else None
        with self._connect() as conn:
            if after_iso:
                rows = conn.execute(
                    """
                    SELECT url, title, content, date, publisher, site, fetched_at
                    FROM feed_items
                    WHERE date >= ?
                    ORDER BY fetched_at DESC
                    LIMIT ?
                    """,
                    (after_iso, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT url, title, content, date, publisher, site, fetched_at
                    FROM feed_items
                    ORDER BY fetched_at DESC
                    LIMIT ?
                    """,
                    (limit,),
                ).fetchall()
        return [dict(r) for r in rows]

    # ---------------------------------------------------------------- fetch

    async def _fetch_feed(
        self, site: str, feed_url: str
    ) -> tuple[list[dict], DataFlag | None]:
        """Fetch and parse a single feed URL.

        Returns ``(items, error_flag)``. ``error_flag`` is set on transport /
        parse / HTTP failures; it is ``None`` on a successful (even empty)
        response. Never raises.
        """
        start = time.monotonic()
        try:
            async with httpx.AsyncClient(timeout=self.timeout, follow_redirects=True) as client:
                resp = await client.get(feed_url, headers=_HEADERS)
                resp.raise_for_status()
                text = resp.text
        except httpx.HTTPStatusError as exc:
            status_code = exc.response.status_code
            latency_ms = int((time.monotonic() - start) * 1000)
            severity = Severity.FATAL if status_code in (400, 401, 403) else Severity.WARNING
            error = DataFlag(
                source="feeds",
                severity=severity,
                message=(
                    f"feeds fetch error site={site} url={feed_url} "
                    f"status={status_code} latency_ms={latency_ms}: {exc}"
                ),
            )
            logger.warning(
                "feeds fetch error site=%s url=%s status=%s latency_ms=%s",
                site,
                feed_url,
                status_code,
                latency_ms,
            )
            return [], error
        except Exception as exc:
            latency_ms = int((time.monotonic() - start) * 1000)
            error = DataFlag(
                source="feeds",
                severity=Severity.WARNING,
                message=f"feeds fetch error site={site} url={feed_url} latency_ms={latency_ms}: {exc}",
            )
            logger.warning(
                "feeds fetch error site=%s url=%s latency_ms=%s: %s",
                site,
                feed_url,
                latency_ms,
                exc,
            )
            return [], error

        # Parse
        try:
            if "wp-json" in feed_url:
                return _parse_wp_json_items(text, site), None
            return _parse_rss_items(text, site), None
        except Exception as exc:
            latency_ms = int((time.monotonic() - start) * 1000)
            error = DataFlag(
                source="feeds",
                severity=Severity.WARNING,
                message=(
                    f"feeds parse error site={site} url={feed_url} "
                    f"latency_ms={latency_ms}: {exc}"
                ),
            )
            logger.warning(
                "feeds parse error site=%s url=%s latency_ms=%s: %s",
                site,
                feed_url,
                latency_ms,
                exc,
            )
            return [], error

    async def _fetch_full_text(self, url: str) -> str | None:
        """Best-effort full-text fetch for a matched article URL."""
        start = time.monotonic()
        try:
            async with httpx.AsyncClient(timeout=self.timeout, follow_redirects=True) as client:
                resp = await client.get(url, headers=_HEADERS)
                resp.raise_for_status()
                text = resp.text
        except Exception as exc:
            latency_ms = int((time.monotonic() - start) * 1000)
            logger.warning(
                "feeds full-text fetch error url=%s latency_ms=%s: %s", url, latency_ms, exc
            )
            return None
        return _strip_tags(text)

    # -------------------------------------------------------------- matching

    def _matches_query(self, item: dict, query: str) -> bool:
        """True if the item matches the query (ticker or free text)."""
        haystack = " ".join(
            [
                str(item.get("title") or ""),
                str(item.get("content") or ""),
            ]
        ).lower()
        # Normalize to NFC so NFD-decomposed keywords (e.g. "itau\u0301") match
        # NFC web content (e.g. "it\u00e1u") and vice versa.
        haystack = unicodedata.normalize("NFC", haystack)
        q = query.strip()
        if not q:
            return False
        q_upper = q.upper()
        # Direct ticker match
        if q_upper in self.tickers:
            if q_upper in haystack.upper():
                return True
            for kw in self.company_keywords.get(q_upper, []):
                if kw.lower() in haystack:
                    return True
            return False
        # Free-text match against tickers and company keywords
        haystack_upper = haystack.upper()
        for ticker in self.tickers:
            if ticker in haystack_upper:
                return True
            for kw in self.company_keywords.get(ticker, []):
                if kw.upper() in haystack_upper:
                    return True
        # Fallback: literal query substring
        return q.lower() in haystack

    # ---------------------------------------------------------------- poll

    async def _poll_site(self, site: str) -> tuple[list[dict], list[DataFlag]]:
        """Try each feed URL for a site until one yields items.

        Returns ``(items, errors)``. ``errors`` contains per-endpoint failure
        flags; the caller decides whether to degrade the site. Empty-but-
        successful feeds do not produce errors.
        """
        feed_urls = self.site_feeds.get(site, [])
        if not feed_urls:
            # Construct default candidates for unknown sites
            feed_urls = [f"https://{site}/feed/", f"https://www.{site}/feed/"]
        errors: list[DataFlag] = []
        for feed_url in feed_urls:
            items, error = await self._fetch_feed(site, feed_url)
            if error is not None:
                errors.append(error)
                continue
            if items:
                return items, errors
        # All feed URLs exhausted without items. Degrade only if there was a
        # real error; an empty-but-successful feed is not a degradation.
        if not errors:
            return [], []
        blocked_flag = site in self.cloudflare_blocked
        msg = (
            f"feeds site={site} all feed endpoints failed "
            + ("(cloudflare-blocked, degraded)" if blocked_flag else "(degraded)")
        )
        site_error = DataFlag(
            source="feeds",
            severity=Severity.WARNING,
            message=msg,
        )
        errors.append(site_error)
        logger.warning("feeds site degraded: %s", site)
        return [], errors

    async def poll(self) -> FeedsResult:
        """Poll all configured sites and store new items in SQLite.

        Returns a ``FeedsResult`` with all freshly polled articles. Per-site
        failures (Cloudflare blocks, transport errors) are recorded as WARNING
        DataFlags with source="feeds"; the service continues with the remaining
        sites and never raises for transport/API errors.
        """
        if not settings.FEEDS_ENABLED:
            logger.info("feeds poll disabled via FEEDS_ENABLED=false")
            return FeedsResult(articles=[], error=None)

        all_items: list[dict] = []
        all_errors: list[DataFlag] = []
        for site in self.sites:
            site_items, site_errors = await self._poll_site(site)
            all_items.extend(site_items)
            all_errors.extend(site_errors)
            for flag in site_errors:
                logger.warning("feeds degradation flag site=%s: %s", site, flag.message)

        written = self._upsert_items(all_items) if all_items else 0
        logger.info(
            "feeds poll complete sites=%d articles=%d stored=%d errors=%d",
            len(self.sites),
            len(all_items),
            written,
            len(all_errors),
        )

        error: DataFlag | None = None
        if all_errors:
            error = DataFlag(
                source="feeds",
                severity=Severity.WARNING,
                message=(
                    f"feeds poll degraded sites={[e.message for e in all_errors]}; "
                    f"continuing with remaining sites"
                ),
            )

        articles = [
            FeedsArticle(
                title=i.get("title"),
                content=i.get("content"),
                url=i.get("url"),
                date=i.get("date"),
                publisher=i.get("publisher"),
                site=i.get("site"),
            )
            for i in all_items
        ]
        return FeedsResult(articles=articles, error=error)

    # ---------------------------------------------------------------- search

    async def search(self, query: str, after_date: str | None = None) -> FeedsResult:
        """Match stored feed items against ``query`` (ticker or free text).

        Queries SQLite for locally stored items, filters by ``after_date`` when
        given, matches tickers/company names locally, and fetches full text only
        for matched hits (skipped for Cloudflare-blocked sites).

        Never raises for transport/API errors: failures return
        ``FeedsResult(articles=[], error=DataFlag(source="feeds", ...))``.
        The decision to fall back to feeds stays with the caller.
        """
        if not settings.FEEDS_ENABLED:
            logger.info("feeds search disabled via FEEDS_ENABLED=false")
            return FeedsResult(articles=[], error=None)

        try:
            rows = await asyncio.to_thread(self._load_items, after_date=after_date)
        except Exception as exc:
            error = DataFlag(
                source="feeds",
                severity=Severity.WARNING,
                message=f"feeds search db error latency_ms=0: {exc}",
            )
            logger.warning("feeds search db error: %s", exc)
            return FeedsResult(articles=[], error=error)

        matched = [r for r in rows if self._matches_query(r, query)]
        logger.info(
            "feeds search query=%s after_date=%s loaded=%d matched=%d",
            query,
            after_date,
            len(rows),
            len(matched),
        )

        # Fetch full text concurrently for matched hits (skipped for blocked
        # sites), bounded by a collective deadline so a large match set cannot
        # block search indefinitely.
        fetch_tasks: list[tuple[dict, asyncio.Task]] = []
        for item in matched:
            site = item.get("site")
            if item.get("url") and site not in self.cloudflare_blocked:
                task = asyncio.create_task(self._fetch_full_text(item["url"]))
                fetch_tasks.append((item, task))

        try:
            async with asyncio.timeout(30):
                results = await asyncio.gather(
                    *(t for _, t in fetch_tasks), return_exceptions=True
                )
        except asyncio.TimeoutError:
            logger.warning(
                "feeds search full-text collective timeout query=%s matched=%d",
                query,
                len(fetch_tasks),
            )
            results = [None] * len(fetch_tasks)

        articles: list[FeedsArticle] = []
        task_idx = 0
        for item in matched:
            site = item.get("site")
            content = item.get("content")
            if item.get("url") and site not in self.cloudflare_blocked and task_idx < len(results):
                full_text = results[task_idx]
                task_idx += 1
                if isinstance(full_text, str) and full_text:
                    content = full_text
            articles.append(
                FeedsArticle(
                    title=item.get("title"),
                    content=content,
                    url=item.get("url"),
                    date=item.get("date"),
                    publisher=item.get("publisher"),
                    site=site,
                )
            )

        return FeedsResult(articles=articles, error=None)
