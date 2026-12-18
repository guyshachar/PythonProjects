import { EFFECT_TYPES, allowedEffectTypes, isMuted, isScreenOff, setEffectAllowed, setMuted, setScreenOff } from "./effectPermissions.js?v=dev";
import { ApiClient } from "./apiClient.js?v=dev";
import { TimeSync } from "./timeSync.js?v=dev";
import { ProgramRunner } from "./programRunner.js?v=dev";
import { WakeLockKeeper } from "./wakeLock.js?v=dev";
import { AssetStore } from "./assetStore.js?v=dev";
import { LocationReporter, userIdFor } from "./locationReporter.js?v=dev";
import { SUPPORTED_LANGS, applyLangToDocument, detectLang, saveLang, t } from "./i18n.js?v=dev";

// Real join flow: open this page as
//   index.html?event=<eventId>[&qr=<qrToken>][&userType=fans|supporters|public_crowd]
//                             [&section=..&row=..&seat=..[&gate=..]]
// `qr` comes from the venue's zone QR code and is optional — without it
// you join as zone "ALL": an unscanned viewer still gets whole-venue
// actions, just not zone-scoped ones, which is the correct fail-safe per
// docs/ARCHITECTURE.md §3. `userType` (e.g. on links handed out in the home
// end) overrides the event's default user type.
//
// The page runs the event's whole program — every scheduled play
// (programRunner.js). All of their assets are downloaded and primed
// before any engine starts; if one fails on first load, main() throws
// rather than starting a program some actions can't render
// (docs/ARCHITECTURE.md §5). The program is re-polled every 30s so plays
// scheduled or edited later are picked up without a reload.
//
// A "Tap to join" gate blocks starting the engine (not the setup work
// before it — that runs immediately) because Chrome/Safari refuse
// audio/video autoplay-with-sound until the page has seen a user
// gesture; without it, every video/audio cue silently no-ops at fire
// time with no network to blame — confirmed via a live-browser test
// (NotAllowedError from a bare page-load with no click).

// Served by the API itself (/web/ in production) -> same origin; the local dev server (:8080) -> :5100.
const API_BASE = window.CHEERAPP_API_BASE || (location.pathname.startsWith("/web/") ? location.origin : "http://localhost:5100");
const PROGRAM_POLL_INTERVAL_MS = 60_000; // while nothing is scheduled yet (a live "program_changed" wakes it sooner)
// Program changes arrive over the live channel ("program_changed"); this slow re-download is
// only the backup for a phone whose live connection was down at the time.
const PROGRAM_REFRESH_MS = 300_000; // once running
const PROGRAM_CHANGED_SPREAD_MS = 3_000; // a crowd re-downloads over 3 s, not all at once

const stage = document.getElementById("stage");
const statusEl = document.getElementById("status");

// Language: applied before anything else runs, so RTL layout (Hebrew)
// and the join button's text are correct from first paint, not just
// after async setup. See i18n.js for the en/he→default resolution order.
const lang = detectLang();
showAdminLink(lang); // before joining too
applyLangToDocument(lang);
document.title = t(lang, "pageTitle");
document.getElementById("joinBtn").textContent = t(lang, "joinBtn");
initLangSwitch(lang);
setStatus(t(lang, "loading"));

function setStatus(text) {
  statusEl.textContent = text;
}

/** Wires the EN/עב buttons: picking one saves it as the user's default
 * (this feature's actual ask) and reloads with ?lang= set explicitly,
 * preserving event/qr — simplest correct way to re-render every
 * already-emitted status string in the new language. */
function initLangSwitch(currentLang) {
  for (const btn of document.querySelectorAll("#langSwitch button")) {
    const btnLang = btn.dataset.lang;
    btn.setAttribute("aria-pressed", String(btnLang === currentLang));
    if (!SUPPORTED_LANGS.includes(btnLang)) continue;
    btn.addEventListener("click", () => {
      saveLang(btnLang);
      const url = new URL(window.location.href);
      url.searchParams.set("lang", btnLang);
      window.location.href = url.toString();
    });
  }
}

