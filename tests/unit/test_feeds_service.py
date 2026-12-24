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
async def test_fetch_feed_rss_returns_typed_items(tmp_path):
    s = FeedsService(db_path=str(tmp_path / "feeds.db"))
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
async def test_fetch_feed_wp_json_returns_typed_items(tmp_path):
    s = FeedsService(db_path=str(tmp_path / "feeds.db"))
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
async def test_fetch_feed_http_401_returns_fatal_flag(tmp_path):
    s = FeedsService(db_path=str(tmp_path / "feeds.db"))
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
async def test_fetch_feed_http_403_returns_fatal_flag(tmp_path):
    s = FeedsService(db_path=str(tmp_path / "feeds.db"))
    with patch(
        "app.services.feeds.httpx.AsyncClient",
        return_value=_mock_client_http_error(403),
    ):
        items, error = await s._fetch_feed("exame.com", "https://exame.com/feed/")
    assert error is not None
    assert error.severity == Severity.FATAL


@pytest.mark.asyncio
async def test_fetch_feed_http_429_returns_warning_flag(tmp_path):
    s = FeedsService(db_path=str(tmp_path / "feeds.db"))
    with patch(
        "app.services.feeds.httpx.AsyncClient",
        return_value=_mock_client_http_error(429),
    ):
        items, error = await s._fetch_feed("exame.com", "https://exame.com/feed/")
    assert error is not None
    assert error.severity == Severity.WARNING


@pytest.mark.asyncio
async def test_fetch_feed_http_502_returns_warning_flag(tmp_path):
    s = FeedsService(db_path=str(tmp_path / "feeds.db"))
    with patch(
        "app.services.feeds.httpx.AsyncClient",
        return_value=_mock_client_http_error(502),
    ):
        items, error = await s._fetch_feed("exame.com", "https://exame.com/feed/")
    assert error is not None
    assert error.severity == Severity.WARNING


@pytest.mark.asyncio
async def test_fetch_feed_network_error_returns_warning_flag(tmp_path):
    s = FeedsService(db_path=str(tmp_path / "feeds.db"))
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
async def test_poll_keeps_fatal_errors_visible(tmp_path):
    """FATAL endpoint errors are surfaced separately, not collapsed into one WARNING."""
    s = FeedsService(db_path=str(tmp_path / "feeds.db"), sites=["exame.com"])

    with patch(
        "app.services.feeds.httpx.AsyncClient",
        return_value=_mock_client_http_error(401),
    ):
        result = await s.poll()

    assert result.error is not None
    assert result.error.source == "feeds"
    assert result.error.severity == Severity.FATAL
    assert "401" in result.error.message


@pytest.mark.asyncio
async def test_poll_continues_when_one_site_blocked(tmp_path):
    """Cloudflare-blocked site degrades with a flag; service continues with others."""
    s = FeedsService(db_path=str(tmp_path / "feeds.db"), sites=["exame.com", "infomoney.com.br"])

    async def fake_fetch(site, feed_url):
        if site == "exame.com":
            return [], DataFlag(
                source="feeds", severity=Severity.WARNING, message="cloudflare block"
            )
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
    assert any("infomoney.com.br" in (a.site or "") for a in result.articles)


@pytest.mark.asyncio
async def test_poll_disabled_returns_distinguishing_flag(tmp_path):
    """FEEDS_ENABLED=false returns a flag, distinguishable from 'no news'."""
    import app.services.feeds as feeds_mod
    orig = feeds_mod.settings.FEEDS_ENABLED
    feeds_mod.settings.FEEDS_ENABLED = False
    try:
        s = FeedsService(db_path=str(tmp_path / "feeds.db"))
        result = await s.poll()
    finally:
        feeds_mod.settings.FEEDS_ENABLED = orig

    assert result.error is not None
    assert result.error.source == "feeds"
    assert "disabled" in result.error.message
    assert result.articles == []


@pytest.mark.asyncio
async def test_search_disabled_returns_distinguishing_flag(tmp_path):
    """FEEDS_ENABLED=false search returns a flag, distinguishable from 'no news'."""
    import app.services.feeds as feeds_mod
    orig = feeds_mod.settings.FEEDS_ENABLED
    feeds_mod.settings.FEEDS_ENABLED = False
    try:
        s = FeedsService(db_path=str(tmp_path / "feeds.db"))
        result = await s.search("PETR4")
    finally:
        feeds_mod.settings.FEEDS_ENABLED = orig

    assert result.error is not None
    assert result.error.source == "feeds"
    assert "disabled" in result.error.message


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
    assert len(r2.articles) == 3
    # AND no duplicate rows in SQLite
    with s._connect() as conn:
        count = conn.execute("SELECT COUNT(*) FROM feed_items").fetchone()[0]
    assert count == 3, f"expected 3 rows, got {count}"


