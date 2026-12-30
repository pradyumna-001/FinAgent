"""Unit tests for the InfoMoney wp-json service (issue #202 last resort).
HTTP is mocked; no network (CI offline)."""

from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest

from app.services.infomoney import InfoMoneyService, mentions_terms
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


def _mock_client_http_error(status_code):
    mock_resp = MagicMock()
    mock_resp.status_code = status_code
    mock_resp.raise_for_status.side_effect = httpx.HTTPStatusError(
        "boom", request=MagicMock(), response=mock_resp
    )
    mock_client = AsyncMock()
    mock_client.get.return_value = mock_resp
    mock_client.__aenter__.return_value = mock_client
    return mock_client


def _post(title, excerpt, link, date="2026-12-20T10:00:00"):
    return {
        "title": {"rendered": title},
        "excerpt": {"rendered": excerpt},
        "link": link,
        "date": date,
    }


@pytest.mark.asyncio
async def test_search_mention_first_and_strips_html():
    payload = [
        _post("Mercado hoje", "<p>bolsa em alta</p>", "https://infomoney.com.br/1"),
        _post(
            "Petrobras &amp; PETR4 sobem",
            "<p>Petrobras anunciou dividendos</p>",
            "https://infomoney.com.br/2",
        ),
        _post("Outra empresa", "<p>sem mencao</p>", "https://infomoney.com.br/3"),
    ]
    client = _mock_client(payload)
    with patch("app.services.infomoney.httpx.AsyncClient", return_value=client):
        result = await InfoMoneyService().search(
            "Petrobras PETR4",
            ticker="PETR4",
            company_name="Petrobras",
            after_date="2026-11-24",
        )

    assert result.error is None
    assert [a.url for a in result.articles] == [
        "https://infomoney.com.br/2",
        "https://infomoney.com.br/1",
        "https://infomoney.com.br/3",
    ]
    assert result.articles[0].title == "Petrobras & PETR4 sobem"
    assert result.articles[0].content == "Petrobras anunciou dividendos"
    assert result.articles[0].date == "2026-12-20T10:00:00"
    # wp-json search term is the company name; after_date becomes `after`.
    params = client.get.await_args.kwargs["params"]
    assert params["search"] == "Petrobras"
    assert params["after"] == "2026-11-24T00:00:00"


@pytest.mark.asyncio
async def test_search_http_403_is_fatal_flag_not_raise():
    with patch(
        "app.services.infomoney.httpx.AsyncClient",
        return_value=_mock_client_http_error(403),
    ):
        result = await InfoMoneyService().search("Petrobras", ticker="PETR4")

    assert result.articles == []
    assert result.error is not None
    assert result.error.source == "infomoney"
    assert result.error.severity == Severity.FATAL


@pytest.mark.asyncio
async def test_search_http_503_is_warning_flag():
    with patch(
        "app.services.infomoney.httpx.AsyncClient",
        return_value=_mock_client_http_error(503),
    ):
        result = await InfoMoneyService().search("Petrobras", ticker="PETR4")

    assert result.error is not None
    assert result.error.severity == Severity.WARNING


@pytest.mark.asyncio
async def test_search_connect_error_never_raises():
    with patch(
        "app.services.infomoney.httpx.AsyncClient",
        return_value=_mock_client_raises(httpx.ConnectError("network down")),
    ):
        result = await InfoMoneyService().search("Petrobras", ticker="PETR4")

    assert result.articles == []
    assert result.error is not None
    assert result.error.source == "infomoney"
    assert result.error.severity == Severity.WARNING


@pytest.mark.asyncio
async def test_search_disabled_returns_distinguishing_flag():
    with patch("app.services.infomoney.settings.INFOMONEY_ENABLED", False):
        result = await InfoMoneyService().search("Petrobras", ticker="PETR4")

    assert result.articles == []
    assert result.error is not None
    assert "INFOMONEY_ENABLED=false" in result.error.message


@pytest.mark.asyncio
async def test_search_non_list_payload_is_empty_not_error():
    with patch(
        "app.services.infomoney.httpx.AsyncClient",
        return_value=_mock_client({"code": "rest_no_route"}),
    ):
        result = await InfoMoneyService().search("Petrobras", ticker="PETR4")

    assert result.articles == []
    assert result.error is None


def test_mentions_terms_whole_word():
    assert mentions_terms("Vale lucra", "", ["vale"])
    assert not mentions_terms("vale-transporte sobe", "", ["vale"])
    assert not mentions_terms("valor equivalente", "", ["vale"])
    assert mentions_terms("Itaú Unibanco", "", ["itaú"])


@pytest.mark.asyncio
async def test_search_non_string_rendered_does_not_raise():
    payload = [
        {
            "title": {"rendered": 123},
            "excerpt": {"rendered": ["not", "a", "string"]},
            "link": 456,
            "date": None,
        },
        _post(
            "Petrobras sobe",
            "<p>PETR4 em alta</p>",
            "https://infomoney.com.br/ok",
        ),
    ]
    with patch(
        "app.services.infomoney.httpx.AsyncClient",
        return_value=_mock_client(payload),
    ):
        result = await InfoMoneyService().search(
            "Petrobras PETR4", ticker="PETR4", company_name="Petrobras"
        )

    assert result.error is None
    assert len(result.articles) == 2
    # Mention-first puts the well-formed post first; malformed fields are
    # coerced to None instead of raising during parsing.
    assert result.articles[0].url == "https://infomoney.com.br/ok"
    malformed = result.articles[1]
    assert malformed.title is None
    assert malformed.content is None
    assert malformed.url is None
    assert malformed.date is None
