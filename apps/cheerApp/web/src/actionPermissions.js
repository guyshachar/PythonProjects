// What the fan lets this phone do (same setting as the iOS/Android apps). The event type
// already limits what plays may use (server policy); this is the fan's own choice on top:
// switched-off cue types are skipped, and the list is reported when joining.
export const ACTION_TYPES = ["screen_paint", "flash", "photo", "video", "audio"];
const KEY = "cheerapp.allowedActionTypes";

export function allowedActionTypes() {
  try {
    const saved = JSON.parse(localStorage.getItem(KEY));
    if (Array.isArray(saved)) return ACTION_TYPES.filter((t) => saved.includes(t));
  } catch {}
  return [...ACTION_TYPES];
}

export function setActionAllowed(type, on) {
  const now = new Set(allowedActionTypes());
  on ? now.add(type) : now.delete(type);
  localStorage.setItem(KEY, JSON.stringify(ACTION_TYPES.filter((t) => now.has(t))));
}

export const isAllowed = (type) => !ACTION_TYPES.includes(type) || allowedActionTypes().includes(type);

/** Wrap a renderer map so switched-off types are skipped at fire time. */
export function gate(renderers) {
  return Object.fromEntries(Object.entries(renderers).map(([type, r]) => [type, (cue) => (isAllowed(cue.type) ? r(cue) : undefined)]));
}
