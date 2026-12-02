"""Teile des MCP-Servers ohne Backend (gemockter HTTP-Client).

Die Werkzeuge gegen die echte App testet `backend/tests/test_mcp_server.py`.
"""

import httpx
import pytest
from mcp import Client

from messdaten_mcp.client import ApiCallError, ApiClient, Config, ConfigError
from messdaten_mcp.server import build_server, main

pytestmark = pytest.mark.anyio
ENV = {"MESSDATEN_URL": "https://karte.example.org", "MESSDATEN_TOKEN": "mdk_test"}


@pytest.fixture
def anyio_backend():
    return "asyncio"


def test_config_from_env():
    config = Config.from_env(ENV)
    assert config.api_url == "https://karte.example.org/api"
    assert Config.from_env({**ENV, "MESSDATEN_URL": "http://h/api/"}).api_url == "http://h/api"
    assert Config.from_env({**ENV, "MESSDATEN_TIMEOUT": "5"}).timeout_s == 5
    with pytest.raises(ConfigError, match="MESSDATEN_URL"):
        Config.from_env({"MESSDATEN_TOKEN": "x"})
    with pytest.raises(ConfigError, match="MESSDATEN_TOKEN"):
        Config.from_env({"MESSDATEN_URL": "http://h", "MESSDATEN_TOKEN": " "})
    with pytest.raises(ConfigError, match="MESSDATEN_TIMEOUT"):
        Config.from_env({**ENV, "MESSDATEN_TIMEOUT": "bald"})


def test_main_exits_with_message_without_config(monkeypatch):
    monkeypatch.delenv("MESSDATEN_URL", raising=False)
    monkeypatch.delenv("MESSDATEN_TOKEN", raising=False)
    with pytest.raises(SystemExit, match="MESSDATEN_URL is not set"):
        main([])


def client_with(handler) -> ApiClient:
    return ApiClient(Config.from_env(ENV), transport=httpx.MockTransport(handler))


async def test_sends_bearer_token_and_drops_empty_params():
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"ok": True})

    api = client_with(handler)
    assert await api.get("/projects", scope="mine", cursor=None) == {"ok": True}
    assert seen[0].headers["authorization"] == "Bearer mdk_test"
    assert str(seen[0].url) == "https://karte.example.org/api/projects?scope=mine"


async def test_error_with_details_and_hint():
    body = {
        "code": "validation_error",
        "message": "Invalid input",
        "details": [{"field": "radius_m", "code": "greater_than_equal", "message": "too small"}],
    }
    api = client_with(lambda r: httpx.Response(422, json=body))
    with pytest.raises(ApiCallError) as err:
        await api.get("/x")
    assert err.value.describe() == (
        "API error 422 `validation_error`: Invalid input\n"
        "- `greater_than_equal` (field `radius_m`): too small"
    )

    scope = {"code": "insufficient_scope", "message": "API token scope is not sufficient"}
    api = client_with(lambda r: httpx.Response(403, json=scope))
    with pytest.raises(ApiCallError) as err:
        await api.get("/x")
    assert err.value.describe().endswith("needs the scope `full`.")


async def test_non_json_error_and_unreachable_server():
    api = client_with(lambda r: httpx.Response(502, text="<html>Bad Gateway</html>"))
    with pytest.raises(ApiCallError) as err:
        await api.get("/x")
    assert (err.value.status, err.value.code) == (502, "http_error")

    def refuse(request):
        raise httpx.ConnectError("connection refused")

    with pytest.raises(ApiCallError) as err:
        await client_with(refuse).get("/x")
    assert err.value.code == "connection_failed" and "karte.example.org" in err.value.message
    assert err.value.describe().startswith("Connection error `connection_failed`")


async def test_list_measurements_reads_pages_until_enough_matches():
    """Die Filter laufen im MCP-Server: er liest weiter, bis genug Treffer da sind."""

    def item(i: int, value: float) -> dict:
        return {
            "id": str(i),
            "source": "user",
            "note": None,
            "author_name": None,
            "values": [{"metric_id": "t", "value": value}],
        }

    pages = {
        None: ([item(1, 1), item(2, 2)], "c1"),
        "c1": ([item(3, 30), item(4, 4)], "c2"),
        "c2": ([item(5, 50), item(6, 60)], "c3"),
        "c3": ([item(7, 70)], None),
    }
    cursors = []

    def handler(request: httpx.Request) -> httpx.Response:
        cursor = request.url.params.get("cursor")
        cursors.append(cursor)
        items, nxt = pages[cursor]
        return httpx.Response(200, json={"items": items, "next_cursor": nxt})

    async with Client(build_server(client_with(handler))) as mcp:
        result = await mcp.call_tool(
            "list_measurements",
            {"project": "p", "metric_id": "t", "min_value": 10, "limit": 2},
        )
    data = result.structured_content
    assert [i["id"] for i in data["items"]] == ["3", "5", "6"]
    assert (data["scanned"], data["next_cursor"]) == (6, "c3")
    assert cursors == [None, "c1", "c2"]
