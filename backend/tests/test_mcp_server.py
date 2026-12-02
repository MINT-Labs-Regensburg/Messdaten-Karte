"""Werkzeuge des MCP-Servers (../mcp-server) gegen die echte App.

Der MCP-Server spricht eine zweite App-Instanz über httpx/ASGI an (wie ein weiterer Worker,
gleiche Test-Datenbank und Test-Redis). Die Benutzer und Tokens legt die synchrone `api` an.
"""

import csv
import io
import json
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from typing import Any

import anyio
import httpx
import pytest
from mcp import Client
from messdaten_mcp.client import ApiClient, Config
from messdaten_mcp.server import build_server

from app.main import create_app
from tests.conftest import CENTER, make_settings
from tests.test_live import connect
from tests.test_measurements import make_token

pytestmark = pytest.mark.anyio

LAT, LON = CENTER["lat"], CENTER["lon"]
METRICS = [
    {"name": "Temperatur", "unit": "°C", "type": "number", "min": -30, "max": 50},
    {"name": "Wohlbefinden", "type": "scale", "min": 1, "max": 10},
]


class Mcp:
    """MCP-Client mit Komfortmethoden; `call` erwartet Erfolg, `fail` einen Werkzeugfehler."""

    def __init__(self, client: Client):
        self.client = client

    async def raw(self, tool: str, **args: Any):
        return await self.client.call_tool(tool, args)

    async def call(self, tool: str, **args: Any) -> Any:
        result = await self.raw(tool, **args)
        assert not result.is_error, result.content[0].text
        if result.structured_content is not None:
            return result.structured_content.get("result", result.structured_content)
        return result.content[0].text

    async def fail(self, tool: str, **args: Any) -> str:
        result = await self.raw(tool, **args)
        assert result.is_error, result
        return result.content[0].text


@pytest.fixture
def mcp_for(db) -> Callable[[str], Any]:
    """`async with mcp_for(token) as mcp:` – MCP-Server mit diesem API-Token."""

    @asynccontextmanager
    async def factory(token: str) -> AsyncIterator[Mcp]:
        app = create_app(make_settings())
        async with app.router.lifespan_context(app):
            api = ApiClient(
                Config("https://testserver", token), transport=httpx.ASGITransport(app=app)
            )
            async with Client(build_server(api)) as client:
                yield Mcp(client)
            await api.aclose()

    return factory


@pytest.fixture
def full_token(api, alice) -> str:
    return make_token(api, alice, scope="full")[0].bearer


async def new_project(mcp: Mcp, **overrides: Any) -> dict[str, Any]:
    args: dict[str, Any] = {
        "name": "Stadtpark",
        "center_lat": LAT,
        "center_lon": LON,
        "radius_m": 500,
        "metrics": METRICS,
        "is_public": True,
    }
    args.update(overrides)
    created = await mcp.call("create_project", **args)
    detail = await mcp.call("get_project", project=created["id"])
    detail["m"] = {m["name"]: m["id"] for m in detail["metrics"]}
    return detail


def temp(project: dict[str, Any], value: float) -> list[dict[str, Any]]:
    return [{"metric_id": project["m"]["Temperatur"], "value": value}]


# ---------------------------------------------------------------- Werkzeuge


async def test_tool_list_marks_destructive_tools(mcp_for, full_token):
    async with mcp_for(full_token) as mcp:
        tools = {t.name: t for t in (await mcp.client.list_tools()).tools}
    destructive = {n for n, t in tools.items() if t.annotations and t.annotations.destructive_hint}
    assert destructive == {"archive_project", "delete_metric", "delete_measurement"}
    for name in destructive:
        assert tools[name].description.startswith("DESTRUCTIVE")
    assert "author names" in tools["archive_project"].description
    assert tools["get_statistics"].annotations.read_only_hint


# ----------------------------------------------------------------- Projekte


