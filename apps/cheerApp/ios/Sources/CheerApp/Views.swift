import AVFoundation
import SwiftUI

let accent = Color(red: 0x2E / 255, green: 0xE6 / 255, blue: 0x6B / 255)
private let muted = Color(red: 0x8B / 255, green: 0x95 / 255, blue: 0xA3 / 255)
private let warn = Color(red: 1, green: 0xC8 / 255, blue: 0x57 / 255)
private let appBackground = Color(red: 0x0B / 255, green: 0x0D / 255, blue: 0x10 / 255)

struct RootView: View {
    @ObservedObject var vm: ShowViewModel
    @AppStorage("lang") private var langRaw = Lang.deviceDefault.rawValue

    var body: some View {
        let lang = Lang(rawValue: langRaw) ?? .en
        Group {
            if vm.target == nil { JoinView(vm: vm, lang: lang, langRaw: $langRaw) } else { ShowView(vm: vm, lang: lang, langRaw: $langRaw) }
        }
        .environment(\.layoutDirection, lang.isRTL ? .rightToLeft : .leftToRight)
        .preferredColorScheme(.dark)
        .tint(accent)
    }
}

/// EN / עב - in-app language; the show keeps running.
struct LanguageSwitch: View {
    @Binding var langRaw: String
    var tint: Color = .white

    var body: some View {
        HStack(spacing: 4) {
            ForEach([(Lang.en, "EN"), (Lang.he, "עב")], id: \.1) { lang, label in
                let selected = langRaw == lang.rawValue
                Button(label) { langRaw = lang.rawValue }
                    .font(.subheadline.weight(selected ? .bold : .regular))
                    .foregroundStyle(selected ? tint : tint.opacity(0.45))
                    .padding(.horizontal, 6)
            }
        }
    }
}

struct JoinView: View {
    @ObservedObject var vm: ShowViewModel
    let lang: Lang
    @Binding var langRaw: String
    @State private var eventId = ""
    @State private var showServer = false
    @State private var showPerms = false
    @State private var server = ""
    @State private var error: String?
    @State private var scanning = false
    @State private var showCatalog = false

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 0) {
                HStack { AccountRow(vm: vm, auth: vm.auth, lang: lang); LanguageSwitch(langRaw: $langRaw) }
                Spacer().frame(height: 32)
                Text("●").font(.system(size: 40)).foregroundStyle(accent)
                Text(lang.t("join_title")).font(.system(size: 30, weight: .bold)).foregroundStyle(.white)
                Spacer().frame(height: 8)
                Text(lang.t("join_subtitle")).foregroundStyle(muted)
                Spacer().frame(height: 28)

                Button {
                    error = nil
                    scanning = true
                } label: {
                    Text(lang.t("scan_qr")).font(.system(size: 17, weight: .semibold)).frame(maxWidth: .infinity, minHeight: 56)
                }
                .buttonStyle(.borderedProminent)
                .foregroundStyle(Color(red: 0.016, green: 0.078, blue: 0.04))

                Text(lang.t("or")).foregroundStyle(muted).frame(maxWidth: .infinity).padding(.vertical, 16)

                TextField(lang.t("event_id"), text: $eventId)
                    .textInputAutocapitalization(.never)
                    .autocorrectionDisabled()
                    .keyboardType(.asciiCapable)
                    .submitLabel(.go)
                    .onSubmit(joinTyped)
                    .padding(14)
                    .background(RoundedRectangle(cornerRadius: 10).stroke(muted.opacity(0.6)))
                Spacer().frame(height: 10)
                Button(action: joinTyped) {
                    Text(lang.t("join_without_zone")).frame(maxWidth: .infinity, minHeight: 50)
                }
                .buttonStyle(.bordered)
                .disabled(eventId.trimmingCharacters(in: .whitespaces).isEmpty)

                if let error {
                    Text(error).foregroundStyle(Color(red: 1, green: 0.42, blue: 0.42)).padding(.top, 12)
                }

                Spacer().frame(height: 16)
                Button { showCatalog = true } label: {
                    Text(lang.t("play_on_phone")).frame(maxWidth: .infinity, minHeight: 50)
                }
                .buttonStyle(.bordered)

                Spacer().frame(height: 32)
                Button(lang.t("perm_title")) { showPerms = true }.foregroundStyle(muted)
                    .padding(.bottom, 8)
                Button(lang.t("advanced")) { showServer.toggle() }.foregroundStyle(muted)
                if showServer {
                    TextField(lang.t("server_url"), text: $server)
                        .textInputAutocapitalization(.never)
                        .autocorrectionDisabled()
                        .keyboardType(.URL)
                        .onChange(of: server) { _, v in vm.updateServerUrl(v) }
                        .padding(14)
                        .background(RoundedRectangle(cornerRadius: 10).stroke(muted.opacity(0.6)))
                        .padding(.top, 8)
                }
            }
            .padding(.horizontal, 24)
            .padding(.bottom, 24)
        }
        .background(appBackground.ignoresSafeArea())
        .onAppear { server = vm.serverUrl }
        .sheet(isPresented: $showPerms) { ActionPermissionsSheet(perms: vm.permissions, lang: lang) }
        .sheet(isPresented: $showCatalog) {
            PlayCatalogSheet(serverUrl: vm.serverUrl, lang: lang) { id in
                showCatalog = false
                vm.playSolo(id)
            }
        }
        .fullScreenCover(isPresented: $scanning) {
            QRScannerSheet(lang: lang) { code in
                scanning = false
                guard let code else { return }
                if let t = JoinLink.parse(code) { vm.join(t) } else { error = lang.t("qr_not_cheerapp") }
            } onError: { message in
                scanning = false
                error = message
            }
        }
    }

    private func joinTyped() {
        let raw = eventId.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !raw.isEmpty else { return }
        // Accept a pasted full join link as well as a bare event id.
        vm.join(JoinLink.parse(raw) ?? JoinTarget(eventId: raw))
    }
}

