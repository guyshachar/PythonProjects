/**
 * Thin fetch wrapper for the CheerApp backend's REST contract
 * (../backend/README.md). Kept separate from main.js so the join flow
 * there reads as orchestration, not fetch plumbing.
 */

/** FastAPI error detail -> readable text: a string as-is; validation errors
 * as "effects.0.type: Input should be ..." lines. */
function describeDetail(detail) {
  if (detail == null) return null;
  if (typeof detail === "string") return detail;
  if (Array.isArray(detail)) {
    return detail
      .map((d) => {
        const loc = (d.loc ?? []).filter((x) => x !== "body").join(".");
        return loc ? `${loc}: ${d.msg}` : d.msg;
      })
      .join("\n");
  }
  return JSON.stringify(detail);
}

export class ApiError extends Error {
  constructor(message, status) {
    super(message);
    this.status = status;
  }
}

export class ApiClient {
  /**
   * @param {string} baseUrl e.g. "http://localhost:5100" (no trailing slash)
   * @param {import("./authSession.js").AuthSession} [auth] sign-in state; when given, requests
   *   carry its access token, a 401 triggers one refresh + retry, and onSignedOut fires if the
   *   session can't be recovered (admin endpoints need an admin account - backend/app/auth.py).
   */
  constructor(baseUrl, auth = null) {
    this.baseUrl = baseUrl;
    this.auth = auth;
    this.onSignedOut = null;
    this._refreshing = null;
  }

  // --- Sign-in (same flow as the other RefereeX apps) ---

  /** WhatsApp pairing: returns {url} - a wa.me link with the pre-filled pairing message. */
  async pairingStart() {
    return this._raw("POST", "/auth/pairing/start", undefined, this.auth.beginLogin());
  }

  /** null until the WhatsApp message reached the server, then the token pair. */
  async pairingPoll() {
    return this._raw("POST", "/auth/pairing/poll", { platform: "web" }, this.auth.identifierHeaders());
  }

  /** Fallback: send a 6-digit code over WhatsApp to this mobile number. */
  async otpRequest(mobileNo) {
    // Keep the current attempt if this request fails (e.g. a resend inside the cooldown), so the
    // code already sent still verifies.
    const previous = this.auth.sessionIdentifier;
    try {
      return await this._raw("POST", "/auth/otp/request", { mobileNo }, this.auth.beginLogin());
    } catch (err) {
      if (previous) this.auth.sessionIdentifier = previous;
      throw err;
    }
  }

  async otpVerify(mobileNo, code) {
    return this._raw("POST", "/auth/otp/verify", { mobileNo, code, platform: "web" }, this.auth.identifierHeaders());
  }

  async me() {
    return this._get("/auth/me");
  }

  async logout() {
    try {
      await this._send("POST", "/auth/logout");
    } finally {
      this.auth?.clear();
    }
  }

  async listAccounts(role = null) {
    return this._get(role ? `/accounts?role=${encodeURIComponent(role)}` : "/accounts");
  }

  async putAccount(account) {
    return this._send("PUT", "/accounts", account);
  }

  async deleteAccount(accountId) {
    return this._send("DELETE", `/accounts/${encodeURIComponent(accountId)}`);
  }

  /** Admin: every event with derived status + live counters (EventSummary[]). */
  async listEvents() {
    return this._get("/events");
  }

  /** Admin: create an event. Zones without a qrToken get one minted server-side. */
  async createEvent(event) {
    return this._post("/events", event);
  }

  /** Admin: live crowd distribution — devices per zone by source + GPS points. */
  async getCrowd(eventId) {
    return this._get(`/events/${encodeURIComponent(eventId)}/crowd`);
  }

  /** Plays anyone may run on their own phone. */
  async catalogPlays() {
    return this._get("/catalog/plays");
  }

  async catalogPlay(playId) {
    return this._get(`/catalog/plays/${encodeURIComponent(playId)}`);
  }

