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


def test_join_qr_code_for_event_and_zone(admin):
    e = _event(admin, _place(admin)["placeId"])
    eid = e["eventId"]
    r = admin.get(f"/events/{eid}/join-qr.svg")
    assert r.status_code == 200 and r.headers["content-type"].startswith("image/svg+xml") and b"<svg" in r.content
    assert r.headers["x-join-url"].endswith(f"/join?event={eid}")
    zones = admin.post(f"/events/{eid}/zones/from-place", json={"granularity": "section"}).json()["zones"]
    token = zones[0]["qrToken"]
    r = admin.get(f"/events/{eid}/join-qr.svg", params={"qr": token, "userType": "supporters"})
    assert r.status_code == 200 and f"qr={token}" in r.headers["x-join-url"] and "userType=supporters" in r.headers["x-join-url"]
    assert admin.get(f"/events/{eid}/join-qr.svg", params={"qr": "not-a-zone"}).status_code == 404
    assert admin.get("/events/no_such_event/join-qr.svg").status_code == 404


def test_app_link_files_and_join_redirect(admin):
    aasa = admin.get("/.well-known/apple-app-site-association")
    assert aasa.headers["content-type"] == "application/json"
    detail = aasa.json()["applinks"]["details"][0]
    assert detail["appIDs"] == ["BLLS9LPHDG.com.guyshachar.cheerapp"] and detail["components"][0]["/"] == "/join"
    links = admin.get("/.well-known/assetlinks.json").json()
    assert {t["target"]["package_name"] for t in links} == {"com.refereex.cheerapp", "com.refereex.cheerapp.dev"}
    r = admin.get("/join?event=abc&qr=tok&userType=fans", follow_redirects=False)
    assert r.status_code == 302 and r.headers["location"] == "/web/index.html?event=abc&qr=tok&userType=fans"


def test_leaving_drops_the_phone_from_every_count(admin):
    import time

    e = _event(admin, _place(admin)["placeId"])
    eid = e["eventId"]
    admin.post(f"/events/{eid}/zones/from-place", json={"granularity": "section"})
    admin.post(f"/events/{eid}/users", json={"userId": "fan-leaving-1"})
    admin.post(f"/events/{eid}/location", json={"userId": "fan-leaving-1", "seat": {"section": "A", "row": "1", "seat": "1"}})

    def row():
        return next(x for x in admin.get("/events").json() if x["eventId"] == eid)

    with admin.websocket_connect(f"/events/{eid}/live?role=fan"):
        time.sleep(0.2)
        r = row()
        assert (r["users"], r["locatedDevices"], r["connectedDevices"]) == (1, 1, 1)
        assert admin.delete(f"/events/{eid}/users/fan-leaving-1").status_code == 204
    time.sleep(0.2)
    r = row()
    assert (r["users"], r["locatedDevices"], r["connectedDevices"]) == (0, 0, 0)
    assert admin.get(f"/events/{eid}/crowd").json()["totalDevices"] == 0
    assert admin.delete(f"/events/{eid}/users/fan-leaving-1").status_code == 204  # leaving twice is fine


def test_device_list_shows_each_phone_and_who_is_live(admin):
    import time

    e = _event(admin, _place(admin)["placeId"])
    eid = e["eventId"]
    admin.post(f"/events/{eid}/zones/from-place", json={"granularity": "section"})
    admin.post(f"/events/{eid}/users", json={"userId": "dev-ios-0001", "platform": "ios", "deviceModel": "iPhone", "appVersion": "3.0 (2026121706)"})
    admin.post(f"/events/{eid}/users", json={"userId": "dev-web-0002", "platform": "web"})
    admin.post(f"/events/{eid}/location", json={"userId": "dev-ios-0001", "seat": {"section": "B", "row": "1", "seat": "2"}})
    with admin.websocket_connect(f"/events/{eid}/live?role=fan&userId=dev-ios-0001"), admin.websocket_connect(f"/events/{eid}/live?role=fan"):
        time.sleep(0.2)
        d = admin.get(f"/events/{eid}/devices").json()
    first, second = d["devices"]
    assert first["userId"] == "dev-ios-0001" and first["connected"] and first["located"]
    assert (first["platform"], first["deviceModel"], first["appVersion"]) == ("ios", "iPhone", "3.0 (2026121706)")
    assert (first["zoneId"], first["zoneLabel"]) == ("B", "Floor · Section B")
    assert first["mobile"] is None and first["name"] is None  # not signed in
    assert second["userId"] == "dev-web-0002" and not second["connected"] and not second["located"]
    assert d["unidentifiedConnections"] == 1