// --- "Get the app" ------------------------------------------------------------
// A join link / QR (https://<host>/join?...) opens the installed app directly (Universal
// Links / App Links). Landing here on a phone means it isn't installed - or the link was
// opened inside another app's browser - so offer to install or open the app, or carry on.
const TESTFLIGHT_URL = "https://testflight.apple.com/join/WCxP6Ii3";
const ANDROID_PACKAGE = "com.refereex.cheerapp";

function showGetApp() {
  const ua = navigator.userAgent;
  const ios = /iPhone|iPad|iPod/.test(ua) || (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);
  const android = /Android/.test(ua);
  if (!(ios || android) || !window.location.search.includes("event=") || sessionStorage.getItem("cheerapp:getAppDismissed")) return;
  const query = window.location.search.slice(1);
  const box = document.getElementById("getApp");
  document.getElementById("getAppTitle").textContent = t(lang, "getAppTitle");
  document.getElementById("getAppText").textContent = t(lang, ios ? "getAppTextIos" : "getAppTextAndroid");
  const install = document.getElementById("getAppInstall");
  const open = document.getElementById("getAppOpen");
  if (ios) {
    install.href = TESTFLIGHT_URL;
    install.textContent = t(lang, "getAppInstallIos");
    open.href = `cheerapp://join?${query}`;
  } else {
    install.hidden = true; // not on Google Play yet
    // Chrome's intent link: opens the app if installed, else stays on this page.
    open.href = `intent://join?${query}#Intent;scheme=cheerapp;package=${ANDROID_PACKAGE};S.browser_fallback_url=${encodeURIComponent(window.location.href)};end`;
  }
  open.textContent = t(lang, "getAppOpen");
  const dismiss = document.getElementById("getAppDismiss");
  dismiss.textContent = t(lang, "getAppContinue");
  dismiss.addEventListener("click", () => {
    sessionStorage.setItem("cheerapp:getAppDismissed", "1");
    box.hidden = true;
  });
  box.hidden = false;
}
showGetApp();

function getParams() {
  const params = new URLSearchParams(window.location.search);
  // A seat QR (seat-back sticker, or a link printed per seat) carries
  // section/row/seat (+ optional gate) alongside the event id.
  const section = params.get("section"), row = params.get("row"), seatNo = params.get("seat");
  const seat = section && row && seatNo ? { section, row, seat: seatNo, ...(params.get("gate") ? { gate: params.get("gate") } : {}) } : null;
  return { eventId: params.get("event"), qrToken: params.get("qr"), seat, userType: params.get("userType"), playId: params.get("play") };
}

// --- "My seat" (gate/section/row/seat entered by the fan) -------------------
// Saved per event in sessionStorage (anonymous, gone with the tab) and sent
// with every location report; the backend maps it to a zone via the event's
// seat ranges and it outranks every other location signal.

const seatKey = (eventId) => `cheerapp:seat:${eventId}`;
function loadSeat(eventId) {
  try {
    return JSON.parse(sessionStorage.getItem(seatKey(eventId)));
  } catch {
    return null;
  }
}
function saveSeat(eventId, seat) {
  if (seat) sessionStorage.setItem(seatKey(eventId), JSON.stringify(seat));
  else sessionStorage.removeItem(seatKey(eventId));
}

