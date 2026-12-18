/**
 * Visual play editor for the admin's play window: a timeline of the play's effects, a row of
 * controls per effect (type, start, length, colour / flash speed / media file, hint), a seat map
 * to choose each effect's zones by clicking or dragging over seats, a media list, and a preview
 * that runs the play on the seat map (crowdLook.js - the phones' own rules).
 *
 *   const ed = createPlayEditor(container, { L, enumLabel, loadSeatMaps, loadZones, assetUrl, onChange });
 *   ed.setValue({ assets, effects }); ed.getValue();
 */
import { activeAt, compileProgram, layoutZones, lookFor } from "./crowdLook.js?v=dev";

const EFFECT_TYPES = ["screen_paint", "flash", "photo", "video", "audio"];
const ASSET_TYPES = ["image", "video", "audio"];
const MEDIA_FOR = { photo: "image", video: "video", audio: "audio" };
const BAR_COLOR = { flash: "#ffffff", photo: "#b48cff", video: "#4ea1ff", audio: "#ffcc33" };

const el = (tag, attrs = {}, ...children) => {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v == null || v === false) continue;
    if (k === "class") node.className = v;
    else if (k === "value") node.value = v;
    else if (k === "checked") node.checked = Boolean(v);
    else if (k.startsWith("on")) node.addEventListener(k.slice(2), v);
    else node.setAttribute(k, v === true ? "" : v);
  }
  for (const c of children.flat()) if (c != null) node.append(c instanceof Node ? c : String(c));
  return node;
};
/** replaceChildren that accepts nested arrays and skips null/false. */
const fill = (node, ...kids) => node.replaceChildren(...kids.flat(Infinity).filter((k) => k != null && k !== false));
const secs = (ms) => Math.round(ms / 100) / 10;
const ms = (s) => Math.max(0, Math.round(Number(s || 0) * 1000));
const uid = (prefix, taken) => {
  for (let i = 1; ; i += 1) if (!taken.has(`${prefix}-${i}`)) return `${prefix}-${i}`;
};

