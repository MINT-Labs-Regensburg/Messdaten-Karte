import uuid
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Query
from sqlalchemy import func, select

from app.deps import DB, Access
from app.errors import invalid
from app.models import Measurement, MeasurementValue
from app.schemas import MetricStats, ProjectStats, StatsBucket, StatsInterval

router = APIRouter(prefix="/projects/{project}/stats", tags=["Statistics"])


@router.get("", response_model=ProjectStats)
async def get_stats(
    access: Access,
    db: DB,
    metric: Annotated[list[uuid.UUID] | None, Query()] = None,
    from_: Annotated[datetime | None, Query(alias="from")] = None,
    to: datetime | None = None,
    include_hidden: bool = False,
    interval: StatsInterval = "day",
) -> ProjectStats:
    """Kennzahlen pro Messgröße und Verlauf in Zeitintervallen (UTC), per SQL aggregiert."""
    if include_hidden:
        access.require_moderator()
    if from_ and to and from_ >= to:
        raise invalid("invalid_time_range", "from must be before to", "from")
    by_id = {m.id: m for m in access.project.metrics}
    if metric:
        if any(i not in by_id for i in metric):
            raise invalid("unknown_metric", "Metric does not belong to this project", "metric")
        metrics = [by_id[i] for i in dict.fromkeys(metric)]
    else:
        metrics = list(access.project.metrics)

    value = MeasurementValue.value
    conds = [
        Measurement.project_id == access.project.id,
        MeasurementValue.metric_id.in_([m.id for m in metrics]),
    ]
    if not include_hidden:
        conds.append(Measurement.hidden.is_(False))
    if from_:
        conds.append(Measurement.measured_at >= from_)
    if to:
        conds.append(Measurement.measured_at < to)

    def base(*columns):
        return (
            select(MeasurementValue.metric_id, *columns)
            .join(Measurement, Measurement.id == MeasurementValue.measurement_id)
            .where(*conds)
        )

    totals = {
        row[0]: row[1:]
        for row in await db.execute(
            base(
                func.count(),
                func.min(value),
                func.max(value),
                func.avg(value),
                func.stddev_pop(value),
                func.min(Measurement.measured_at),
                func.max(Measurement.measured_at),
            ).group_by(MeasurementValue.metric_id)
        )
    }
    # date_trunc mit Zeitzone: Intervallgrenzen in UTC, unabhängig von der Session-Zeitzone
    bucket = func.date_trunc(interval, Measurement.measured_at, "UTC").label("bucket")
    series: dict[uuid.UUID, list[StatsBucket]] = {m.id: [] for m in metrics}
    rows = await db.execute(
        base(bucket, func.count(), func.min(value), func.max(value), func.avg(value))
        .group_by(MeasurementValue.metric_id, bucket)
        .order_by(bucket)
    )
    for metric_id, start, count, vmin, vmax, mean in rows:
        series[metric_id].append(
            StatsBucket(start=start, count=count, min=vmin, max=vmax, mean=float(mean))
        )

    out = []
    for m in metrics:
        count, vmin, vmax, mean, stddev, first, last = totals.get(
            m.id, (0, None, None, None, None, None, None)
        )
        out.append(
            MetricStats(
                metric_id=m.id,
                name=m.name,
                unit=m.unit,
                count=count,
                min=vmin,
                max=vmax,
                mean=None if mean is None else float(mean),
                stddev=None if stddev is None else float(stddev),
                first_at=first,
                last_at=last,
                series=series[m.id],
            )
        )
    return ProjectStats(from_=from_, to=to, interval=interval, metrics=out)
