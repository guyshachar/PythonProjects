import Foundation

/// SNTP-style clock offset against the backend's /time endpoint. Behaviorally identical to
/// web/src/timeSync.js and the Android TimeSync (docs/SYNC_DESIGN.md §1-2): 8 samples, keep the
/// lowest-delay 75%, take the true median offset, confidence = best delay.
struct TimeSample: Equatable { let delayMs: Double; let offsetMs: Double }
struct OffsetEstimate: Equatable { let offsetMs: Double; let confidenceMs: Double }

enum OffsetMath {
    static let sampleCount = 8
    /// Later checks use fewer round trips: at stadium scale every /time call counts, and the
    /// clock barely drifts between checks (web/src/timeSync.js does the same).
    static let resyncSampleCount = 4
    static let keepFraction = 0.75
    static let maxEstimateAgeMs = 15.0 * 60_000

    /// Take a new estimate unless it's much noisier than a recent one we already hold.
    static func accept(newConfidenceMs: Double, current: OffsetEstimate?, currentAgeMs: Double) -> Bool {
        guard let current, currentAgeMs <= maxEstimateAgeMs else { return true }
        return newConfidenceMs <= max(current.confidenceMs * 2, current.confidenceMs + 30)
    }

    /// t0/t3 client send/receive, t1/t2 server receive/send - all epoch ms.
    static func sample(t0: Double, t1: Double, t2: Double, t3: Double) -> TimeSample {
        TimeSample(delayMs: (t3 - t0) - (t2 - t1), offsetMs: ((t1 - t0) + (t2 - t3)) / 2)
    }

    static func estimate(_ samples: [TimeSample], expected: Int = sampleCount) throws -> OffsetEstimate {
        guard samples.count >= Int((Double(expected) / 2).rounded(.up)) else {
            throw ApiError(message: "Clock sync failed: only \(samples.count)/\(expected) /time samples succeeded", status: 0)
        }
        let keep = max(1, Int((Double(samples.count) * keepFraction).rounded(.up)))
        let kept = samples.sorted { $0.delayMs < $1.delayMs }.prefix(keep)
        let offsets = kept.map(\.offsetMs).sorted()
        let mid = offsets.count / 2
        let median = offsets.count % 2 == 0 ? (offsets[mid - 1] + offsets[mid]) / 2 : offsets[mid]
        return OffsetEstimate(offsetMs: median, confidenceMs: kept.first!.delayMs)
    }
}

/// Thread-safe: serverNow() is read from the cue engine's background task every iteration.
final class TimeSync: @unchecked Sendable {
    private let url: URL
    private let resyncInterval: TimeInterval
    private let session: URLSession
    private let lock = NSLock()
    private var _offset: Double?
    private var _confidence: Double?
    private var sampledAt: Double = 0
    private var task: Task<Void, Never>?

    init(url: URL, resyncInterval: TimeInterval = 300) {
        self.url = url
        self.resyncInterval = resyncInterval
        let cfg = URLSessionConfiguration.ephemeral
        cfg.timeoutIntervalForRequest = 3
        cfg.requestCachePolicy = .reloadIgnoringLocalCacheData
        session = URLSession(configuration: cfg)
    }

    var offsetMs: Double? { lock.withLock { _offset } }
    var confidenceMs: Double? { lock.withLock { _confidence } }

    /// Returns once the first estimate lands (throws if it can't), then keeps resyncing.
    func start() async throws {
        apply(try await measure(OffsetMath.sampleCount))
        task = Task { [weak self] in
            while !Task.isCancelled {
                try? await Task.sleep(nanoseconds: UInt64((self?.resyncInterval ?? 300) * 1e9))
                guard let self, !Task.isCancelled else { return }
                // Keep the previous offset on a failed or noisy check - stale-but-valid beats none.
                if let e = try? await self.measure(OffsetMath.resyncSampleCount) { self.applyIfBetter(e) }
            }
        }
    }

    func stop() {
        task?.cancel()
        task = nil
    }

    /// Best current estimate of server time, epoch ms (local clock until synced).
    func serverNow() -> Double { Self.nowMs() + (offsetMs ?? 0) }

    private func apply(_ e: OffsetEstimate) {
        lock.withLock {
            _offset = e.offsetMs
            _confidence = e.confidenceMs
            sampledAt = Self.nowMs()
        }
    }

    private func applyIfBetter(_ e: OffsetEstimate) {
        let (current, age): (OffsetEstimate?, Double) = lock.withLock {
            (_offset.flatMap { o in _confidence.map { OffsetEstimate(offsetMs: o, confidenceMs: $0) } }, Self.nowMs() - sampledAt)
        }
        if OffsetMath.accept(newConfidenceMs: e.confidenceMs, current: current, currentAgeMs: age) { apply(e) }
    }

    private func measure(_ count: Int) async throws -> OffsetEstimate {
        var samples: [TimeSample] = []
        var attempts = 0
        while attempts < count * 2 && samples.count < count {
            attempts += 1
            do {
                let t0 = Self.nowMs()
                let (data, _) = try await session.data(from: url)
                let t3 = Self.nowMs()
                let r = try JSONDecoder().decode(TimeResponse.self, from: data)
                samples.append(OffsetMath.sample(t0: t0, t1: Double(r.t1), t2: Double(r.t2), t3: t3))
            } catch {
                continue
            }
        }
        return try OffsetMath.estimate(samples, expected: count)
    }

    static func nowMs() -> Double { Date().timeIntervalSince1970 * 1000 }
}
