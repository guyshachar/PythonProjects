// What the fan lets this phone do (same setting as the iOS/Android apps). The event type
// already limits what plays may use (server policy); this is the fan's own choice on top:
// switched-off cue types are skipped, and the list is reported when joining.
export const EFFECT_TYPES = ["screen_paint", "flash", "photo", "video", "audio"];
const KEY = "cheerapp.allowedEffectTypes";

export function allowedEffectTypes() {
  try {
    const saved = JSON.parse(localStorage.getItem(KEY));
    if (Array.isArray(saved)) return EFFECT_TYPES.filter((t) => saved.includes(t));
  } catch {}
  return [...EFFECT_TYPES];
}

export function setEffectAllowed(type, on) {
  const now = new Set(allowedEffectTypes());
  on ? now.add(type) : now.delete(type);
  localStorage.setItem(KEY, JSON.stringify(EFFECT_TYPES.filter((t) => now.has(t))));
}

export const isAllowed = (type) => !EFFECT_TYPES.includes(type) || allowedEffectTypes().includes(type);

// --- Quick switches on the show screen, independent of the per-type choices above -------------
// Mute: every sound (audio and video soundtracks) silent at once, mid-play too; unmuting brings
// it straight back. Screen off: no colours, flashes, photos or videos - running ones stop at
// once and the screen stays dark; sound still plays unless muted.
export const SCREEN_TYPES = ["screen_paint", "flash", "photo", "video"];
const MUTE_KEY = "cheerapp.muted";
const SCREEN_OFF_KEY = "cheerapp.screenOff";
const running = new Set(); // { type, cancel } of effects on screen now

export const isMuted = () => localStorage.getItem(MUTE_KEY) === "1";
export const isScreenOff = () => localStorage.getItem(SCREEN_OFF_KEY) === "1";

export function setMuted(on) {
  localStorage.setItem(MUTE_KEY, on ? "1" : "0");
  for (const m of document.querySelectorAll("audio, video")) m.muted = on;
}

export function setScreenOff(on) {
  localStorage.setItem(SCREEN_OFF_KEY, on ? "1" : "0");
  if (!on) return;
  for (const r of [...running]) {
    if (SCREEN_TYPES.includes(r.type)) {
      running.delete(r);
      r.cancel();
    }
  }
}

const shouldRun = (type) => isAllowed(type) && !(isScreenOff() && SCREEN_TYPES.includes(type));

/** Wrap a renderer map so switched-off types are skipped at fire time (and a running screen
 * effect can be cut off by Screen off). */
export function gate(renderers) {
  return Object.fromEntries(Object.entries(renderers).map(([type, r]) => [type, (cue) => {
    if (!shouldRun(cue.type)) return undefined;
    const cancel = r(cue);
    if (typeof cancel !== "function") return cancel;
    const entry = { type: cue.type, cancel };
    running.add(entry);
    setTimeout(() => running.delete(entry), (cue.durationMs ?? 0) + 2000);
    return () => { running.delete(entry); cancel(); };
  }]));
}