struct ShowView: View {
    @ObservedObject var vm: ShowViewModel
    @ObservedObject private var stage: StageState
    let lang: Lang
    @Binding var langRaw: String
    @State private var showSeat = false
    @State private var showPerms = false
    @ObservedObject private var perms: ActionPermissions

    init(vm: ShowViewModel, lang: Lang, langRaw: Binding<String>) {
        self.vm = vm
        self.stage = vm.stage
        self.perms = vm.permissions
        self.lang = lang
        self._langRaw = langRaw
    }

    var body: some View {
        ZStack(alignment: .top) {
            stage.background.ignoresSafeArea()
            if let img = stage.image {
                Image(uiImage: img).resizable().scaledToFit().frame(maxWidth: .infinity, maxHeight: .infinity).ignoresSafeArea()
            }
            if let player = stage.videoPlayer {
                PlayerLayerView(player: player).ignoresSafeArea()
            }
            if let hint = stage.hint {
                VStack {
                    Spacer()
                    Text(hint)
                        .font(.system(size: 30, weight: .bold))
                        .multilineTextAlignment(.center)
                        .minimumScaleFactor(0.6)
                        .foregroundStyle(.white)
                        .padding(.horizontal, 22).padding(.vertical, 14)
                        .background(Color.black.opacity(0.72), in: RoundedRectangle(cornerRadius: 18))
                        .padding(.horizontal, 20)
                        .padding(.bottom, 90)
                        .accessibilityAddTraits(.updatesFrequently)
                }
                .allowsHitTesting(false)
                .transition(.opacity)
            }

            if vm.isSolo, case .ended = vm.phase {
                VStack {
                    Spacer()
                    Button { vm.playAgain() } label: {
                        Text(lang.t("solo_again")).font(.system(size: 18, weight: .semibold)).padding(.horizontal, 26).padding(.vertical, 12)
                    }
                    .buttonStyle(.borderedProminent)
                    .foregroundStyle(Color(red: 0.016, green: 0.078, blue: 0.04))
                    .padding(.bottom, 50)
                }
            }

            VStack(alignment: .leading, spacing: 2) {
                HStack(alignment: .center) {
                    Text(statusText).font(.system(size: 14)).foregroundStyle(accent).frame(maxWidth: .infinity, alignment: .leading)
                    LanguageSwitch(langRaw: $langRaw, tint: accent)
                }
                if let loc = vm.location {
                    Text(locationText(loc)).font(.system(size: 12)).foregroundStyle(.white.opacity(0.75))
                }
                if vm.qrNotRecognized { Text(lang.t("qr_not_recognized")).font(.system(size: 13)).foregroundStyle(warn) }
                if vm.backgroundedWarning { Text(lang.t("backgrounded_warning")).font(.system(size: 13)).foregroundStyle(warn) }
                if perms.screenOff || perms.muted {
                    Text([perms.screenOff ? lang.t("screen_off_notice") : nil, perms.muted ? lang.t("muted_notice") : nil]
                        .compactMap { $0 }.joined(separator: " "))
                        .font(.system(size: 12)).foregroundStyle(warn)
                }
                HStack(spacing: 18) {
                    if !vm.isSolo { Button(seatLabel) { showSeat = true }.foregroundStyle(accent) }
                    Button { showPerms = true } label: { Image(systemName: "slider.horizontal.3") }
                        .foregroundStyle(accent)
                        .accessibilityLabel(lang.t("perm_title"))
                    Button { perms.setMuted(!perms.muted) } label: {
                        Image(systemName: perms.muted ? "speaker.slash.fill" : "speaker.wave.2.fill")
                    }
                    .foregroundStyle(perms.muted ? warn : accent)
                    .accessibilityLabel(lang.t(perms.muted ? "unmute" : "mute"))
                    Button { perms.setScreenOff(!perms.screenOff) } label: {
                        Image(systemName: perms.screenOff ? "lightbulb.slash.fill" : "lightbulb.fill")
                    }
                    .foregroundStyle(perms.screenOff ? warn : accent)
                    .accessibilityLabel(lang.t(perms.screenOff ? "screen_on" : "screen_off"))
                    Button(lang.t("leave")) { vm.leave() }.foregroundStyle(.white.opacity(0.7))
                    if case .failed = vm.phase { Button(lang.t("retry")) { vm.retry() }.foregroundStyle(accent) }
                }
                .font(.system(size: 15))
                .padding(.top, 6)
            }
            .padding(.horizontal, 14)
            .padding(.vertical, 8)
            .background(Color.black.opacity(0.6))
        }
        .sheet(isPresented: $showSeat) { SeatSheet(vm: vm, lang: lang) }
        .sheet(isPresented: $showPerms) { ActionPermissionsSheet(perms: vm.permissions, lang: lang) { vm.permissionsChanged() } }
    }

