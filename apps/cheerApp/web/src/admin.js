/**
 * Admin screen (admin.html). Three views:
 *
 *  - Events: monitors every event (status, program, users, devices — 5s poll
 *    of GET /events) and creates events. An event's drawer shows details, its
 *    Program (scheduled plays: add/remove), users by type, live crowd location
 *    and per-zone join links.
 *  - Plays: the reusable play library — create/edit/delete plays (JSON editor
 *    for assets + effects). A play can be scheduled in any number of events.
 *  - Clients: teams/clubs/theaters/stadiums that own events and plays.
 *
 * No auth yet (docs/ROADMAP.md Phase 1): anyone who can reach the API can
 * reach this page. Don't expose it publicly until auth lands.
 */
import { ApiClient } from "./apiClient.js?v=dev";
import { AuthSession } from "./authSession.js?v=dev";
import { SUPPORTED_LANGS, applyLangToDocument, detectLang, saveLang, t } from "./i18n.js?v=dev";
import { createPlayEditor } from "./playEditor.js?v=dev";

// Served by the API itself (/web/ in production) -> same origin; the local dev server (:8080) -> :5100.
const API_BASE = window.CHEERAPP_API_BASE || (location.pathname.startsWith("/web/") ? location.origin : "http://localhost:5100");
const POLL_MS = 5000;

const CLIENT_TYPES = ["team", "club", "theater", "stadium"];
const EVENT_TYPES = ["sports_game", "concert", "show", "opera"];
const USER_TYPES = ["fans", "supporters", "public_crowd"];
const PLACE_TYPES = ["stadium", "arena", "concert"];
const ZONE_GRANULARITIES = ["section", "row", "seat", "stand"];

const auth = new AuthSession();
const api = new ApiClient(API_BASE, auth);
const lang = detectLang();
const L = (key, ...args) => t(lang, key, ...args);

const $ = (id) => document.getElementById(id);
const el = (tag, attrs = {}, ...children) => {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k === "class") node.className = v;
    else if (k.startsWith("on")) node.addEventListener(k.slice(2), v);
    else node.setAttribute(k, v);
  }
  for (const c of children.flat()) {
    if (c != null) node.append(c instanceof Node ? c : String(c));
  }
  return node;
};

let view = "events";
let events = [];
let plays = [];
let clients = [];
let placeList = [];
let filter = "all";
let lastUpdatedAt = null;
let openEventId = null;
let openEventDetail = null; // full Event (zones/qrTokens) for the open drawer
let openProgram = null; // GET /events/{id}/program for the open drawer
let openCrowd = null; // GET /events/{id}/crowd for the open drawer
let linkUserType = ""; // join links in the drawer: "" = event default
let editingPlayId = null;

// --- Language & labels ------------------------------------------------------

applyLangToDocument(lang);
document.title = L("adminPageTitle");
for (const node of document.querySelectorAll("[data-i18n]")) node.textContent = L(node.dataset.i18n);
for (const node of document.querySelectorAll("[data-i18n-placeholder]")) node.placeholder = L(node.dataset.i18nPlaceholder);
for (const btn of document.querySelectorAll("#langSwitch button")) {
  btn.setAttribute("aria-pressed", String(btn.dataset.lang === lang));
  btn.addEventListener("click", () => {
    if (!SUPPORTED_LANGS.includes(btn.dataset.lang)) return;
    saveLang(btn.dataset.lang);
    const url = new URL(window.location.href);
    url.searchParams.set("lang", btn.dataset.lang);
    window.location.href = url.toString();
  });
}

const dateFmt = new Intl.DateTimeFormat(lang === "he" ? "he-IL" : "en-GB", { dateStyle: "medium", timeStyle: "short" });
const fmt = (iso) => (iso ? dateFmt.format(new Date(iso)) : "—");
const secs = (ms) => `${Math.round(ms / 100) / 10}s`;
const enumLabel = (kind, value) => L(`${kind}_${value}`);
const fillSelect = (select, values, kind, selected) => {
  select.replaceChildren(...values.map((v) => el("option", { value: v }, enumLabel(kind, v))));
  if (selected) select.value = selected;
};
const pad = (n) => String(n).padStart(2, "0");
const toLocalInput = (d) => `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`;

function showError(msg) {
  $("error").textContent = msg;
  $("error").style.display = msg ? "block" : "none";
}

// --- Views --------------------------------------------------------------------

for (const tab of document.querySelectorAll("nav.tabs button")) {
  tab.addEventListener("click", () => {
    view = tab.dataset.view;
    for (const b of document.querySelectorAll("nav.tabs button")) b.setAttribute("aria-selected", String(b === tab));
    for (const v of ["events", "plays", "places", "clients", "policies", "admins"]) $(`view-${v}`).hidden = v !== view;
    render();
  });
}

async function refresh() {
  if (!auth.signedIn) return;
  try {
    [events, plays, clients, placeList] = await Promise.all([
      api.listEvents(), api.listPlays(), api.listClients(), api.listPlaces().catch(() => placeList),
    ]);
    if (openEventId) {
      [openCrowd, openProgram] = await Promise.all([
        api.getCrowd(openEventId).catch(() => openCrowd),
        api.getProgram(openEventId).catch(() => openProgram),
      ]);
    }
    lastUpdatedAt = Date.now();
    showError("");
    render();
  } catch (err) {
    if (err.status === 403) return showSignedOut(L("authNotAdmin"));
    if (auth.signedIn) showError(L("adminUpdateFailed", err.message));
  }
}

function render() {
  if (view === "events") renderEvents();
  if (view === "plays") renderPlays();
  if (view === "places") renderPlaces();
  if (view === "clients") renderClients();
  if (view === "admins") loadAdmins();
  if (view === "policies") loadPolicies();
  if (openEventId) renderDrawer();
}

setInterval(() => {
  if (lastUpdatedAt) $("updated").textContent = L("adminUpdated", Math.round((Date.now() - lastUpdatedAt) / 1000));
}, 1000);

// --- Events view ----------------------------------------------------------------

function statusBadge(status) {
  const key = { live: "statusLive", scheduled: "statusScheduled", draft: "statusDraft", ended: "statusEnded" }[status];
  return el("span", { class: `badge ${status}` }, L(key));
}

function renderEvents() {
  $("tileEvents").textContent = events.length;
  $("tileLive").textContent = events.filter((e) => e.status === "live").length;
  $("tileUsers").textContent = events.reduce((n, e) => n + e.users, 0);
  $("tileDevices").textContent = events.reduce((n, e) => n + e.connectedDevices, 0);
  $("tileLocated").textContent = events.reduce((n, e) => n + e.locatedDevices, 0);

  // Live first, then upcoming (soonest first), then drafts, then ended (latest first).
  const rank = { live: 0, scheduled: 1, draft: 2, ended: 3 };
  const key = (e) => Date.parse(e.nextPlayStartAtUtc ?? e.programStartAtUtc ?? e.startTimeUtc);
  const visible = events
    .filter((e) => filter === "all" || e.status === filter)
    .sort((a, b) => (rank[a.status] !== rank[b.status] ? rank[a.status] - rank[b.status] : a.status === "ended" ? key(b) - key(a) : key(a) - key(b)));

  const tbody = $("rows");
  tbody.replaceChildren();
  if (visible.length === 0) {
    tbody.append(el("tr", {}, el("td", { colspan: "9", class: "empty" }, L(events.length ? "adminNoMatches" : "adminNoEvents"))));
  }
  for (const e of visible) {
    tbody.append(
      el(
        "tr",
        { onclick: () => openDrawer(e.eventId) },
        el("td", {}, el("div", {}, e.name, e.eventId.startsWith("show_") ? [" ", el("span", { class: "chip" }, L("adminQuickShowChip"))] : null),
          el("div", { class: "sub" }, `${e.venue} · ${e.clientName}`)),
        el("td", { class: "hide-sm" }, enumLabel("eventType", e.eventType)),
        el("td", {}, fmt(e.startTimeUtc)),
        el("td", {}, statusBadge(e.status)),
        el(
          "td",
          { class: "hide-sm" },
          e.playCount
            ? [
                el("div", {}, L("adminProgramSummary", e.playCount, e.effectCount)),
                e.nextPlayName ? el("div", { class: "sub" }, L("adminNextPlay", e.nextPlayName, fmt(e.nextPlayStartAtUtc))) : null,
              ]
            : el("span", { class: "sub" }, L("adminNoPlays"))
        ),
        el("td", { class: "num" }, e.users),
        el("td", { class: "num hide-sm devicesLink", title: L("adminShowDevices"),
          onclick: (ev) => { ev.stopPropagation(); openDevices(e.eventId, e.name); } }, e.connectedDevices),
        el("td", { class: "num hide-sm" }, e.locatedDevices),
        el("td", {}, el("button", { type: "button", class: "btn small", title: L("adminPreviewTitle"),
          onclick: (ev) => { ev.stopPropagation(); openPreview(e.eventId); } }, L("adminPreview")), " ",
          el("button", { type: "button", class: "btn small qr", title: L("adminShowQr"),
          onclick: (ev) => { ev.stopPropagation(); linkUserType = ""; openQr(e.name, null, null, e.eventId); },
          "data-event": e.eventId }, L("adminQr")))
      )
    );
  }
}

