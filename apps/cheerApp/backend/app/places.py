"""Places: what the seat map means.

A place's layout is stands > sections > rows of seats, each section placed on a 0-1000 map.
From it we derive (a) an event's zones, at the granularity a play needs - one per stand down
to one per seat - and (b) every seat's position on the map, so a play can be designed across
the real seats (a heart drawn over a stand lights the phones sitting in it).
"""
from __future__ import annotations

import math

from app.models import Place, PlaceLayout, SeatPoint, SeatRange, Section, Zone, ZoneGranularity

SEAT_PITCH = 10.0  # map units between seats in a row, and between rows
MAX_SEAT_ZONES = 5000  # one zone per seat is for small sections (a demo block, a VIP box)


class LayoutError(ValueError):
    pass


def validate(layout: PlaceLayout) -> None:
    stands = [s.standId for s in layout.stands]
    if len(set(stands)) != len(stands):
        raise LayoutError("stand ids must be unique")
    sections = [sec.sectionId for s in layout.stands for sec in s.sections]
    dup = {x for x in sections if sections.count(x) > 1}
    if dup:
        raise LayoutError(f"section ids must be unique across the place: {sorted(dup)}")
    for s in layout.stands:
        for sec in s.sections:
            rows = [r.row for r in sec.rows]
            if len(set(rows)) != len(rows):
                raise LayoutError(f"section {sec.sectionId}: row labels must be unique")


def counts(layout: PlaceLayout) -> tuple[int, int, int]:
    """(stands, sections, seats)."""
    sections = [sec for s in layout.stands for sec in s.sections]
    return len(layout.stands), len(sections), sum(r.seats for sec in sections for r in sec.rows)


def _seat_label(row, i: int) -> str:
    return str(row.firstSeat + i)


def _section_range(sec: Section) -> SeatRange:
    return SeatRange(section=sec.sectionId, gate=sec.gate)


# Words in generated zone names, in the admin's language (names are stored as written).
LABEL_WORDS = {
    "en": {"section": "Section", "row": "row", "seat": "seat"},
    "he": {"section": "גוש", "row": "שורה", "seat": "כסא"},
}


def zones_from_layout(place: Place, granularity: ZoneGranularity, lang: str = "en") -> list[Zone]:
    """Zones that match fans' seat entries (section / row / seat as on the ticket)."""
    w = LABEL_WORDS.get(lang, LABEL_WORDS["en"])
    zones: list[Zone] = []
    for stand in place.layout.stands:
        if granularity == "stand":
            if stand.sections:
                zones.append(Zone(zoneId=stand.standId, label=stand.name, seats=[_section_range(s) for s in stand.sections]))
            continue
        for sec in stand.sections:
            name = sec.name or f"{w['section']} {sec.sectionId}"
            if granularity == "section":
                zones.append(Zone(zoneId=sec.sectionId, label=f"{stand.name} · {name}", seats=[_section_range(sec)]))
                continue
            for row in sec.rows:
                if granularity == "row":
                    zones.append(Zone(
                        zoneId=f"{sec.sectionId}-r{row.row}", label=f"{name} · {w['row']} {row.row}",
                        seats=[SeatRange(section=sec.sectionId, gate=sec.gate, rowFrom=row.row, rowTo=row.row)]))
                    continue
                for i in range(row.seats):
                    seat = _seat_label(row, i)
                    zones.append(Zone(
                        zoneId=f"{sec.sectionId}-r{row.row}-s{seat}", label=f"{name} · {w['row']} {row.row} · {w['seat']} {seat}",
                        seats=[SeatRange(section=sec.sectionId, gate=sec.gate, rowFrom=row.row, rowTo=row.row,
                                         seatFrom=seat, seatTo=seat)]))
    if granularity == "seat" and len(zones) > MAX_SEAT_ZONES:
        raise LayoutError(f"{len(zones)} seats is too many for one zone per seat (max {MAX_SEAT_ZONES}); use rows")
    return zones


