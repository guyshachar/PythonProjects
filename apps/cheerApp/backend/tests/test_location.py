"""Rules for app/location.py's QR + beacon + GPS fusion."""
from app.location import (
    BeaconReading,
    Seat,
    SeatRange,
    seat_zone,
    GpsFix,
    VenueGeo,
    ZoneGeo,
    beacon_zone,
    point_in_polygon,
    resolve,
)

UUID = "f7826da6-4fa2-4e98-8024-bc5b71e0893e"
# Two side-by-side stands, ~100m x ~100m each.
NORTH = ((32.0010, 34.8000), (32.0010, 34.8010), (32.0019, 34.8010), (32.0019, 34.8000))
SOUTH = ((32.0000, 34.8000), (32.0000, 34.8010), (32.0009, 34.8010), (32.0009, 34.8000))
VENUE = VenueGeo(
    beacon_uuid=UUID,
    center=(32.0010, 34.8005),
    radius_m=300,
    zones=(
        ZoneGeo("north", beacon_majors=(1, 2), geofence=NORTH, seats=(SeatRange("12", "1", "20", "1", "30", gate="3"),)),
        ZoneGeo("south", beacon_majors=(3,), geofence=SOUTH, seats=(SeatRange("14", "A", "F"),)),
    ),
)


def b(major, rssi, uuid=UUID):
    return BeaconReading(uuid, major, None, rssi)


def test_point_in_polygon():
    assert point_in_polygon(32.0015, 34.8005, NORTH)
    assert not point_in_polygon(32.0005, 34.8005, NORTH)


def test_beacon_picks_strongest_zone_by_mean_rssi():
    zone, conf = beacon_zone(VENUE, [b(1, -70), b(2, -74), b(3, -85)], None)
    assert (zone, conf) == ("north", "high")


def test_beacon_ignores_foreign_uuid_and_noise():
    assert beacon_zone(VENUE, [b(3, -60, uuid="other"), b(1, -99)], None) == (None, "none")


def test_beacon_hysteresis_keeps_previous_zone_on_small_margin():
    # south is 2dB stronger, under the 4dB switch margin: stay north.
    zone, _ = beacon_zone(VENUE, [b(1, -72), b(3, -70)], previous_beacon_zone="north")
    assert zone == "north"
    zone, _ = beacon_zone(VENUE, [b(1, -80), b(3, -70)], previous_beacon_zone="north")
    assert zone == "south"


def test_priority_beacon_over_qr_over_gps():
    in_south = GpsFix(32.0005, 34.8005, 8)
    r = resolve(VENUE, qr_zone="north", readings=[b(3, -65)], gps=in_south)
    assert (r.zone_id, r.source) == ("south", "beacon")
    r = resolve(VENUE, qr_zone="north", readings=[], gps=in_south)
    assert (r.zone_id, r.source, r.confidence) == ("north", "qr", "high")
    r = resolve(VENUE, qr_zone=None, readings=[], gps=in_south)
    assert (r.zone_id, r.source, r.confidence, r.in_venue) == ("south", "gps", "medium", True)


def test_gps_confidence_drops_with_accuracy_and_gives_up_past_limit():
    assert resolve(VENUE, qr_zone=None, readings=[], gps=GpsFix(32.0015, 34.8005, 30)).confidence == "low"
    r = resolve(VENUE, qr_zone=None, readings=[], gps=GpsFix(32.0015, 34.8005, 120))
    assert (r.zone_id, r.source) == (None, "none")


def test_gps_outside_venue_is_flagged():
    r = resolve(VENUE, qr_zone=None, readings=[], gps=GpsFix(32.1, 34.9, 10))
    assert r.zone_id is None and r.in_venue is False


def test_nothing_known_means_no_zone():
    r = resolve(VENUE, qr_zone=None, readings=[], gps=None)
    assert (r.zone_id, r.source, r.in_venue) == (None, "none", None)


def test_seat_maps_through_numeric_and_letter_ranges():
    assert seat_zone(VENUE, Seat(section="12", row="5", seat="7", gate="3")) == "north"
    assert seat_zone(VENUE, Seat(section=" 14 ", row="c", seat="101")) == "south"  # any seat, letter rows
    assert seat_zone(VENUE, Seat(section="12", row="25", seat="7")) is None  # row out of range
    assert seat_zone(VENUE, Seat(section="12", row="5", seat="7", gate="9")) is None  # wrong gate
    assert seat_zone(VENUE, Seat(section="12", row="5", seat="7")) == "north"  # gate not given: not checked


def test_seat_outranks_beacon():
    r = resolve(VENUE, qr_zone=None, readings=[b(3, -60)], gps=None, seat_zone_id="north")
    assert (r.zone_id, r.source, r.confidence) == ("north", "seat", "high")