/** The live crowd preview (preview.html) in its own window - one window per event. */
function openPreview(eventId) {
  window.open(`preview.html?event=${encodeURIComponent(eventId)}&lang=${lang}`, `cheerapp_preview_${eventId}`, "width=1200,height=800");
}

// --- Devices in an event ------------------------------------------------------------
// Every phone that joined: its CheerApp id, platform/model/app version, live + located
// state, zone, and (only if the fan signed in) their name and mobile. Refreshes while open.

let devicesEventId = null;
let devicesTimer = null;

async function openDevices(eventId, eventName) {
  devicesEventId = eventId;
  $("devicesTitle").textContent = L("adminDevicesTitle", eventName);
  $("deviceRows").replaceChildren(el("tr", {}, el("td", { colspan: "6", class: "empty" }, L("loading"))));
  openModal($("devicesModal"));
  await loadDevices();
  clearInterval(devicesTimer);
  devicesTimer = setInterval(() => {
    if (!$("devicesModal").classList.contains("open")) return clearInterval(devicesTimer);
    loadDevices();
  }, POLL_MS);
}

const ago = (iso) => {
  const s = Math.max(0, Math.round((Date.now() - new Date(iso).getTime()) / 1000));
  return s < 60 ? L("adminAgoSec", s) : s < 3600 ? L("adminAgoMin", Math.round(s / 60)) : fmt(iso);
};

async function loadDevices() {
  let data;
  try {
    data = await api.listDevices(devicesEventId);
  } catch (err) {
    $("devicesSub").textContent = L("errorPrefix", err.message);
    return;
  }
  const live = data.devices.filter((d) => d.connected).length;
  $("devicesSub").textContent = L("adminDevicesSummary", data.devices.length, live, data.devices.filter((d) => d.located).length)
    + (data.unidentifiedConnections ? " · " + L("adminDevicesUnidentified", data.unidentifiedConnections) : "");
  const tbody = $("deviceRows");
  tbody.replaceChildren();
  if (!data.devices.length) tbody.append(el("tr", {}, el("td", { colspan: "6", class: "empty" }, L("adminNoDevices"))));
  for (const d of data.devices) {
    const status = d.connected ? ["live", "adminDevLive"] : d.located ? ["located", "adminDevLocated"] : ["", "adminDevAway"];
    const blocked = d.allowedEffectTypes ? ALL_EFFECT_TYPES.filter((t) => !d.allowedEffectTypes.includes(t)) : [];
    tbody.append(el("tr", {},
      el("td", {}, el("span", { class: `dot ${status[0]}` }), L(status[1]),
        el("div", { class: "sub" }, enumLabel("userType", d.userType))),
      el("td", {}, d.platform ? L(`platform_${d.platform}`) : "—",
        d.deviceModel ? el("div", { class: "sub" }, d.deviceModel) : null,
        d.appVersion ? el("div", { class: "sub" }, L("adminDevApp", d.appVersion)) : null),
      el("td", {}, el("code", {}, d.userId), " ", copyButton(d.userId, "adminCopyId")),
      el("td", {}, d.accountId
        ? [el("div", {}, d.name || el("span", { class: "sub" }, L("adminDevNoName"))), el("div", { class: "sub" }, d.mobile ? `+${d.mobile}` : "")]
        : el("span", { class: "sub" }, L("adminDevNotSignedIn"))),
      el("td", {}, d.zoneLabel ?? d.zoneId ?? L("adminSrcNone"),
        el("div", { class: "sub" }, `${L(`src_${d.source}`)}${d.inVenue === false ? " · " + L("adminDevOutside") : ""}`),
        blocked.length ? el("div", { class: "sub" }, L("adminDevEffectsOff", blocked.map((t) => L(`perm_${t}`)).join(", "))) : null),
      el("td", {}, ago(d.lastSeenAt), el("div", { class: "sub" }, L("adminDevJoined", fmt(d.joinedAt))))));
  }
}

// --- Join QR codes ---------------------------------------------------------------
// The server draws the QR (GET /events/{id}/join-qr.svg) of the same web join link the
// drawer lists, so a phone camera opens the event straight away - no app needed.

let qrState = null; // { eventId, name, zoneLabel, url, svgUrl }

function qrSvgUrl(eventId, qrToken, userType) {
  const u = new URL(`${API_BASE}/events/${encodeURIComponent(eventId)}/join-qr.svg`);
  if (qrToken) u.searchParams.set("qr", qrToken);
  if (userType) u.searchParams.set("userType", userType);
  u.searchParams.set("v", "2"); // v2 = the /join app link; bump when the QR target changes (edge cache)
  return u.toString();
}

function openQr(eventName, zoneLabel, qrToken, eventId = null, quickPlayId = null) {
  const id = eventId ?? events.find((x) => x.name === eventName)?.eventId;
  qrState = {
    eventId: id, name: eventName, zoneLabel, quickPlayId,
    url: joinUrl(id, qrToken),
    svgUrl: qrSvgUrl(id, qrToken, linkUserType || null),
  };
  $("qrTitle").textContent = eventName;
  $("qrSub").textContent = zoneLabel ? L("adminQrZone", zoneLabel) : L("adminQrWholeVenue");
  $("qrImg").src = qrState.svgUrl;
  $("qrImg").alt = L("adminQrAlt", eventName);
  $("qrLink").textContent = qrState.url;
  $("qrCopy").textContent = L("adminCopyLink");
  $("qrRun").hidden = !quickPlayId;
  $("qrMsg").textContent = "";
  openModal($("qrModal"));
}

// --- Quick show: run a play without setting up an event ------------------------------
// Each play has one standing quick-show event (show_<playId>), so its link and QR can be shared
// before the run and stay valid for the next one.
async function openQuickShow(play, run) {
  try {
    const r = await api.quickShow(play.playId, run ? 10 : null);
    linkUserType = "";
    openQr(r.name, null, null, r.eventId, play.playId);
    $("qrSub").textContent = L("adminQuickShowSub");
    if (r.run) $("qrMsg").textContent = L("adminRunNowDone", r.run.phonesNotified);
    if (r.created) refresh();
  } catch (err) {
    showError(L("errorPrefix", err.message));
  }
}

$("qrRun").addEventListener("click", async () => {
  $("qrRun").disabled = true;
  try {
    const r = await api.quickShow(qrState.quickPlayId, 10);
    $("qrMsg").textContent = L("adminRunNowDone", r.run.phonesNotified);
  } catch (err) {
    $("qrMsg").textContent = L("errorPrefix", err.message);
  } finally {
    setTimeout(() => ($("qrRun").disabled = false), 3000);
  }
});

/** The QR as a PNG (messaging apps don't show SVG), with the event name under it. */
async function qrPng() {
  const svg = await fetch(qrState.svgUrl).then((r) => r.text());
  const img = new Image();
  img.src = URL.createObjectURL(new Blob([svg], { type: "image/svg+xml" }));
  await img.decode();
  const size = 1024, pad = 64, caption = 120;
  const canvas = Object.assign(document.createElement("canvas"), { width: size, height: size + caption });
  const g = canvas.getContext("2d");
  g.fillStyle = "#fff";
  g.fillRect(0, 0, canvas.width, canvas.height);
  g.imageSmoothingEnabled = false;
  g.drawImage(img, pad, pad, size - 2 * pad, size - 2 * pad);
  g.fillStyle = "#111";
  g.textAlign = "center";
  g.font = "bold 52px system-ui, sans-serif";
  g.fillText(qrState.name, size / 2, size + 10, size - 2 * pad);
  g.font = "38px system-ui, sans-serif";
  g.fillText(qrState.zoneLabel ?? L("adminQrWholeVenue"), size / 2, size + 70, size - 2 * pad);
  URL.revokeObjectURL(img.src);
  return new Promise((resolve) => canvas.toBlob(resolve, "image/png"));
}

