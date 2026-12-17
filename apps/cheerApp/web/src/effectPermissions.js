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

/** Wrap a renderer map so switched-off types are skipped at fire time. */
export function gate(renderers) {
  return Object.fromEntries(Object.entries(renderers).map(([type, r]) => [type, (cue) => (isAllowed(cue.type) ? r(cue) : undefined)]));
}