@pytest.mark.asyncio
async def test_search_matches_ticker_locally(tmp_path):
    s = FeedsService(db_path=str(tmp_path / "feeds.db"))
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
    """Content has company name "vale" but NO "VALE3" ticker -> keyword match."""
    s = FeedsService(db_path=str(tmp_path / "feeds.db"))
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
    """ITUB4 ticker query matches company keyword 'Itaú' (NFC) without the ticker in content.

    Regression test for the Unicode NFD/NFC normalization bug: keywords are
    stored NFC, haystack is normalized NFC before comparison.
    """
    s = FeedsService(db_path=str(tmp_path / "feeds.db"))
    s._upsert_items([
        {"url": "https://exame.com/a", "title": "Ita\u00fa divulga resultado", "content": "banco Ita\u00fa lucro recorde", "date": "2026-12-21", "publisher": "Exame", "site": "exame.com"},
    ])
    result = await s.search("ITUB4")
    assert result.error is None
    assert len(result.articles) == 1
    assert result.articles[0].title == "Ita\u00fa divulga resultado"


# ---------------------------------------------------------------- matching precision

@pytest.mark.asyncio
async def test_word_boundary_prevents_substring_false_positive(tmp_path):
    """Query "vale" must NOT match "vale-transporte" or "equivalente"."""
    s = FeedsService(db_path=str(tmp_path / "feeds.db"))
    s._upsert_items([
        {"url": "https://exame.com/a", "title": "Empresa vale-transporte cresce", "content": "setor de transporte", "date": "2026-12-21", "publisher": "Exame", "site": "exame.com"},
        {"url": "https://exame.com/b", "title": "Produto equivalente", "content": "sem qualquer relacao", "date": "2026-12-21", "publisher": "Exame", "site": "exame.com"},
        {"url": "https://exame.com/c", "title": "Vale minério de ferro", "content": "VALE3 exporta", "date": "2026-12-21", "publisher": "Exame", "site": "exame.com"},
    ])
    result = await s.search("vale")
    assert result.error is None
    # Only the item with whole-word "Vale" should match (1 of 3)
    assert len(result.articles) == 1
    assert result.articles[0].title == "Vale minério de ferro"


@pytest.mark.asyncio
async def test_free_text_does_not_match_any_configured_ticker(tmp_path):
    """A free-text query must not return items for ANY configured ticker,
    only for the query term itself or tickers named in it."""
    s = FeedsService(db_path=str(tmp_path / "feeds.db"))
    s._upsert_items([
        {"url": "https://exame.com/a", "title": "PETR4 fecha em alta", "content": "Petrobras sobe", "date": "2026-12-21", "publisher": "Exame", "site": "exame.com"},
        {"url": "https://exame.com/b", "title": "Dolar fecha estable", "content": "cambio exterior", "date": "2026-12-21", "publisher": "Exame", "site": "exame.com"},
    ])
    # Query "dolar" should match only item b, NOT item a just because PETR4 is configured
    result = await s.search("dolar")
    assert result.error is None
    assert len(result.articles) == 1
    assert result.articles[0].title == "Dolar fecha estable"


@pytest.mark.asyncio
async def test_free_text_matches_named_ticker_and_company_keyword(tmp_path):
    """Free text "petrobras" matches items with PETR4 (named ticker) or "petrobras" keyword."""
    s = FeedsService(db_path=str(tmp_path / "feeds.db"))
    s._upsert_items([
        {"url": "https://exame.com/a", "title": "PETR4 petrobras resultado", "content": "petrobras lucro", "date": "2026-12-21", "publisher": "Exame", "site": "exame.com"},
        {"url": "https://exame.com/b", "title": "Outra empresa", "content": "sem relacao", "date": "2026-12-21", "publisher": "Exame", "site": "exame.com"},
    ])
    result = await s.search("petrobras")
    assert result.error is None
    assert len(result.articles) == 1
    assert result.articles[0].title == "PETR4 petrobras resultado"


