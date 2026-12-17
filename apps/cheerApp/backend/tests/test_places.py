"""Places: venues with a location and an internal seat map that events' zones come from."""
import os
import uuid

os.environ.update({"CHEERAPP_ENV": "test", "CHEERAPP_JWT_SECRET": "test-secret-0123456789abcdef0123456789abcdef"})

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app import auth, places  # noqa: E402
from app.main import app  # noqa: E402
from app.models import Place  # noqa: E402

LAYOUT = {
    "focal": {"kind": "stage", "x": 300, "y": 50, "w": 400, "h": 100},
    "stands": [
        {"standId": "floor", "name": "Floor", "sections": [
            {"sectionId": "A", "gate": "3", "rows": [{"row": "1", "seats": 3}, {"row": "2", "seats": 2}], "x": 100, "y": 200},
            {"sectionId": "B", "rows": [{"row": "1", "seats": 4}], "x": 300, "y": 200, "angle": 90},
        ]},
        {"standId": "bal", "name": "Balcony", "sections": [
            {"sectionId": "C", "rows": [{"row": "A", "seats": 2, "firstSeat": 101}], "x": 500, "y": 400},
        ]},
    ],
}


@pytest.fixture(scope="module")
def admin():
    auth.reset_settings_for_tests()
    app.dependency_overrides[auth.require_admin] = lambda: None
    with TestClient(app) as c:
        yield c
    app.dependency_overrides.clear()


def _place(c, **kw):
    body = {"name": "Test Hall", "placeType": "concert", "lat": 32.1, "lng": 34.8, "radiusM": 250, "layout": LAYOUT} | kw
    r = c.post("/places", json=body)
    assert r.status_code == 201, r.text
    return r.json()


def _event(c, place_id=None):
    client = c.post("/clients", json={"name": "Places Test", "clientType": "theater"}).json()["clientId"]
    body = {"eventId": f"evt_{uuid.uuid4().hex[:10]}", "clientId": client, "eventType": "concert", "name": "Gig",
            "venue": "Test Hall", "startTimeUtc": "2030-01-01T20:00:00Z"}
    if place_id:
        body["placeId"] = place_id
    r = c.post("/events", json=body)
    assert r.status_code == 201, r.text
    return r.json()


def test_place_round_trip_and_summary(admin):
    p = _place(admin)
    got = admin.get(f"/places/{p['placeId']}").json()
    assert got["layout"]["stands"][0]["sections"][0]["gate"] == "3"
    row = next(s for s in admin.get("/places").json() if s["placeId"] == p["placeId"])
    assert (row["standCount"], row["sectionCount"], row["seatCount"], row["eventCount"]) == (2, 3, 11, 0)


def test_layout_must_have_unique_sections(admin):
    bad = {"stands": [{"standId": "x", "name": "X", "sections": [
        {"sectionId": "A", "rows": [{"row": "1", "seats": 1}]}, {"sectionId": "A", "rows": [{"row": "1", "seats": 1}]}]}]}
    r = admin.post("/places", json={"name": "Bad", "placeType": "arena", "lat": 0, "lng": 0, "layout": bad})
    assert r.status_code == 422 and "unique" in r.text


def test_event_takes_place_location_and_zones_match_seats(admin):
    p = _place(admin)
    e = _event(admin, p["placeId"])
    assert (e["venueLat"], e["venueLng"], e["venueRadiusM"], e["placeId"]) == (32.1, 34.8, 250, p["placeId"])
    eid = e["eventId"]

    by_section = admin.post(f"/events/{eid}/zones/from-place", json={"granularity": "section"}).json()
    assert {z["zoneId"] for z in by_section["zones"]} == {"A", "B", "C"}
    token_a = next(z["qrToken"] for z in by_section["zones"] if z["zoneId"] == "A")

    # A fan entering their ticket's section lands in that zone.
    admin.post(f"/events/{eid}/users", json={"userId": "fan-place-1"})
    r = admin.post(f"/events/{eid}/location", json={"userId": "fan-place-1", "seat": {"section": "A", "row": "2", "seat": "1"}})
    assert r.json()["zoneId"] == "A"

    # Regenerating keeps the QR token of a zone that survives.
    again = admin.post(f"/events/{eid}/zones/from-place", json={"granularity": "section"}).json()
    assert next(z["qrToken"] for z in again["zones"] if z["zoneId"] == "A") == token_a

    by_seat = admin.post(f"/events/{eid}/zones/from-place", json={"granularity": "seat"}).json()
    ids = {z["zoneId"] for z in by_seat["zones"]}
    assert len(ids) == 11 and {"A-r2-s2", "C-rA-s102"} <= ids
    r = admin.post(f"/events/{eid}/location", json={"userId": "fan-place-1", "seat": {"section": "C", "row": "A", "seat": "102"}})
    assert r.json()["zoneId"] == "C-rA-s102"

    by_stand = admin.post(f"/events/{eid}/zones/from-place", json={"granularity": "stand"}).json()
    assert {z["zoneId"] for z in by_stand["zones"]} == {"bal", "floor"}


def test_attach_place_to_existing_event_and_delete_guard(admin):
    p = _place(admin)
    e = _event(admin)
    assert admin.post(f"/events/{e['eventId']}/zones/from-place", json={}).status_code == 422
    assert admin.put(f"/events/{e['eventId']}/place", json={"placeId": p["placeId"]}).json()["placeId"] == p["placeId"]
    assert admin.delete(f"/places/{p['placeId']}").status_code == 409
    admin.put(f"/events/{e['eventId']}/place", json={"placeId": None})
    assert admin.delete(f"/places/{p['placeId']}").status_code == 204


def test_seat_positions_follow_section_placement(admin):
    p = _place(admin)
    seats = admin.get(f"/places/{p['placeId']}/seats").json()
    a = {(s["row"], s["seat"]): (s["x"], s["y"]) for s in seats if s["sectionId"] == "A"}
    assert a[("1", "1")] == (100, 200) and a[("1", "3")] == (120, 200)
    assert a[("2", "1")] == (105, 210)  # a shorter row is centred on the widest
    b = [(s["x"], s["y"]) for s in seats if s["sectionId"] == "B"]
    assert b[1] == (300, 210)  # rotated 90 degrees: seats run down the map


@pytest.mark.parametrize("kind", ["stadium", "arena", "concert"])
def test_templates_are_valid_and_fit_the_map(admin, kind):
    layout = admin.get(f"/place-templates/{kind}").json()
    place = Place(name="T", placeType=kind, lat=0, lng=0, layout=layout)
    places.validate(place.layout)
    pts = places.seat_points(place.layout)
    assert pts and all(0 <= s.x <= 1000 and 0 <= s.y <= 1000 for s in pts)
