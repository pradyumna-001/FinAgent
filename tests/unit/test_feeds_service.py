from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest

from app.services.feeds import (
    FeedsArticle,
    FeedsError,
    FeedsResult,
    FeedsService,
)
from app.utils.flags import DataFlag, Severity

RSS_XML = """<?xml version="1.0"?>
<rss version="2.0" xmlns:dc="http://purl.org/dc/elements/1.1"><channel>
  <item>
    <title>Petrobras anuncia novo plano de investimentos</title>
    <description>PETR4 fechou em alta após o anúncio.</description>
    <link>https://exame.com/petr4-plano</link>
    <pubDate>Mon, 21 Dec 2026 10:00:00 GMT</pubDate>
    <dc:creator>Exame</dc:creator>
  </item>
  <item>
    <title>Vale expande produção de minério de ferro</title>
    <description>VALE3 exportação cresce no trimestre.</description>
    <link>https://exame.com/vale-producao</link>
    <pubDate>Mon, 20 Dec 2026 10:00:00 GMT</pubDate>
  </item>
  <item>
    <title>Itaú divulga resultado recorde</title>
    <description>ITUB4 lucro líquido sobe no ano.</description>
    <link>https://exame.com/itau-resultado</link>
    <pubDate>Mon, 19 Dec 2026 10:00:00 GMT</pubDate>
  </item>
</channel></rss>"""

WP_JSON = """[
  {"title":{"rendered":"Petrobras sobe no pregão"},"content":{"rendered":"PETR4 ações em alta"},"link":"https://www.infomoney.com.br/petr4","date":"2026-12-21T10:00:00","author_name":"InfoMoney"},
  {"title":{"rendered":"Vale e siderurgia"},"content":{"rendered":"VALE3 minério de ferro preço"},"link":"https://www.infomoney.com.br/vale","date":"2026-12-20T10:00:00","author_name":"InfoMoney"}
]"""


def _mock_client(response_text, status_code=200):
    mock_resp = MagicMock()
    mock_resp.status_code = status_code
    mock_resp.text = response_text
    mock_resp.headers = {}
    mock_resp.raise_for_status = MagicMock()
    mock_resp.json.return_value = {"error": {"code": str(status_code), "message": "upstream error"}}
    mock_client = AsyncMock()
    mock_client.get.return_value = mock_resp
    mock_client.__aenter__.return_value = mock_client
    return mock_client


def _mock_client_http_error(status_code, body=None):
    mock_resp = MagicMock()
    mock_resp.status_code = status_code
    mock_resp.headers = {}
    mock_resp.text = ""
    mock_resp.json.return_value = body or {"error": {"code": str(status_code), "message": "boom"}}
    mock_resp.raise_for_status.side_effect = httpx.HTTPStatusError(
        "boom", request=MagicMock(), response=mock_resp
    )
    mock_client = AsyncMock()
    mock_client.get.return_value = mock_resp
    mock_client.__aenter__.return_value = mock_client
    return mock_client


def _mock_client_raises(exc):
    mock_client = AsyncMock()
    mock_client.get.side_effect = exc
    mock_client.__aenter__.return_value = mock_client
    return mock_client


@pytest.mark.asyncio
async def test_fetch_feed_rss_returns_typed_items():
    s = FeedsService()
    with patch(
        "app.services.feeds.httpx.AsyncClient",
        return_value=_mock_client(RSS_XML),
    ):
        items, error = await s._fetch_feed("exame.com", "https://exame.com/feed/")
    assert error is None
    assert len(items) == 3
    assert items[0]["site"] == "exame.com"
    assert items[0]["title"] == "Petrobras anuncia novo plano de investimentos"
    assert "PETR4" in items[0]["content"]
    assert items[0]["url"] == "https://exame.com/petr4-plano"


@pytest.mark.asyncio
async def test_fetch_feed_wp_json_returns_typed_items():
    s = FeedsService()
    with patch(
        "app.services.feeds.httpx.AsyncClient",
        return_value=_mock_client(WP_JSON),
    ):
        items, error = await s._fetch_feed("infomoney.com.br", "https://www.infomoney.com.br/wp-json/wp/v2/posts")
    assert error is None
    assert len(items) == 2
    assert items[0]["site"] == "infomoney.com.br"
    assert items[0]["title"] == "Petrobras sobe no pregão"
    assert items[0]["publisher"] == "InfoMoney"