async def test_project_lifecycle(mcp_for, full_token, api, alice):
    async with mcp_for(full_token) as mcp:
        p = await new_project(mcp, slug="stadtpark")
        assert p["my_role"] == "owner" and set(p["m"]) == {"Temperatur", "Wohlbefinden"}

        listed = await mcp.call("list_projects")
        assert [x["slug"] for x in listed["items"]] == ["stadtpark"]

        updated = await mcp.call(
            "update_project", project="stadtpark", name="Park Nord", radius_m=800
        )
        assert (updated["name"], updated["radius_m"]) == ("Park Nord", 800)
        # Änderungen über MCP sind dieselben wie über die API
        assert api.get("/projects/stadtpark", alice).json()["name"] == "Park Nord"

        metric = await mcp.call(
            "create_metric",
            project="stadtpark",
            metric={"name": "Lärm", "unit": "dB", "type": "number", "min": 0, "max": 140},
        )
        changed = await mcp.call(
            "update_metric", project="stadtpark", metric_id=metric["id"], max=120
        )
        assert changed["max"] == 120
        names = [m["name"] for m in await mcp.call("list_metrics", project="stadtpark")]
        assert names == ["Temperatur", "Wohlbefinden", "Lärm"]


async def test_archive_removes_author_names_irreversibly(mcp_for, full_token):
    async with mcp_for(full_token) as mcp:
        p = await new_project(mcp)
        m = await mcp.call(
            "create_measurement",
            project=p["id"],
            lat=LAT,
            lon=LON,
            values=temp(p, 20),
            author_name="Mario",
        )
        assert m["author_name"] == "Mario"

        assert (await mcp.call("archive_project", project=p["id"]))["archived"] is True
        error = await mcp.fail(
            "create_measurement", project=p["id"], lat=LAT, lon=LON, values=temp(p, 21)
        )
        assert "`project_archived`" in error and "unarchive" in error
        archived = await mcp.call("list_projects", archived=True)
        assert [x["id"] for x in archived["items"]] == [p["id"]]

        await mcp.call("unarchive_project", project=p["id"])
        items = (await mcp.call("list_measurements", project=p["id"]))["items"]
        assert [i["author_name"] for i in items] == [None]


# ----------------------------------------------------------------- Messungen


async def test_measurements_crud_hide_and_delete(mcp_for, full_token, api):
    async with mcp_for(full_token) as mcp:
        p = await new_project(mcp)
        m = await mcp.call(
            "create_measurement",
            project=p["id"],
            lat=LAT,
            lon=LON,
            values=temp(p, 20),
            measured_at="2026-05-01T10:00:00Z",
            note="Bank am Teich",
        )
        assert m["source"] == "api_token" and m["measured_at"].startswith("2026-05-01T10:00")

        changed = await mcp.call(
            "update_measurement",
            project=p["id"],
            measurement_id=m["id"],
            values=[*temp(p, 22.5), {"metric_id": p["m"]["Wohlbefinden"], "value": 8}],
        )
        assert sorted(v["value"] for v in changed["values"]) == [8, 22.5]
        assert changed["note"] == "Bank am Teich"  # nicht übergeben = unverändert

        await mcp.call(
            "set_measurement_hidden", project=p["id"], measurement_id=m["id"], hidden=True
        )
        assert (await mcp.call("list_measurements", project=p["id"]))["items"] == []
        assert api.get(f"/projects/{p['id']}/measurements").json()["items"] == []
        hidden = await mcp.call("list_measurements", project=p["id"], include_hidden=True)
        assert [i["hidden"] for i in hidden["items"]] == [True]

        await mcp.call("delete_measurement", project=p["id"], measurement_id=m["id"])
        all_items = await mcp.call("list_measurements", project=p["id"], include_hidden=True)
        assert all_items["items"] == []
        error = await mcp.fail("delete_measurement", project=p["id"], measurement_id=m["id"])
        assert "404 `measurement_not_found`" in error


async def test_list_measurements_time_range_filters_and_paging(mcp_for, full_token):
    async with mcp_for(full_token) as mcp:
        p = await new_project(mcp)
        for day, value in enumerate([5, 15, 25, 35, 45], start=1):
            await mcp.call(
                "create_measurement",
                project=p["id"],
                lat=LAT,
                lon=LON,
                values=temp(p, value),
                measured_at=f"2026-05-0{day}T12:00:00Z",
                note="schattig" if value < 20 else None,
            )

        def values(page):
            return [i["values"][0]["value"] for i in page["items"]]

        ranged = await mcp.call(
            "list_measurements",
            project=p["id"],
            time_from="2026-05-02T00:00:00Z",
            time_to="2026-05-04T12:00:00Z",
        )
        assert values(ranged) == [15, 25]

        warm = await mcp.call(
            "list_measurements",
            project=p["id"],
            metric_id=p["m"]["Temperatur"],
            min_value=20,
            max_value=40,
        )
        assert values(warm) == [25, 35]
        shade = await mcp.call("list_measurements", project=p["id"], text="SCHATTIG")
        assert values(shade) == [5, 15]
        none = await mcp.call(
            "list_measurements", project=p["id"], metric_id=p["m"]["Wohlbefinden"]
        )
        assert none["items"] == [] and none["scanned"] == 5

        first = await mcp.call("list_measurements", project=p["id"], limit=2)
        assert values(first) == [5, 15] and first["next_cursor"]
        rest = await mcp.call(
            "list_measurements", project=p["id"], limit=10, cursor=first["next_cursor"]
        )
        assert values(rest) == [25, 35, 45] and rest["next_cursor"] is None