  async getEvent(eventId) {
    return this._get(`/events/${encodeURIComponent(eventId)}`);
  }

  /** @returns {Promise<{zoneId: string}>} */
  async checkin(eventId, qrToken) {
    return this._post(`/events/${encodeURIComponent(eventId)}/checkin`, { qrToken });
  }

  /** Every play scheduled in the event, with effects + assets, in start order.
   * @returns {Promise<{eventId: string, plays: {scheduleId: string, startAtUtc: string, play: object}[]}>} */
  /** v: the version from a live "program_changed" message - a new cache key, so the edge
   * can't hand back the copy it cached before the change. */
  async getProgram(eventId, v = null) {
    return this._get(`/events/${encodeURIComponent(eventId)}/program${v ? `?v=${encodeURIComponent(v)}` : ""}`);
  }

  /** Register this phone as a participant. userType null -> the event's default. */
  async joinEvent(eventId, userId, userType = null, allowedEffectTypes = null) {
    const body = { userId, platform: "web", deviceModel: describeBrowser() };
    if (userType) body.userType = userType;
    if (allowedEffectTypes) body.allowedEffectTypes = allowedEffectTypes;
    return this._post(`/events/${encodeURIComponent(eventId)}/users`, body);
  }

  // --- Event-type effect policies ---
  async listEventTypePolicies() {
    return this._send("GET", "/event-types");
  }

  async saveEventTypePolicy(eventType, allowedEffectTypes) {
    return this._send("PUT", `/event-types/${encodeURIComponent(eventType)}`, { allowedEffectTypes });
  }

  // --- Admin: places (venues + seat maps) ---
  async listPlaces() {
    return this._get("/places");
  }

  async getPlace(placeId) {
    return this._get(`/places/${encodeURIComponent(placeId)}`);
  }

  async createPlace(place) {
    return this._post("/places", place);
  }

  async updatePlace(placeId, place) {
    return this._send("PUT", `/places/${encodeURIComponent(placeId)}`, place);
  }

  async deletePlace(placeId) {
    return this._send("DELETE", `/places/${encodeURIComponent(placeId)}`);
  }

  async placeTemplate(placeType) {
    return this._get(`/place-templates/${encodeURIComponent(placeType)}`);
  }

  async listDevices(eventId) {
    return this._get(`/events/${encodeURIComponent(eventId)}/devices`);
  }

  async setEventPlace(eventId, placeId) {
    return this._send("PUT", `/events/${encodeURIComponent(eventId)}/place`, { placeId });
  }

  async zonesFromPlace(eventId, granularity, lang = "en") {
    return this._post(`/events/${encodeURIComponent(eventId)}/zones/from-place`, { granularity, lang });
  }

  // --- Admin: clients & plays ---
  async listClients() {
    return this._get("/clients");
  }

  async createClient(client) {
    return this._post("/clients", client);
  }

  async listPlays(clientId = null) {
    return this._get(clientId ? `/plays?clientId=${encodeURIComponent(clientId)}` : "/plays");
  }

  async getPlay(playId) {
    return this._get(`/plays/${encodeURIComponent(playId)}`);
  }

  async createPlay(play) {
    return this._post("/plays", play);
  }

  async updatePlay(playId, play) {
    return this._send("PUT", `/plays/${encodeURIComponent(playId)}`, play);
  }

  async deletePlay(playId) {
    return this._send("DELETE", `/plays/${encodeURIComponent(playId)}`);
  }

  async schedulePlay(eventId, playId, startAtUtc) {
    return this._post(`/events/${encodeURIComponent(eventId)}/plays`, { playId, startAtUtc });
  }

  /** Run a play now: starts in leadSeconds; connected phones are told at once. */
  /** Run a play without an event: its standing quick-show event (made on first use); leadSeconds null = just get the link. */
  async quickShow(playId, leadSeconds = null) {
    return this._post(`/plays/${encodeURIComponent(playId)}/quick-show`, { leadSeconds });
  }