def test_zone_names_in_hebrew(admin):
    e = _event(admin, _place(admin)["placeId"])
    zones = admin.post(f"/events/{e['eventId']}/zones/from-place", json={"granularity": "seat", "lang": "he"}).json()["zones"]
    label = next(z["label"] for z in zones if z["zoneId"] == "A-r2-s1")
    assert label == "גוש A · שורה 2 · כסא 1"


def test_phones_hear_program_changes_live(admin):
    e = _event(admin, _place(admin)["placeId"])
    eid = e["eventId"]
    play = admin.post("/plays", json={"clientId": e["clientId"], "name": "Push", "effects": [
        {"id": "p", "offsetMs": 0, "durationMs": 500, "type": "screen_paint", "params": {"hex": "#FF0000"}, "zones": ["ALL"]}]}).json()
    with admin.websocket_connect(f"/events/{eid}/live?role=fan&userId=push-phone-1") as ws:
        assert ws.receive_json()["type"] == "program_changed"  # the version, on connecting
        sched = admin.post(f"/events/{eid}/plays", json={"playId": play["playId"], "startAtUtc": "2030-01-01T20:00:00Z"}).json()
        msg = ws.receive_json()
        assert msg["type"] == "program_changed" and msg["v"] > 0
        admin.delete(f"/events/{eid}/plays/{sched['scheduleId']}")
        assert ws.receive_json()["type"] == "program_changed"


def test_location_reports_are_batched_but_never_lost(admin):
    from app import location_buffer

    e = _event(admin, _place(admin)["placeId"])
    eid = e["eventId"]
    admin.post(f"/events/{eid}/zones/from-place", json={"granularity": "section"})
    admin.post(f"/events/{eid}/users", json={"userId": "batch-phone-1"})
    assert admin.post(f"/events/{eid}/location", json={"userId": "batch-phone-1", "seat": {"section": "B", "row": "1", "seat": "1"}}).json()["zoneId"] == "B"
    assert location_buffer.prior(eid, "batch-phone-1") is not None  # not written yet
    # The next report (no seat) still knows the seat from the pending one.
    assert admin.post(f"/events/{eid}/location", json={"userId": "batch-phone-1"}).json()["zoneId"] == "B"
    # Admin views flush first, so they see it at once.
    crowd = admin.get(f"/events/{eid}/crowd").json()
    assert crowd["totalDevices"] == 1
    assert location_buffer.prior(eid, "batch-phone-1") is None
    # Leaving right after a report: the pending report must not bring the phone back.
    admin.post(f"/events/{eid}/location", json={"userId": "batch-phone-1"})
    admin.delete(f"/events/{eid}/users/batch-phone-1")
    assert admin.get(f"/events/{eid}/crowd").json()["totalDevices"] == 0


def test_run_now_and_changes_show_in_the_program_at_once(admin):
    e = _event(admin, _place(admin)["placeId"])
    eid = e["eventId"]
    play = admin.post("/plays", json={"clientId": e["clientId"], "name": "Now", "effects": [
        {"id": "p", "offsetMs": 0, "durationMs": 500, "type": "screen_paint", "params": {"hex": "#FF0000"}, "zones": ["ALL"]}]}).json()
    assert admin.get(f"/events/{eid}/program").json()["plays"] == []  # now cached
    admin.post(f"/events/{eid}/run-now", json={"playId": play["playId"], "leadSeconds": 10})
    assert len(admin.get(f"/events/{eid}/program").json()["plays"]) == 1
    admin.post(f"/events/{eid}/plays", json={"playId": play["playId"], "startAtUtc": "2030-01-01T20:00:00Z"})
    assert len(admin.get(f"/events/{eid}/program").json()["plays"]) == 2