@pytest.mark.asyncio
async def test_fetch_feed_http_401_returns_fatal_flag():
    s = FeedsService()
    with patch(
        "app.services.feeds.httpx.AsyncClient",
        return_value=_mock_client_http_error(401),
    ):
        items, error = await s._fetch_feed("exame.com", "https://exame.com/feed/")
    assert items == []
    assert error is not None
    assert error.source == "feeds"
    assert error.severity == Severity.FATAL
    assert "401" in error.message


@pytest.mark.asyncio
async def test_fetch_feed_http_403_returns_fatal_flag():
    s = FeedsService()
    with patch(
        "app.services.feeds.httpx.AsyncClient",
        return_value=_mock_client_http_error(403),
    ):
        items, error = await s._fetch_feed("exame.com", "https://exame.com/feed/")
    assert error is not None
    assert error.severity == Severity.FATAL


@pytest.mark.asyncio
async def test_fetch_feed_http_429_returns_warning_flag():
    s = FeedsService()
    with patch(
        "app.services.feeds.httpx.AsyncClient",
        return_value=_mock_client_http_error(429),
    ):
        items, error = await s._fetch_feed("exame.com", "https://exame.com/feed/")
    assert error is not None
    assert error.severity == Severity.WARNING


@pytest.mark.asyncio
async def test_fetch_feed_http_502_returns_warning_flag():
    s = FeedsService()
    with patch(
        "app.services.feeds.httpx.AsyncClient",
        return_value=_mock_client_http_error(502),
    ):
        items, error = await s._fetch_feed("exame.com", "https://exame.com/feed/")
    assert error is not None
    assert error.severity == Severity.WARNING


@pytest.mark.asyncio
async def test_fetch_feed_network_error_returns_warning_flag():
    s = FeedsService()
    with patch(
        "app.services.feeds.httpx.AsyncClient",
        return_value=_mock_client_raises(httpx.ConnectError("network down")),
    ):
        items, error = await s._fetch_feed("exame.com", "https://exame.com/feed/")
    assert items == []
    assert error is not None
    assert error.source == "feeds"
    assert error.severity == Severity.WARNING
    assert "network down" in error.message


@pytest.mark.asyncio
async def test_poll_continues_when_one_site_blocked(tmp_path):
    """Cloudflare-blocked site degrades with a flag; service continues with others."""
    s = FeedsService(db_path=str(tmp_path / "feeds.db"), sites=["exame.com", "infomoney.com.br"])

    async def fake_fetch(site, feed_url):
        if site == "exame.com":
            # Cloudflare block -> error flag, no items
            return [], DataFlag(
                source="feeds", severity=Severity.WARNING, message="cloudflare block"
            )
        # infomoney succeeds
        return [
            {
                "url": "https://infomoney.com.br/a",
                "title": "PETR4 sobe",
                "content": "Petrobras alta",
                "date": "2026-12-21",
                "publisher": "InfoMoney",
                "site": "infomoney.com.br",
            }
        ], None

    with patch.object(s, "_fetch_feed", side_effect=fake_fetch):
        result = await s.poll()

    assert result.error is not None
    assert result.error.source == "feeds"
    assert result.error.severity == Severity.WARNING
    # infomoney articles still stored/returned despite exame being blocked
    assert any("infomoney.com.br" in (a.site or "") for a in result.articles)


@pytest.mark.asyncio
async def test_poll_stores_and_dedupe(tmp_path):
    s = FeedsService(db_path=str(tmp_path / "feeds.db"), sites=["exame.com"])
    with patch(
        "app.services.feeds.httpx.AsyncClient",
        return_value=_mock_client(RSS_XML),
    ):
        r1 = await s.poll()
    with patch(
        "app.services.feeds.httpx.AsyncClient",
        return_value=_mock_client(RSS_XML),
    ):
        r2 = await s.poll()
    assert len(r1.articles) == 3
    # Second poll dedupes by URL -> same articles returned
    assert len(r2.articles) == 3
    # AND no duplicate rows in SQLite
    with s._connect() as conn:
        count = conn.execute("SELECT COUNT(*) FROM feed_items").fetchone()[0]
    assert count == 3, f"expected 3 rows, got {count}"


