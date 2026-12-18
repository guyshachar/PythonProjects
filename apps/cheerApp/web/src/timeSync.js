/**
 * SNTP-style clock offset estimation against the CheerApp backend's
 * cheap /time endpoint. See cheerApp/docs/SYNC_DESIGN.md §1-2 for the
 * math and the sampling/filtering rationale — keep this file and
 * ../../ios/Sources/TimeSyncService.swift behavioraly identical.
 */

const SAMPLE_COUNT = 8;
// Later checks use fewer round trips: at stadium scale every /time call counts, and the clock
// barely drifts between checks. A check much noisier than the estimate we hold is ignored.
const RESYNC_SAMPLE_COUNT = 4;
const MAX_ESTIMATE_AGE_MS = 15 * 60_000; // past this, take any fresh estimate
const KEEP_FRACTION = 0.75; // keep the best (lowest-RTT) 75%, discard the worst quarter
const REQUEST_TIMEOUT_MS = 3000; // abort one hung /time round trip rather than stall the whole batch
// Retries are bounded (2x the count) so a fully dead network still fails fast, and an offset
// built from fewer than half the samples isn't trusted.

async function fetchSample(timeEndpoint) {
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), REQUEST_TIMEOUT_MS);
  try {
    const t0 = Date.now();
    const res = await fetch(timeEndpoint, { cache: "no-store", signal: controller.signal });
    const t3 = Date.now();
    const { t1, t2 } = await res.json();

    return {
      delay: (t3 - t0) - (t2 - t1), // round-trip minus server processing
      offset: ((t1 - t0) + (t2 - t3)) / 2,
    };
  } finally {
    clearTimeout(timeout);
  }
}

/**
 * @param {string} timeEndpoint e.g. "https://api.cheerapp.example/time"
 * @returns {Promise<{offsetMs: number, confidenceMs: number, sampledAt: number}>}
 */
export async function measureOffset(timeEndpoint, sampleCount = SAMPLE_COUNT) {
  const MAX_ATTEMPTS = sampleCount * 2;
  const MIN_SAMPLES = Math.ceil(sampleCount / 2);
  const samples = [];
  // One bad round trip (timeout, dropped connection, bad JSON, ...) doesn't
  // cost the whole batch — skip it and keep sampling, bounded by MAX_ATTEMPTS
  // so a fully dead network still fails in finite time.
  for (let attempt = 0; attempt < MAX_ATTEMPTS && samples.length < sampleCount; attempt++) {
    try {
      samples.push(await fetchSample(timeEndpoint));
    } catch {
      // skip this attempt
    }
  }

  if (samples.length < MIN_SAMPLES) {
    throw new Error(`TimeSync: only ${samples.length}/${sampleCount} /time samples succeeded`);
  }

  samples.sort((a, b) => a.delay - b.delay);
  const kept = samples.slice(0, Math.max(1, Math.ceil(samples.length * KEEP_FRACTION)));
  const offsets = kept.map((s) => s.offset).sort((a, b) => a - b);
  const mid = offsets.length / 2;
  // True median: average the two middle values on an even-sized set instead
  // of just taking the upper-middle one.
  const medianOffset = Number.isInteger(mid) ? (offsets[mid - 1] + offsets[mid]) / 2 : offsets[Math.floor(mid)];

  return {
    offsetMs: medianOffset,
    confidenceMs: kept[0].delay,
    sampledAt: Date.now(),
  };
}

/** Take a new estimate unless it's much noisier than a recent one we already hold. */
export function acceptEstimate(current, confidenceMs, nowMs) {
  if (current.offsetMs === null || nowMs - current.sampledAt > MAX_ESTIMATE_AGE_MS) return true;
  return confidenceMs <= Math.max(current.confidenceMs * 2, current.confidenceMs + 30);
}

/**
 * Keeps a live offset estimate fresh by resampling on an interval.
 * Call .current() at schedule time to get the latest offset — a
 * mid-wait resync self-corrects any pending cue, per SYNC_DESIGN.md §3.
 */
export class TimeSync {
  /**
   * @param {string} timeEndpoint
   * @param {number} resyncIntervalMs default 5 min (light 4-sample checks; see RESYNC_SAMPLE_COUNT)
   */
  constructor(timeEndpoint, resyncIntervalMs = 300_000) {
    this.timeEndpoint = timeEndpoint;
    this.resyncIntervalMs = resyncIntervalMs;
    this.offsetMs = null;
    this.confidenceMs = null;
    this.sampledAt = 0;
    this._timer = null;
  }

  /** Resolves once the first sample lands; keeps resyncing after. */
  async start() {
    await this._resync(SAMPLE_COUNT);
    this._timer = setInterval(() => this._resync(), this.resyncIntervalMs);
  }

  stop() {
    if (this._timer) clearInterval(this._timer);
    this._timer = null;
  }

  async _resync(sampleCount = RESYNC_SAMPLE_COUNT) {
    try {
      const { offsetMs, confidenceMs } = await measureOffset(this.timeEndpoint, sampleCount);
      if (!acceptEstimate(this, confidenceMs, Date.now())) return;
      this.offsetMs = offsetMs;
      this.confidenceMs = confidenceMs;
      this.sampledAt = Date.now();
    } catch {
      // Keep the previous offset on a failed resync — a stale-but-valid
      // estimate beats none. Caller can inspect confidenceMs/age if it
      // wants to gate on freshness.
    }
  }

  /** True once at least one sample has landed. */
  get isSynced() {
    return this.offsetMs !== null;
  }

  /** Best current estimate of server time, in epoch ms. */
  serverNow() {
    if (this.offsetMs === null) {
      throw new Error("TimeSync: not synced yet — call start() and await its first resolution");
    }
    return Date.now() + this.offsetMs;
  }
}
