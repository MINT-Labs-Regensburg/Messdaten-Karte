import pytest

from tests.test_measurements import make_token, values


def seed(api, owner, project):
    """Fünf Messungen an zwei Tagen (Temperatur), zwei davon mit Wohlbefinden."""
    sensor, _ = make_token(api, owner)
    rows = [
        ("2026-03-01T08:00:00Z", 10.0, 3),
        ("2026-03-01T20:30:00Z", 20.0, None),
        ("2026-03-02T00:00:00Z", 30.0, 7),
        ("2026-03-02T12:00:00Z", 40.0, None),
        ("2026-03-02T23:59:59Z", 50.0, None),
    ]
    ids = []
    for when, temp, mood in rows:
        r = api.measure(project, sensor, measured_at=when, values=values(project, temp, mood))
        assert r.status_code == 201, r.text
        ids.append(r.json()["id"])
    return ids


def by_name(body):
    return {m["name"]: m for m in body["metrics"]}


def test_stats_per_metric_and_daily_series(api, alice):
    p = api.project(alice)
    seed(api, alice, p)
    r = api.get(f"/projects/{p['id']}/stats")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["interval"] == "day" and body["from"] is None
    temp, mood = by_name(body)["Temperatur"], by_name(body)["Wohlbefinden"]
    assert temp["unit"] == "°C"
    assert (temp["count"], temp["min"], temp["max"], temp["mean"]) == (5, 10, 50, 30)
    assert temp["stddev"] == pytest.approx(14.1421, abs=1e-3)
    assert temp["first_at"].startswith("2026-03-01T08:00:00")
    assert temp["last_at"].startswith("2026-03-02T23:59:59")
    # Tagesgrenzen in UTC: 00:00:00 gehört zum neuen Tag, 23:59:59 noch zum alten
    assert [(b["start"][:10], b["count"], b["mean"]) for b in temp["series"]] == [
        ("2026-03-01", 2, 15),
        ("2026-03-02", 3, 40),
    ]
    assert (mood["count"], mood["min"], mood["max"]) == (2, 3, 7)


def test_stats_interval_metric_filter_and_time_range(api, alice):
    p = api.project(alice)
    seed(api, alice, p)
    temp_id = p["metrics"]["Temperatur"]["id"]
    r = api.get(
        f"/projects/{p['id']}/stats",
        params={
            "metric": temp_id,
            "interval": "hour",
            "from": "2026-03-01T12:00:00Z",
            "to": "2026-03-02T12:00:00Z",
        },
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert [m["name"] for m in body["metrics"]] == ["Temperatur"]
    temp = body["metrics"][0]
    # `to` ist exklusiv: 12:00 am 2. März zählt nicht mehr
    assert temp["count"] == 2
    assert [b["start"][:16] for b in temp["series"]] == ["2026-03-01T20:00", "2026-03-02T00:00"]
    assert body["from"].startswith("2026-03-01T12:00")


def test_stats_without_data_lists_metrics_with_zero_count(api, alice):
    p = api.project(alice)
    body = api.get(f"/projects/{p['id']}/stats").json()
    temp = by_name(body)["Temperatur"]
    assert temp["count"] == 0 and temp["min"] is None and temp["series"] == []


def test_stats_hidden_only_for_moderators(api, alice, bob):
    p = api.project(alice)
    ids = seed(api, alice, p)
    r = api.patch(f"/projects/{p['id']}/measurements/{ids[0]}", alice, json={"hidden": True})
    assert r.status_code == 200
    url = f"/projects/{p['id']}/stats"
    assert by_name(api.get(url).json())["Temperatur"]["count"] == 4
    params = {"include_hidden": "true"}
    assert by_name(api.get(url, alice, params=params).json())["Temperatur"]["count"] == 5
    assert api.get(url, bob, params=params).status_code == 403
    assert api.get(url, params=params).status_code == 401


def test_stats_validation(api, alice, bob):
    p = api.project(alice)
    other = api.project(bob)
    url = f"/projects/{p['id']}/stats"
    r = api.get(url, params={"metric": other["metrics"]["Temperatur"]["id"]})
    assert r.status_code == 422 and r.json()["code"] == "unknown_metric"
    r = api.get(url, params={"from": "2026-03-02T00:00:00Z", "to": "2026-03-01T00:00:00Z"})
    assert r.json()["code"] == "invalid_time_range"
    assert api.get(url, params={"interval": "minute"}).status_code == 422


def test_stats_access_and_token_scopes(api, alice, bob):
    private = api.project(alice, is_public=False)
    url = f"/projects/{private['id']}/stats"
    assert api.get(url).status_code == 404
    assert api.get(url, bob).status_code == 404
    sensor, _ = make_token(api, alice)
    r = api.get(url, sensor)
    assert r.status_code == 403 and r.json()["code"] == "insufficient_scope"
    full, _ = make_token(api, alice, scope="full")
    assert api.get(url, full).status_code == 200
    other = api.project(alice)
    bound, _ = make_token(api, alice, scope="full", project_id=other["id"])
    r = api.get(url, bound)
    assert r.status_code == 403 and r.json()["code"] == "token_project_mismatch"