const qrFileName = () => `cheerapp-${qrState.eventId}${qrState.zoneLabel ? "-" + qrState.zoneLabel.replace(/[^A-Za-z0-9]+/g, "-") : ""}.png`;

$("qrCopy").addEventListener("click", async () => {
  await navigator.clipboard.writeText(qrState.url);
  $("qrCopy").textContent = L("adminCopied");
});
$("qrDownload").addEventListener("click", async () => {
  const a = Object.assign(document.createElement("a"), { href: URL.createObjectURL(await qrPng()), download: qrFileName() });
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 5000);
});
$("qrShare").addEventListener("click", async () => {
  const text = L("adminQrShareText", qrState.name);
  try {
    const file = new File([await qrPng()], qrFileName(), { type: "image/png" });
    if (navigator.canShare?.({ files: [file] })) await navigator.share({ title: qrState.name, text: `${text}\n${qrState.url}`, files: [file] });
    else if (navigator.share) await navigator.share({ title: qrState.name, text, url: qrState.url });
    else {
      await navigator.clipboard.writeText(`${text}\n${qrState.url}`);
      $("qrShare").textContent = L("adminCopied");
      setTimeout(() => ($("qrShare").textContent = L("adminShare")), 1500);
    }
  } catch (err) {
    if (err?.name !== "AbortError") showError(L("errorPrefix", err.message));
  }
});

for (const btn of document.querySelectorAll("#filters button")) {
  btn.addEventListener("click", () => {
    filter = btn.dataset.filter;
    for (const b of document.querySelectorAll("#filters button")) b.setAttribute("aria-pressed", String(b === btn));
    renderEvents();
  });
}

// --- Event drawer -------------------------------------------------------------------

/** The shared join link: opens the CheerApp app when installed (Universal Links / App
 * Links on /join), the web fan page otherwise. Same link the QR codes carry. */
function joinUrl(eventId, qrToken) {
  const url = new URL(`${API_BASE}/join`);
  url.searchParams.set("event", eventId);
  if (qrToken) url.searchParams.set("qr", qrToken);
  if (linkUserType) url.searchParams.set("userType", linkUserType);
  return url.toString();
}

async function openDrawer(eventId) {
  openEventId = eventId;
  openEventDetail = openProgram = openCrowd = null;
  linkUserType = "";
  $("overlay").classList.add("open");
  $("drawer").classList.add("open");
  $("drawer").setAttribute("aria-hidden", "false");
  renderDrawer();
  try {
    const [detail, crowd, program] = await Promise.all([
      api.getEvent(eventId),
      api.getCrowd(eventId).catch(() => null),
      api.getProgram(eventId).catch(() => null),
    ]);
    if (openEventId === eventId) {
      [openEventDetail, openCrowd, openProgram] = [detail, crowd, program];
      renderDrawer();
    }
  } catch (err) {
    showError(L("errorPrefix", err.message));
  }
}

function closeOverlays() {
  openEventId = null;
  $("overlay").classList.remove("open");
  $("drawer").classList.remove("open");
  $("drawer").setAttribute("aria-hidden", "true");
  for (const m of document.querySelectorAll(".modal")) m.classList.remove("open");
}

function closeModal(modal) {
  modal.classList.remove("open");
  if (!openEventId) $("overlay").classList.remove("open");
}

function openModal(modal) {
  $("overlay").classList.add("open");
  modal.classList.add("open");
}

for (const btn of document.querySelectorAll(".modal [data-close]")) {
  btn.addEventListener("click", () => closeModal(btn.closest(".modal")));
}

function copyButton(text, labelKey = "adminCopyLink") {
  const btn = el("button", { type: "button", class: "btn small" }, L(labelKey));
  btn.addEventListener("click", async (ev) => {
    ev.stopPropagation();
    await navigator.clipboard.writeText(text);
    btn.textContent = L("adminCopied");
    setTimeout(() => (btn.textContent = L(labelKey)), 1500);
  });
  return btn;
}

/** One zone: who is there right now (phones + how they were located) and how to join it. */
function zoneCard(title, sub, url, eventId, eventName, qrToken, crowd = null) {
  return el(
    "div",
    { class: "zone" },
    el(
      "div",
      { class: "row" },
      el("strong", {}, title),
      sub ? el("span", { class: "sub" }, sub) : null,
      crowd ? el("span", { class: "num devices", title: L("adminZoneDevices") }, L("adminZonePhones", crowd.count)) : null
    ),
    crowd?.count ? crowdBar(crowd.count, crowd.bySource, crowd.max) : null,
    el(
      "div",
      { class: "row links" },
      el("code", {}, url),
      copyButton(url),
      qrToken !== undefined ? el("button", { type: "button", class: "btn small", onclick: () => openQr(eventName, qrToken ? title : null, qrToken, eventId) }, L("adminQr")) : null,
      el("a", { class: "btn small", href: url, target: "_blank", rel: "noopener" }, L("adminOpen"))
    )
  );
}

function programNodes(summary) {
  if (!openProgram) return [el("p", { class: "sub" }, L("loading"))];
  const nodes = openProgram.plays.map((sp) => {
    const dur = Math.max(0, ...sp.play.effects.map((a) => a.offsetMs + a.durationMs));
    return el(
      "div",
      { class: "zone" },
      el(
        "div",
        { class: "row" },
        el("strong", {}, sp.play.name),
        el("span", { class: "sub" }, `${fmt(sp.startAtUtc)} · ${secs(dur)} · ${L("adminEffectsCount", sp.play.effects.length)}`),
        el(
          "button",
          {
            type: "button",
            class: "btn small",
            onclick: async () => {
              try {
                await api.unschedulePlay(summary.eventId, sp.scheduleId);
                await refresh();
              } catch (err) {
                showError(L("errorPrefix", err.message));
              }
            },
          },
          L("adminRemove")
        )
      )
    );
  });
  if (nodes.length === 0) nodes.push(el("p", { class: "sub" }, L("adminNoPlaysYet")));

  // Schedule a play: library select + local start time.
  const select = el("select", {}, plays.map((p) => el("option", { value: p.playId }, `${p.name} (${L("adminEffectsCount", p.effectCount)})`)));
  const when = el("input", { type: "datetime-local" });
  when.value = toLocalInput(new Date(Date.now() + 10 * 60_000));
  const msg = el("div", { class: "formError" });
  const add = el(
    "button",
    {
      type: "button",
      class: "btn primary small",
      onclick: async () => {
        msg.textContent = "";
        try {
          await api.schedulePlay(summary.eventId, select.value, new Date(when.value).toISOString());
          await refresh();
        } catch (err) {
          msg.textContent = L("errorPrefix", err.message);
        }
      },
    },
    L("adminSchedule")
  );
  // Run now: starts in 10 s; phones on the live channel are notified immediately.
  const runNow = el(
    "button",
    {
      type: "button",
      class: "btn small runnow",
      onclick: async () => {
        msg.textContent = "";
        try {
          const r = await api.runNow(summary.eventId, select.value, 10);
          msg.textContent = L("adminRunNowDone", r.phonesNotified);
          await refresh();
        } catch (err) {
          msg.textContent = L("errorPrefix", err.message);
        }
      },
    },
    L("adminRunNow")
  );
  nodes.push(plays.length ? el("div", { class: "sched" }, select, when, add, runNow) : el("p", { class: "sub" }, L("adminNoPlaysInLibrary")), msg);
  return nodes;
}

