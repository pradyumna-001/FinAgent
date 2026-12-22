from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest

from app.services.tinysearch import (
    TinySearchArticle,
    TinySearchConfigError,
    TinySearchResult,
    TinySearchService,
)
from app.utils.flags import Severity


def _mock_client(response_json):
    mock_resp = MagicMock()
    mock_resp.json.return_value = response_json
    mock_resp.raise_for_status = MagicMock()
    mock_client = AsyncMock()
    mock_client.get.return_value = mock_resp
    mock_client.__aenter__.return_value = mock_client
    return mock_client


def _mock_client_raises(exc):
    mock_client = AsyncMock()
    mock_client.get.side_effect = exc
    mock_client.__aenter__.return_value = mock_client
    return mock_client


def _mock_client_http_error(status_code, error_body=None):
    mock_resp = MagicMock()
    mock_resp.status_code = status_code
    mock_resp.headers = {}
    mock_resp.json.return_value = error_body or {
        "error": {"code": str(status_code), "message": "upstream error"}
    }
    mock_resp.raise_for_status.side_effect = httpx.HTTPStatusError(
        "boom", request=MagicMock(), response=mock_resp
    )
    mock_client = AsyncMock()
    mock_client.get.return_value = mock_resp
    mock_client.__aenter__.return_value = mock_client
    return mock_client


@pytest.mark.asyncio
async def test_search_happy_path_returns_typed_articles():
    payload = {
        "results": [
            {
                "title": "Petrobras sobe",
                "snippet": "PETR4 fechou em alta",
                "url": "https://infomoney.com.br/petr4",
                "date": "2026-12-20",
                "publisher": "InfoMoney",
            }
        ]
    }
    s = TinySearchService(api_key="fake")
    with patch("app.services.tinysearch.httpx.AsyncClient", return_value=_mock_client(payload)):
        r = await s.search("PETR4 news Brazil", after_date="2026-11-20")
    assert r.error is None
    assert len(r.articles) == 1
    assert isinstance(r.articles[0], TinySearchArticle)
    assert r.articles[0] == TinySearchArticle(
        title="Petrobras sobe",
        content="PETR4 fechou em alta",
        url="https://infomoney.com.br/petr4",
        date="2026-12-20",
        publisher="InfoMoney",
    )


@pytest.mark.asyncio
async def test_search_empty_results_returns_empty_no_error():
    payload = {"results": []}
    s = TinySearchService(api_key="fake")
    with patch("app.services.tinysearch.httpx.AsyncClient", return_value=_mock_client(payload)):
        r = await s.search("slow news day")
    assert r.articles == []
    assert r.error is None


@pytest.mark.asyncio
async def test_search_http_401_returns_fatal_flag_with_request_id():
    s = TinySearchService(api_key="fake")
    with patch(
        "app.services.tinysearch.httpx.AsyncClient",
        return_value=_mock_client_http_error(
            401, {"error": {"code": "401", "message": "invalid key", "request_id": "req-abc"}}
        ),
    ):
        r = await s.search("PETR4 news Brazil")
    assert r.articles == []
    assert r.error is not None
    assert r.error.source == "tinysearch"
    assert r.error.severity == Severity.FATAL
    assert "401" in r.error.message
    assert "req-abc" in r.error.message


@pytest.mark.asyncio
async def test_search_http_403_returns_fatal_flag():
    s = TinySearchService(api_key="fake")
    with patch(
        "app.services.tinysearch.httpx.AsyncClient",
        return_value=_mock_client_http_error(403),
    ):
        r = await s.search("PETR4 news Brazil")
    assert r.error is not None
    assert r.error.severity == Severity.FATAL


@pytest.mark.asyncio
async def test_search_http_429_returns_warning_flag():
    s = TinySearchService(api_key="fake")
    with patch(
        "app.services.tinysearch.httpx.AsyncClient",
        return_value=_mock_client_http_error(429),
    ):
        r = await s.search("PETR4 news Brazil")
    assert r.error is not None
    assert r.error.severity == Severity.WARNING


@pytest.mark.asyncio
async def test_search_http_502_returns_warning_flag():
    s = TinySearchService(api_key="fake")
    with patch(
        "app.services.tinysearch.httpx.AsyncClient",
        return_value=_mock_client_http_error(502),
    ):
        r = await s.search("PETR4 news Brazil")
    assert r.error is not None
    assert r.error.severity == Severity.WARNING


@pytest.mark.asyncio
async def test_search_http_400_invalid_input_returns_fatal_no_retry():
    s = TinySearchService(api_key="fake")
    with patch(
        "app.services.tinysearch.httpx.AsyncClient",
        return_value=_mock_client_http_error(
            400, {"error": {"code": "INVALID_INPUT", "message": "cannot combine"}}
        ),
    ):
        r = await s.search("PETR4 news Brazil")
    assert r.error is not None
    assert r.error.severity == Severity.FATAL


@pytest.mark.asyncio
async def test_search_network_error_returns_warning_flag():
    s = TinySearchService(api_key="fake")
    with patch(
        "app.services.tinysearch.httpx.AsyncClient",
        return_value=_mock_client_raises(httpx.ConnectError("network down")),
    ):
        r = await s.search("PETR4 news Brazil")
    assert r.articles == []
    assert r.error is not None
    assert r.error.source == "tinysearch"
    assert r.error.severity == Severity.WARNING
    assert "network down" in r.error.message


@pytest.mark.asyncio
async def test_search_sends_page_zero_no_limit_no_recency_minutes():
    s = TinySearchService(api_key="fake")
    with patch(
        "app.services.tinysearch.httpx.AsyncClient", return_value=_mock_client({"results": []})
    ) as mock_client_cls:
        mock_client = mock_client_cls.return_value
        await s.search("PETR4 news Brazil", after_date="2026-11-20", page=0)
        call_kwargs = mock_client.get.call_args.kwargs
        params = call_kwargs["params"]
    assert params["page"] == 0
    assert "limit" not in params
    assert "count" not in params
    assert "recency_minutes" not in params
    assert params["after_date"] == "2026-11-20"
    assert params["domain_type"] == "news"
    assert params["location"] == "BR"
    assert params["query"] == "PETR4 news Brazil"


@pytest.mark.asyncio
async def test_search_uses_x_api_key_header():
    s = TinySearchService(api_key="secret-key")
    with patch(
        "app.services.tinysearch.httpx.AsyncClient", return_value=_mock_client({"results": []})
    ) as mock_client_cls:
        mock_client = mock_client_cls.return_value
        await s.search("q")
        headers = mock_client.get.call_args.kwargs["headers"]
    assert headers["X-API-Key"] == "secret-key"


def test_init_missing_key_raises_config_error():
    with pytest.raises(TinySearchConfigError):
        TinySearchService(api_key="")


def test_init_explicit_key_does_not_read_settings():
    s = TinySearchService(api_key="explicit")
    assert s.api_key == "explicit"
    assert s.timeout == 10.0


def test_result_immutable():
    r = TinySearchResult(articles=[], error=None)
    with pytest.raises(Exception):
        r.articles = []