/** @param {() => import('./locationReporter.js').LocationReporter | null} getReporter */
function initSeatPanel(eventId, getReporter) {
  const panel = document.getElementById("seatPanel");
  const btn = document.getElementById("seatBtn");
  const msg = document.getElementById("seatMsg");
  const f = panel.elements;
  for (const [id, key] of [["seatHint", "seatHint"], ["seatSave", "seatSave"], ["seatClear", "seatClear"], ["seatCancel", "seatClose"]]) {
    document.getElementById(id).textContent = t(lang, key);
  }
  for (const [name, key] of [["gate", "seatGate"], ["section", "seatSection"], ["row", "seatRow"], ["seat", "seatSeat"]]) {
    panel.querySelector(`label[for=seat${name[0].toUpperCase()}${name.slice(1)}]`).textContent = t(lang, key);
  }
  const label = () => {
    const s = loadSeat(eventId);
    btn.textContent = s ? t(lang, "seatBtnSet", s.section, s.row, s.seat) : t(lang, "seatBtn");
  };
  label();
  if (!eventId) btn.style.display = "none";

  btn.addEventListener("click", () => {
    const s = loadSeat(eventId) ?? {};
    f.gate.value = s.gate ?? "";
    f.section.value = s.section ?? "";
    f.row.value = s.row ?? "";
    f.seat.value = s.seat ?? "";
    msg.textContent = "";
    panel.classList.add("open");
  });
  document.getElementById("seatCancel").addEventListener("click", () => panel.classList.remove("open"));

  const send = async (seat) => {
    saveSeat(eventId, seat);
    label();
    const reporter = getReporter();
    if (!reporter) return; // picked up when the reporter starts
    msg.textContent = t(lang, "seatSaving");
    const result = await reporter.setSeat(seat);
    if (!result) msg.textContent = t(lang, "seatOffline");
    else if (seat && result.seatRecognized === false) msg.textContent = t(lang, "seatNotRecognized");
    else {
      msg.textContent = seat ? t(lang, "seatRecognized") : "";
      setTimeout(() => panel.classList.remove("open"), seat ? 1200 : 0);
    }
  };
  panel.addEventListener("submit", (ev) => {
    ev.preventDefault();
    const seat = { section: f.section.value.trim(), row: f.row.value.trim(), seat: f.seat.value.trim() };
    if (f.gate.value.trim()) seat.gate = f.gate.value.trim();
    send(seat);
  });
  document.getElementById("seatClear").addEventListener("click", () => send(null));
}

/** Resolves on the first tap of the join gate — starts listening
 * immediately so it can resolve while setup work is still in flight. */
function waitForTap() {
  return new Promise((resolve) => {
    document.getElementById("joinBtn").addEventListener("click", () => resolve(), { once: true });
  });
}

function removeJoinGate() {
  document.getElementById("joinGate")?.remove();
}

/** Holds a fan-role connection to the event's live channel so the admin
 * screen can count connected devices (backend EventSummary.connectedDevices).
 * Presence only — the show never depends on it (docs/ARCHITECTURE.md §4),
 * so failures just retry quietly in the background. */
// --- "Run now" pushed over the live channel ---------------------------------
// The admin's Run now starts a play in ~10 s; the server pushes it here at once (the program
// endpoint is edge-cached, so a refresh could see it up to ~40 s late). Pushed runs are merged
// into every program we use until they've finished.
const pushedRuns = [];
let onPushed = () => {};
let onProgramChanged = () => {};

function mergePushed(program) {
  const known = new Set(program.plays.map((sp) => sp.scheduleId));
  const cutoff = Date.now() - 5 * 60_000;
  const extra = pushedRuns.filter((sp) => !known.has(sp.scheduleId) && Date.parse(sp.startAtUtc) > cutoff);
  if (!extra.length) return program;
  const plays = [...program.plays, ...extra].sort((a, b) => Date.parse(a.startAtUtc) - Date.parse(b.startAtUtc));
  return { ...program, plays };
}

function handleLiveMessage(raw) {
  let msg;
  try {
    msg = JSON.parse(raw);
  } catch {
    return;
  }
  if (msg?.type === "program_changed") {
    setTimeout(() => onProgramChanged(msg.v), Math.random() * PROGRAM_CHANGED_SPREAD_MS);
    return;
  }
  if (msg?.type !== "run_now" || !msg.scheduledPlay) return;
  const sp = msg.scheduledPlay;
  if (!pushedRuns.some((p) => p.scheduleId === sp.scheduleId)) pushedRuns.push(sp);
  const text = t(lang, "runNowNotice", sp.play.name);
  if ("Notification" in window && Notification.permission === "granted" && document.hidden) new Notification(text);
  onPushed();
}