def seat_points(layout: PlaceLayout) -> list[SeatPoint]:
    """Every seat's map position: rows step away from the focal point, seats along the row,
    the whole block rotated about its first seat. Rows are centred on the section's widest."""
    out: list[SeatPoint] = []
    for stand in layout.stands:
        for sec in stand.sections:
            a = math.radians(sec.angle)
            ca, sa = math.cos(a), math.sin(a)
            widest = max(r.seats for r in sec.rows)
            for ri, row in enumerate(sec.rows):
                pad = (widest - row.seats) / 2
                for i in range(row.seats):
                    dx, dy = (pad + i) * SEAT_PITCH, ri * SEAT_PITCH
                    out.append(SeatPoint(
                        standId=stand.standId, sectionId=sec.sectionId, row=row.row, seat=_seat_label(row, i),
                        x=round(sec.x + dx * ca - dy * sa, 1), y=round(sec.y + dx * sa + dy * ca, 1)))
    return out


# --- Starting layouts ----------------------------------------------------------
# A typical map per place type, for the admin's "start from template": the admin then renames
# and resizes. All of them fit the 0-1000 map with the focal area in the middle.

def _rows(n: int, seats: int, letters: bool = False) -> list[dict]:
    return [{"row": chr(65 + i) if letters else str(i + 1), "seats": seats} for i in range(n)]


def template(place_type: str) -> PlaceLayout:
    if place_type == "concert":
        # A hall: stalls facing the stage, a balcony behind.
        return PlaceLayout.model_validate({
            "focal": {"kind": "stage", "x": 300, "y": 60, "w": 400, "h": 120},
            "stands": [
                {"standId": "stalls", "name": "Stalls", "sections": [
                    {"sectionId": "SL", "name": "Stalls left", "rows": _rows(12, 10, True), "x": 230, "y": 240},
                    {"sectionId": "SC", "name": "Stalls centre", "rows": _rows(12, 16, True), "x": 420, "y": 240},
                    {"sectionId": "SR", "name": "Stalls right", "rows": _rows(12, 10, True), "x": 680, "y": 240},
                ]},
                {"standId": "balcony", "name": "Balcony", "sections": [
                    {"sectionId": "B", "name": "Balcony", "rows": _rows(6, 50), "x": 250, "y": 420},
                ]},
            ],
        })
    focal = {"kind": "pitch", "x": 250, "y": 300, "w": 500, "h": 400} if place_type == "stadium" else \
            {"kind": "court", "x": 350, "y": 400, "w": 300, "h": 200}
    fx, fy, fw, fh = focal["x"], focal["y"], focal["w"], focal["h"]
    depth = 15 if place_type == "stadium" else 10
    gap = 20
    per_side = 3 if place_type == "stadium" else 2

    def side(stand_id, name, prefix, length, x0, y0, angle, gate):
        width = int(length / per_side / SEAT_PITCH) - 2
        step = length / per_side
        dx, dy = math.cos(math.radians(angle)), math.sin(math.radians(angle))
        return {"standId": stand_id, "name": name, "sections": [
            {"sectionId": f"{prefix}{i + 1}", "name": f"{name} {i + 1}", "gate": gate, "rows": _rows(depth, width),
             "x": round(x0 + dx * (i * step + SEAT_PITCH)), "y": round(y0 + dy * (i * step + SEAT_PITCH)), "angle": angle}
            for i in range(per_side)]}

    # Each stand's front row faces the focal area; rows run outwards.
    return PlaceLayout.model_validate({
        "focal": focal,
        "stands": [
            side("north", "North", "N", fw, fx + fw, fy - gap, 180, "1"),
            side("east", "East", "E", fh, fx + fw + gap, fy + fh, 270, "2"),
            side("south", "South", "S", fw, fx, fy + fh + gap, 0, "3"),
            side("west", "West", "W", fh, fx - gap, fy, 90, "4"),
        ],
    })

