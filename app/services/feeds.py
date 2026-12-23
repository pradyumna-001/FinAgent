from __future__ import annotations

import asyncio
import html
import logging
import os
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


# Candidate feed URLs per site, tried in order (RSS first, then wp-json,
# then news sitemap as thin-feed fallback).
# These are best-effort guesses; the service degrades per-site on failure and
# never fights bot walls (see FEEDS_CLOUDFLARE_BLOCKED).
DEFAULT_SITE_FEEDS: dict[str, list[str]] = {
    "exame.com": [
        "https://exame.com/feed/",
        "https://exame.com/wp-json/wp/v2/posts",
        "https://exame.com/wp-sitemap.xml",
    ],
    "infomoney.com.br": [
        "https://www.infomoney.com.br/wp-json/wp/v2/posts",
        "https://www.infomoney.com.br/feed/",
        "https://www.infomoney.com.br/wp-sitemap.xml",
    ],
    "moneytimes.com.br": [
        "https://www.moneytimes.com.br/rss/",
        "https://www.moneytimes.com.br/feed/",
        "https://www.moneytimes.com.br/sitemap.xml",
    ],
    "seudinheiro.com": [
        "https://seudinheiro.com/feed/",
        "https://seudinheiro.com/sitemap.xml",
    ],
    "braziljournal.com": [
        "https://braziljournal.com/feed/",
        "https://braziljournal.com/sitemap.xml",
    ],
    "cnnbrasil.com.br": [
        "https://www.cnnbrasil.com.br/feed/",
        "https://www.cnnbrasil.com.br/sitemap.xml",
    ],
}

# Company-name keywords matched (case-insensitive, whole-word) against feed
# title/content. Stored in NFC (precomposed) form; haystack is normalized to
# NFC before comparison in _matches_query. Escape sequences keep accents
# intact regardless of file encoding.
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

# Browser-like User-Agent so sites that block generic clients still respond.
_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/120.0.0.0 Safari/537.36"
    )
}

# Max characters of full text kept per article. Truncated articles keep a
# trailing marker so consumers know the text was cut.
FULL_TEXT_CHAR_CAP = 4000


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
    """Return the text of a child element, tolerant of XML namespaces."""
    node = element.find(tag)
    if node is not None and node.text:
        return node.text.strip()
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


async def _parse_sitemap_urls(xml_text: str, site: str) -> list[dict]:
    """Parse a sitemap XML into a list of url dicts.

    Handles both sitemap indexes (recurses into child sitemaps) and urlsets.
    For urlset entries, derives ``date`` from ``lastmod`` and ``title`` from
    the URL path so items enter matching. Items with no parseable date are
    still kept (they carry a URL); they simply don't pass the ``after_date``
    SQL filter.
    """
    items: list[dict] = []
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return items
    # Sitemap index: recurse into child sitemaps instead of storing them.
    sitemaps = root.findall(".//{*}sitemap/{*}loc")
    if sitemaps:
        for loc in sitemaps[:20]:
            child_url = loc.text.strip() if loc.text else None
            if not child_url:
                continue
            try:
                async with httpx.AsyncClient(timeout=10.0, follow_redirects=True) as client:
                    resp = await client.get(child_url, headers=_HEADERS)
                    resp.raise_for_status()
                    items.extend(_parse_urlset_items(resp.text, site))
            except Exception as exc:
                logger.warning(
                    "feeds sitemap child fetch error url=%s: %s", child_url, exc
                )
        return items
    # Urlset: parse entries with date from lastmod and title from URL.
    return _parse_urlset_items(xml_text, site)