function keepPresence(eventId, userId) {
  const wsUrl = `${API_BASE.replace(/^http/, "ws")}/events/${encodeURIComponent(eventId)}/live?role=fan&userId=${encodeURIComponent(userId)}`;
  let ws = null;
  let closed = false;
  const connect = () => {
    if (closed) return;
    try {
      ws = new WebSocket(wsUrl);
    } catch {
      setTimeout(connect, 5000);
      return;
    }
    ws.addEventListener("close", () => setTimeout(connect, 5000));
    ws.addEventListener("message", (e) => handleLiveMessage(e.data));
  };
  connect();
  return () => {
    closed = true;
    ws?.close();
  };
}

/** Poll the program until at least one play is scheduled. */
async function waitForProgram(api, eventId, onWaiting) {
  let v = null;
  for (;;) {
    const program = mergePushed(await api.getProgram(eventId, v));
    if (program.plays.length) return program;
    onWaiting();
    // A pushed "run now" or "program_changed" ends the wait at once.
    v = await new Promise((resolve) => {
      setTimeout(() => resolve(null), PROGRAM_POLL_INTERVAL_MS);
      onPushed = () => resolve(null);
      onProgramChanged = resolve;
    });
  }
}

async function main() {
  const { eventId, qrToken, seat: seatFromUrl, userType, playId } = getParams();
  if (!eventId && playId) return playSolo(playId);
  if (seatFromUrl) saveSeat(eventId, seatFromUrl);
  let awaitingTap = false;
  let locReporter = null; // not "location": would shadow window.location
  initSeatPanel(eventId, () => locReporter);
  if (!eventId) {
    removeJoinGate();
    setStatus(t(lang, "noEvent"));
    showCatalog();
    return;
  }

  const tapped = waitForTap(); // listening now; awaited later, right before anything needs to autoplay

  const api = new ApiClient(API_BASE);

  setStatus(t(lang, "joiningEvent"));
  const event = await api.getEvent(eventId); // throws (and aborts main()) if the event doesn't exist

  setStatus(t(lang, "joined", event.name));
  // Register as a participant (anonymous per-event id). Best-effort: the show
  // doesn't depend on it, and location reports would create the user anyway.
  api.joinEvent(eventId, userIdFor(eventId), ["fans", "supporters", "public_crowd"].includes(userType) ? userType : null,
    allowedEffectTypes()).catch(() => {});
  setupEffects(lang, () => api.joinEvent(eventId, userIdFor(eventId), null, allowedEffectTypes()).catch(() => {}));
  setupQuickSwitches(lang);
  const stopPresence = keepPresence(eventId, userIdFor(eventId));
  // Closing the page = leaving: the admin's counts drop at once.
  window.addEventListener("pagehide", () => {
    fetch(`${API_BASE}/events/${encodeURIComponent(eventId)}/users/${encodeURIComponent(userIdFor(eventId))}`, { method: "DELETE", keepalive: true }).catch(() => {});
  });
  const timeSync = new TimeSync(`${API_BASE}/time`);
  const timeSyncStarted = timeSync.start();

  let zoneId = "ALL";
  if (qrToken) {
    try {
      const { zoneId: resolved } = await api.checkin(eventId, qrToken);
      zoneId = resolved;
    } catch {
      // Unrecognized/expired QR token — fall back to ALL rather than
      // blocking the join; the fan still sees whole-venue cues.
      setStatus(t(lang, "qrNotRecognized"));
    }
  }

  // Continuous location (QR + GPS, fused server-side): the zone can change
  // mid-show if the fan moves; the CueEngine reads it at fire time.
  locReporter = new LocationReporter(API_BASE, eventId, {
    qrToken,
    seat: loadSeat(eventId),
    onZone: (r) => {
      const changed = zoneId !== (r.zoneId ?? "ALL");
      zoneId = r.zoneId ?? "ALL";
      if (changed && awaitingTap) setStatus(t(lang, "readyTap", zoneId)); // countdown/live text refreshes itself every second
    },
  });
  locReporter.start();

  await timeSyncStarted;
  setStatus(t(lang, "syncedWaitingShow", zoneId, Math.round(timeSync.confidenceMs)));

  let program = await waitForProgram(api, eventId, () => setStatus(t(lang, "waitingForPublish", zoneId)));

  const audioHost = document.createElement("div");
  audioHost.style.display = "none";
  document.body.appendChild(audioHost);
  let wasBackgrounded = false;
  const assetStore = new AssetStore();
  const runner = new ProgramRunner({
    stage,
    audioHost,
    assetStore,
    timeSync,
    zoneOf: () => zoneId,
    onVisibilityChange: (hidden) => {
      if (hidden) wasBackgrounded = true;
      else if (wasBackgrounded) setStatus(t(lang, "backgroundedWarning"));
    },
  });

  setStatus(t(lang, "downloadingAssets", zoneId));
  await runner.prepare(program, (done, total) => {
    if (total > 0) setStatus(t(lang, "downloadingAssetsProgress", zoneId, done, total));
  });

  setStatus(t(lang, "readyTap", zoneId));
  awaitingTap = true;
  await tapped;
  awaitingTap = false;
  removeJoinGate();

  const wakeLock = new WakeLockKeeper();
  await wakeLock.start();

  runner.sync(program);
  onPushed = async () => {
    const next = mergePushed(program);
    await runner.prepare(next);
    runner.sync(next);
    program = next;
  };
  if ("Notification" in window && Notification.permission === "default") Notification.requestPermission().catch(() => {});

  // Pick up plays scheduled/edited/removed after joining. A failed refresh
  // (network, or an asset that won't download) keeps running what we have.
  const refresh = async (v = null) => {
    try {
      const next = mergePushed(await api.getProgram(eventId, v));
      await runner.prepare(next);
      runner.sync(next);
      program = next;
    } catch (err) {
      console.warn("program refresh failed", err);
    }
  };
  onProgramChanged = refresh;
  // Per-phone 5-6 min, so a crowd doesn't refresh in lockstep.
  const refreshTimer = setInterval(refresh, PROGRAM_REFRESH_MS + Math.floor(Math.random() * 60_000));

  const foregroundReminder = t(lang, "foregroundReminder");
  const updateStatus = () => {
    const pos = runner.position(timeSync.serverNow());
    if (pos.state === "live") setStatus(t(lang, "playLive", zoneId, pos.name, foregroundReminder));
    else if (pos.state === "upcoming" || pos.state === "between") setStatus(t(lang, "playStartsIn", zoneId, pos.name, pos.secs, foregroundReminder));
    else if (pos.state === "ended") setStatus(t(lang, "programEnded", zoneId));
  };
  const statusTimer = setInterval(updateStatus, 1000);
  updateStatus();

  window.addEventListener("beforeunload", () => {
    clearInterval(statusTimer);
    clearInterval(refreshTimer);
    onProgramChanged = () => {};
    stopPresence();
    locReporter.stop();
    runner.stop();
    timeSync.stop();
    wakeLock.stop();
    assetStore.clear();
  });
}