@pytest.mark.asyncio
async def test_search_matches_ticker_locally(tmp_path):
    s = FeedsService(db_path=str(tmp_path / "feeds.db"))
    # Seed the DB directly
    s._upsert_items([
        {"url": "https://exame.com/a", "title": "PETR4 sobe", "content": "Petrobras alta", "date": "2026-12-21", "publisher": "Exame", "site": "exame.com"},
        {"url": "https://exame.com/b", "title": "Outra noticia", "content": "sem ticker aqui", "date": "2026-12-21", "publisher": "Exame", "site": "exame.com"},
    ])
    result = await s.search("PETR4")
    assert result.error is None
    assert len(result.articles) == 1
    assert result.articles[0].title == "PETR4 sobe"
    assert isinstance(result.articles[0], FeedsArticle)


@pytest.mark.asyncio
async def test_search_matches_company_keyword(tmp_path):
    s = FeedsService(db_path=str(tmp_path / "feeds.db"))
    # Content has company name "vale" but NO "VALE3" ticker -> match must come
    # from the company keyword, not the ticker substring.
    s._upsert_items([
        {"url": "https://exame.com/a", "title": "Vale expande producao", "content": "mineracao de ferro cresce", "date": "2026-12-21", "publisher": "Exame", "site": "exame.com"},
        {"url": "https://exame.com/b", "title": "Outra noticia", "content": "sem relacao", "date": "2026-12-21", "publisher": "Exame", "site": "exame.com"},
    ])
    result = await s.search("vale")
    assert result.error is None
    assert len(result.articles) == 1
    assert result.articles[0].title == "Vale expande producao"


@pytest.mark.asyncio
async def test_search_matches_itub4_accented_company_name(tmp_path):
    """ITUB4 keyword 'Itaú' (NFC) matches NFC web content without the ticker.

    Regression test for the Unicode NFD/NFC normalization bug: keywords are
    stored NFC, haystack is normalized NFC before comparison.
    """
    s = FeedsService(db_path=str(tmp_path / "feeds.db"))
    s._upsert_items([
        {"url": "https://exame.com/a", "title": "Ita\u00fa divulga resultado", "content": "banco Ita\u00fa lucro recorde", "date": "2026-12-21", "publisher": "Exame", "site": "exame.com"},
    ])
    result = await s.search("itau")
    assert result.error is None
    assert len(result.articles) == 1
    assert result.articles[0].title == "Ita\u00fa divulga resultado"


@pytest.mark.asyncio
async def test_search_after_date_filters(tmp_path):
    s = FeedsService(db_path=str(tmp_path / "feeds.db"))
    s._upsert_items([
        {"url": "https://exame.com/a", "title": "PETR4 novo", "content": "Petrobras", "date": "2026-12-21", "publisher": "Exame", "site": "exame.com"},
        {"url": "https://exame.com/b", "title": "PETR4 velho", "content": "Petrobras", "date": "2026-11-01", "publisher": "Exame", "site": "exame.com"},
    ])
    result = await s.search("PETR4", after_date="2026-12-01")
    assert len(result.articles) == 1
    assert result.articles[0].title == "PETR4 novo"


@pytest.mark.asyncio
async def test_search_skips_full_text_for_blocked_site(tmp_path):
    s = FeedsService(db_path=str(tmp_path / "feeds.db"))
    s._upsert_items([
        {"url": "https://exame.com/blocked", "title": "PETR4 exame", "content": "Petrobras snippet", "date": "2026-12-21", "publisher": "Exame", "site": "exame.com"},
    ])
    # exame.com is Cloudflare-blocked -> full text fetch skipped, snippet kept
    result = await s.search("PETR4")
    assert len(result.articles) == 1
    assert result.articles[0].content == "Petrobras snippet"


@pytest.mark.asyncio
async def test_search_empty_db_returns_no_error(tmp_path):
    s = FeedsService(db_path=str(tmp_path / "feeds.db"))
    result = await s.search("PETR4")
    assert result.articles == []
    assert result.error is None


def test_article_immutable():
    a = FeedsArticle(title="t", content="c", url="u", site="s")
    with pytest.raises(Exception):
        a.title = "x"


def test_result_immutable():
    r = FeedsResult(articles=[], error=None)
    with pytest.raises(Exception):
        r.articles = []


def test_feeds_error_hierarchy():
    assert issubclass(FeedsError, Exception)
    try:
        raise FeedsError("boom")
    except FeedsError:
        pass