function renderDrawer() {
  const summary = events.find((e) => e.eventId === openEventId);
  const drawer = $("drawer");
  if (!summary) {
    drawer.replaceChildren(el("p", { class: "sub" }, L("loading")));
    return;
  }
  // Don't rebuild while the user is typing/selecting in the drawer (5s poll).
  if (drawer.contains(document.activeElement) && ["SELECT", "INPUT"].includes(document.activeElement.tagName)) return;

  const kv = (pairs) => el("dl", { class: "kv" }, pairs.flatMap(([k, v]) => [el("dt", {}, k), el("dd", {}, v)]));
  const zones = openEventDetail?.zones ?? [];
  const userTypeSelect = el(
    "select",
    { onchange: (ev) => ((linkUserType = ev.target.value), renderDrawer()) },
    el("option", { value: "" }, L("adminLinkDefaultUserType", enumLabel("userType", summary.defaultUserType))),
    USER_TYPES.map((u) => el("option", { value: u }, enumLabel("userType", u)))
  );
  userTypeSelect.value = linkUserType;
  // Live crowd per zone, merged into the zone's card. Zones with phones first, busiest first.
  const crowdByZone = Object.fromEntries((openCrowd?.zones ?? []).map((z) => [z.zoneId, z]));
  const maxDevices = Math.max(1, ...(openCrowd?.zones ?? []).map((z) => z.devices), openCrowd?.unassigned ?? 0);
  const crowdOf = (zoneId) => openCrowd && { count: crowdByZone[zoneId]?.devices ?? 0, bySource: crowdByZone[zoneId]?.bySource ?? {}, max: maxDevices };
  const ordered = [...zones].sort((a, b) => (crowdByZone[b.zoneId]?.devices ?? 0) - (crowdByZone[a.zoneId]?.devices ?? 0));
  const zoneNodes = !openEventDetail
    ? [el("p", { class: "sub" }, L("loading"))]
    : [
        ...crowdSummaryNodes(),
        placeZoneControls(summary),
        el("label", { class: "field" }, el("span", {}, L("adminLinkUserType")), userTypeSelect),
        zoneCard(L("adminAllZonesLink"), null, joinUrl(summary.eventId, null), summary.eventId, summary.name, null,
          openCrowd && { count: openCrowd.unassigned, bySource: { none: openCrowd.unassigned }, max: maxDevices }),
        ...ordered.slice(0, MAX_ZONE_CARDS).map((z) => zoneCard(z.label, `${z.zoneId} · ${L("adminZoneCheckins", summary.checkinsByZone[z.zoneId] ?? 0)}`, joinUrl(summary.eventId, z.qrToken), summary.eventId, summary.name, z.qrToken, crowdOf(z.zoneId))),
        zones.length === 0 ? el("p", { class: "sub" }, L("adminNoZones")) : null,
        zones.length > MAX_ZONE_CARDS ? el("p", { class: "sub" }, L("adminMoreZones", zones.length - MAX_ZONE_CARDS)) : null,
      ].filter(Boolean);

  const byType = USER_TYPES.map((u) => `${enumLabel("userType", u)}: ${summary.usersByType[u] ?? 0}`).join(" · ");

  drawer.replaceChildren(
    el("button", { type: "button", class: "btn small close", onclick: closeOverlays }, L("adminClose")),
    el("h2", {}, summary.name),
    el("div", {}, statusBadge(summary.status), " ", el("span", { class: "chip" }, enumLabel("eventType", summary.eventType)), " ",
      el("button", { type: "button", class: "btn small", title: L("adminPreviewTitle"), onclick: () => openPreview(summary.eventId) }, L("adminPreview"))),
    el("h3", {}, L("adminSectionDetails")),
    kv([
      [L("adminEventId"), el("code", {}, summary.eventId)],
      [L("adminColClient"), `${summary.clientName} (${enumLabel("clientType", clients.find((c) => c.clientId === summary.clientId)?.clientType ?? "stadium")})`],
      [L("adminVenue"), summary.venue],
      [L("adminFieldPlace"), placeList.find((p) => p.placeId === summary.placeId)?.name ?? "—"],
      [L("adminEventStart"), fmt(summary.startTimeUtc)],
      [L("adminFieldDefaultUserType"), enumLabel("userType", summary.defaultUserType)],
    ]),
    el("h3", {}, L("adminSectionProgram")),
    ...programNodes(summary),
    el("h3", {}, L("adminSectionUsers")),
    kv([
      [L("adminColUsers"), String(summary.users)],
      [L("adminUsersByType"), byType],
      [L("adminLiveDevices"), el("a", { href: "#", title: L("adminShowDevices"),
        onclick: (ev) => { ev.preventDefault(); openDevices(summary.eventId, summary.name); } }, L("adminDevicesLink", summary.connectedDevices))],
    ]),
    el("h3", {}, L("adminSectionZones")),
    ...zoneNodes,
    el("p", { class: "sub", style: "margin-top:18px" }, L("adminCountersNote"))
  );
}

// --- Crowd location -------------------------------------------------------

const SOURCES = [
  ["seat", "adminSrcSeat"],
  ["beacon", "adminSrcBeacon"],
  ["qr", "adminSrcQr"],
  ["gps", "adminSrcGps"],
];
const SRC_COLOR = { seat: "#ff9f43", beacon: "#b07cff", qr: "#2ee66b", gps: "#4ea1ff", none: "#6b7380" };

/** A zone's phones as a bar, split by how each was located (seat / beacon / QR / GPS). */
function crowdBar(count, bySource, max) {
  const bar = el("div", { class: "bar", style: `width:${Math.max(4, (count / max) * 100)}%` });
  for (const [src] of SOURCES) {
    const n = bySource[src] ?? 0;
    if (n) bar.append(el("span", { class: `src-${src}`, style: `width:${(n / count) * 100}%`, title: `${src}: ${n}` }));
  }
  if (bySource.none) bar.append(el("span", { class: "src-none", style: "width:100%" }));
  return bar;
}

/** The crowd as a whole, above the zone cards: totals, the colour key, effect opt-outs, GPS map. */
function crowdSummaryNodes() {
  const c = openCrowd;
  if (!c) return [el("p", { class: "sub" }, L("loading"))];
  if (c.totalDevices === 0) return [el("p", { class: "sub" }, L("adminCrowdNone"))];
  return [
    el("p", { class: "sub" }, L("adminCrowdSummary", c.totalDevices, c.unassigned, c.outsideVenue)),
    el("div", { class: "legend" },
      [...SOURCES, ["none", "adminSrcNone"]].map(([src, key]) => el("span", {}, el("i", { class: `src-${src}` }), L(key)))),
    c.allowByEffectType
      ? el("p", { class: "sub" }, L("adminCrowdAllow"),
          Object.entries(c.allowByEffectType).map(([type, n]) => `${L(`perm_${type}`)} ${n}`).join(" · "))
      : null,
    crowdMap(c),
  ].filter(Boolean);
}

/** Plain SVG: zone geofences + anonymous GPS points, no map tiles (no third-
 * party tile server sees the crowd's positions). Equirectangular projection
 * with a cos(lat) x-correction — accurate enough at stadium scale. */
function crowdMap(c) {
  const zones = (openEventDetail?.zones ?? []).filter((z) => z.geofence?.length >= 3);
  const pts = c.points;
  const all = [...zones.flatMap((z) => z.geofence), ...pts.map((p) => [p.lat, p.lng])];
  if (all.length === 0) return null;

  const lats = all.map((p) => p[0]);
  const lngs = all.map((p) => p[1]);
  const midLat = (Math.min(...lats) + Math.max(...lats)) / 2;
  const kx = Math.cos((midLat * Math.PI) / 180);
  const minX = Math.min(...lngs) * kx, maxX = Math.max(...lngs) * kx;
  const minY = Math.min(...lats), maxY = Math.max(...lats);
  const W = 500, H = 260, pad = 24;
  const span = Math.max(maxX - minX, maxY - minY, 1e-5);
  const scale = Math.min((W - 2 * pad) / span, (H - 2 * pad) / span);
  const ox = (W - (maxX - minX) * scale) / 2, oy = (H - (maxY - minY) * scale) / 2;
  const proj = ([lat, lng]) => [ox + (lng * kx - minX) * scale, H - (oy + (lat - minY) * scale)];

  const NS = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(NS, "svg");
  svg.setAttribute("class", "map");
  svg.setAttribute("viewBox", `0 0 ${W} ${H}`);
  const add = (tag, attrs, text) => {
    const n = document.createElementNS(NS, tag);
    for (const [k, v] of Object.entries(attrs)) n.setAttribute(k, v);
    if (text) n.textContent = text;
    svg.append(n);
    return n;
  };
  for (const z of zones) {
    const ring = z.geofence.map(proj);
    add("polygon", { points: ring.map((p) => p.join(",")).join(" "), fill: "rgba(255,255,255,0.04)", stroke: "#3a4350" });
    const cx = ring.reduce((a, p) => a + p[0], 0) / ring.length;
    const cy = ring.reduce((a, p) => a + p[1], 0) / ring.length;
    add("text", { x: cx, y: cy, fill: "#8b95a3", "font-size": 12, "text-anchor": "middle" }, z.label);
  }
  for (const p of pts) {
    const [x, y] = proj([p.lat, p.lng]);
    add("circle", { cx: x, cy: y, r: 4, fill: SRC_COLOR[p.source] ?? SRC_COLOR.none, "fill-opacity": 0.85 });
  }
  return el("div", {}, svg, el("p", { class: "sub" }, L("adminCrowdMapNote")));
}

