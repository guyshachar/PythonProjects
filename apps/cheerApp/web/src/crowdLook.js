/**
 * What each phone in the crowd shows at a given moment, worked out from the event's program -
 * the same rules the phones follow (cueEngine.js): an effect runs on its zones (or ALL) from
 * startAtUtc + offsetMs for durationMs; a later effect paints over an earlier one; a flash
 * strobes white/black at frequencyHz; audio plays alongside whatever is on screen.
 * Used by the admin's live crowd preview (preview.html). No DOM here.
 */

/** Flatten a program into effects with absolute times. assetUrl(asset) resolves media. */
export function compileProgram(program, assetUrl = (a) => a.url) {
  const effects = [];
  for (const sp of program?.plays ?? []) {
    const start = Date.parse(sp.startAtUtc);
    const assets = Object.fromEntries((sp.play.assets ?? []).map((a) => [a.assetId, a]));
    for (const e of sp.play.effects ?? []) {
      const asset = assets[e.params?.assetId];
      effects.push({
        start: start + e.offsetMs,
        end: start + e.offsetMs + e.durationMs,
        type: e.type,
        params: e.params ?? {},
        zones: e.zones.includes("ALL") ? null : new Set(e.zones),
        hint: e.hint ?? null,
        playName: sp.play.name,
        scheduleId: sp.scheduleId,
        mediaUrl: asset ? assetUrl(asset) : null,
      });
    }
  }
  return effects.sort((a, b) => a.start - b.start);
}

/** The effects running at `now` (in start order). */
export function activeAt(effects, now) {
  return effects.filter((e) => e.start <= now && now < e.end);
}

const DARK = "#000000";

/**
 * One phone's screen: { bg, image, video, audio, hint, effectTypes }.
 * `active` is activeAt(...) - pass it in so a whole crowd shares one scan.
 */
export function lookFor(active, zoneId, now) {
  const look = { bg: DARK, image: null, video: false, audio: false, hint: null, effectTypes: [] };
  for (const e of active) {
    if (e.zones && !e.zones.has(zoneId)) continue;
    look.effectTypes.push(e.type);
    if (e.hint) look.hint = e.hint;
    switch (e.type) {
      case "screen_paint":
        look.bg = e.params.hex ?? DARK;
        look.image = null;
        look.video = false;
        break;
      case "flash": {
        const half = 500 / Math.max(0.1, e.params.frequencyHz ?? 4);
        look.bg = Math.floor((now - e.start) / half) % 2 === 0 ? "#FFFFFF" : DARK;
        look.image = null;
        look.video = false;
        break;
      }
      case "photo":
        look.bg = DARK;
        look.image = e.mediaUrl;
        look.video = false;
        break;
      case "video":
        look.bg = DARK;
        look.image = null;
        look.video = true;
        break;
      case "audio":
        look.audio = true;
        break;
    }
  }
  return look;
}

/** The show's state at `now`: live (with play names), the next play and seconds to it, or ended. */
export function showStatus(program, now) {
  const live = [];
  let next = null;
  for (const sp of program?.plays ?? []) {
    const start = Date.parse(sp.startAtUtc);
    const end = start + Math.max(0, ...(sp.play.effects ?? []).map((e) => e.offsetMs + e.durationMs));
    if (start <= now && now < end) live.push(sp.play.name);
    else if (start > now && (!next || start < next.start)) next = { start, name: sp.play.name };
  }
  if (live.length) return { state: "live", names: live, next };
  if (next) return { state: "upcoming", name: next.name, secs: Math.ceil((next.start - now) / 1000) };
  return { state: (program?.plays ?? []).length ? "ended" : "empty" };
}

/**
 * Arrange zones as a seat map. Zone ids made from a place's seat map look like
 * "<section>-r<row>-s<seat>" or "<section>-r<row>"; the demo grid uses "r01-s01". Those become
 * blocks of rows of seats; any other zone (whole stands or sections) is listed on its own.
 * @returns {{blocks: {name: string, rows: {row: string, zones: object[]}[]}[], others: object[]}}
 */
export function layoutZones(zones) {
  const blocks = new Map();
  const others = [];
  for (const z of zones ?? []) {
    const m = /^(?:(.+?)-)?r(\w+?)(?:-s(\w+))?$/.exec(z.zoneId);
    if (!m) {
      others.push(z);
      continue;
    }
    const [, block = "", row, seat] = m;
    if (!blocks.has(block)) blocks.set(block, { name: blockName(z, block), rows: new Map() });
    const rows = blocks.get(block).rows;
    if (!rows.has(row)) rows.set(row, []);
    rows.get(row).push({ ...z, seat: seat ?? null });
  }
  const byNum = (a, b) => (parseInt(a, 10) - parseInt(b, 10)) || String(a).localeCompare(String(b));
  return {
    blocks: [...blocks.values()].map((b) => ({
      name: b.name,
      rows: [...b.rows.entries()]
        .sort(([a], [b2]) => byNum(a, b2))
        .map(([row, zs]) => ({ row, zones: zs.sort((a, b) => byNum(a.seat ?? "0", b.seat ?? "0")) })),
    })),
    others,
  };
}

function blockName(zone, block) {
  const first = String(zone.label ?? "").split(" · ")[0];
  return block ? first || block : "";
}
