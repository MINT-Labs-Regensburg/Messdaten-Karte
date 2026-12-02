"""MCP-Server für die Messdaten Karte.

Alle Werkzeuge rufen die REST-API mit dem konfigurierten API-Token auf; Berechtigungen,
Validierung, Limits und Live-Ereignisse gelten damit unverändert. Die Werkzeugbeschreibungen
sind englisch, weil sie sich an das Sprachmodell richten.
"""

import argparse
import sys
from collections.abc import Awaitable
from datetime import datetime
from pathlib import Path
from typing import Annotated, Any, Literal

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.mcpserver.utilities.types import Image
from mcp.types import ToolAnnotations
from pydantic import BaseModel, Field

from messdaten_mcp.client import ApiCallError, ApiClient, Config, ConfigError

INSTRUCTIONS = """\
Tools for "Messdaten Karte", a web app where people collect location-based measurements
(temperature, humidity, well-being, ...) inside the circular area of a project and view them
as an interpolated heatmap (ordinary kriging).

Concepts:
- A project has a center (lat/lon), a radius in metres and a list of metrics. Projects are
  addressed by UUID or slug (`project` argument).
- A metric has a type (`number` or `scale` with integer values), a unit and min/max bounds.
  Measurements reference metrics by `metric_id` (UUID from get_project or list_metrics).
- A measurement is a point inside the project circle with one or more metric values.
- Times are ISO 8601; without a time zone they are read as UTC. Time ranges include
  `time_from` and exclude `time_to`.

All calls run with the rights of the user who owns the configured API token: members and admins
may edit a project and its measurements, others may only read public projects. Errors carry a
machine-readable code such as `point_outside_circle` or `value_out_of_range`; fix the input
instead of retrying unchanged. Tools marked DESTRUCTIVE cannot be undone: confirm with the user
before calling them.
"""

ProjectRef = Annotated[str, Field(description="Project UUID or slug")]
MetricId = Annotated[str, Field(description="Metric UUID (see get_project or list_metrics)")]
MeasurementId = Annotated[str, Field(description="Measurement UUID")]
TimeFrom = Annotated[
    datetime | None, Field(description="Start of the time range (ISO 8601, inclusive)")
]
TimeTo = Annotated[
    datetime | None, Field(description="End of the time range (ISO 8601, exclusive)")
]
ColorScaleName = Literal["viridis", "plasma", "coolwarm", "rdylgn", "rdylgn_r", "custom"]

READ = ToolAnnotations(readOnlyHint=True, openWorldHint=False)
WRITE = ToolAnnotations(readOnlyHint=False, destructiveHint=False, openWorldHint=False)
IDEMPOTENT = ToolAnnotations(
    readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=False
)
DESTRUCTIVE = ToolAnnotations(readOnlyHint=False, destructiveHint=True, openWorldHint=False)


class ColorStop(BaseModel):
    at: float = Field(ge=0, le=1, description="Position on the scale from 0 to 1")
    color: str = Field(description="Hex color such as #1a9850")


class MetricSpec(BaseModel):
    name: str = Field(description="Unique name within the project, e.g. 'Temperature'")
    type: Literal["number", "scale"] = Field(
        description="`number` for measured values, `scale` for integer ratings such as 1-10"
    )
    min: float = Field(description="Smallest allowed value")
    max: float = Field(description="Largest allowed value (must be greater than min)")
    unit: str | None = Field(default=None, description="Unit such as °C or %")
    color_scale: ColorScaleName = Field(default="viridis", description="Heatmap color scale")
    color_stops: list[ColorStop] | None = Field(
        default=None, description="Only for color_scale `custom`: at least two stops"
    )

    def to_api(self) -> dict[str, Any]:
        scale: dict[str, Any] = {"name": self.color_scale}
        if self.color_stops is not None:
            scale["stops"] = [s.model_dump() for s in self.color_stops]
        body = self.model_dump(exclude={"color_scale", "color_stops"})
        return {**body, "color_scale": scale}


class Value(BaseModel):
    metric_id: str = Field(description="Metric UUID")
    value: float = Field(description="Value within the metric's min/max bounds")


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


def _set(**fields: Any) -> dict[str, Any]:
    """Nur gesetzte Felder (PATCH-Semantik)."""
    return {k: v for k, v in fields.items() if v is not None}