async def test_delete_metric_removes_values_and_empty_measurements(mcp_for, full_token):
    async with mcp_for(full_token) as mcp:
        p = await new_project(mcp)
        mood = {"metric_id": p["m"]["Wohlbefinden"], "value": 5}
        only_temp = await mcp.call(
            "create_measurement", project=p["id"], lat=LAT, lon=LON, values=temp(p, 10)
        )
        both = await mcp.call(
            "create_measurement", project=p["id"], lat=LAT, lon=LON, values=[*temp(p, 11), mood]
        )
        await mcp.call("delete_metric", project=p["id"], metric_id=p["m"]["Temperatur"])
        items = (await mcp.call("list_measurements", project=p["id"]))["items"]
        assert [i["id"] for i in items] == [both["id"]] and only_temp["id"] != both["id"]
        assert items[0]["values"] == [mood]


async def test_measurement_created_via_mcp_reaches_websocket(mcp_for, full_token, api):
    """Live-Ereignisse gelten unverändert: Die zweite App-Instanz verteilt über Redis."""
    async with mcp_for(full_token) as mcp:
        p = await new_project(mcp)
        with connect(api, p) as ws:
            m = await mcp.call(
                "create_measurement", project=p["id"], lat=LAT, lon=LON, values=temp(p, 20)
            )
            with anyio.fail_after(5):
                event = await anyio.to_thread.run_sync(ws.receive_json)
    assert event["type"] == "measurement.created" and event["measurement"]["id"] == m["id"]


# --------------------------------------------------------------- Validierung


async def test_validation_errors_are_passed_on_with_code(mcp_for, full_token):
    async with mcp_for(full_token) as mcp:
        p = await new_project(mcp)
        far = await mcp.fail(
            "create_measurement", project=p["id"], lat=LAT + 0.1, lon=LON, values=temp(p, 20)
        )
        assert "API error 422 `point_outside_circle` (field `lat`)" in far
        hot = await mcp.fail(
            "create_measurement", project=p["id"], lat=LAT, lon=LON, values=temp(p, 99)
        )
        assert "422 `value_out_of_range` (field `values.0.value`)" in hot
        scale = await mcp.fail(
            "create_measurement",
            project=p["id"],
            lat=LAT,
            lon=LON,
            values=[{"metric_id": p["m"]["Wohlbefinden"], "value": 2.5}],
        )
        assert "`value_not_integer`" in scale
        future = await mcp.fail(
            "create_measurement",
            project=p["id"],
            lat=LAT,
            lon=LON,
            values=temp(p, 20),
            measured_at="2999-01-01T00:00:00Z",
        )
        assert "`measured_at_in_future`" in future

        big = await mcp.fail("update_project", project=p["id"], radius_m=10_000_000)
        assert "`radius_too_large`" in big
        await mcp.call(
            "create_measurement", project=p["id"], lat=LAT, lon=LON + 0.004, values=temp(p, 20)
        )
        shrink = await mcp.fail("update_project", project=p["id"], radius_m=100)
        assert "409 `measurements_outside_circle`" in shrink
        bounds = await mcp.fail(
            "update_metric", project=p["id"], metric_id=p["m"]["Temperatur"], max=10
        )
        assert "`values_out_of_range`" in bounds

        bad_range = await mcp.fail(
            "create_metric",
            project=p["id"],
            metric={"name": "X", "type": "number", "min": 5, "max": 1},
        )
        assert "422 `validation_error`" in bad_range and "min must be smaller" in bad_range
        taken = await mcp.fail(
            "create_metric",
            project=p["id"],
            metric={"name": "temperatur", "type": "number", "min": 0, "max": 1},
        )
        assert "`metric_name_taken`" in taken

        # Prüfungen im MCP-Server selbst, bevor die API gefragt wird
        assert "together" in await mcp.fail("update_project", project=p["id"], center_lat=LAT)
        assert "Nothing to change" in await mcp.fail("update_project", project=p["id"])
        assert "need metric_id" in await mcp.fail("list_measurements", project=p["id"], min_value=1)
        missing = await mcp.fail("get_project", project="gibt-es-nicht")
        assert "404 `project_not_found`" in missing