$("overlay").addEventListener("click", closeOverlays);
document.addEventListener("keydown", (ev) => {
  if (ev.key === "Escape") closeOverlays();
});

// --- Plays view ------------------------------------------------------------------

const clientName = (id) => clients.find((c) => c.clientId === id)?.name ?? id;

function renderPlays() {
  const tbody = $("playRows");
  tbody.replaceChildren();
  if (plays.length === 0) tbody.append(el("tr", {}, el("td", { colspan: "6", class: "empty" }, L("adminNoPlaysInLibrary"))));
  const eventName = (id) => events.find((e) => e.eventId === id)?.name ?? id;
  for (const p of plays) {
    tbody.append(
      el(
        "tr",
        { onclick: () => openPlayModal(p.playId) },
        el("td", {}, el("div", {}, p.name), p.description ? el("div", { class: "sub" }, p.description) : null),
        el("td", { class: "hide-sm" }, clientName(p.clientId)),
        el("td", {}, String(p.effectCount), " ", p.effectTypes.map((t) => el("span", { class: "chip" }, enumLabel("effectType", t)))),
        el("td", { class: "hide-sm num" }, secs(p.durationMs)),
        el("td", {}, p.usedByEvents.filter((id) => !id.startsWith("show_")).length
          ? p.usedByEvents.filter((id) => !id.startsWith("show_")).map((id) => el("span", { class: "chip" }, eventName(id)))
          : el("span", { class: "sub" }, "—")),
        el("td", { class: "nowrap" },
          el("button", { type: "button", class: "btn small", title: L("adminQuickRunTitle"),
            onclick: (ev) => { ev.stopPropagation(); openQuickShow(p, true); } }, L("adminQuickRun")), " ",
          el("button", { type: "button", class: "btn small", title: L("adminQuickShareTitle"),
            onclick: (ev) => { ev.stopPropagation(); openQuickShow(p, false); } }, L("adminShare")))
      )
    );
  }
}

const PLAY_TEMPLATE = {
  assets: [],
  effects: [
    { id: "paint-red", offsetMs: 0, durationMs: 3000, type: "screen_paint", params: { hex: "#E6002E" }, zones: ["ALL"] },
    { id: "flash", offsetMs: 3000, durationMs: 2000, type: "flash", params: { frequencyHz: 4 }, zones: ["ALL"] },
  ],
};

async function openPlayModal(playId = null) {
  const form = $("playModal");
  form.reset();
  $("playError").textContent = "";
  editingPlayId = playId;
  $("playModalTitle").textContent = L(playId ? "adminEditPlay" : "adminNewPlay");
  $("deletePlayBtn").style.display = playId ? "" : "none";
  form.elements.clientId.replaceChildren(...clients.map((c) => el("option", { value: c.clientId }, c.name)));
  form.elements.clientId.disabled = Boolean(playId); // a play's owner doesn't change
  if (playId) {
    const play = await api.getPlay(playId);
    form.elements.clientId.value = play.clientId;
    form.elements.name.value = play.name;
    form.elements.description.value = play.description ?? "";
    playEditor().setValue({ assets: play.assets, effects: play.effects });
  } else {
    playEditor().setValue(PLAY_TEMPLATE);
  }
  form.elements.json.value = JSON.stringify(playEditor().getValue(), null, 2);
  openModal(form);
}

$("newPlayBtn").addEventListener("click", () => {
  if (!clients.length) return showError(L("adminNeedClientFirst"));
  openPlayModal();
});

// The visual editor is the source of truth; the Advanced text box mirrors it both ways.
let _playEditor = null;
function playEditor() {
  if (_playEditor) return _playEditor;
  const json = $("playModal").elements.json;
  _playEditor = createPlayEditor($("playEditor"), {
    L,
    enumLabel,
    assetUrl: (a) => (/^https?:/.test(a.url) ? a.url : API_BASE + a.url),
    // Seat maps: events showing this play first, then the rest that have zones.
    loadSeatMaps: async () => {
      const using = new Set(plays.find((p) => p.playId === editingPlayId)?.usedByEvents ?? []);
      return [...events]
        .sort((a, b) => Number(using.has(b.eventId)) - Number(using.has(a.eventId)))
        .map((e) => ({ id: e.eventId, name: e.name }));
    },
    loadZones: async (eventId) => (await api.getEvent(eventId)).zones ?? [],
    uploadAsset: (file) => api.uploadAsset(file),
    onChange: (value) => {
      if (document.activeElement !== json) json.value = JSON.stringify(value, null, 2);
      $("playError").textContent = "";
    },
  });
  json.addEventListener("change", () => {
    try {
      playEditor().setValue(JSON.parse(json.value));
      $("playError").textContent = "";
    } catch (err) {
      $("playError").textContent = L("peBadJson", err.message);
    }
  });
  return _playEditor;
}

$("playModal").addEventListener("submit", async (ev) => {
  ev.preventDefault();
  const form = ev.target;
  const body = playEditor().getValue();
  const play = {
    clientId: form.elements.clientId.value,
    name: form.elements.name.value.trim(),
    description: form.elements.description.value.trim() || null,
    assets: body.assets ?? [],
    effects: body.effects ?? body.actions ?? [],
  };
  try {
    if (editingPlayId) await api.updatePlay(editingPlayId, play);
    else await api.createPlay(play);
    closeModal(form);
    await refresh();
  } catch (err) {
    $("playError").textContent = L("errorPrefix", err.message);
  }
});

$("deletePlayBtn").addEventListener("click", async () => {
  try {
    await api.deletePlay(editingPlayId);
    closeModal($("playModal"));
    await refresh();
  } catch (err) {
    $("playError").textContent = L("errorPrefix", err.message);
  }
});

// --- Clients view ------------------------------------------------------------------

function renderClients() {
  const tbody = $("clientRows");
  tbody.replaceChildren();
  if (clients.length === 0) tbody.append(el("tr", {}, el("td", { colspan: "4", class: "empty" }, L("adminNoClients"))));
  for (const c of clients) {
    tbody.append(
      el(
        "tr",
        {},
        el("td", {}, c.name),
        el("td", {}, enumLabel("clientType", c.clientType)),
        el("td", { class: "num" }, events.filter((e) => e.clientId === c.clientId).length),
        el("td", { class: "num" }, plays.filter((p) => p.clientId === c.clientId).length)
      )
    );
  }
}

let afterClientCreated = null; // re-open the event form with the new client selected
function openClientModal(then = null) {
  const form = $("clientModal");
  form.reset();
  $("clientError").textContent = "";
  fillSelect(form.elements.clientType, CLIENT_TYPES, "clientType", "club");
  afterClientCreated = then;
  openModal(form);
  form.elements.name.focus();
}
$("newClientBtn").addEventListener("click", () => openClientModal());

$("clientModal").addEventListener("submit", async (ev) => {
  ev.preventDefault();
  const form = ev.target;
  try {
    const created = await api.createClient({ name: form.elements.name.value.trim(), clientType: form.elements.clientType.value });
    closeModal(form);
    await refresh();
    afterClientCreated?.(created);
  } catch (err) {
    $("clientError").textContent = L("errorPrefix", err.message);
  }
});

// --- Places view ------------------------------------------------------------------
// A place = location + seat map (stands > sections > rows). The editor keeps the layout in
// memory, draws it live (same geometry as the server's app/places.py seat_points), and saves
// it whole.

const SEAT_PITCH = 10;
const MAX_ZONE_CARDS = 60; // one zone per seat can be thousands of QR cards
let editingPlaceId = null;
let placeLayout = { stands: [], focal: null };

function renderPlaces() {
  const tbody = $("placeRows");
  tbody.replaceChildren();
  if (placeList.length === 0) tbody.append(el("tr", {}, el("td", { colspan: "5", class: "empty" }, L("adminNoPlaces"))));
  for (const p of placeList) {
    tbody.append(el("tr", { class: "clickable", onclick: () => openPlaceModal(p.placeId) },
      el("td", {}, el("strong", {}, p.name), p.address ? el("div", { class: "sub" }, p.address) : null),
      el("td", {}, enumLabel("placeType", p.placeType)),
      el("td", { class: "hide-sm" }, `${p.lat.toFixed(4)}, ${p.lng.toFixed(4)}`),
      el("td", { class: "num" }, L("adminPlaceSeatsSummary", p.seatCount, p.sectionCount, p.standCount)),
      el("td", { class: "num" }, p.eventCount)));
  }
}