def _parse_urlset_items(xml_text: str, site: str) -> list[dict]:
    """Parse a sitemap urlset into item dicts (date from lastmod, title from URL)."""
    items: list[dict] = []
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return items
    for url_el in root.findall(".//{*}url"):
        loc = url_el.find("{*}loc")
        lastmod = url_el.find("{*}lastmod")
        url = loc.text.strip() if loc is not None and loc.text else None
        if not url:
            continue
        date_iso = None
        if lastmod is not None and lastmod.text:
            parsed = _parse_date(lastmod.text.strip())
            date_iso = parsed.isoformat() if parsed else None
        items.append(
            {
                "url": url,
                "title": _title_from_url(url),
                "content": None,
                "date": date_iso,
                "publisher": site,
                "site": site,
            }
        )
    return items


def _title_from_url(url: str | None) -> str | None:
    """Derive a human-readable title from a URL path.

    Takes the last path segment, replaces hyphens/underscores with spaces,
    and title-cases each word.
    """
    if not url:
        return None
    from urllib.parse import urlparse

    path = urlparse(url).path
    segment = path.rstrip("/").split("/")[-1]
    if not segment or segment in ("index.html", "index.php"):
        return None
    title = segment.replace("-", " ").replace("_", " ")
    title = " ".join(w.capitalize() for w in title.split())
    return title or None


def _word_match(haystack: str, terms: list[str]) -> bool:
    """True if any term appears as a whole word in haystack (case-insensitive).

    Uses (?<![\\w-])/(?![\\w-]) instead of \b so a term like ``vale`` does not
    match inside ``vale-transporte`` (hyphen is not a word boundary for us).
    """
    for term in terms:
        if not term:
            continue
        if re.search(r"(?<![\w-])" + re.escape(term) + r"(?![\w-])", haystack):
            return True
    return False