# ------------------------------------------------ Berechtigungen und Scopes


async def test_token_scopes_and_project_binding(mcp_for, api, alice):
    own = api.project(alice, name="Eigenes")
    other = api.project(alice, name="Anderes")

    sensor = make_token(api, alice)[0].bearer  # measurements:write
    async with mcp_for(sensor) as mcp:
        error = await mcp.fail("list_projects")
        assert "403 `insufficient_scope`" in error and "scope `full`" in error
        assert "`insufficient_scope`" in await mcp.fail("get_project", project=own["id"])

    bound = make_token(api, alice, scope="full", project_id=own["id"])[0].bearer
    async with mcp_for(bound) as mcp:
        assert (await mcp.call("get_project", project=own["id"]))["name"] == "Eigenes"
        await mcp.call("update_project", project=own["id"], description="ok")
        mismatch = await mcp.fail("get_project", project=other["id"])
        assert "403 `token_project_mismatch`" in mismatch and "different project" in mismatch
        assert "`token_project_restricted`" in await mcp.fail("list_projects")
        create = await mcp.fail(
            "create_project", name="X", center_lat=LAT, center_lon=LON, radius_m=100, metrics=[]
        )
        assert "`token_project_restricted`" in create

    async with mcp_for("mdk_ungueltig") as mcp:
        error = await mcp.fail("list_projects", scope="public")
        assert "401 `invalid_token`" in error and "revoked or expired" in error


async def test_permissions_follow_the_token_owner(mcp_for, api, alice, bob, admin):
    public = api.project(alice, name="Öffentlich", is_public=True, is_editable=False)
    private = api.project(alice, name="Privat", is_public=False)
    m = api.measure(public, alice).json()

    async with mcp_for(make_token(api, bob, scope="full")[0].bearer) as mcp:
        # Fremdes öffentliches Projekt: lesen ja, ändern nein
        assert (await mcp.call("get_project", project=public["id"]))["my_role"] is None
        assert (await mcp.call("get_statistics", project=public["id"]))["metrics"]
        assert "403 `forbidden`" in await mcp.fail(
            "update_project", project=public["id"], name="Übernommen"
        )
        assert "403" in await mcp.fail(
            "set_measurement_hidden", project=public["id"], measurement_id=m["id"], hidden=True
        )
        assert "403" in await mcp.fail(
            "delete_measurement", project=public["id"], measurement_id=m["id"]
        )
        assert "403 `forbidden`" in await mcp.fail("archive_project", project=public["id"])
        assert "`project_not_editable`" in await mcp.fail(
            "create_measurement",
            project=public["id"],
            lat=LAT,
            lon=LON,
            values=[{"metric_id": public["metrics"]["Temperatur"]["id"], "value": 1}],
        )
        assert "403" in await mcp.fail(
            "list_measurements", project=public["id"], include_hidden=True
        )
        # Private Projekte existieren für Außenstehende nicht
        assert "404 `project_not_found`" in await mcp.fail("get_project", project=private["id"])
        assert "403" in await mcp.fail("list_projects", scope="all")

    async with mcp_for(make_token(api, admin, scope="full")[0].bearer) as mcp:
        assert (await mcp.call("get_project", project=private["id"]))["name"] == "Privat"
        everything = await mcp.call("list_projects", scope="all")
        assert {x["name"] for x in everything["items"]} == {"Öffentlich", "Privat"}
        await mcp.call(
            "set_measurement_hidden", project=public["id"], measurement_id=m["id"], hidden=True
        )


# ---------------------------------------------------------------- Auswertung


async def seed_points(mcp: Mcp, p: dict[str, Any]) -> None:
    points = [(0, 0, 10), (0.003, 0, 20), (-0.002, 0.002, 15), (0, -0.004, 30), (0.001, 0.003, 25)]
    for i, (dlat, dlon, value) in enumerate(points):
        await mcp.call(
            "create_measurement",
            project=p["id"],
            lat=LAT + dlat,
            lon=LON + dlon,
            values=temp(p, value),
            measured_at=f"2026-05-0{1 + i // 3}T08:00:0{i}Z",
        )


