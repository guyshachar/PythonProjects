/**
 * Runs an event's program: every scheduled play (GET /events/{id}/program),
 * each as its own CueEngine on the shared synced clock.
 *
 * A play is reusable and undated; each scheduled run supplies the start time
 * (docs/PLAY_FORMAT.md). The same play can appear more than once in a program,
 * so engines are keyed by scheduleId, and assets by playId (downloaded once per
 * play version, however many times it's scheduled).
 *
 * sync(program) is idempotent and is called again on every re-poll: runs that
 * are new — or whose play was edited (updatedAt changed) — get their assets
 * pre-fetched and an engine started; runs no longer in the program are stopped.
 * So plays scheduled after a fan joined are picked up without a reload.
 */
import { gate } from "./effectPermissions.js?v=dev";
import { withHints, CueEngine, colorRenderer, flashRenderer, imageRenderer, mediaRenderer, videoRenderer } from "./cueEngine.js?v=dev";

const assetKey = (playId, assetId) => `${playId}/${assetId}`;

export class ProgramRunner {
  /**
   * @param {{stage: HTMLElement, audioHost: HTMLElement, assetStore: import('./assetStore.js').AssetStore,
   *          timeSync: import('./timeSync.js').TimeSync, zoneOf: () => string,
   *          onVisibilityChange?: (hidden: boolean) => void}} deps
   */
  constructor({ stage, audioHost, assetStore, timeSync, zoneOf, onVisibilityChange }) {
    Object.assign(this, { stage, audioHost, assetStore, timeSync, zoneOf, onVisibilityChange });
    this.runs = new Map(); // scheduleId -> {version, engine, scheduled}
    this.loadedPlays = new Map(); // playId -> updatedAt whose assets are loaded
    this.started = false;
    this.program = [];
  }

  /**
   * Pre-fetch assets for any new/changed plays. Throws if an asset can't be
   * fetched (the caller decides whether that's fatal: it is on first load).
   * @param {{plays: {scheduleId: string, startAtUtc: string, play: object}[]}} program
   */
  async prepare(program, onProgress) {
    const toLoad = [];
    for (const sp of program.plays) {
      if (this.loadedPlays.get(sp.play.playId) === sp.play.updatedAt) continue;
      if (toLoad.some((p) => p.playId === sp.play.playId)) continue;
      toLoad.push(sp.play);
    }
    const assets = toLoad.flatMap((play) =>
      play.assets.map((a) => ({ ...a, assetId: assetKey(play.playId, a.assetId) }))
    );
    await this.assetStore.preload(assets, onProgress);
    for (const a of assets) this._attachMedia(a);
    for (const play of toLoad) this.loadedPlays.set(play.playId, play.updatedAt);
  }

  /** Start (or reconcile) engines for the program. Call after prepare(). */
  sync(program) {
    this.program = program.plays;
    const wanted = new Map(program.plays.map((sp) => [sp.scheduleId, sp]));
    for (const [id, run] of this.runs) {
      const sp = wanted.get(id);
      if (!sp || this._version(sp) !== run.version) {
        run.engine.stop();
        this.runs.delete(id);
      }
    }
    for (const sp of program.plays) {
      if (this.runs.has(sp.scheduleId)) continue;
      const engine = this._engineFor(sp);
      this.runs.set(sp.scheduleId, { version: this._version(sp), engine });
      engine.start();
    }
    this.started = true;
  }

  stop() {
    for (const run of this.runs.values()) run.engine.stop();
    this.runs.clear();
  }

  /**
   * Where the fan is in the program right now, for the status line.
   * @returns {{state: "upcoming", secs: number, name: string} | {state: "live", name: string} | {state: "between", secs: number, name: string} | {state: "ended"} | {state: "empty"}}
   */
  position(nowMs) {
    if (this.program.length === 0) return { state: "empty" };
    let next = null;
    let anyStarted = false;
    for (const sp of this.program) {
      const start = Date.parse(sp.startAtUtc);
      const end = start + Math.max(0, ...sp.play.effects.map((a) => a.offsetMs + a.durationMs));
      if (nowMs >= start && nowMs <= end) return { state: "live", name: sp.play.name };
      if (nowMs > end) anyStarted = true;
      if (start > nowMs && (!next || start < Date.parse(next.startAtUtc))) next = sp;
    }
    if (next) {
      const secs = Math.ceil((Date.parse(next.startAtUtc) - nowMs) / 1000);
      return { state: anyStarted ? "between" : "upcoming", secs, name: next.play.name };
    }
    return { state: "ended" };
  }

  _version(sp) {
    return `${sp.play.updatedAt}|${sp.startAtUtc}`;
  }

  _engineFor(sp) {
    const { playId } = sp.play;
    const entry = (assetId) => this.assetStore.get(assetKey(playId, assetId));
    const mediaElFor = (assetId) => entry(assetId)?.mediaEl;
    return new CueEngine({ startAtUtc: sp.startAtUtc, cues: sp.play.effects }, this.timeSync, {
      zoneId: this.zoneOf,
      renderers: gate(withHints({
        flash: flashRenderer(this.stage),
        screen_paint: colorRenderer(this.stage),
        photo: imageRenderer(this.stage, (assetId) => entry(assetId)?.objectUrl),
        video: videoRenderer(mediaElFor),
        audio: mediaRenderer(mediaElFor),
      })),
      onVisibilityChange: this.onVisibilityChange,
    });
  }

  /** Primed video elements go on the stage (transparent until a video action
   * shows them); audio elements into a hidden host. */
  _attachMedia(asset) {
    const el = this.assetStore.get(asset.assetId)?.mediaEl;
    if (!el || el.isConnected) return;
    if (asset.type === "video") {
      el.style.cssText = "position:absolute;inset:0;width:100%;height:100%;object-fit:cover;opacity:0;transition:opacity 40ms linear;";
      this.stage.appendChild(el);
    } else {
      this.audioHost.appendChild(el);
    }
  }
}
