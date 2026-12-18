/**
 * Live crowd preview (preview.html?event=<id>): the event's seat map with every seat lit the way
 * its phones are lit right now, on the server's clock - opened from the admin page. Reads the
 * same public event + program the phones use, so it needs no sign-in. Click a seat to see that
 * phone's screen, with the hint text fans see.
 */
import { TimeSync } from "./timeSync.js?v=dev";
import { activeAt, compileProgram, layoutZones, lookFor, showStatus } from "./crowdLook.js?v=dev";
import { applyLangToDocument, detectLang, t } from "./i18n.js?v=dev";

const API_BASE = window.CHEERAPP_API_BASE || (location.pathname.startsWith("/web/") ? location.origin : "http://localhost:5100");
const PROGRAM_POLL_MS = 5000;
const FRAME_MS = 40; // ~25 updates a second: smooth enough for a strobe

const lang = detectLang();
applyLangToDocument(lang);
const L = (key, ...args) => t(lang, key, ...args);
const $ = (id) => document.getElementById(id);
const eventId = new URLSearchParams(location.search).get("event");

let program = { plays: [] };
let effects = [];
let cells = []; // { zoneId, label, el, key }
let selected = null;

const assetUrl = (a) => (/^https?:/.test(a.url) ? a.url : API_BASE + a.url);
const getJson = async (path) => {
  const r = await fetch(API_BASE + path, { cache: "no-store" });
  if (!r.ok) throw new Error(`${r.status} ${path}`);
  return r.json();
};

async function loadProgram() {
  try {
    // A fresh cache key each time: the admin wants the latest, not the edge's copy.
    program = await getJson(`/events/${encodeURIComponent(eventId)}/program?v=${Date.now()}`);
    effects = compileProgram(program, assetUrl);
  } catch (err) {
    console.warn("program refresh failed", err);
  }
}

function buildMap(event) {
  const map = $("map");
  map.replaceChildren();
  cells = [];
  const add = (zone, el) => {
    el.title = zone.label;
    el.addEventListener("click", () => select(cells.find((c) => c.el === el)));
    cells.push({ zoneId: zone.zoneId, label: zone.label, el, key: "" });
    return el;
  };
  const { blocks, others } = layoutZones(event.zones);
  // Seat size: as big as fits (up to 40 px) for the widest block, at least 8 px for huge ones.
  const widest = Math.max(1, ...blocks.flatMap((b) => b.rows.map((r) => r.zones.length)));
  const tallest = Math.max(1, ...blocks.map((b) => b.rows.length));
  const fit = Math.min((map.clientWidth - 90) / widest, (map.clientHeight - 80) / tallest) - 3;
  document.documentElement.style.setProperty("--cell", `${Math.max(8, Math.min(40, Math.floor(fit)))}px`);
  for (const b of blocks) {
    const box = document.createElement("div");
    box.className = "block";
    if (b.name) box.append(Object.assign(document.createElement("h2"), { textContent: b.name }));
    for (const r of b.rows) {
      const row = document.createElement("div");
      row.className = "row";
      row.append(Object.assign(document.createElement("span"), { className: "rn", textContent: r.row }));
      for (const z of r.zones) {
        const c = document.createElement("div");
        c.className = z.seat ? "cell" : "cell wide";
        if (!z.seat) c.textContent = z.label;
        row.append(add(z, c));
      }
      box.append(row);
    }
    map.append(box);
  }
  const loose = others.length || blocks.length ? others : [{ zoneId: "ALL", label: L("previewWholeVenue") }];
  for (const z of loose) {
    const tile = document.createElement("div");
    tile.className = "tile";
    tile.textContent = z.label;
    map.append(add(z, tile));
  }
  select(cells[0]);
}

function select(cell) {
  if (!cell) return;
  selected?.el.classList.remove("sel");
  selected = cell;
  cell.el.classList.add("sel");
  $("phoneZone").textContent = cell.label;
}

function paint(el, look, keyHolder) {
  const key = `${look.bg}|${look.image ?? ""}|${look.video}|${look.audio}`;
  if (keyHolder.key === key) return;
  keyHolder.key = key;
  el.style.backgroundColor = look.bg;
  el.style.backgroundImage = look.image ? `url("${look.image}")` : "";
  el.classList.toggle("video", look.video);
  el.classList.toggle("audio", look.audio);
}

const phoneKey = { key: "" };
let idleDrawn = false;

function frame(timeSync) {
  const now = timeSync.isSynced ? timeSync.serverNow() : Date.now();
  const active = activeAt(effects, now);

  // Seats: skip the walk entirely while nothing is running (and the map is already dark).
  if (active.length || !idleDrawn) {
    let lit = 0;
    for (const c of cells) {
      const look = lookFor(active, c.zoneId, now);
      if (look.effectTypes.length) lit += 1;
      paint(c.el, look, c);
    }
    idleDrawn = active.length === 0;
    const types = [...new Set(active.map((e) => L(`effectType_${e.type}`)))].join(", ");
    $("activity").textContent = active.length ? L("previewNowRunning", lit, types) : L("previewIdle");
  }

  if (selected) {
    const look = lookFor(active, selected.zoneId, now);
    paint($("phone"), look, phoneKey);
    $("phoneHint").textContent = look.hint ?? "";
    $("phoneTypes").textContent = [...new Set(look.effectTypes.map((x) => L(`effectType_${x}`)))].join(" · ");
  }

  const st = showStatus(program, now);
  const status = $("status");
  status.className = st.state === "live" ? "" : "idle";
  status.textContent =
    st.state === "live" ? L("previewLive", st.names.join(", "))
    : st.state === "upcoming" ? L("previewNext", st.name, st.secs)
    : st.state === "ended" ? L("previewEnded")
    : L("previewEmpty");
}

async function main() {
  $("phoneTitle").textContent = L("previewPhone");
  $("pickHint").textContent = L("previewPickSeat");
  if (!eventId) {
    $("title").textContent = L("previewNoEvent");
    return;
  }
  $("title").textContent = L("previewLoading");
  const timeSync = new TimeSync(`${API_BASE}/time`);
  const [event] = await Promise.all([getJson(`/events/${encodeURIComponent(eventId)}`), timeSync.start(), loadProgram()]);
  document.title = L("previewTitle", event.name);
  $("title").textContent = L("previewTitle", event.name);
  if (timeSync.isSynced) $("clock").textContent = L("previewClockSync", Math.round(timeSync.confidenceMs ?? 0));
  buildMap(event);
  setInterval(loadProgram, PROGRAM_POLL_MS);
  setInterval(() => frame(timeSync), FRAME_MS);
  frame(timeSync);
}

main().catch((err) => {
  $("title").textContent = String(err.message ?? err);
});