def _extract_tickers_from_query(query: str, tickers: set[str]) -> list[str]:
    """Return configured tickers mentioned as whole words in the query."""
    found: list[str] = []
    q_upper = query.upper()
    for t in tickers:
        if re.search(r"\b" + re.escape(t) + r"\b", q_upper):
            found.append(t)
    return found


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
        full_text_char_cap: int = FULL_TEXT_CHAR_CAP,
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
        self.full_text_char_cap = full_text_char_cap

        self._ensure_db()

    # ------------------------------------------------------------------ DB

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def _ensure_db(self) -> None:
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
        written = 0
        with self._connect() as conn:
            for item in items:
                if not item.get("url"):
                    continue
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
                written += 1
            conn.commit()
        return written

    def _load_items(
        self,
        after_date: str | None = None,
        window: int = 500,
    ) -> list[dict]:
        """Load a window of stored feed items, newest by publication date first.

        The ``window`` (default 500) is the load size, not the result limit.
        Dates are stored in ISO format (normalized on upsert), so the
        ``after_date`` filter is pushed into SQL. Items are ordered by
        publication date (not fetched_at) so search surfaces the most recent
        news first. The caller applies ``limit`` to the matched subset.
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
                    WHERE date IS NOT NULL AND date >= ?
                    ORDER BY date DESC, fetched_at DESC
                    LIMIT ?
                    """,
                    (after_iso, window),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT url, title, content, date, publisher, site, fetched_at
                    FROM feed_items
                    WHERE date IS NOT NULL
                    ORDER BY date DESC, fetched_at DESC
                    LIMIT ?
                    """,
                    (window,),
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
            if "sitemap" in feed_url:
                return await _parse_sitemap_urls(text, site), None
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
        """Best-effort full-text fetch for a matched article URL.

        Truncates to ``full_text_char_cap`` characters; truncated text keeps a
        trailing marker so consumers know it was cut.
        """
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
        stripped = _strip_tags(text)
        if stripped and len(stripped) > self.full_text_char_cap:
            stripped = stripped[: self.full_text_char_cap] + "[truncated]"
        return stripped

    # -------------------------------------------------------------- matching

    def _matches_query(self, item: dict, query: str) -> bool:
        """True if the item matches the query (ticker or free text).

        Matching uses whole-word boundaries so a query like ``vale`` does not
        match ``vale-transporte`` or ``equivalente``. A free-text query is
        tokenized into significant terms (alphanumeric words of length >= 3)
        and matches if ANY term appears as a whole word — so a macro query
        like ``"notícias macro economia Brasil"`` matches items containing
        ``macro`` or ``economia`` or ``brasil``. A direct ticker query also
        matches that ticker's company keywords.
        """
        haystack = " ".join(
            [
                str(item.get("title") or ""),
                str(item.get("content") or ""),
            ]
        ).lower()
        haystack = unicodedata.normalize("NFC", haystack)
        haystack_upper = haystack.upper()

        q = query.strip()
        if not q:
            return False
        q_upper = q.upper()

        # Direct ticker query: match ticker (whole word) or its company keywords.
        if q_upper in self.tickers:
            if _word_match(haystack_upper, [q_upper]):
                return True
            for kw in self.company_keywords.get(q_upper, []):
                if _word_match(haystack, [kw.lower()]):
                    return True
            return False

        # Free-text query: tokenize into significant terms and match if ANY
        # term appears as a whole word. Also match tickers explicitly named
        # in the query (whole word) and their company keywords.
        terms = _tokenize_query(q)
        if _word_match(haystack, terms):
            return True
        named = _extract_tickers_from_query(q, self.tickers)
        if _word_match(haystack_upper, named):
            return True
        for ticker in named:
            for kw in self.company_keywords.get(ticker, []):
                if _word_match(haystack, [kw.lower()]):
                    return True
        return False
    # ---------------------------------------------------------------- poll

    async def _poll_site(self, site: str) -> tuple[list[dict], list[DataFlag], list[DataFlag]]:
        """Try each feed URL for a site until one yields items.

        Returns ``(items, errors, fatal_errors)``. ``errors`` contains
        WARNING-level per-endpoint failure flags; ``fatal_errors`` contains
        FATAL-level endpoint errors preserved separately so callers can
        distinguish them from WARNINGs. Empty-but-successful feeds do not
        produce errors.
        """
        feed_urls = self.site_feeds.get(site, [])
        if not feed_urls:
            feed_urls = [f"https://{site}/feed/", f"https://www.{site}/feed/"]
        errors: list[DataFlag] = []
        fatal_errors: list[DataFlag] = []
        for feed_url in feed_urls:
            items, error = await self._fetch_feed(site, feed_url)
            if error is not None:
                if error.is_fatal():
                    fatal_errors.append(error)
                else:
                    errors.append(error)
                continue
            if items:
                return items, errors, fatal_errors
        # All feed URLs exhausted without items. Degrade only if there was a
        # real error; an empty-but-successful feed is not a degradation.
        if not errors and not fatal_errors:
            return [], [], []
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
        return [], errors, fatal_errors

    async def poll(self) -> FeedsResult:
        """Poll all configured sites and store new items in SQLite.

        Returns a ``FeedsResult`` with all freshly polled articles. Per-site
        failures are recorded as DataFlags with source="feeds"; FATAL endpoint
        errors are surfaced separately from WARNINGs. The service continues
        with remaining sites and never raises for transport/API errors.
        """
        if not settings.FEEDS_ENABLED:
            disabled_error = DataFlag(
                source="feeds",
                severity=Severity.WARNING,
                message="feeds poll disabled via FEEDS_ENABLED=false",
            )
            logger.info("feeds poll disabled via FEEDS_ENABLED=false")
            return FeedsResult(articles=[], error=disabled_error)

        all_items: list[dict] = []
        all_errors: list[DataFlag] = []
        all_fatal: list[DataFlag] = []
        for site in self.sites:
            site_items, site_errors, site_fatal = await self._poll_site(site)
            all_items.extend(site_items)
            all_errors.extend(site_errors)
            all_fatal.extend(site_fatal)
            for flag in site_errors + site_fatal:
                logger.warning("feeds degradation flag site=%s: %s", site, flag.message)

        written = self._upsert_items(all_items) if all_items else 0
        logger.info(
            "feeds poll complete sites=%d articles=%d stored=%d warnings=%d fatals=%d",
            len(self.sites),
            len(all_items),
            written,
            len(all_errors),
            len(all_fatal),
        )

        error: DataFlag | None = None
        # FATAL errors are surfaced first so callers can't miss them.
        if all_fatal:
            error = DataFlag(
                source="feeds",
                severity=Severity.FATAL,
                message=(
                    f"feeds poll FATAL endpoints={[e.message for e in all_fatal]}; "
                    f"{len(all_errors)} additional warning(s)"
                ),
            )
        elif all_errors:
            error = DataFlag(
                source="feeds",
                severity=Severity.WARNING,
                message=(
                    f"feeds poll degraded: "
                    f"{'; '.join(e.message for e in all_errors)}; "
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

    async def search(
        self,
        query: str,
        after_date: str | None = None,
        limit: int = 10,
    ) -> FeedsResult:
        """Match stored feed items against ``query`` (ticker or free text).

        Loads a window of the most recent items (default 500) regardless of
        topic, matches tickers/company names locally with whole-word
        boundaries, and applies ``limit`` to the *matched* subset — so a query
        for a ticker that appears deeper in the DB still returns matches even
        when none of the 10 newest items mention it. Full text is fetched only
        for matched hits (skipped for Cloudflare-blocked sites). Full-text
        fetches are bounded by a semaphore and a collective deadline;
        per-article text is capped at ``full_text_char_cap`` characters with a
        ``[truncated]`` marker.

        Never raises for transport/API errors. When feeds are disabled,
        returns a distinguishing flag so D2-A callers can tell "disabled" from
        "no news".
        """
        if not settings.FEEDS_ENABLED:
            disabled_error = DataFlag(
                source="feeds",
                severity=Severity.WARNING,
                message="feeds search disabled via FEEDS_ENABLED=false",
            )
            logger.info("feeds search disabled via FEEDS_ENABLED=false")
            return FeedsResult(articles=[], error=disabled_error)

        try:
            rows = await asyncio.to_thread(
                self._load_items, after_date=after_date
            )
        except Exception as exc:
            error = DataFlag(
                source="feeds",
                severity=Severity.WARNING,
                message=f"feeds search db error latency_ms=0: {exc}",
            )
            logger.warning("feeds search db error: %s", exc)
            return FeedsResult(articles=[], error=error)

        if not rows:
            # Empty DB is "no news", distinct from a disabled/degraded service.
            return FeedsResult(articles=[], error=None)

        matched = [r for r in rows if self._matches_query(r, query)]
        logger.info(
            "feeds search query=%s after_date=%s loaded=%d matched=%d limit=%d",
            query,
            after_date,
            len(rows),
            len(matched),
            limit,
        )

        # Apply limit to the matched subset (not the load window).
        matched = matched[:limit]

        # Bounded full-text fetch: semaphore limits concurrency; collective
        # deadline prevents a large match set from blocking search indefinitely.
        semaphore = asyncio.Semaphore(5)

        async def _bounded_fetch(item: dict) -> str | None:
            site = item.get("site")
            if not item.get("url") or site in self.cloudflare_blocked:
                return None
            async with semaphore:
                return await self._fetch_full_text(item["url"])

        fetch_tasks: list[tuple[dict, asyncio.Task]] = []
        for item in matched:
            task = asyncio.create_task(_bounded_fetch(item))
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
            if task_idx < len(results):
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


def _tokenize_query(query: str) -> list[str]:
    """Tokenize a free-text query into significant whole-word terms.

    Extracts alphanumeric words of length >= 3 (filtering short stop words
    like ``de``, ``da``, ``em``, ``os``, ``as``, ``a``, ``e``) and normalizes
    to NFC. Returns lowercased terms.
    """
    import unicodedata as _uc

    words = re.findall(r"[A-Za-zÀ-ÿ0-9]+", query)
    terms: list[str] = []
    for w in words:
        w = _uc.normalize("NFC", w).lower()
        if len(w) >= 3:
            terms.append(w)
    return terms