// --- Play on my phone: a play from the catalog, on this phone alone, no event --------------
const SOLO_LEAD_MS = 3000;

/** The play list shown when the page is opened without an event: tap one to play it here. */
async function showCatalog() {
  const box = document.getElementById("catalog");
  try {
    const plays = await new ApiClient(API_BASE).catalogPlays();
    if (!plays.length) return;
    document.getElementById("catalogTitle").textContent = t(lang, "catalogTitle");
    document.getElementById("catalogList").replaceChildren(...plays.map((p) => {
      const a = document.createElement("a");
      a.href = `?play=${encodeURIComponent(p.playId)}&lang=${lang}`;
      a.innerHTML = "<span></span><small></small>";
      a.firstChild.textContent = "▶ " + p.name;
      a.lastChild.textContent = t(lang, "catalogLength", Math.max(1, Math.round(p.durationMs / 1000)));
      return a;
    }));
    box.hidden = false;
  } catch (err) {
    console.warn("catalog failed", err);
  }
}

async function playSolo(playId) {
  const api = new ApiClient(API_BASE);
  const tapped = waitForTap();
  document.getElementById("joinBtn").textContent = t(lang, "soloTapToPlay");
  setupEffects(lang, () => {});
  setupQuickSwitches(lang);
  document.getElementById("seatBtn").hidden = true;
  const timeSync = new TimeSync(`${API_BASE}/time`);
  const [play] = await Promise.all([api.catalogPlay(playId), timeSync.start()]);
  setStatus(t(lang, "soloReady", play.name));
  const audioHost = document.createElement("div");
  audioHost.style.display = "none";
  document.body.appendChild(audioHost);
  const runner = new ProgramRunner({ stage, audioHost, assetStore: new AssetStore(), timeSync, zoneOf: () => "*" });
  let runNo = 0;
  const programAt = () => ({ eventId: "solo", plays: [{ scheduleId: `solo-${++runNo}`, play,
    startAtUtc: new Date(timeSync.serverNow() + SOLO_LEAD_MS).toISOString() }] });
  await runner.prepare(programAt(), (done, total) => {
    if (total > 0) setStatus(t(lang, "downloadingAssetsProgress", "-", done, total));
  });
  setStatus(t(lang, "soloReady", play.name));
  await tapped;
  removeJoinGate();
  const wakeLock = new WakeLockKeeper();
  await wakeLock.start();
  const again = document.getElementById("againBtn");
  again.textContent = t(lang, "soloAgain");
  const start = () => { again.hidden = true; runner.sync(programAt()); };
  again.addEventListener("click", start);
  start();
  setInterval(() => {
    const pos = runner.position(timeSync.serverNow());
    if (pos.state === "live") setStatus(t(lang, "soloLive", play.name));
    else if (pos.state === "upcoming") setStatus(t(lang, "soloStartsIn", play.name, pos.secs));
    else if (pos.state === "ended") { setStatus(t(lang, "soloEnded", play.name)); again.hidden = false; }
  }, 250);
}

