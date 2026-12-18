/**
 * Reports this fan's location signals to the backend, which fuses them into
 * one zone (backend/app/location.py) and returns it.
 *
 * Web has QR + GPS only: browsers expose no BLE beacon scanning, so beacon
 * positioning is native-app only (android/). GPS is optional — if the fan
 * declines the permission prompt we still report the QR token, and a fan
 * with neither just keeps whole-venue ("ALL") cues.
 *
 * userId is random per event and kept in sessionStorage only: anonymous,
 * and gone when the tab closes (privacy rule in docs/LOCATION_ID.md).
 */

// Signals are checked every 15 s, but a report only goes out when they changed, or once a
// minute so the phone still counts as located (the server's window is 2 minutes). At stadium
// scale this cuts location traffic by an order of magnitude.
const REPORT_INTERVAL_MS = 15_000;
const HEARTBEAT_MS = 60_000;

/** Anonymous participant id for this event, per browser tab session. */
export function userIdFor(eventId) {
  const key = `cheerapp:device:${eventId}`;
  let id = sessionStorage.getItem(key);
  if (!id) {
    id = "web_" + [...crypto.getRandomValues(new Uint8Array(12))].map((b) => b.toString(16).padStart(2, "0")).join("");
    sessionStorage.setItem(key, id);
  }
  return id;
}

export class LocationReporter {
  /**
   * @param {string} apiBase
   * @param {string} eventId
   * @param {{qrToken?: string|null, onZone?: (r: {zoneId: string|null, source: string, confidence: string, inVenue: boolean|null}) => void}} opts
   */
  constructor(apiBase, eventId, { qrToken = null, seat = null, onZone } = {}) {
    this.url = `${apiBase}/events/${encodeURIComponent(eventId)}/location`;
    this.userId = userIdFor(eventId);
    this.qrToken = qrToken;
    this.onZone = onZone ?? (() => {});
    this.gps = null;
    this.seat = seat; // {gate?, section, row, seat} — fan-entered or from a seat QR
    this._clearSeat = false;
    this._watchId = null;
    this._timer = null;
  }

  /** Sends the first report right away (so a QR scan resolves immediately), then every 15s. */
  async start() {
    if ("geolocation" in navigator) {
      this._watchId = navigator.geolocation.watchPosition(
        (pos) => {
          const first = this.gps === null;
          this.gps = { lat: pos.coords.latitude, lng: pos.coords.longitude, accuracyM: pos.coords.accuracy };
          if (first) this.report();
        },
        () => {}, // denied/unavailable: carry on with QR only
        { enableHighAccuracy: true, maximumAge: 10_000, timeout: 20_000 }
      );
    }
    const result = await this.report();
    this._timer = setInterval(() => this.reportIfNeeded(), REPORT_INTERVAL_MS);
    return result;
  }

  stop() {
    if (this._watchId !== null) navigator.geolocation.clearWatch(this._watchId);
    clearInterval(this._timer);
  }

  /** Set (or clear with null) the fan's seat and report right away.
   * @returns the server's LocationResult (seatRecognized tells the UI if it mapped to a zone), or null offline */
  async setSeat(seat) {
    this.seat = seat;
    this._clearSeat = seat === null;
    return this.report();
  }

  /** GPS rounded to ~10 m: jitter within that never changes a zone. */
  _signature() {
    const g = this.gps;
    return JSON.stringify([this.qrToken, this.seat, this._clearSeat,
      g ? [g.lat.toFixed(4), g.lng.toFixed(4), Math.round(Math.log2(Math.max(1, g.accuracyM)))] : null]);
  }

  reportIfNeeded(nowMs = Date.now()) {
    if (this._signature() === this._sentSignature && nowMs - this._sentAt < HEARTBEAT_MS) return null;
    return this.report();
  }

  async report() {
    const signature = this._signature();
    const body = { userId: this.userId };
    if (this.qrToken) body.qrToken = this.qrToken;
    if (this.gps) body.gps = this.gps;
    // Seat is re-sent each time while set (cheap, and survives a server restart).
    if (this.seat) body.seat = this.seat;
    if (this._clearSeat) body.clearSeat = true;
    try {
      const res = await fetch(this.url, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      });
      if (!res.ok) return null;
      const result = await res.json();
      this._clearSeat = false;
      this._sentSignature = signature;
      this._sentAt = Date.now();
      this.onZone(result);
      return result;
    } catch {
      return null; // location is best-effort; never break the show over it
    }
  }
}