async def test_statistics(mcp_for, full_token):
    async with mcp_for(full_token) as mcp:
        p = await new_project(mcp)
        await seed_points(mcp, p)
        stats = await mcp.call("get_statistics", project=p["id"], metric_ids=[p["m"]["Temperatur"]])
        (t,) = stats["metrics"]
        assert (t["count"], t["min"], t["max"], t["mean"]) == (5, 10, 30, 20)
        assert [(b["start"][:10], b["count"]) for b in t["series"]] == [
            ("2026-05-01", 3),
            ("2026-05-02", 2),
        ]
        monthly = await mcp.call("get_statistics", project=p["id"], interval="month")
        assert {m["name"]: len(m["series"]) for m in monthly["metrics"]} == {
            "Temperatur": 1,
            "Wohlbefinden": 0,
        }
        error = await mcp.fail("get_statistics", project=p["id"], interval="minute")
        assert "interval" in error


async def test_heatmap_summary_and_insufficient_data(mcp_for, full_token):
    async with mcp_for(full_token) as mcp:
        p = await new_project(mcp)
        metric = p["m"]["Temperatur"]
        await mcp.call("create_measurement", project=p["id"], lat=LAT, lon=LON, values=temp(p, 5))
        few = await mcp.call("get_heatmap", project=p["id"], metric_id=metric)
        assert few["status"] == "insufficient_data" and "summary" not in few

        await seed_points(mcp, p)
        heat = await mcp.call("get_heatmap", project=p["id"], metric_id=metric, resolution=20)
        assert heat["status"] == "ok" and heat["point_count"] == 5
        assert "grid" not in heat
        summary = heat["summary"]
        low, high = heat["value_range"]["min"], heat["value_range"]["max"]
        assert low <= summary["coldspot"]["value"] < summary["hotspot"]["value"] <= high
        assert summary["coldspot"]["value"] <= summary["grid_mean"] <= summary["hotspot"]["value"]
        # Der wärmste Punkt (30) liegt rund 290 m westlich der Mitte, der Hotspot also auch
        assert summary["hotspot"]["lon"] < LON - 0.002
        b = heat["bounds"]
        assert b["south"] < summary["hotspot"]["lat"] < b["north"]

        full = await mcp.call(
            "get_heatmap", project=p["id"], metric_id=metric, resolution=10, include_grid=True
        )
        assert full["grid"]["rows"] == 10 and len(full["grid"]["values"]) == 10
        unknown = await mcp.fail("get_heatmap", project=p["id"], metric_id=p["id"])
        assert "`unknown_metric`" in unknown


# -------------------------------------------------------------------- Export


async def test_exports(mcp_for, full_token, tmp_path):
    async with mcp_for(full_token) as mcp:
        p = await new_project(mcp)
        await seed_points(mcp, p)

        text = await mcp.call("export_measurements", project=p["id"], format="csv")
        rows = list(csv.reader(io.StringIO(text)))
        assert rows[0][:4] == ["id", "measured_at", "lat", "lon"] and len(rows) == 6

        geo = json.loads(
            await mcp.call(
                "export_measurements",
                project=p["id"],
                format="geojson",
                time_from="2026-05-02T00:00:00Z",
            )
        )
        assert geo["type"] == "FeatureCollection" and len(geo["features"]) == 2

        target = tmp_path / "out" / "park.csv"
        saved = await mcp.call(
            "export_measurements", project=p["id"], format="csv", output_path=str(target)
        )
        assert saved["saved_to"] == str(target) and target.read_bytes().startswith(b"id,")
        again = await mcp.fail(
            "export_measurements", project=p["id"], format="csv", output_path=str(target)
        )
        assert "already exists" in again
        await mcp.call(
            "export_measurements",
            project=p["id"],
            format="geojson",
            output_path=str(target),
            overwrite=True,
        )
        assert target.read_bytes().startswith(b'{"type"')

        metric = p["m"]["Temperatur"]
        svg = await mcp.call("export_map_image", project=p["id"], metric_id=metric, format="svg")
        assert "<svg" in svg[:500]
        png = await mcp.raw("export_map_image", project=p["id"], metric_id=metric, width_px=300)
        assert not png.is_error and png.content[0].type == "image"
        assert png.content[0].mime_type == "image/png"
        basemap = await mcp.fail(
            "export_map_image", project=p["id"], metric_id=metric, format="svg", basemap="osm"
        )
        assert "`basemap_not_supported`" in basemap