@pytest.mark.asyncio
async def test_free_text_tokenizes_macro_query(tmp_path):
    """Free-text query is tokenized; a macro query matches items with any
    significant term (e.g. "macro" or "economia" or "brasil")."""
    s = FeedsService(db_path=str(tmp_path / "feeds.db"))
    s._upsert_items([
        {"url": "https://exame.com/a", "title": "PETR4 fecha em alta", "content": "notícias macro economia Brasil", "date": "2026-12-21", "publisher": "Exame", "site": "exame.com"},
        {"url": "https://exame.com/b", "title": "Outra empresa", "content": "sem qualquer relacao", "date": "2026-12-21", "publisher": "Exame", "site": "exame.com"},
    ])
    # Macro query: should match item a via "macro"/"economia"/"brasil"
    result = await s.search("notícias macro economia Brasil")
    assert result.error is None
    assert len(result.articles) == 1
    assert result.articles[0].title == "PETR4 fecha em alta"

    # Short stop words alone should not match anything
    result = await s.search("de da em os as a e")
    assert result.error is None
    assert len(result.articles) == 0


# ---------------------------------------------------------------- search bounds

@pytest.mark.asyncio
async def test_search_limit_defaults_to_ten(tmp_path):
    """search() defaults limit=10; more than 10 matches should be capped."""
    s = FeedsService(db_path=str(tmp_path / "feeds.db"))
    items = [
        {"url": f"https://exame.com/i{n}", "title": f"PETR4 item {n}", "content": "Petrobras", "date": "2026-12-21", "publisher": "Exame", "site": "exame.com"}
        for n in range(15)
    ]
    s._upsert_items(items)
    result = await s.search("PETR4")
    assert result.error is None
    assert len(result.articles) == 10


@pytest.mark.asyncio
async def test_search_limit_param_respected(tmp_path):
    """search(limit=3) returns at most 3 articles."""
    s = FeedsService(db_path=str(tmp_path / "feeds.db"))
    items = [
        {"url": f"https://exame.com/i{n}", "title": f"PETR4 item {n}", "content": "Petrobras", "date": "2026-12-21", "publisher": "Exame", "site": "exame.com"}
        for n in range(5)
    ]
    s._upsert_items(items)
    result = await s.search("PETR4", limit=3)
    assert result.error is None
    assert len(result.articles) == 3


@pytest.mark.asyncio
async def test_search_limit_applies_to_matched_not_load_window(tmp_path):
    """Regression: limit applies to matched results, not the load window.

    15 newer non-matching items + 5 older matching items. search("PETR4")
    must return the 5 matches even though none of the 10 newest items match.
    """
    from datetime import date, timedelta

    today = date(2026, 12, 21)
    s = FeedsService(db_path=str(tmp_path / "feeds.db"))

    # 15 newer non-matching items (recent dates, no PETR4)
    newer = [
        {
            "url": f"https://exame.com/new{n}",
            "title": f"Notícia geral {n}",
            "content": "sem relação com petroleiro",
            "date": (today - timedelta(days=n)).isoformat(),
            "publisher": "Exame",
            "site": "exame.com",
        }
        for n in range(15)
    ]
    # 5 older matching items (older dates, PETR4 in title)
    older = [
        {
            "url": f"https://exame.com/old{n}",
            "title": f"PETR4 item {n}",
            "content": "Petrobras",
            "date": (today - timedelta(days=20 + n)).isoformat(),
            "publisher": "Exame",
            "site": "exame.com",
        }
        for n in range(5)
    ]
    s._upsert_items(newer + older)

    # Default limit=10; all 5 matches should be returned (not 0)
    result = await s.search("PETR4")
    assert result.error is None
    assert len(result.articles) == 5
    titles = {a.title for a in result.articles}
    assert titles == {f"PETR4 item {n}" for n in range(5)}


@pytest.mark.asyncio
async def test_search_full_text_char_cap(tmp_path, monkeypatch):
    """Full text is capped at full_text_char_cap with truncation marker,
    exercised through real _fetch_full_text with mocked HTTP."""
    s = FeedsService(db_path=str(tmp_path / "feeds.db"))
    s.full_text_char_cap = 50
    s._upsert_items([
        {"url": "https://braziljournal.com/a", "title": "PETR4 sobe", "content": "Petrobras snippet", "date": "2026-12-21", "publisher": "BrazilJournal", "site": "braziljournal.com"},
    ])

    long_text = "A" * 200  # way over the cap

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

    with patch(
        "app.services.feeds.httpx.AsyncClient",
        return_value=_mock_client(long_text),
    ):
        result = await s.search("PETR4")
    assert result.error is None
    assert len(result.articles) == 1
    content = result.articles[0].content or ""
    assert content.endswith("[truncated]")
    assert len(content) <= 50 + len("[truncated]")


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