function seatPoints(layout) {
  const out = [];
  for (const stand of layout.stands) {
    for (const sec of stand.sections) {
      const a = (sec.angle || 0) * Math.PI / 180, ca = Math.cos(a), sa = Math.sin(a);
      const widest = Math.max(...sec.rows.map((r) => r.seats));
      sec.rows.forEach((row, ri) => {
        const pad = (widest - row.seats) / 2;
        for (let i = 0; i < row.seats; i++) {
          const dx = (pad + i) * SEAT_PITCH, dy = ri * SEAT_PITCH;
          out.push({ stand: stand.standId, x: (sec.x || 0) + dx * ca - dy * sa, y: (sec.y || 0) + dx * sa + dy * ca });
        }
      });
    }
  }
  return out;
}

const STAND_COLORS = ["#E8412B", "#F28C1E", "#F6C21C", "#6CC24A", "#3BA5E8", "#A56CE8"];
const SVG = "http://www.w3.org/2000/svg";
const svgEl = (tag, attrs) => {
  const n = document.createElementNS(SVG, tag);
  for (const [k, v] of Object.entries(attrs)) n.setAttribute(k, v);
  return n;
};

function drawPlaceMap() {
  const svg = $("placeMap");
  svg.replaceChildren();
  const f = placeLayout.focal;
  if (f) {
    svg.append(svgEl("rect", { x: f.x, y: f.y, width: f.w, height: f.h, rx: 12, fill: f.kind === "pitch" ? "#1f6b3a" : f.kind === "court" ? "#8a5a2b" : "#3a3f48" }));
    const label = svgEl("text", { x: f.x + f.w / 2, y: f.y + f.h / 2 + 12, "text-anchor": "middle", fill: "#fff", "font-size": 36, opacity: 0.7 });
    label.textContent = L(`focal_${f.kind}`);
    svg.append(label);
  }
  const colorOf = Object.fromEntries(placeLayout.stands.map((s, i) => [s.standId, STAND_COLORS[i % STAND_COLORS.length]]));
  const pts = seatPoints(placeLayout);
  const r = pts.length > 4000 ? 2.5 : 3.5;
  for (const p of pts) svg.append(svgEl("circle", { cx: p.x.toFixed(1), cy: p.y.toFixed(1), r, fill: colorOf[p.stand] }));
  for (const stand of placeLayout.stands) {
    for (const sec of stand.sections) {
      const t = svgEl("text", { x: sec.x, y: (sec.y || 0) - 6, fill: "#fff", "font-size": 18 });
      t.textContent = sec.sectionId;
      svg.append(t);
    }
  }
  const sections = placeLayout.stands.flatMap((s) => s.sections);
  $("placeCounts").textContent = L("adminPlaceSeatsSummary", pts.length, sections.length, placeLayout.stands.length);
  $("placeJson").value = JSON.stringify(placeLayout, null, 2);
}

const rowLabels = (n, letters) => Array.from({ length: n }, (_, i) => (letters ? String.fromCharCode(65 + (i % 26)) + (i >= 26 ? Math.floor(i / 26) : "") : String(i + 1)));

function numInput(value, onchange, attrs = {}) {
  const input = el("input", { type: "number", step: "any", ...attrs });
  input.value = value;
  input.addEventListener("input", () => { onchange(Number(input.value)); drawPlaceMap(); });
  return input;
}
function textInput(value, onchange, attrs = {}) {
  const input = el("input", { type: "text", ...attrs });
  input.value = value ?? "";
  input.addEventListener("input", () => { onchange(input.value.trim()); drawPlaceMap(); });
  return input;
}

function renderStandRows() {
  const box = $("standRows");
  box.replaceChildren();
  placeLayout.stands.forEach((stand, si) => {
    const sections = el("div", {});
    if (stand.sections.length) {
      sections.append(el("div", { class: "secRow secHead" },
        ...["adminSecId", "adminSecName", "adminSecGate", "adminSecRows", "adminSecSeats", "adminSecLetters", "X", "Y", "adminSecAngle"].map((k) => el("span", {}, k.length > 2 ? L(k) : k)), el("span", {})));
    }
    stand.sections.forEach((sec, ci) => {
      const uniform = sec.rows.every((r) => r.seats === sec.rows[0].seats);
      const letters = /^[A-Z]/.test(sec.rows[0]?.row ?? "1");
      const reshape = (n, seats, useLetters) => {
        sec.rows = rowLabels(Math.max(1, Math.min(200, n || 1)), useLetters).map((row) => ({ row, seats: Math.max(1, Math.min(500, seats || 1)) }));
      };
      const lettersBox = el("input", { type: "checkbox", title: L("adminSecLetters") });
      lettersBox.checked = letters;
      lettersBox.addEventListener("change", () => { reshape(sec.rows.length, sec.rows[0].seats, lettersBox.checked); drawPlaceMap(); });
      sections.append(el("div", { class: "secRow" },
        textInput(sec.sectionId, (v) => (sec.sectionId = v), { maxlength: "20", required: "" }),
        textInput(sec.name, (v) => (sec.name = v), { maxlength: "60" }),
        textInput(sec.gate, (v) => (sec.gate = v || null), { maxlength: "20" }),
        numInput(sec.rows.length, (v) => reshape(v, sec.rows[0].seats, letters), { min: "1", max: "200" }),
        numInput(uniform ? sec.rows[0].seats : "", (v) => reshape(sec.rows.length, v, letters), { min: "1", max: "500", placeholder: uniform ? "" : L("adminSecMixed") }),
        lettersBox,
        numInput(sec.x ?? 0, (v) => (sec.x = v)),
        numInput(sec.y ?? 0, (v) => (sec.y = v)),
        numInput(sec.angle ?? 0, (v) => (sec.angle = v)),
        el("button", { type: "button", class: "btn small", onclick: () => { stand.sections.splice(ci, 1); renderStandRows(); } }, "×")));
    });
    box.append(el("div", { class: "stand" },
      el("div", { class: "head" },
        textInput(stand.standId, (v) => (stand.standId = v), { maxlength: "20", required: "" }),
        textInput(stand.name, (v) => (stand.name = v), { maxlength: "60", required: "" }),
        el("button", { type: "button", class: "btn small", onclick: () => {
          const n = placeLayout.stands.flatMap((s) => s.sections).length + 1;
          stand.sections.push({ sectionId: `S${n}`, name: "", gate: null, rows: rowLabels(10, false).map((row) => ({ row, seats: 20 })), x: 400, y: 400, angle: 0 });
          renderStandRows();
        } }, L("adminAddSection")),
        el("button", { type: "button", class: "btn small", onclick: () => { placeLayout.stands.splice(si, 1); renderStandRows(); } }, L("adminRemove"))),
      sections));
  });
  if (!placeLayout.stands.length) box.append(el("p", { class: "sub" }, L("adminPlaceEmptyMap")));
  drawPlaceMap();
}

async function openPlaceModal(placeId = null) {
  const form = $("placeModal");
  form.reset();
  $("placeError").textContent = "";
  editingPlaceId = placeId;
  fillSelect(form.elements.placeType, PLACE_TYPES, "placeType", "stadium");
  $("placeModalTitle").textContent = L(placeId ? "adminEditPlace" : "adminNewPlace");
  $("deletePlaceBtn").hidden = !placeId;
  placeLayout = { stands: [], focal: null };
  if (placeId) {
    try {
      const p = await api.getPlace(placeId);
      form.elements.name.value = p.name;
      form.elements.placeType.value = p.placeType;
      form.elements.address.value = p.address ?? "";
      form.elements.center.value = `${p.lat}, ${p.lng}`;
      form.elements.radius.value = p.radiusM;
      form.elements.beaconUuid.value = p.beaconUuid ?? "";
      placeLayout = p.layout;
    } catch (err) {
      return showError(L("errorPrefix", err.message));
    }
  }
  renderStandRows();
  openModal(form);
  form.elements.name.focus();
}