main().catch((err) => {
  removeJoinGate();
  setStatus(t(lang, "errorPrefix", err.message));
  console.error(err);
});


/** "Admin" link for a browser signed in to the admin screen as an admin (same saved sign-in). */
function showAdminLink(lang) {
  try {
    const saved = JSON.parse(localStorage.getItem("cheerapp.auth") || "null");
    const link = document.getElementById("adminLink");
    if (link && saved?.accessToken && saved.account?.role === "admin") {
      link.textContent = t(lang, "adminLink");
      link.hidden = false;
    }
  } catch {}
}

/** Mute and Screen off buttons: take effect at once, mid-play too, and are remembered. */
function setupQuickSwitches(lang) {
  const mute = document.getElementById("muteBtn");
  const screen = document.getElementById("screenBtn");
  const show = () => {
    mute.textContent = t(lang, isMuted() ? "mutedBtn" : "muteBtn");
    mute.setAttribute("aria-pressed", String(isMuted()));
    mute.title = t(lang, "muteTitle");
    screen.textContent = t(lang, isScreenOff() ? "screenOffBtn" : "screenBtn");
    screen.setAttribute("aria-pressed", String(isScreenOff()));
    screen.title = t(lang, "screenTitle");
  };
  mute.onclick = () => { setMuted(!isMuted()); show(); };
  screen.onclick = () => { setScreenOff(!isScreenOff()); show(); };
  setMuted(isMuted()); // apply to media already on the page
  show();
}

/** "Effects" button + panel: the fan's on/off per effect type. */
function setupEffects(lang, onChange) {
  const btn = document.getElementById("effectsBtn");
  const panel = document.getElementById("effectsPanel");
  btn.textContent = t(lang, "permShort");
  document.getElementById("effectsTitle").textContent = t(lang, "permTitle");
  document.getElementById("effectsFooter").textContent = t(lang, "permFooter");
  document.getElementById("effectsClose").textContent = t(lang, "seatClose");
  const list = document.getElementById("effectsList");
  const allowed = new Set(allowedEffectTypes());
  list.replaceChildren(...EFFECT_TYPES.map((type) => {
    const label = document.createElement("label");
    const box = Object.assign(document.createElement("input"), { type: "checkbox", checked: allowed.has(type) });
    box.addEventListener("change", () => { setEffectAllowed(type, box.checked); onChange(); });
    label.append(box, " ", t(lang, `perm_${type}`));
    return label;
  }));
  btn.onclick = () => panel.classList.toggle("open");
  document.getElementById("effectsClose").onclick = () => panel.classList.remove("open");
}