def test_upload_a_photo_for_a_play(admin):
    png = bytes.fromhex("89504e470d0a1a0a") + b"cheerapp-test-photo" * 10
    r = admin.post("/assets", content=png, headers={"Content-Type": "image/png"})
    assert r.status_code == 201, r.text
    up = r.json()
    assert up["type"] == "image" and up["url"].startswith("/assets/up_") and up["url"].endswith(".png")
    assert admin.get(up["url"]).content == png  # served back as-is
    again = admin.post("/assets", content=png, headers={"Content-Type": "image/png"}).json()
    assert again["url"] == up["url"]  # same file, same address
    assert admin.post("/assets", content=b"x", headers={"Content-Type": "application/pdf"}).status_code == 415
    assert admin.post("/assets", content=b"", headers={"Content-Type": "image/png"}).status_code == 422
    # a play can use it as a photo effect
    e = _event(admin, _place(admin)["placeId"])
    play = admin.post("/plays", json={"clientId": e["clientId"], "name": "Photo", "assets": [
        {"assetId": "logo", "type": "image", "url": up["url"], "sha256": up["sha256"]}], "effects": [
        {"id": "p", "offsetMs": 0, "durationMs": 3000, "type": "photo", "params": {"assetId": "logo"}, "zones": ["ALL"]}]})
    assert play.status_code == 201, play.text


def test_run_a_play_without_an_event(admin):
    client_id = _event(admin, _place(admin)["placeId"])["clientId"]
    play = admin.post("/plays", json={"clientId": client_id, "name": "Pop-up", "effects": [
        {"id": "a", "offsetMs": 0, "durationMs": 2000, "type": "screen_paint", "params": {"hex": "#00FF00"}, "zones": ["ALL"]}]}).json()
    r = admin.post(f"/plays/{play['playId']}/quick-show", json={})
    assert r.status_code == 201, r.text
    show = r.json()
    assert show["eventId"] == "show_" + play["playId"] and show["created"] and show["run"] is None
    assert admin.get(f"/events/{show['eventId']}").json()["name"] == "Pop-up"
    again = admin.post(f"/plays/{play['playId']}/quick-show", json={"leadSeconds": 10}).json()
    assert again["eventId"] == show["eventId"] and not again["created"] and again["run"]["scheduleId"]
    prog = admin.get(f"/events/{show['eventId']}/program").json()
    assert [p["play"]["playId"] for p in prog["plays"]] == [play["playId"]]
    assert admin.post("/plays/nope/quick-show", json={}).status_code == 404


def test_a_seat_play_borrows_the_seats_of_an_event_that_schedules_it(admin):
    e = _event(admin, _place(admin)["placeId"])
    admin.post(f"/events/{e['eventId']}/zones/from-place", json={"granularity": "section"})
    zones = admin.get(f"/events/{e['eventId']}").json()["zones"]
    seat = next(z["zoneId"] for z in zones if z["zoneId"] != "ALL")
    play = admin.post("/plays", json={"clientId": e["clientId"], "name": "Seat", "effects": [
        {"id": "a", "offsetMs": 0, "durationMs": 2000, "type": "screen_paint", "params": {"hex": "#FF0000"}, "zones": [seat]}]}).json()
    assert admin.post(f"/plays/{play['playId']}/quick-show", json={}).status_code == 422  # no seats to borrow yet
    admin.post(f"/events/{e['eventId']}/plays", json={"playId": play["playId"], "startAtUtc": "2030-01-01T00:00:00Z"})
    show = admin.post(f"/plays/{play['playId']}/quick-show", json={"leadSeconds": 10})
    assert show.status_code == 201, show.text
    got = admin.get(f"/events/{show.json()['eventId']}").json()
    assert seat in {z["zoneId"] for z in got["zones"]} and got["placeId"] == e["placeId"]


def test_catalog_lists_only_plays_used_in_an_event(admin):
    client_id = _event(admin, None)["clientId"]
    mk = lambda n: admin.post("/plays", json={"clientId": client_id, "name": n, "effects": [
        {"id": "a", "offsetMs": 0, "durationMs": 1000, "type": "flash", "params": {"frequencyHz": 2}, "zones": ["ALL"]}]}).json()
    draft, shared = mk("Draft play"), mk("Shared play")
    admin.post(f"/plays/{shared['playId']}/quick-show", json={})
    ids = {p["playId"] for p in admin.get("/catalog/plays").json()}
    assert shared["playId"] in ids and draft["playId"] not in ids
    assert admin.get(f"/catalog/plays/{shared['playId']}").json()["effects"][0]["type"] == "flash"
    assert admin.get(f"/catalog/plays/{draft['playId']}").status_code == 404
