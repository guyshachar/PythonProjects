import AVFoundation
import CryptoKit
import UIKit

/// Downloads every play asset before its engine starts, verifies sha256, decodes images and
/// pre-rolls one AVPlayer per video/audio asset - so no cue touches the network or a cold
/// decoder at fire time (docs/ARCHITECTURE.md §5). Same contract as web/src/assetStore.js: any
/// asset that fails after retries fails the whole preload.
@MainActor
final class AssetStore {
    private var images: [String: UIImage] = [:]
    private var players: [String: AVPlayer] = [:]
    private let session: URLSession
    private let resolveUrl: (String) -> URL?
    private let dir: URL

    private nonisolated static let retryAttempts = 3
    private static let primeTimeout: TimeInterval = 8

    init(session: URLSession, resolveUrl: @escaping (String) -> URL?) {
        self.session = session
        self.resolveUrl = resolveUrl
        dir = FileManager.default.urls(for: .cachesDirectory, in: .userDomainMask)[0].appendingPathComponent("show-assets")
        try? FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
    }

    func image(_ assetId: String) -> UIImage? { images[assetId] }
    func player(_ assetId: String) -> AVPlayer? { players[assetId] }

    /// The fan's Mute switch: silence (or restore) every primed sound and video at once.
    func setMuted(_ on: Bool) { players.values.forEach { $0.isMuted = on } }

    /// Downloads, verifies and primes assets. Safe to call again as the program changes: an
    /// asset id loaded before is replaced.
    func preload(_ assets: [Asset], onProgress: @escaping (Int, Int) -> Void = { _, _ in }) async throws {
        let total = assets.count
        var done = 0
        onProgress(0, total)
        try await withThrowingTaskGroup(of: (Asset, URL).self) { group in
            for asset in assets {
                group.addTask { [session, resolveUrl, dir] in
                    let file = try await Self.withRetry {
                        try await Self.download(asset, session: session, url: resolveUrl(asset.url), dir: dir)
                    }
                    return (asset, file)
                }
            }
            for try await (asset, file) in group {
                try await prime(asset, file)
                done += 1
                onProgress(done, total)
            }
        }
    }

    func release() {
        players.values.forEach { $0.pause() }
        players.removeAll()
        images.removeAll()
    }

    private nonisolated static func withRetry<T>(_ block: () async throws -> T) async throws -> T {
        var last: Error?
        for attempt in 0..<retryAttempts {
            do { return try await block() } catch {
                last = error
                if attempt < retryAttempts - 1 { try? await Task.sleep(nanoseconds: UInt64(500_000_000 * (attempt + 1))) }
            }
        }
        throw last!
    }

    private nonisolated static func download(_ asset: Asset, session: URLSession, url: URL?, dir: URL) async throws -> URL {
        guard let url else { throw ApiError(message: "asset \(asset.assetId): bad URL \(asset.url)", status: 0) }
        let (data, res) = try await session.data(from: url)
        let status = (res as? HTTPURLResponse)?.statusCode ?? 0
        guard (200..<300).contains(status) else {
            throw ApiError(message: "asset \(asset.assetId): HTTP \(status) fetching \(url)", status: status)
        }
        if let expected = asset.sha256 {
            let actual = SHA256.hash(data: data).map { String(format: "%02x", $0) }.joined()
            guard actual == expected.lowercased() else {
                throw ApiError(message: "asset \(asset.assetId): sha256 mismatch (got \(actual))", status: 0)
            }
        }
        let safe = asset.assetId.replacingOccurrences(of: "[^A-Za-z0-9._-]", with: "_", options: .regularExpression)
        let ext = url.pathExtension.isEmpty ? "" : "." + url.pathExtension
        let file = dir.appendingPathComponent(safe + ext)
        try data.write(to: file, options: .atomic)
        return file
    }

    private func prime(_ asset: Asset, _ file: URL) async throws {
        switch asset.type {
        case "image":
            guard let img = UIImage(contentsOfFile: file.path) else {
                throw ApiError(message: "asset \(asset.assetId): not a decodable image", status: 0)
            }
            images[asset.assetId] = img
        case "video", "audio":
            let item = AVPlayerItem(url: file)
            let player = AVPlayer(playerItem: item)
            player.automaticallyWaitsToMinimizeStalling = false
            players[asset.assetId]?.pause()
            players[asset.assetId] = player
            // Pre-roll: wait until ready (bounded, like the web's PRIME_TIMEOUT_MS) so play() at
            // fire time has no startup stall.
            let deadline = Date().addingTimeInterval(Self.primeTimeout)
            while item.status == .unknown && Date() < deadline {
                try? await Task.sleep(nanoseconds: 50_000_000)
            }
            if item.status == .readyToPlay { _ = await player.preroll(atRate: 1) }
        default:
            break
        }
    }
}