$("newPlaceBtn").addEventListener("click", () => openPlaceModal());
$("addStandBtn").addEventListener("click", () => {
  const n = placeLayout.stands.length + 1;
  placeLayout.stands.push({ standId: `stand${n}`, name: `${L("adminStand")} ${n}`, sections: [] });
  renderStandRows();
});
$("placeTemplateBtn").addEventListener("click", async () => {
  if (placeLayout.stands.length && !window.confirm(L("adminPlaceTemplateReplace"))) return;
  try {
    placeLayout = await api.placeTemplate($("placeModal").elements.placeType.value);
    renderStandRows();
  } catch (err) {
    $("placeError").textContent = L("errorPrefix", err.message);
  }
});
$("placeJsonApply").addEventListener("click", () => {
  try {
    const parsed = JSON.parse($("placeJson").value);
    if (!Array.isArray(parsed.stands)) throw new Error("stands");
    placeLayout = parsed;
    $("placeError").textContent = "";
    renderStandRows();
  } catch (err) {
    $("placeError").textContent = L("adminBadJson", err.message);
  }
});
$("deletePlaceBtn").addEventListener("click", async () => {
  if (!editingPlaceId || !window.confirm(L("adminDeletePlaceConfirm"))) return;
  try {
    await api.deletePlace(editingPlaceId);
    closeModal($("placeModal"));
    await refresh();
  } catch (err) {
    $("placeError").textContent = L("errorPrefix", err.message);
  }
});
$("placeModal").addEventListener("submit", async (ev) => {
  ev.preventDefault();
  const f = ev.target;
  let body;
  try {
    const [[lat, lng]] = parseCoords(f.elements.center.value);
    body = {
      name: f.elements.name.value.trim(),
      placeType: f.elements.placeType.value,
      address: f.elements.address.value.trim() || null,
      lat, lng,
      radiusM: Number(f.elements.radius.value) || 300,
      beaconUuid: f.elements.beaconUuid.value.trim() || null,
      layout: placeLayout,
    };
  } catch (err) {
    $("placeError").textContent = err.message;
    return;
  }
  try {
    if (editingPlaceId) await api.updatePlace(editingPlaceId, body);
    else await api.createPlace(body);
    closeModal(f);
    await refresh();
  } catch (err) {
    $("placeError").textContent = L("errorPrefix", err.message);
  }
});

/** Drawer: host the event at a place, and (re)generate its zones from the place's map. */
function placeZoneControls(summary) {
  const msg = el("span", { class: "sub" });
  if (!summary.placeId) {
    if (!placeList.length) return el("p", { class: "sub" }, L("adminNoPlaceForZones"));
    const pick = el("select", {}, placeList.map((p) => el("option", { value: p.placeId }, p.name)));
    return el("div", { class: "zoneGen" }, el("span", { class: "sub" }, L("adminHostAt")), pick,
      el("button", { type: "button", class: "btn small", onclick: async () => {
        try {
          await api.setEventPlace(summary.eventId, pick.value);
          await refresh();
        } catch (err) { msg.textContent = L("errorPrefix", err.message); }
      } }, L("adminAttachPlace")), msg);
  }
  const gran = el("select", {}, ZONE_GRANULARITIES.map((g) => el("option", { value: g }, L(`granularity_${g}`))));
  return el("div", { class: "zoneGen" }, el("span", { class: "sub" }, L("adminZonesFromMap")), gran,
    el("button", { type: "button", class: "btn small", onclick: async () => {
      if (!window.confirm(L("adminZonesReplaceConfirm"))) return;
      try {
        openEventDetail = await api.zonesFromPlace(summary.eventId, gran.value, lang);
        await refresh();
      } catch (err) { msg.textContent = L("errorPrefix", err.message); }
    } }, L("adminGenerateZones")), msg);
}

// --- New event ------------------------------------------------------------------------

const form = $("newEventModal");
const NEW_CLIENT = "__new__";

function addZoneRow(value = "") {
  const input = el("input", { type: "text", placeholder: L("adminZonePlaceholder"), maxlength: "60", "data-role": "label" });
  input.value = value;
  const majors = el("input", { type: "text", placeholder: L("adminZoneMajorsPlaceholder"), title: L("adminZoneMajors"), "data-role": "majors" });
  const geo = el("input", { type: "text", class: "geo", placeholder: L("adminZoneGeofence"), "data-role": "geofence" });
  const seats = el("input", { type: "text", class: "geo", placeholder: L("adminZoneSeats"), "data-role": "seats" });
  const row = el("div", { class: "zoneRow" }, input, majors, el("button", { type: "button", class: "btn small", onclick: () => row.remove() }, L("adminRemove")), seats, geo);
  $("zoneRows").append(row);
  return input;
}

/** Seat ranges: "[gate/]section:rows:seats; ..." e.g. "G3/12:1-10:1-20; 14:A-F".
 * Rows/seats may be a range "a-b", a single value, or omitted (= all). */
function parseSeatRanges(text) {
  return text
    .split(";")
    .map((part) => part.trim())
    .filter(Boolean)
    .map((part) => {
      let gate = null;
      if (part.includes("/")) [gate, part] = part.split("/").map((x) => x.trim());
      const [section, rows, seatsSpec] = part.split(":").map((x) => x?.trim());
      if (!section) throw new Error(L("adminBadSeats"));
      const range = (spec) => {
        if (!spec) return [null, null];
        const [a, b] = spec.split("-").map((x) => x.trim());
        return [a || null, b || null];
      };
      const [rowFrom, rowTo] = range(rows);
      const [seatFrom, seatTo] = range(seatsSpec);
      const r = { section };
      if (gate) r.gate = gate;
      if (rowFrom) r.rowFrom = rowFrom;
      if (rowTo) r.rowTo = rowTo;
      if (seatFrom) r.seatFrom = seatFrom;
      if (seatTo) r.seatTo = seatTo;
      return r;
    });
}

/** "32.1,34.8; 32.2,34.9" -> [[32.1,34.8],[32.2,34.9]]. Throws on bad input. */
function parseCoords(text) {
  return text
    .split(";")
    .map((pair) => pair.trim())
    .filter(Boolean)
    .map((pair) => {
      const [lat, lng] = pair.split(",").map((n) => Number(n.trim()));
      if (!Number.isFinite(lat) || !Number.isFinite(lng) || Math.abs(lat) > 90 || Math.abs(lng) > 180) {
        throw new Error(L("adminBadCoords"));
      }
      return [lat, lng];
    });
}

/** "North stand" -> "north-stand"; non-Latin labels (e.g. Hebrew) fall
 * back to zone-N so ids stay URL/QR-safe ASCII. Deduplicated per event. */
function zoneIdsFor(labels) {
  const used = new Set();
  return labels.map((label, i) => {
    let base = label.toLowerCase().normalize("NFKD").replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "");
    if (!base) base = `zone-${i + 1}`;
    let id = base;
    for (let n = 2; used.has(id); n++) id = `${base}-${n}`;
    used.add(id);
    return id;
  });
}

function fillClientSelect(selected) {
  form.elements.clientId.replaceChildren(
    ...clients.map((c) => el("option", { value: c.clientId }, `${c.name} (${enumLabel("clientType", c.clientType)})`)),
    el("option", { value: NEW_CLIENT }, L("adminNewClientOption"))
  );
  if (selected) form.elements.clientId.value = selected;
}

form.elements.placeId.addEventListener("change", () => {
  const p = placeList.find((x) => x.placeId === form.elements.placeId.value);
  if (p && !form.elements.venue.value.trim()) form.elements.venue.value = p.name;
});

form.elements.clientId.addEventListener("change", () => {
  if (form.elements.clientId.value !== NEW_CLIENT) return;
  openClientModal((created) => {
    fillClientSelect(created.clientId);
    openModal(form);
  });
});

$("newEventBtn").addEventListener("click", () => {
  form.reset();
  $("formError").textContent = "";
  $("zoneRows").replaceChildren();
  addZoneRow();
  fillClientSelect(clients[0]?.clientId);
  form.elements.placeId.replaceChildren(el("option", { value: "" }, L("adminNoPlace")), ...placeList.map((p) => el("option", { value: p.placeId }, `${p.name} (${enumLabel("placeType", p.placeType)})`)));
  fillSelect(form.elements.eventType, EVENT_TYPES, "eventType", "sports_game");
  fillSelect(form.elements.defaultUserType, USER_TYPES, "userType", "fans");
  // Default to tonight 20:00 local, a sensible starting point to edit.
  const d = new Date();
  d.setHours(20, 0, 0, 0);
  if (d < new Date()) d.setDate(d.getDate() + 1);
  form.elements.start.value = toLocalInput(d);
  openModal(form);
  if (!clients.length) openClientModal((created) => fillClientSelect(created.clientId));
  else form.elements.name.focus();
});
$("addZoneBtn").addEventListener("click", () => addZoneRow().focus());