    private var seatLabel: String {
        if let s = vm.seat { return lang.t("seat_button_set", s.section, s.row, s.seat) }
        return lang.t("seat_button")
    }

    private var statusText: String {
        if vm.isSolo {
            switch vm.phase {
            case .countdown(_, let name, let s): return lang.t("solo_starts_in", name, s)
            case .live(_, let name): return lang.t("solo_live", name)
            case .ended: return lang.t("solo_ended")
            case .downloading(_, let done, let total): return lang.t("solo_downloading", done, total)
            default: break
            }
        }
        switch vm.phase {
        case .joining: return lang.t("joining_event")
        case .syncing(let name): return lang.t("joined", name)
        case .waiting(let z, let ms): return lang.t("synced_waiting_show", z, ms)
        case .downloading(let z, let done, let total): return lang.t("downloading_assets", z, done, total)
        case .countdown(let z, let name, let s): return lang.t("play_starts_in", z, name, s)
        case .live(let z, let name): return lang.t("play_live", z, name)
        case .ended(let z): return lang.t("show_ended", z)
        case .failed(let m): return lang.t("error_prefix", m)
        }
    }

    private func locationText(_ loc: LocationResult) -> String {
        let zone = loc.zoneId ?? lang.t("location_no_zone")
        let via: String? = switch loc.source {
        case "seat": lang.t("location_src_seat")
        case "beacon": lang.t("location_src_beacon")
        case "qr": lang.t("location_src_qr")
        case "gps": lang.t("location_src_gps")
        default: nil
        }
        return via.map { lang.t("location_line", zone, $0) } ?? lang.t("location_line_unknown")
    }
}

/// Gate / section / row / seat entry. Gate is optional; the backend maps the seat to a zone.
struct SeatSheet: View {
    @ObservedObject var vm: ShowViewModel
    let lang: Lang
    @Environment(\.dismiss) private var dismiss
    @State private var gate = ""
    @State private var section = ""
    @State private var row = ""
    @State private var seat = ""