async def _call[T](coro: Awaitable[T]) -> T:
    """API-Fehler als ToolError, damit das Modell Code und Meldung lesen kann."""
    try:
        return await coro
    except ApiCallError as exc:
        raise ToolError(exc.describe()) from exc


def _write_file(path: str, data: bytes, overwrite: bool) -> dict[str, Any]:
    target = Path(path).expanduser()
    if target.exists() and not overwrite:
        raise ToolError(f"{target} already exists; pass overwrite=true to replace it")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)
    return {"saved_to": str(target.resolve()), "bytes": len(data)}


def _summarize_heatmap(result: dict[str, Any], include_grid: bool) -> dict[str, Any]:
    """Gitter auf Hotspot, Coldspot und Mittelwert verdichten (das volle Gitter ist groß)."""
    grid = result.pop("grid", None)
    if not grid:
        return result
    b, n_rows, n_cols = result["bounds"], grid["rows"], grid["cols"]

    def center(i: int, j: int) -> dict[str, float]:
        lat = b["north"] - (i + 0.5) / n_rows * (b["north"] - b["south"])
        lon = b["west"] + (j + 0.5) / n_cols * (b["east"] - b["west"])
        return {"lat": round(lat, 6), "lon": round(lon, 6)}

    cells = [
        (v, i, j)
        for i, row in enumerate(grid["values"])
        for j, v in enumerate(row)
        if v is not None
    ]
    if cells:
        hot, cold = max(cells), min(cells)
        result["summary"] = {
            "hotspot": {"value": hot[0], **center(hot[1], hot[2])},
            "coldspot": {"value": cold[0], **center(cold[1], cold[2])},
            "grid_mean": round(sum(c[0] for c in cells) / len(cells), 4),
            "cells_inside_circle": len(cells),
        }
    if include_grid:
        result["grid"] = grid
    return result


def _matches(
    m: dict[str, Any],
    metric_id: str | None,
    min_value: float | None,
    max_value: float | None,
    source: str | None,
    text: str | None,
) -> bool:
    if source and m["source"] != source:
        return False
    if text:
        haystack = f"{m.get('note') or ''} {m.get('author_name') or ''}".lower()
        if text.lower() not in haystack:
            return False
    if metric_id is None:
        return True
    value = next((v["value"] for v in m["values"] if v["metric_id"] == metric_id), None)
    if value is None:
        return False
    return (min_value is None or value >= min_value) and (max_value is None or value <= max_value)