  async runNow(eventId, playId, leadSeconds = 10) {
    return this._post(`/events/${encodeURIComponent(eventId)}/run-now`, { playId, leadSeconds });
  }

  async unschedulePlay(eventId, scheduleId) {
    return this._send("DELETE", `/events/${encodeURIComponent(eventId)}/plays/${encodeURIComponent(scheduleId)}`);
  }

  async _get(path) {
    return this._send("GET", path);
  }

  /** Admin: upload a photo, video or sound file. @returns {Promise<{type, url, sha256, bytes}>} */
  async uploadAsset(file, retried = false) {
    const headers = { "Content-Type": file.type || "application/octet-stream" };
    if (this.auth?.accessToken) headers.Authorization = `Bearer ${this.auth.accessToken}`;
    const res = await fetch(this.baseUrl + "/assets", { method: "POST", cache: "no-store", headers, body: file });
    if (res.status === 401 && this.auth?.refreshToken && !retried && (await this._refresh())) return this.uploadAsset(file, true);
    return this._handle(res);
  }

  async _post(path, body) {
    return this._send("POST", path, body);
  }

  async _send(method, path, body, retried = false) {
    const headers = this.auth?.accessToken ? { Authorization: `Bearer ${this.auth.accessToken}` } : {};
    const res = await this._fetch(method, path, body, headers);
    if (res.status === 401 && this.auth?.refreshToken && !retried) {
      if (await this._refresh()) return this._send(method, path, body, true);
    }
    if (res.status === 401 && this.auth) {
      this.auth.clear();
      this.onSignedOut?.();
    }
    return this._handle(res);
  }

  /** Unauthenticated call with explicit headers (sign-in endpoints). */
  async _raw(method, path, body, headers) {
    return this._handle(await this._fetch(method, path, body, headers));
  }

  _fetch(method, path, body, headers = {}) {
    return fetch(this.baseUrl + path, {
      method,
      cache: "no-store",
      headers: body === undefined ? headers : { ...headers, "Content-Type": "application/json" },
      body: body === undefined ? undefined : JSON.stringify(body),
    });
  }

  /** One refresh at a time, shared by concurrent 401s. */
  async _refresh() {
    this._refreshing ??= (async () => {
      try {
        const res = await this._fetch("POST", "/auth/refresh", { refreshToken: this.auth.refreshToken });
        if (!res.ok) return false;
        this.auth.save(await res.json());
        return true;
      } catch {
        return false;
      } finally {
        setTimeout(() => (this._refreshing = null), 0);
      }
    })();
    return this._refreshing;
  }

  async _handle(res) {
    if (res.status === 204) return null;
    if (!res.ok) {
      const detail = await res.json().catch(() => null);
      const d = detail?.detail;
      const message = d && typeof d === "object" && !Array.isArray(d) && d.message ? d.message : describeDetail(d);
      throw new ApiError(message ?? res.statusText, res.status);
    }
    return res.json();
  }
}

/** e.g. "iPhone · Safari", "Android · Chrome", "Mac · Chrome" - for the admin's device list. */
function describeBrowser() {
  const ua = navigator.userAgent;
  const device = /iPhone/.test(ua) ? "iPhone" : /iPad/.test(ua) ? "iPad" : /Android/.test(ua) ? "Android"
    : /Macintosh/.test(ua) ? "Mac" : /Windows/.test(ua) ? "Windows" : /Linux/.test(ua) ? "Linux" : "Browser";
  const browser = /Edg\//.test(ua) ? "Edge" : /CriOS|Chrome\//.test(ua) ? "Chrome" : /FxiOS|Firefox\//.test(ua) ? "Firefox"
    : /Safari\//.test(ua) ? "Safari" : "";
  return browser ? `${device} · ${browser}` : device;
}
