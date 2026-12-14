"""Tests for terminalq.providers.coingecko with mocked HTTP."""

from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest

from terminalq.providers import coingecko


@pytest.fixture(autouse=True)
def _isolated(tmp_cache_dir, monkeypatch):
    monkeypatch.setattr(coingecko._rate_limiter, "acquire", AsyncMock())


def _client(json_data=None, status=200, exc=None):
    calls = []

    async def get(url, params=None, timeout=None):
        calls.append((url, params))
        if exc:
            raise exc
        resp = MagicMock()
        resp.json.return_value = json_data
        resp.raise_for_status = MagicMock()
        if status >= 400:
            resp.status_code = status
            resp.raise_for_status.side_effect = httpx.HTTPStatusError("err", request=MagicMock(), response=resp)
        return resp

    client = AsyncMock()
    client.get = get
    client.__aenter__ = AsyncMock(return_value=client)
    client.__aexit__ = AsyncMock(return_value=False)
    return client, calls


COIN = {
    "name": "Bitcoin",
    "market_cap_rank": 1,
    "market_data": {
        "current_price": {"usd": 100000.0},
        "market_cap": {"usd": 2.0e12},
        "total_volume": {"usd": 5.0e10},
        "high_24h": {"usd": 101000.0},
        "low_24h": {"usd": 98000.0},
        "price_change_24h": 1500.0,
        "price_change_percentage_24h": 1.52,
        "price_change_percentage_7d": -2.1,
        "price_change_percentage_30d": 8.4,
        "circulating_supply": 19.8e6,
        "total_supply": 21e6,
        "ath": {"usd": 110000.0},
        "ath_change_percentage": {"usd": -9.09},
    },
}


def test_resolve_id():
    assert coingecko._resolve_id("btc") == "bitcoin"
    assert coingecko._resolve_id("AVAX") == "avalanche-2"
    assert coingecko._resolve_id("Some-Coin") == "some-coin"


async def test_quote_parses_market_data():
    client, calls = _client(COIN)
    with patch("terminalq.providers.coingecko.httpx.AsyncClient", return_value=client):
        q = await coingecko.get_crypto_quote("btc")
    assert calls[0][0].endswith("/coins/bitcoin")
    assert q["symbol"] == "BTC" and q["name"] == "Bitcoin"
    assert q["current_price"] == 100000.0
    assert q["price_change_pct_24h"] == 1.52
    assert q["ath_change_pct"] == -9.09
    assert q["source"] == "coingecko"


async def test_quote_is_cached():
    client, calls = _client(COIN)
    with patch("terminalq.providers.coingecko.httpx.AsyncClient", return_value=client):
        await coingecko.get_crypto_quote("BTC")
        await coingecko.get_crypto_quote("BTC")
    assert len(calls) == 1


@pytest.mark.parametrize(
    "kwargs, error",
    [
        ({"status": 429}, "HTTP 429"),
        ({"exc": httpx.ConnectTimeout("t")}, "Request timed out"),
        ({"exc": httpx.ConnectError("c")}, "Connection failed"),
    ],
)
async def test_quote_errors_become_error_dicts(kwargs, error):
    client, _ = _client({}, **kwargs)
    with patch("terminalq.providers.coingecko.httpx.AsyncClient", return_value=client):
        q = await coingecko.get_crypto_quote("ETH")
    assert q == {"symbol": "ETH", "error": error, "source": "coingecko"}


MARKETS = [
    {"id": "bitcoin", "name": "Bitcoin", "current_price": 100000.0, "price_change_percentage_7d_in_currency": -2.1},
    {"id": "ethereum", "name": "Ethereum", "current_price": 4000.0, "price_change_percentage_7d_in_currency": 3.3},
]


async def test_batch_preserves_order_and_reports_missing():
    client, calls = _client(MARKETS)
    with patch("terminalq.providers.coingecko.httpx.AsyncClient", return_value=client):
        out = await coingecko.get_crypto_batch(["ETH", "NOPE", "BTC"])
    assert len(calls) == 1  # one /coins/markets request for all
    assert calls[0][1]["ids"] == "ethereum,nope,bitcoin"
    assert [q["symbol"] for q in out] == ["ETH", "NOPE", "BTC"]
    assert out[0]["current_price"] == 4000.0 and out[0]["price_change_pct_7d"] == 3.3
    assert "error" in out[1]
    assert out[2]["current_price"] == 100000.0


async def test_batch_uses_cache_for_known_symbols():
    client, calls = _client(MARKETS)
    with patch("terminalq.providers.coingecko.httpx.AsyncClient", return_value=client):
        await coingecko.get_crypto_batch(["BTC", "ETH"])
        out = await coingecko.get_crypto_batch(["BTC", "ETH"])
    assert len(calls) == 1
    assert out[1]["name"] == "Ethereum"


async def test_batch_http_error_marks_all_uncached():
    client, _ = _client([], status=500)
    with patch("terminalq.providers.coingecko.httpx.AsyncClient", return_value=client):
        out = await coingecko.get_crypto_batch(["BTC", "SOL"])
    assert all(q["error"] == "HTTP 500" for q in out)