def build_server(api: ApiClient) -> MCPServer:
    mcp = MCPServer("messdaten-karte", instructions=INSTRUCTIONS, version="0.1.0")

    # ------------------------------------------------------------------ Projekte

    @mcp.tool(annotations=READ)
    async def list_projects(
        scope: Annotated[
            Literal["mine", "public", "all"],
            Field(
                description="`mine` = projects you are a member of, `public` = public projects "
                "plus yours, `all` = every project (admins only)"
            ),
        ] = "mine",
        archived: Annotated[bool, Field(description="List archived instead of active")] = False,
        limit: Annotated[int, Field(ge=1, le=1000)] = 100,
        offset: Annotated[int, Field(ge=0)] = 0,
    ) -> dict[str, Any]:
        """List projects with their measurement count and your role (`owner`, `editor` or null).

        Needs an API token that is not bound to a single project."""
        params = {"scope": scope, "archived": archived, "limit": limit, "offset": offset}
        return await _call(api.get("/projects", **params))

    @mcp.tool(annotations=READ)
    async def get_project(project: ProjectRef) -> dict[str, Any]:
        """Get one project with its metrics (IDs, units, bounds) and the time of the first and
        last measurement. Call this first to learn the metric IDs."""
        return await _call(api.get(f"/projects/{project}"))

    @mcp.tool(annotations=WRITE)
    async def create_project(
        name: Annotated[str, Field(min_length=1, max_length=100)],
        center_lat: Annotated[float, Field(ge=-90, le=90, description="Latitude of the center")],
        center_lon: Annotated[float, Field(ge=-180, le=180, description="Longitude of the center")],
        radius_m: Annotated[int, Field(ge=1, description="Radius of the area in metres")],
        metrics: Annotated[
            list[MetricSpec], Field(description="Metrics to record; more can be added later")
        ],
        description: str | None = None,
        slug: Annotated[
            str | None,
            Field(description="URL name (a-z, 0-9, -); derived from the name if omitted"),
        ] = None,
        is_public: Annotated[bool, Field(description="Anyone may view the map")] = False,
        is_editable: Annotated[
            bool, Field(description="If public: anyone, even anonymous, may add measurements")
        ] = False,
    ) -> dict[str, Any]:
        """Create a project; the token owner becomes its owner. Needs an API token that is not
        bound to a single project. The server caps the radius (error `radius_too_large`)."""
        body = _set(
            name=name,
            description=description,
            slug=slug,
            center={"lat": center_lat, "lon": center_lon},
            radius_m=radius_m,
            is_public=is_public,
            is_editable=is_editable,
            metrics=[m.to_api() for m in metrics],
        )
        return await _call(api.send("POST", "/projects", body))

    @mcp.tool(annotations=IDEMPOTENT)
    async def update_project(
        project: ProjectRef,
        name: Annotated[str | None, Field(min_length=1, max_length=100)] = None,
        slug: str | None = None,
        description: str | None = None,
        center_lat: Annotated[
            float | None, Field(ge=-90, le=90, description="Give together with center_lon")
        ] = None,
        center_lon: Annotated[
            float | None, Field(ge=-180, le=180, description="Give together with center_lat")
        ] = None,
        radius_m: Annotated[int | None, Field(ge=1)] = None,
        is_public: bool | None = None,
        is_editable: bool | None = None,
    ) -> dict[str, Any]:
        """Change project settings; omitted fields stay unchanged. Moving or shrinking the circle
        fails with `measurements_outside_circle` if existing measurements would lie outside."""
        if (center_lat is None) != (center_lon is None):
            raise ToolError("center_lat and center_lon must be given together")
        body = _set(
            name=name,
            slug=slug,
            description=description,
            radius_m=radius_m,
            is_public=is_public,
            is_editable=is_editable,
        )
        if center_lat is not None:
            body["center"] = {"lat": center_lat, "lon": center_lon}
        if not body:
            raise ToolError("Nothing to change: give at least one field")
        return await _call(api.send("PATCH", f"/projects/{project}", body))

    @mcp.tool(annotations=DESTRUCTIVE)
    async def archive_project(project: ProjectRef) -> dict[str, Any]:
        """DESTRUCTIVE, partly irreversible: archive a project. The project becomes read-only
        and the author names of ALL its measurements are deleted permanently (privacy); they
        do not come back when the project is unarchived. Measurements and values are kept.
        Confirm with the user first."""
        await _call(api.send("PUT", f"/projects/{project}/archive"))
        return {"archived": True, "project": project, "author_names_removed": True}

    @mcp.tool(annotations=IDEMPOTENT)
    async def unarchive_project(project: ProjectRef) -> dict[str, Any]:
        """Make an archived project editable again (author names removed on archiving stay
        removed)."""
        await _call(api.send("DELETE", f"/projects/{project}/archive"))
        return {"archived": False, "project": project}

    # ---------------------------------------------------------------- Messgrößen

    @mcp.tool(annotations=READ)
    async def list_metrics(project: ProjectRef) -> list[dict[str, Any]]:
        """List the metrics of a project (ID, name, unit, type, min/max, color scale)."""
        return await _call(api.get(f"/projects/{project}/metrics"))

    @mcp.tool(annotations=WRITE)
    async def create_metric(project: ProjectRef, metric: MetricSpec) -> dict[str, Any]:
        """Add a metric to a project (members and admins). Names must be unique per project."""
        return await _call(api.send("POST", f"/projects/{project}/metrics", metric.to_api()))

    @mcp.tool(annotations=IDEMPOTENT)
    async def update_metric(
        project: ProjectRef,
        metric_id: MetricId,
        name: str | None = None,
        unit: str | None = None,
        min: float | None = None,
        max: float | None = None,
        color_scale: ColorScaleName | None = None,
        color_stops: list[ColorStop] | None = None,
        position: Annotated[int | None, Field(ge=0, description="Sort order")] = None,
    ) -> dict[str, Any]:
        """Change a metric; omitted fields stay unchanged. The type cannot change. New bounds
        fail with `values_out_of_range` if existing values lie outside them."""
        body = _set(name=name, unit=unit, min=min, max=max, position=position)
        if color_scale is not None:
            body["color_scale"] = _set(
                name=color_scale,
                stops=[s.model_dump() for s in color_stops] if color_stops else None,
            )
        if not body:
            raise ToolError("Nothing to change: give at least one field")
        return await _call(api.send("PATCH", f"/projects/{project}/metrics/{metric_id}", body))

    @mcp.tool(annotations=DESTRUCTIVE)
    async def delete_metric(project: ProjectRef, metric_id: MetricId) -> dict[str, Any]:
        """DESTRUCTIVE, irreversible: delete a metric together with ALL its values. Measurements
        that would have no value left are deleted as well. Confirm with the user first."""
        await _call(api.send("DELETE", f"/projects/{project}/metrics/{metric_id}"))
        return {"deleted": True, "metric_id": metric_id}

    # ----------------------------------------------------------------- Messungen

    @mcp.tool(annotations=READ)
    async def list_measurements(
        project: ProjectRef,
        time_from: TimeFrom = None,
        time_to: TimeTo = None,
        metric_id: Annotated[
            str | None, Field(description="Only measurements with a value for this metric")
        ] = None,
        min_value: Annotated[
            float | None, Field(description="With metric_id: value >= min_value")
        ] = None,
        max_value: Annotated[
            float | None, Field(description="With metric_id: value <= max_value")
        ] = None,
        source: Annotated[
            Literal["anonymous", "user", "api_token"] | None,
            Field(description="Only measurements entered this way"),
        ] = None,
        text: Annotated[
            str | None, Field(description="Case-insensitive search in note and author name")
        ] = None,
        include_hidden: Annotated[
            bool, Field(description="Include hidden measurements (members and admins only)")
        ] = False,
        limit: Annotated[int, Field(ge=1, le=1000, description="Page size")] = 100,
        cursor: Annotated[
            str | None, Field(description="`next_cursor` of the previous call to continue")
        ] = None,
    ) -> dict[str, Any]:
        """List measurements, oldest first, with time range and filters.

        The server filters by time; the other filters are applied to the pages read. A call
        returns at least `limit` matches unless the data runs out, and `next_cursor` continues
        after the last page read (null = no more data). For counts, min/max/mean and trends use
        get_statistics instead of paging through everything."""
        if (min_value is not None or max_value is not None) and metric_id is None:
            raise ToolError("min_value/max_value need metric_id")
        items: list[dict[str, Any]] = []
        scanned = 0
        while True:
            page = await _call(
                api.get(
                    f"/projects/{project}/measurements",
                    **{
                        "from": _iso(time_from),
                        "to": _iso(time_to),
                        "include_hidden": include_hidden,
                        "limit": limit,
                        "cursor": cursor,
                    },
                )
            )
            scanned += len(page["items"])
            items += [
                m
                for m in page["items"]
                if _matches(m, metric_id, min_value, max_value, source, text)
            ]
            cursor = page.get("next_cursor")
            if cursor is None or len(items) >= limit:
                break
        return {"items": items, "count": len(items), "scanned": scanned, "next_cursor": cursor}

    @mcp.tool(annotations=WRITE)
    async def create_measurement(
        project: ProjectRef,
        lat: Annotated[float, Field(ge=-90, le=90)],
        lon: Annotated[float, Field(ge=-180, le=180)],
        values: Annotated[list[Value], Field(min_length=1, description="One value per metric")],
        measured_at: Annotated[
            datetime | None,
            Field(description="Time of the measurement (not in the future); default: now"),
        ] = None,
        note: Annotated[str | None, Field(max_length=500)] = None,
        author_name: Annotated[
            str | None, Field(max_length=40, description="Optional display name")
        ] = None,
    ) -> dict[str, Any]:
        """Add a measurement. The point must lie inside the project circle and each value
        within its metric's bounds (`scale` metrics need integers). Archived projects and full
        projects (`measurement_limit_reached`) reject new measurements."""
        body = _set(
            lat=lat,
            lon=lon,
            values=[v.model_dump() for v in values],
            measured_at=_iso(measured_at),
            note=note,
            author_name=author_name,
        )
        return await _call(api.send("POST", f"/projects/{project}/measurements", body))

    @mcp.tool(annotations=IDEMPOTENT)
    async def update_measurement(
        project: ProjectRef,
        measurement_id: MeasurementId,
        values: Annotated[
            list[Value] | None,
            Field(description="Replaces ALL values of the measurement; omit to keep them"),
        ] = None,
        note: Annotated[str | None, Field(max_length=500)] = None,
        author_name: Annotated[str | None, Field(max_length=40)] = None,
    ) -> dict[str, Any]:
        """Change values, note or author name of a measurement; omitted fields stay unchanged.
        Position and time cannot change. Members and admins may change any measurement, other
        users only their own. To hide a measurement use set_measurement_hidden."""
        body = _set(
            values=[v.model_dump() for v in values] if values is not None else None,
            note=note,
            author_name=author_name,
        )
        if not body:
            raise ToolError("Nothing to change: give values, note or author_name")
        path = f"/projects/{project}/measurements/{measurement_id}"
        return await _call(api.send("PATCH", path, body))

    @mcp.tool(annotations=IDEMPOTENT)
    async def set_measurement_hidden(
        project: ProjectRef,
        measurement_id: MeasurementId,
        hidden: Annotated[bool, Field(description="true = hide, false = show again")],
    ) -> dict[str, Any]:
        """Hide a measurement (e.g. an outlier or spam) or show it again; reversible. Hidden
        measurements are excluded from the map, heatmap, statistics and exports, and only
        members and admins can see them. Members and admins only."""
        path = f"/projects/{project}/measurements/{measurement_id}"
        return await _call(api.send("PATCH", path, {"hidden": hidden}))

    @mcp.tool(annotations=DESTRUCTIVE)
    async def delete_measurement(project: ProjectRef, measurement_id: MeasurementId) -> dict:
        """DESTRUCTIVE, irreversible: delete a measurement permanently. Prefer
        set_measurement_hidden if it might be needed later. Confirm with the user first."""
        path = f"/projects/{project}/measurements/{measurement_id}"
        await _call(api.send("DELETE", path))
        return {"deleted": True, "measurement_id": measurement_id}

    # ---------------------------------------------------------------- Auswertung

    @mcp.tool(annotations=READ)
    async def get_statistics(
        project: ProjectRef,
        metric_ids: Annotated[
            list[str] | None, Field(description="Restrict to these metrics; default: all")
        ] = None,
        time_from: TimeFrom = None,
        time_to: TimeTo = None,
        interval: Annotated[
            Literal["hour", "day", "week", "month"],
            Field(description="Bucket size of the time series (UTC)"),
        ] = "day",
        include_hidden: Annotated[
            bool, Field(description="Include hidden measurements (members and admins only)")
        ] = False,
    ) -> dict[str, Any]:
        """Statistics per metric: count, min, max, mean, standard deviation, first/last time,
        and a time series with count/min/max/mean per interval (empty intervals are left out)."""
        params = {
            "metric": metric_ids,
            "from": _iso(time_from),
            "to": _iso(time_to),
            "interval": interval,
            "include_hidden": include_hidden,
        }
        return await _call(api.get(f"/projects/{project}/stats", **params))

    @mcp.tool(annotations=READ)
    async def get_heatmap(
        project: ProjectRef,
        metric_id: MetricId,
        time_from: TimeFrom = None,
        time_to: TimeTo = None,
        resolution: Annotated[
            int, Field(ge=10, le=200, description="Grid cells across the diameter")
        ] = 40,
        bounds: Annotated[
            Literal["auto", "metric"],
            Field(description="`auto` = clip to measured min/max, `metric` = metric bounds"),
        ] = "auto",
        include_grid: Annotated[
            bool, Field(description="Also return the full grid (large: resolution² cells)")
        ] = False,
    ) -> dict[str, Any]:
        """Interpolated heatmap (ordinary kriging, IDW fallback) of one metric.

        Returns `status` (`ok`, `insufficient_data` with fewer than 4 distinct points, or
        `failed`), the method used, point count, value range, the bounding box and a summary
        with hotspot and coldspot (value and lat/lon of the grid cell) and the grid mean.
        Grid rows run north to south, columns west to east; cells outside the circle are null."""
        params = {
            "metric": metric_id,
            "from": _iso(time_from),
            "to": _iso(time_to),
            "resolution": resolution,
            "bounds": bounds,
        }
        result = await _call(api.get(f"/projects/{project}/heatmap", **params))
        return _summarize_heatmap(result, include_grid)

    # -------------------------------------------------------------------- Export

    def _select(metric_ids, time_from, time_to, include_hidden, include_notes_and_names):
        return _set(
            metric_ids=metric_ids,
            **{"from": _iso(time_from)},
            to=_iso(time_to),
            include_hidden=include_hidden,
            include_notes_and_names=include_notes_and_names,
        )

    async def _export(project: str, body: dict[str, Any]) -> bytes:
        response = await _call(api.request("POST", f"/projects/{project}/exports", json=body))
        return response.content

    @mcp.tool(annotations=READ)
    async def export_measurements(
        project: ProjectRef,
        format: Literal["csv", "geojson"],
        metric_ids: Annotated[
            list[str] | None, Field(description="Columns/values to include; default: all")
        ] = None,
        time_from: TimeFrom = None,
        time_to: TimeTo = None,
        include_hidden: Annotated[bool, Field(description="Members and admins only")] = False,
        include_notes_and_names: Annotated[
            bool, Field(description="Add note and author name")
        ] = False,
        output_path: Annotated[
            str | None,
            Field(
                description="Save to this file on the machine running the MCP server instead "
                "of returning the content"
            ),
        ] = None,
        overwrite: bool = False,
    ) -> str | dict[str, Any]:
        """Export measurements as CSV or GeoJSON. Returns the file content, or saves it to
        `output_path` and returns the path (better for large projects)."""
        select = _select(metric_ids, time_from, time_to, include_hidden, include_notes_and_names)
        data = await _export(project, {"format": format, "select": select})
        if output_path:
            return _write_file(output_path, data, overwrite)
        return data.decode()

    @mcp.tool(annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=True))
    async def export_map_image(
        project: ProjectRef,
        metric_id: MetricId,
        format: Literal["png", "jpeg", "svg"] = "png",
        basemap: Annotated[
            Literal["none", "osm", "satellite"],
            Field(description="Map background (PNG/JPEG only); loaded from OSM/Esri tiles"),
        ] = "none",
        width_px: Annotated[int | None, Field(ge=100, le=8000)] = None,
        height_px: Annotated[int | None, Field(ge=100, le=8000)] = None,
        time_from: TimeFrom = None,
        time_to: TimeTo = None,
        show_points: bool = True,
        show_legend: bool = True,
        output_path: Annotated[
            str | None,
            Field(description="Save to this file on the machine running the MCP server"),
        ] = None,
        overwrite: bool = False,
    ) -> Image | str | dict[str, Any]:
        """Render the heatmap of one metric as an image with points, legend and time range.
        PNG/JPEG are returned as an image, SVG as text, unless `output_path` is given."""
        body = {
            "format": format,
            "select": _select(None, time_from, time_to, False, False),
            "image": _set(
                metric_id=metric_id,
                basemap=basemap,
                width_px=width_px,
                height_px=height_px,
                show_points=show_points,
                show_legend=show_legend,
            ),
        }
        data = await _export(project, body)
        if output_path:
            return _write_file(output_path, data, overwrite)
        if format == "svg":
            return data.decode()
        return Image(data=data, format=format)

    return mcp


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        prog="messdaten-mcp",
        description="MCP server for Messdaten Karte. Configuration: MESSDATEN_URL, "
        "MESSDATEN_TOKEN (API token with scope `full`), optional MESSDATEN_TIMEOUT.",
    )
    parser.add_argument("--transport", choices=["stdio", "http"], default="stdio")
    parser.add_argument(
        "--host",
        default="127.0.0.1",
        help="HTTP only. Everyone who can reach the server acts with the configured token, "
        "so keep the default unless the port is protected otherwise.",
    )
    parser.add_argument("--port", type=int, default=8765, help="HTTP only")
    args = parser.parse_args(argv)
    try:
        config = Config.from_env()
    except ConfigError as exc:
        sys.exit(f"messdaten-mcp: {exc}")
    server = build_server(ApiClient(config))
    if args.transport == "http":
        server.run("streamable-http", host=args.host, port=args.port)
    else:
        server.run()


if __name__ == "__main__":
    main()