export function createPlayEditor(root, { L, enumLabel, loadSeatMaps, loadZones, uploadAsset = null, assetUrl = (a) => a.url, onChange = () => {} }) {
  let assets = [];
  let effects = [];
  let selected = -1; // effect whose zones the seat map shows/edits
  let zones = []; // zones of the chosen seat map
  let cells = [];
  let preview = null; // { timer }
  let dragging = null; // painting seats: true = adding, false = removing
  document.addEventListener("mouseup", () => (dragging = null));

  const changed = () => onChange(getValue());

  // --- layout ------------------------------------------------------------------------------
  const timeline = el("div", { class: "pe-timeline" });
  const list = el("div", { class: "pe-list" });
  const mapSelect = el("select", { onchange: () => chooseMap(mapSelect.value) });
  const mapInfo = el("div", { class: "sub pe-mapinfo" });
  const mapBox = el("div", { class: "pe-map" });
  const playBtn = el("button", { type: "button", class: "btn small", onclick: () => (preview ? stopPreview() : startPreview()) });
  const assetsBox = el("div", { class: "pe-assets" });
  const mediaStatus = el("span", { class: "pe-status" });
  fill(root, 
    el("div", { class: "pe-head" }, el("strong", {}, L("peEffects")),
      el("button", { type: "button", class: "btn small", onclick: () => addEffect() }, "+ " + L("peAddEffect")), playBtn),
    timeline,
    list,
    el("div", { class: "pe-head" }, el("strong", {}, L("peSeatMap")), mapSelect),
    mapInfo,
    mapBox,
    el("details", { class: "pe-media" }, el("summary", {}, L("peMedia")), assetsBox),
  );

  // --- uploads -----------------------------------------------------------------------------
  const ACCEPT = { image: "image/jpeg,image/png,image/gif,image/webp", video: "video/mp4,video/quicktime,video/webm",
    audio: "audio/mpeg,audio/mp4,audio/x-m4a,audio/aac,audio/wav,audio/ogg" };

  /** Pick a file, upload it, add it to the play's media; resolves with the new media id (or null). */
  function pickAndUpload(kind, statusEl) {
    return new Promise((resolve) => {
      const input = el("input", { type: "file", accept: ACCEPT[kind] });
      input.addEventListener("change", async () => {
        const file = input.files?.[0];
        if (!file) return resolve(null);
        if (statusEl) statusEl.textContent = L("peUploading");
        try {
          const up = await uploadAsset(file);
          const base = (file.name.replace(/\.[^.]+$/, "").toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "") || up.type).slice(0, 40);
          const existing = assets.find((a) => a.url === up.url);
          const id = existing?.assetId ?? (assets.some((a) => a.assetId === base) ? uid(base, new Set(assets.map((a) => a.assetId))) : base);
          if (!existing) assets.push({ assetId: id, type: up.type, url: up.url, sha256: up.sha256 });
          resolve(id);
        } catch (err) {
          if (statusEl) statusEl.textContent = L("peUploadFailed", err.message ?? String(err));
          resolve(null);
        }
      });
      input.click();
    });
  }

  // --- effects -----------------------------------------------------------------------------
  function addEffect() {
    const last = effects.reduce((m, e) => Math.max(m, e.offsetMs + e.durationMs), 0);
    effects.push({ id: uid("effect", new Set(effects.map((e) => e.id))), offsetMs: last, durationMs: 2000,
      type: "screen_paint", params: { hex: "#E6002E" }, zones: ["ALL"] });
    selected = effects.length - 1;
    render();
    changed();
  }

  function setType(e, type) {
    e.type = type;
    if (type === "screen_paint") e.params = { hex: e.params.hex ?? "#E6002E" };
    else if (type === "flash") e.params = { frequencyHz: e.params.frequencyHz ?? 4 };
    else {
      const first = assets.find((a) => a.type === MEDIA_FOR[type]);
      e.params = { assetId: first?.assetId ?? "" , ...(type === "audio" ? { volume: e.params.volume ?? 1 } : {}) };
    }
  }

  function paramControl(e) {
    const update = () => { renderTimeline(); changed(); };
    if (e.type === "screen_paint") {
      return el("input", { type: "color", value: e.params.hex ?? "#000000", title: L("peColor"),
        oninput: (ev) => { e.params.hex = ev.target.value.toUpperCase(); update(); } });
    }
    if (e.type === "flash") {
      return el("label", { class: "pe-inline" },
        el("input", { type: "number", min: "0.5", max: "20", step: "0.5", value: e.params.frequencyHz ?? 4,
          oninput: (ev) => { e.params.frequencyHz = Number(ev.target.value) || 4; update(); } }), L("peHz"));
    }
    const kind = MEDIA_FOR[e.type];
    const options = assets.filter((a) => a.type === kind);
    const pick = el("select", { onchange: (ev) => { e.params.assetId = ev.target.value; render(); changed(); } },
      options.length ? null : el("option", { value: "" }, L("peNoMedia", enumLabel("assetType", kind))),
      options.map((a) => el("option", { value: a.assetId }, a.assetId)));
    pick.value = e.params.assetId ?? "";
    const status = el("span", { class: "pe-status" });
    const upload = uploadAsset ? el("button", { type: "button", class: "btn small", title: L("peUploadTitle", enumLabel("assetType", kind)),
      onclick: async () => {
        const id = await pickAndUpload(kind, status);
        if (!id) return;
        e.params.assetId = id;
        render();
        changed();
      } }, "⬆") : null;
    const current = assets.find((a) => a.assetId === e.params.assetId);
    const thumb = kind === "image" && current?.url ? el("img", { class: "pe-thumb", src: assetUrl(current), alt: "" }) : null;
    if (e.type !== "audio") return el("span", { class: "pe-inline" }, thumb, pick, upload, status);
    return el("span", { class: "pe-inline" }, pick, upload, status,
      el("input", { type: "range", min: "0", max: "1", step: "0.1", value: e.params.volume ?? 1, title: L("peVolume"),
        oninput: (ev) => { e.params.volume = Number(ev.target.value); changed(); } }));
  }

  function zonesLabel(e) {
    return e.zones.includes("ALL") ? L("peAllSeats") : L("peSomeSeats", e.zones.length);
  }

  function renderList() {
    fill(list, 
      effects.length ? null : el("p", { class: "sub" }, L("peNoEffects")),
      el("div", { class: "pe-row pe-labels" },
        el("span", {}, L("peType")), el("span", {}, L("peStart")), el("span", {}, L("peLength")),
        el("span", {}, L("peLook")), el("span", {}, L("peWhere")), el("span", {}, L("peHint")), el("span", {})),
      effects.map((e, i) => el("div", { class: `pe-row${i === selected ? " sel" : ""}`, onclick: (ev) => {
        if (ev.target.closest("input,select,button")) return;
        select(i);
      } },
        withValue(el("select", { onchange: async (ev) => {
          setType(e, ev.target.value);
          render();
          changed();
          // Switched to a photo/video/sound with none in the play yet: offer the file picker.
          const kind = MEDIA_FOR[e.type];
          if (kind && uploadAsset && !assets.some((a) => a.type === kind)) {
            const id = await pickAndUpload(kind, null);
            if (id) { e.params.assetId = id; render(); changed(); }
          }
        } },
          EFFECT_TYPES.map((t) => el("option", { value: t }, enumLabel("effectType", t)))), e.type),
        el("input", { type: "number", min: "0", step: "0.1", value: secs(e.offsetMs), title: L("peSeconds"),
          onchange: (ev) => { e.offsetMs = ms(ev.target.value); renderTimeline(); changed(); } }),
        el("input", { type: "number", min: "0.1", step: "0.1", value: secs(e.durationMs), title: L("peSeconds"),
          onchange: (ev) => { e.durationMs = Math.max(100, ms(ev.target.value)); renderTimeline(); changed(); } }),
        paramControl(e),
        el("button", { type: "button", class: `btn small${i === selected ? " primary" : ""}`, onclick: () => select(i) }, zonesLabel(e)),
        el("input", { type: "text", maxlength: "140", value: e.hint ?? "", placeholder: L("peHintPlaceholder"),
          oninput: (ev) => { e.hint = ev.target.value.trim() ? ev.target.value : undefined; changed(); } }),
        el("span", { class: "pe-actions" },
          el("button", { type: "button", class: "btn small", title: L("peDuplicate"), onclick: () => {
            const copy = structuredClone(e);
            copy.id = uid(e.id.replace(/-\d+$/, ""), new Set(effects.map((x) => x.id)));
            copy.offsetMs = e.offsetMs + e.durationMs;
            effects.splice(i + 1, 0, copy);
            selected = i + 1;
            render();
            changed();
          } }, "⧉"),
          el("button", { type: "button", class: "btn small", title: L("peDelete"), onclick: () => {
            effects.splice(i, 1);
            selected = Math.min(selected, effects.length - 1);
            render();
            changed();
          } }, "✕")),
      )),
    );
  }

  function withValue(node, value) {
    node.value = value;
    return node;
  }

  function renderTimeline() {
    const total = Math.max(1000, ...effects.map((e) => e.offsetMs + e.durationMs));
    const ticks = [];
    const step = total > 60000 ? 10000 : total > 20000 ? 5000 : 1000;
    for (let t = 0; t <= total; t += step) {
      ticks.push(el("span", { class: "pe-tick", style: `inset-inline-start:${(t / total) * 100}%` }, `${t / 1000}s`));
    }
    // Pack effects onto as few rows as possible: a row takes the next effect that starts after
    // its last one ends.
    const rowEnds = [];
    const rowOf = effects.map((e) => {
      let r = rowEnds.findIndex((end) => end <= e.offsetMs);
      if (r < 0) { r = rowEnds.length; rowEnds.push(0); }
      rowEnds[r] = e.offsetMs + e.durationMs;
      return r;
    });
    const lanes = rowEnds.map(() => el("div", { class: "pe-lane" }));
    effects.forEach((e, i) => lanes[rowOf[i]].append(
      el("div", {
        class: `pe-bar${i === selected ? " sel" : ""}`,
        title: `${enumLabel("effectType", e.type)} · ${secs(e.offsetMs)}s → ${secs(e.offsetMs + e.durationMs)}s`,
        style: `inset-inline-start:${(e.offsetMs / total) * 100}%;width:${Math.max(0.6, (e.durationMs / total) * 100)}%;` +
          `background:${e.type === "screen_paint" ? e.params.hex : BAR_COLOR[e.type]}`,
        onclick: () => select(i),
      }, e.type === "flash" ? "⚡" : e.type === "photo" ? "🖼" : e.type === "video" ? "▶" : e.type === "audio" ? "♪" : "")));
    fill(timeline, el("div", { class: "pe-ruler" }, ticks), lanes,
      el("div", { class: "pe-cursor", hidden: !preview }));
  }

  function select(i) {
    selected = i;
    render();
  }

  // --- seat map ----------------------------------------------------------------------------
  async function fillMaps() {
    const maps = await loadSeatMaps().catch(() => []);
    fill(mapSelect, el("option", { value: "" }, L("pePickMap")), maps.map((m) => el("option", { value: m.id }, m.name)));
    if (maps.length) {
      mapSelect.value = maps[0].id;
      await chooseMap(maps[0].id);
    } else {
      renderMap();
    }
  }

  async function chooseMap(id) {
    zones = id ? await loadZones(id).catch(() => []) : [];
    renderMap();
  }

  function renderMap() {
    cells = [];
    mapBox.replaceChildren();
    const e = effects[selected];
    if (!zones.length) {
      mapInfo.textContent = L("peNoMap");
      return;
    }
    const { blocks, others } = layoutZones(zones);
    const toggle = (zoneId, on) => {
      const cur = effects[selected];
      if (!cur) return;
      let set = new Set(cur.zones.includes("ALL") ? zones.map((z) => z.zoneId) : cur.zones);
      if (on) set.add(zoneId); else set.delete(zoneId);
      cur.zones = set.size === zones.length && zones.every((z) => set.has(z.zoneId)) ? ["ALL"] : [...set];
      if (!cur.zones.length) cur.zones = [zoneId]; // an effect needs somewhere to run
      paintSelection();
      renderList();
      changed();
    };
    const cell = (z, cls, text) => {
      const node = el("div", { class: cls, title: z.label,
        onmousedown: (ev) => { ev.preventDefault(); if (preview || !effects[selected]) return; dragging = !inZones(z.zoneId); toggle(z.zoneId, dragging); },
        onmouseenter: () => { if (dragging !== null) toggle(z.zoneId, dragging); } }, text);
      cells.push({ zoneId: z.zoneId, el: node, key: "" });
      return node;
    };
    for (const b of blocks) {
      mapBox.append(el("div", { class: "pe-block" }, b.name ? el("div", { class: "sub" }, b.name) : null,
        b.rows.map((r) => el("div", { class: "pe-seatrow" }, el("span", { class: "pe-rn" }, r.row),
          r.zones.map((z) => (z.seat ? cell(z, "pe-seat") : cell(z, "pe-seat wide", z.label)))))));
    }
    if (others.length) mapBox.append(el("div", { class: "pe-block" }, others.map((z) => cell(z, "pe-seat wide", z.label))));
    const quick = e && !preview ? el("div", { class: "pe-quick" },
      el("button", { type: "button", class: "btn small", onclick: () => { e.zones = ["ALL"]; paintSelection(); renderList(); changed(); } }, L("peAllSeats")),
      el("button", { type: "button", class: "btn small", onclick: () => {
        const set = new Set(e.zones.includes("ALL") ? [] : e.zones);
        const inv = zones.map((z) => z.zoneId).filter((id) => !set.has(id));
        if (inv.length) { e.zones = inv.length === zones.length ? ["ALL"] : inv; paintSelection(); renderList(); changed(); }
      } }, L("peInvert"))) : null;
    if (quick) mapBox.prepend(quick);
    paintSelection();
  }

  function inZones(zoneId) {
    const e = effects[selected];
    return Boolean(e) && (e.zones.includes("ALL") || e.zones.includes(zoneId));
  }

  function paintSelection() {
    const e = effects[selected];
    const color = e ? (e.type === "screen_paint" ? e.params.hex : BAR_COLOR[e.type]) : null;
    for (const c of cells) {
      const on = inZones(c.zoneId);
      c.el.style.background = on ? color : "";
      c.el.style.backgroundImage = "";
      c.el.classList.toggle("on", on);
      c.key = "";
    }
    if (!e) mapInfo.textContent = L("pePickEffect");
    else {
      const known = new Set(zones.map((z) => z.zoneId));
      const missing = e.zones.includes("ALL") ? 0 : e.zones.filter((z) => !known.has(z)).length;
      mapInfo.textContent = L("peMapHelp", enumLabel("effectType", e.type), secs(e.offsetMs)) + (missing ? " · " + L("peMissingZones", missing) : "");
    }
  }

  // --- preview -----------------------------------------------------------------------------
  function startPreview() {
    if (!effects.length || !cells.length) return;
    const t0 = Date.now() + 300;
    const program = { plays: [{ scheduleId: "preview", startAtUtc: new Date(t0).toISOString(), play: { name: "", assets, effects } }] };
    const fx = compileProgram(program, assetUrl);
    const end = Math.max(...effects.map((e) => e.offsetMs + e.durationMs));
    playBtn.textContent = "■ " + L("peStop");
    renderMap();
    preview = { timer: setInterval(() => {
      const now = Date.now();
      const active = activeAt(fx, now);
      for (const c of cells) {
        const look = lookFor(active, c.zoneId, now);
        const key = `${look.bg}|${look.image}|${look.video}|${look.audio}`;
        if (c.key === key) continue;
        c.key = key;
        c.el.style.background = look.bg;
        c.el.style.backgroundImage = look.image ? `url("${look.image}")` : "";
        c.el.style.backgroundSize = "cover";
        c.el.classList.toggle("video", look.video);
        c.el.classList.toggle("audio", look.audio);
      }
      const cursor = timeline.querySelector(".pe-cursor");
      if (cursor) {
        cursor.hidden = false;
        cursor.style.insetInlineStart = `${Math.min(100, Math.max(0, ((now - t0) / Math.max(1000, end)) * 100))}%`;
      }
      if (now > t0 + end + 500) stopPreview();
    }, 40) };
  }

  function stopPreview() {
    if (!preview) return;
    clearInterval(preview.timer);
    preview = null;
    playBtn.textContent = "▶ " + L("pePreview");
    for (const c of cells) c.el.classList.remove("video", "audio");
    render();
  }

  // --- media -------------------------------------------------------------------------------
  function renderAssets() {
    fill(assetsBox, 
      el("p", { class: "sub" }, L("peMediaHint")),
      assets.map((a, i) => el("div", { class: "pe-assetrow" },
        el("input", { type: "text", value: a.assetId, placeholder: L("peMediaId"),
          onchange: (ev) => {
            const old = a.assetId;
            a.assetId = ev.target.value.trim() || old;
            for (const e of effects) if (e.params.assetId === old) e.params.assetId = a.assetId;
            render();
            changed();
          } }),
        withValue(el("select", { onchange: (ev) => { a.type = ev.target.value; render(); changed(); } },
          ASSET_TYPES.map((t) => el("option", { value: t }, enumLabel("assetType", t)))), a.type),
        el("input", { type: "text", value: a.url, placeholder: "https://… or /assets/…", onchange: (ev) => { a.url = ev.target.value.trim(); changed(); } }),
        el("button", { type: "button", class: "btn small", onclick: () => { assets.splice(i, 1); render(); changed(); } }, "✕"))),
      el("div", { class: "pe-inline" },
        uploadAsset ? ["image", "video", "audio"].map((kind) => el("button", { type: "button", class: "btn small", onclick: async () => {
          if (await pickAndUpload(kind, mediaStatus)) { mediaStatus.textContent = ""; render(); changed(); }
        } }, "⬆ " + L("peUploadKind", enumLabel("assetType", kind)))) : null,
        el("button", { type: "button", class: "btn small", onclick: () => {
          assets.push({ assetId: uid("media", new Set(assets.map((a) => a.assetId))), type: "image", url: "" });
          render();
          changed();
        } }, "+ " + L("peAddMedia")),
        mediaStatus),
    );
  }

  // --- api ---------------------------------------------------------------------------------
  function render() {
    if (!preview) playBtn.textContent = "▶ " + L("pePreview");
    renderTimeline();
    renderList();
    renderAssets();
    renderMap();
  }

  function setValue(value) {
    stopPreview();
    assets = structuredClone(value?.assets ?? []);
    effects = structuredClone(value?.effects ?? value?.actions ?? []).sort((a, b) => a.offsetMs - b.offsetMs);
    selected = effects.length ? 0 : -1;
    render();
    fillMaps(); // events using this play come first
  }

  function getValue() {
    const clean = effects.map((e) => {
      const out = { id: e.id, offsetMs: e.offsetMs, durationMs: e.durationMs, type: e.type, params: e.params, zones: e.zones };
      if (e.hint && e.hint.trim()) out.hint = e.hint.trim();
      return out;
    });
    return { assets: structuredClone(assets), effects: clean.sort((a, b) => a.offsetMs - b.offsetMs) };
  }

  return { setValue, getValue, destroy: stopPreview };
}
