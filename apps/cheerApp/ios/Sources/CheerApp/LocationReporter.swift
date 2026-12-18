import CoreLocation
import Foundation
import os

/// Collects this phone's location signals - zone QR token, iBeacons, GPS - and reports them to
/// POST /events/{id}/location every 10s. The backend fuses them into one zone
/// (backend/app/location.py) and onZone receives it; the cue engine reads the latest zone at
/// fire time, so a fan who moves gets their new zone's cues.
///
/// Every signal is optional: no location permission -> no GPS/beacons, QR (if scanned) still
/// works. iOS only ranges beacons with a known proximity UUID, so beacons need the event's
/// beaconUuid. userId is random per join and kept in memory only (docs/LOCATION_ID.md "Privacy").
@MainActor
final class LocationReporter: NSObject, CLLocationManagerDelegate {
    private static let log = Logger(subsystem: "com.guyshachar.cheerapp", category: "Location")
    /// Signals are checked every 10 s, but a report only goes out when they changed (see
    /// LocationSignature), or once a minute so the phone still counts as located (the server's
    /// window is 2 minutes). At stadium scale this cuts location traffic by an order of magnitude.
    private static let reportInterval: UInt64 = 10_000_000_000
    static let heartbeat: TimeInterval = 60
    private static let beaconWindow: TimeInterval = 10

    let userId: String = "ios_" + (0..<12).map { _ in String(format: "%02x", UInt8.random(in: 0...255)) }.joined()

    private let api: ApiClient
    private let eventId: String
    private let qrToken: String?
    private let beaconUuid: UUID?
    private let onZone: (LocationResult) -> Void
    private let manager = CLLocationManager()
    private var gps: GpsReport?
    private var sightings: [(id: BeaconReport, at: Date)] = []
    private(set) var seat: SeatReport?
    private var clearSeat = false
    private var task: Task<Void, Never>?
    private var sentSignature: LocationSignature?
    private var sentAt = Date.distantPast

    init(api: ApiClient, eventId: String, qrToken: String?, beaconUuid: String?, onZone: @escaping (LocationResult) -> Void) {
        self.api = api
        self.eventId = eventId
        self.qrToken = qrToken
        self.beaconUuid = beaconUuid.flatMap(UUID.init(uuidString:))
        self.onZone = onZone
        super.init()
        manager.delegate = self
        manager.desiredAccuracy = kCLLocationAccuracyBest
        manager.distanceFilter = 2
    }

    func start() {
        // Optional: whatever the fan answers, the show goes on (QR / seat / whole-venue fallback).
        if manager.authorizationStatus == .notDetermined { manager.requestWhenInUseAuthorization() }
        startSensors()
        task = Task { [weak self] in
            _ = await self?.report(force: true)
            while !Task.isCancelled {
                try? await Task.sleep(nanoseconds: Self.reportInterval)
                _ = await self?.report(force: false)
            }
        }
    }

    func stop() {
        task?.cancel()
        task = nil
        manager.stopUpdatingLocation()
        if let c = constraint { manager.stopRangingBeacons(satisfying: c) }
    }

    /// Set or clear (nil) the seat and report immediately; returns the server's answer, or nil offline.
    func setSeat(_ newSeat: SeatReport?) async -> LocationResult? {
        seat = newSeat
        clearSeat = newSeat == nil
        return await report(force: true)
    }

    private var constraint: CLBeaconIdentityConstraint? { beaconUuid.map { CLBeaconIdentityConstraint(uuid: $0) } }

    private func startSensors() {
        let status = manager.authorizationStatus
        guard status == .authorizedWhenInUse || status == .authorizedAlways else { return }
        manager.startUpdatingLocation()
        if let c = constraint, CLLocationManager.isRangingAvailable() { manager.startRangingBeacons(satisfying: c) }
    }

    private func report(force: Bool) async -> LocationResult? {
        let now = Date()
        sightings.removeAll { now.timeIntervalSince($0.at) > Self.beaconWindow }
        // One mean RSSI per beacon over the window smooths per-sample noise.
        var grouped: [String: (b: BeaconReport, sum: Double, n: Double)] = [:]
        for s in sightings {
            let k = "\(s.id.uuid)|\(s.id.major)|\(s.id.minor ?? -1)"
            let cur = grouped[k] ?? (s.id, 0, 0)
            grouped[k] = (cur.b, cur.sum + s.id.rssi, cur.n + 1)
        }
        let beacons = grouped.values
            .map { BeaconReport(uuid: $0.b.uuid, major: $0.b.major, minor: $0.b.minor, rssi: $0.sum / $0.n) }
            .sorted { $0.rssi > $1.rssi }
            .prefix(32)
        let signature = LocationSignature(qrToken: qrToken, seat: seat, clearSeat: clearSeat, gps: gps, beacons: Array(beacons))
        if !force, signature == sentSignature, now.timeIntervalSince(sentAt) < Self.heartbeat { return nil }
        let body = LocationReport(userId: userId, qrToken: qrToken, gps: gps, beacons: Array(beacons), seat: seat, clearSeat: clearSeat)
        do {
            let result = try await api.reportLocation(eventId, body)
            clearSeat = false
            sentSignature = signature
            sentAt = now
            onZone(result)
            return result
        } catch {
            Self.log.debug("location report failed: \(error.localizedDescription, privacy: .public)")
            return nil
        }
    }

    // MARK: CLLocationManagerDelegate

    nonisolated func locationManagerDidChangeAuthorization(_ manager: CLLocationManager) {
        Task { @MainActor in self.startSensors() }
    }

    nonisolated func locationManager(_ manager: CLLocationManager, didUpdateLocations locations: [CLLocation]) {
        guard let l = locations.last, l.horizontalAccuracy >= 0 else { return }
        let report = GpsReport(lat: l.coordinate.latitude, lng: l.coordinate.longitude, accuracyM: l.horizontalAccuracy)
        Task { @MainActor in self.gps = report }
    }

    nonisolated func locationManager(_ manager: CLLocationManager, didRange beacons: [CLBeacon], satisfying constraint: CLBeaconIdentityConstraint) {
        let now = Date()
        let seen = beacons.filter { $0.rssi != 0 }.map {
            BeaconReport(uuid: $0.uuid.uuidString.lowercased(), major: $0.major.intValue, minor: $0.minor.intValue, rssi: Double($0.rssi))
        }
        Task { @MainActor in self.sightings += seen.map { ($0, now) } }
    }

    nonisolated func locationManager(_ manager: CLLocationManager, didFailWithError error: Error) {}
}

/// What a location report says, reduced to what can change the zone: GPS rounded to ~10 m
/// and accuracy by power of two, and which beacons are heard (the strongest first), not
/// their exact signal strength. Equal signatures -> no need to report again yet.
struct LocationSignature: Equatable {
    let qrToken: String?
    let seat: String?
    let clearSeat: Bool
    let gps: [Int]?
    let strongestBeacon: String?
    let beaconSet: [String]

    init(qrToken: String?, seat: SeatReport?, clearSeat: Bool, gps: GpsReport?, beacons: [BeaconReport]) {
        self.qrToken = qrToken
        self.seat = seat.map { "\($0.gate ?? "")/\($0.section)/\($0.row)/\($0.seat)" }
        self.clearSeat = clearSeat
        self.gps = gps.map { [Int(($0.lat * 10_000).rounded()), Int(($0.lng * 10_000).rounded()),
                              Int(log2(max(1, $0.accuracyM)).rounded())] }
        let ids = beacons.map { "\($0.major)/\($0.minor ?? -1)" }
        strongestBeacon = ids.first
        beaconSet = ids.sorted()
    }
}