    var body: some View {
        NavigationStack {
            Form {
                Section {
                    Text(lang.t("seat_hint")).font(.footnote).foregroundStyle(muted)
                    field("seat_gate", $gate)
                    field("seat_section", $section)
                    field("seat_row", $row)
                    field("seat_seat", $seat)
                }
                if let fb = vm.seatFeedback {
                    Section {
                        switch fb {
                        case .saving: Text(lang.t("seat_saving"))
                        case .recognized: Text(lang.t("seat_recognized")).foregroundStyle(accent)
                        case .notRecognized: Text(lang.t("seat_not_recognized")).foregroundStyle(warn)
                        case .offline: Text(lang.t("seat_offline")).foregroundStyle(warn)
                        }
                    }
                }
                if vm.seat != nil {
                    Section {
                        Button(lang.t("seat_clear"), role: .destructive) {
                            vm.saveSeat(nil)
                            dismiss()
                        }
                    }
                }
            }
            .navigationTitle(lang.t("seat_title"))
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) { Button(lang.t("seat_close")) { dismiss() } }
                ToolbarItem(placement: .confirmationAction) {
                    Button(lang.t("seat_save")) {
                        let g = gate.trimmingCharacters(in: .whitespaces)
                        vm.saveSeat(SeatReport(section: section.trimmingCharacters(in: .whitespaces),
                                               row: row.trimmingCharacters(in: .whitespaces),
                                               seat: seat.trimmingCharacters(in: .whitespaces),
                                               gate: g.isEmpty ? nil : g))
                    }
                    .disabled([section, row, seat].contains { $0.trimmingCharacters(in: .whitespaces).isEmpty })
                }
            }
        }
        .environment(\.layoutDirection, lang.isRTL ? .rightToLeft : .leftToRight)
        .onAppear {
            gate = vm.seat?.gate ?? ""
            section = vm.seat?.section ?? ""
            row = vm.seat?.row ?? ""
            seat = vm.seat?.seat ?? ""
        }
        .onChange(of: vm.seatFeedback) { _, fb in
            if fb == .recognized {
                Task {
                    try? await Task.sleep(nanoseconds: 1_000_000_000)
                    dismiss()
                }
            }
        }
    }

    private func field(_ key: String, _ text: Binding<String>) -> some View {
        LabeledContent(lang.t(key)) {
            TextField(lang.t(key), text: Binding(get: { text.wrappedValue }, set: { text.wrappedValue = String($0.prefix(20)) }))
                .multilineTextAlignment(.trailing)
                .textInputAutocapitalization(.characters)
                .autocorrectionDisabled()
        }
    }
}

/// Full-screen video stage (aspect fill, no controls).
struct PlayerLayerView: UIViewRepresentable {
    let player: AVPlayer

    final class PlayerView: UIView {
        override class var layerClass: AnyClass { AVPlayerLayer.self }
        var playerLayer: AVPlayerLayer { layer as! AVPlayerLayer }
    }

    func makeUIView(context: Context) -> PlayerView {
        let v = PlayerView()
        v.playerLayer.videoGravity = .resizeAspectFill
        v.playerLayer.player = player
        return v
    }

    func updateUIView(_ v: PlayerView, context: Context) { v.playerLayer.player = player }
}


/// Plays anyone may run on their own phone: tap one and it plays here, now.
struct PlayCatalogSheet: View {
    let serverUrl: String
    let lang: Lang
    let onPick: (String) -> Void
    @Environment(\.dismiss) private var dismiss
    @State private var plays: [CatalogPlay]?
    @State private var error: String?

    var body: some View {
        NavigationStack {
            Group {
                if let plays, !plays.isEmpty {
                    List(plays) { p in
                        Button { onPick(p.playId) } label: {
                            HStack {
                                Text("▶ " + p.name)
                                Spacer()
                                Text(lang.t("catalog_length", max(1, Int((Double(p.durationMs) / 1000).rounded())))).foregroundStyle(.secondary)
                            }
                        }
                    }
                } else if let error {
                    Text(error).foregroundStyle(.secondary).padding()
                } else if plays != nil {
                    Text(lang.t("catalog_empty")).foregroundStyle(.secondary).padding()
                } else {
                    ProgressView()
                }
            }
            .navigationTitle(lang.t("play_on_phone"))
            .navigationBarTitleDisplayMode(.inline)
            .toolbar { ToolbarItem(placement: .cancellationAction) { Button(lang.t("seat_close")) { dismiss() } } }
        }
        .task {
            do { plays = try await ApiClient(baseUrl: serverUrl).catalogPlays() } catch { self.error = error.localizedDescription }
        }
    }
}