form.addEventListener("submit", async (ev) => {
  ev.preventDefault();
  let payload;
  try {
    if (form.elements.clientId.value === NEW_CLIENT || !form.elements.clientId.value) throw new Error(L("adminNeedClientFirst"));
    const rows = [...$("zoneRows").querySelectorAll(".zoneRow")]
      .map((row) => ({
        label: row.querySelector('[data-role="label"]').value.trim(),
        majors: row.querySelector('[data-role="majors"]').value,
        geofence: row.querySelector('[data-role="geofence"]').value.trim(),
        seats: row.querySelector('[data-role="seats"]').value.trim(),
      }))
      .filter((r) => r.label);
    const ids = zoneIdsFor(rows.map((r) => r.label));
    const zones = rows.map((r, i) => {
      const zone = {
        zoneId: ids[i],
        label: r.label,
        beaconMajors: r.majors.split(",").map((n) => n.trim()).filter(Boolean).map(Number).filter((n) => Number.isInteger(n) && n >= 0 && n <= 65535),
      };
      if (r.seats) zone.seats = parseSeatRanges(r.seats);
      if (r.geofence) {
        zone.geofence = parseCoords(r.geofence);
        if (zone.geofence.length < 3) throw new Error(L("adminBadCoords"));
      }
      return zone;
    });
    payload = {
      clientId: form.elements.clientId.value,
      eventType: form.elements.eventType.value,
      defaultUserType: form.elements.defaultUserType.value,
      name: form.elements.name.value.trim(),
      venue: form.elements.venue.value.trim(),
      startTimeUtc: new Date(form.elements.start.value).toISOString(), // datetime-local is local time; send UTC
      zones,
    };
    if (form.elements.placeId.value) payload.placeId = form.elements.placeId.value;
    const beaconUuid = form.elements.beaconUuid.value.trim();
    if (beaconUuid) payload.beaconUuid = beaconUuid;
    const center = form.elements.venueCenter.value.trim();
    if (center) {
      const [[lat, lng]] = parseCoords(center);
      payload.venueLat = lat;
      payload.venueLng = lng;
      payload.venueRadiusM = Number(form.elements.venueRadius.value) || 300;
    }
  } catch (err) {
    $("formError").textContent = err.message;
    return;
  }
  const submit = form.querySelector("button[type=submit]");
  submit.disabled = true;
  submit.textContent = L("adminCreating");
  $("formError").textContent = "";
  try {
    const created = await api.createEvent(payload);
    // At a place with no zones typed in: one zone per section of its map.
    if (payload.placeId && !payload.zones.length) await api.zonesFromPlace(created.eventId, "section", lang).catch(() => null);
    form.classList.remove("open");
    await refresh();
    openDrawer(created.eventId);
  } catch (err) {
    $("formError").textContent = L("errorPrefix", err.message);
  } finally {
    submit.disabled = false;
    submit.textContent = L("adminCreate");
  }
});

// --- Admins ---------------------------------------------------------------------

const ALL_EFFECT_TYPES = ["screen_paint", "flash", "photo", "video", "audio"];

async function loadPolicies() {
  $("policiesError").textContent = "";
  try {
    const policies = await api.listEventTypePolicies();
    $("policyHead").replaceChildren(
      el("tr", {}, el("th", {}, L("adminColType")), ...ALL_EFFECT_TYPES.map((type) => el("th", {}, L(`perm_${type}`))))
    );
    $("policyRows").replaceChildren(
      ...policies.map((p) =>
        el(
          "tr",
          {},
          el("td", {}, L(`eventType_${p.eventType}`)),
          ...ALL_EFFECT_TYPES.map((type) => {
            const box = el("input", { type: "checkbox" });
            box.checked = p.allowedEffectTypes.includes(type);
            box.addEventListener("change", async () => {
              const next = ALL_EFFECT_TYPES.filter((t) => (t === type ? box.checked : p.allowedEffectTypes.includes(t)));
              try {
                p.allowedEffectTypes = (await api.saveEventTypePolicy(p.eventType, next)).allowedEffectTypes;
              } catch (err) {
                box.checked = !box.checked;
                $("policiesError").textContent = err.message;
              }
            });
            return el("td", {}, box);
          })
        )
      )
    );
  } catch (err) {
    $("policiesError").textContent = err.message;
  }
}

async function loadAdmins() {
  try {
    const admins = await api.listAccounts("admin");
    const tbody = $("adminRows");
    tbody.replaceChildren(
      ...admins.map((a) =>
        el(
          "tr",
          {},
          el("td", {}, a.name ?? "—"),
          el("td", { dir: "ltr" }, `+${a.mobileNo}`),
          el(
            "td",
            {},
            a.accountId === auth.account?.accountId
              ? L("adminYou")
              : el("button", { class: "btn small", type: "button", onclick: () => removeAdmin(a) }, L("adminRemoveAdmin"))
          )
        )
      )
    );
  } catch (err) {
    $("adminsError").textContent = err.message;
  }
}

async function removeAdmin(a) {
  if (!confirm(L("adminRemoveAdminConfirm", a.name ?? `+${a.mobileNo}`))) return;
  try {
    await api.putAccount({ mobileNo: a.mobileNo, role: "fan" });
    loadAdmins();
  } catch (err) {
    $("adminsError").textContent = err.message;
  }
}

$("addAdminForm").addEventListener("submit", async (ev) => {
  ev.preventDefault();
  const form = ev.target;
  $("adminsError").textContent = "";
  try {
    await api.putAccount({ mobileNo: form.elements.mobile.value, name: form.elements.name.value || null, role: "admin" });
    form.reset();
    loadAdmins();
  } catch (err) {
    $("adminsError").textContent = err.message;
  }
});

// --- Sign-in (backend/app/auth.py: WhatsApp pairing, or a code sent over WhatsApp) ---------

let pairingTimer = null;

function stopPairing() {
  clearInterval(pairingTimer);
  pairingTimer = null;
  $("waStatus").textContent = "";
}

function showSignedOut(message = "") {
  stopPairing();
  auth.clear();
  document.body.classList.add("signed-out");
  $("loginError").textContent = message;
}

async function signedIn(tokens) {
  stopPairing();
  auth.save(tokens);
  if (tokens.account.role !== "admin") return showSignedOut(L("authNotAdmin"));
  enterAdmin();
}

function enterAdmin() {
  document.body.classList.remove("signed-out");
  $("loginError").textContent = "";
  $("accountName").textContent = auth.account?.name || `+${auth.account?.mobileNo ?? ""}`;
  refresh();
}

api.onSignedOut = () => showSignedOut(L("authExpired"));

$("waBtn").addEventListener("click", async () => {
  $("loginError").textContent = "";
  stopPairing();
  try {
    const { url, expiresIn } = await api.pairingStart();
    // wa.me opens WhatsApp on a phone, or WhatsApp Desktop/Web on a computer.
    window.open(url, "_blank", "noopener");
    $("waStatus").textContent = L("authWaiting");
    const deadline = Date.now() + expiresIn * 1000;
    pairingTimer = setInterval(async () => {
      if (Date.now() > deadline) {
        stopPairing();
        $("loginError").textContent = L("authPairingExpired");
        return;
      }
      try {
        const tokens = await api.pairingPoll();
        if (tokens) signedIn(tokens);
      } catch (err) {
        stopPairing();
        $("loginError").textContent = err.message;
      }
    }, 2000);
  } catch (err) {
    $("loginError").textContent = err.message;
  }
});

$("codeForm").addEventListener("submit", async (ev) => {
  ev.preventDefault();
  $("loginError").textContent = "";
  const mobile = ev.target.elements.mobile.value;
  try {
    await api.otpRequest(mobile);
    $("codeStep").hidden = false;
    ev.target.elements.code.focus();
    $("waStatus").textContent = L("authCodeSent");
  } catch (err) {
    $("loginError").textContent = err.message;
  }
});

$("verifyBtn").addEventListener("click", async () => {
  const form = $("codeForm");
  $("loginError").textContent = "";
  try {
    signedIn(await api.otpVerify(form.elements.mobile.value, form.elements.code.value.trim()));
  } catch (err) {
    $("loginError").textContent = err.message;
  }
});

$("signOutBtn").addEventListener("click", async () => {
  await api.logout().catch(() => {});
  showSignedOut();
});

if (auth.signedIn) {
  if (auth.account?.role === "admin") enterAdmin();
  else showSignedOut(L("authNotAdmin"));
}
setInterval(refresh, POLL_MS);
