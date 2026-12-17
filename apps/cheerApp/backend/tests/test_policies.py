"""Action-type policies: per event type (admin) and per fan (app setting)."""
import os
import uuid

os.environ.update({"CHEERAPP_ENV": "test", "CHEERAPP_JWT_SECRET": "test-secret-0123456789abcdef0123456789abcdef"})

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import delete  # noqa: E402

from app import auth  # noqa: E402
from app.db import SessionLocal  # noqa: E402
from app.db_models import EventTypePolicyORM  # noqa: E402
from app.main import app  # noqa: E402


@pytest.fixture(scope="module")
def admin():
    auth.reset_settings_for_tests()
    app.dependency_overrides[auth.require_admin] = lambda: None
    with TestClient(app) as c:
        c.portal.call(_reset)
        yield c
        c.portal.call(_reset)
    app.dependency_overrides.clear()


async def _reset():
    async with SessionLocal() as s:
        await s.execute(delete(EventTypePolicyORM))
        await s.commit()


def _setup(c, event_type):
    sfx = uuid.uuid4().hex[:8]
    client = c.post("/clients", json={"name": "Policy Test", "clientType": "theater"}).json()["clientId"]
    play = c.post("/plays", json={"clientId": client, "name": "Mixed", "actions": [
        {"id": "p", "offsetMs": 0, "durationMs": 500, "type": "screen_paint", "params": {"hex": "#FF0000"}, "zones": ["ALL"]},
        {"id": "f", "offsetMs": 500, "durationMs": 500, "type": "flash", "params": {"frequencyHz": 4}, "zones": ["ALL"]},
    ]}).json()["playId"]
    paint_only = c.post("/plays", json={"clientId": client, "name": "Paint", "actions": [
        {"id": "p", "offsetMs": 0, "durationMs": 500, "type": "screen_paint", "params": {"hex": "#FF0000"}, "zones": ["ALL"]},
    ]}).json()["playId"]
    ev = c.post("/events", json={"eventId": f"pol_{sfx}", "clientId": client, "eventType": event_type, "name": "P",
                                 "venue": "V", "startTimeUtc": "2030-01-01T20:00:00Z"}).json()["eventId"]
    return ev, play, paint_only


def test_defaults_and_scheduling_blocked(admin):
    pols = {p["eventType"]: p for p in admin.get("/event-types").json()}
    assert "flash" not in pols["opera"]["allowedActionTypes"] and pols["opera"]["isDefault"]
    assert len(pols["concert"]["allowedActionTypes"]) == 5
    ev, mixed, paint = _setup(admin, "opera")
    r = admin.post(f"/events/{ev}/plays", json={"playId": mixed, "startAtUtc": "2030-01-01T20:00:00Z"})
    assert r.status_code == 422 and "flash" in r.text
    assert admin.post(f"/events/{ev}/plays", json={"playId": paint, "startAtUtc": "2030-01-01T20:00:00Z"}).status_code == 201
    # editing the scheduled play to add flash is refused too
    p = admin.get(f"/plays/{paint}").json()
    p["actions"].append({"id": "f", "offsetMs": 500, "durationMs": 500, "type": "flash", "params": {}, "zones": ["ALL"]})
    assert admin.put(f"/plays/{paint}", json=p).status_code == 422


def test_policy_change_filters_program(admin):
    ev, mixed, _ = _setup(admin, "concert")
    assert admin.post(f"/events/{ev}/plays", json={"playId": mixed, "startAtUtc": "2030-01-01T20:00:00Z"}).status_code == 201
    types = lambda: [a["type"] for a in admin.get(f"/events/{ev}/program").json()["plays"][0]["play"]["actions"]]  # noqa: E731
    assert types() == ["screen_paint", "flash"]
    r = admin.put("/event-types/concert", json={"allowedActionTypes": ["screen_paint", "audio"]})
    assert r.json() == {"eventType": "concert", "allowedActionTypes": ["screen_paint", "audio"], "isDefault": False}
    assert types() == ["screen_paint"]
    assert admin.put("/event-types/rave", json={"allowedActionTypes": []}).status_code == 404


def test_fan_preference_counts(admin):
    ev, _, _ = _setup(admin, "sports_game")
    admin.post(f"/events/{ev}/users", json={"userId": "fan_all_0001"})
    r = admin.post(f"/events/{ev}/users", json={"userId": "fan_quiet_001", "allowedActionTypes": ["screen_paint", "photo"]})
    assert r.json()["allowedActionTypes"] == ["screen_paint", "photo"]
    # rejoining without the field keeps the preference
    assert admin.post(f"/events/{ev}/users", json={"userId": "fan_quiet_001"}).json()["allowedActionTypes"] == ["screen_paint", "photo"]
    crowd = admin.get(f"/events/{ev}/crowd").json()
    assert crowd["allowByActionType"] == {"flash": 1, "screen_paint": 2, "photo": 2, "audio": 1, "video": 1}


def test_program_is_edge_cacheable_with_etag(admin):
    ev, _, paint = _setup(admin, "concert")
    admin.post(f"/events/{ev}/plays", json={"playId": paint, "startAtUtc": "2030-01-01T20:00:00Z"})
    r = admin.get(f"/events/{ev}/program")
    assert r.status_code == 200 and "s-maxage" in r.headers["cache-control"]
    etag = r.headers["etag"]
    assert admin.get(f"/events/{ev}/program", headers={"If-None-Match": etag}).status_code == 304
    # a change gives a new ETag
    admin.post(f"/events/{ev}/plays", json={"playId": paint, "startAtUtc": "2030-01-02T20:00:00Z"})
    r2 = admin.get(f"/events/{ev}/program", headers={"If-None-Match": etag})
    assert r2.status_code == 200 and r2.headers["etag"] != etag and len(r2.json()["plays"]) == 2
    assert admin.get(f"/events/{ev}").headers["etag"]


def test_run_now_schedules_and_pushes_to_connected_phones(admin):
    ev, _, paint = _setup(admin, "concert")
    with admin.websocket_connect(f"/events/{ev}/live?role=fan") as ws:
        r = admin.post(f"/events/{ev}/run-now", json={"playId": paint})
        assert r.status_code == 201, r.text
        assert r.json()["phonesNotified"] == 1
        msg = ws.receive_json()
    assert msg["type"] == "run_now" and msg["leadSeconds"] == 10
    assert msg["scheduledPlay"]["scheduleId"] == r.json()["scheduleId"]
    assert msg["scheduledPlay"]["play"]["actions"][0]["type"] == "screen_paint"
    # and it's in the program for phones that weren't connected
    assert any(p["scheduleId"] == r.json()["scheduleId"] for p in admin.get(f"/events/{ev}/program").json()["plays"])


def test_run_now_respects_event_type_policy(admin):
    ev, mixed, _ = _setup(admin, "opera")
    r = admin.post(f"/events/{ev}/run-now", json={"playId": mixed})
    assert r.status_code == 422 and "flash" in r.text


def test_web_pages_always_revalidate():
    with TestClient(app) as c:
        r = c.get("/web/src/admin.js")
    assert r.status_code == 200
    assert r.headers["cache-control"] == "no-cache"
