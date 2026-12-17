import SwiftUI

/// What the fan lets their phone do (flash, screen colours, photos, sound, video). The event
/// type already limits what plays may use (server-side policy); this is the fan's own choice on
/// top: cues of a switched-off type are skipped on this phone, and the choice is reported when
/// joining so the admin sees how many phones allow each type.
@MainActor
final class ActionPermissions: ObservableObject {
    static let types = ["screen_paint", "flash", "photo", "video", "audio"]
    private static let key = "allowedActionTypes"

    @Published private(set) var allowed: Set<String>

    init() {
        if let saved = UserDefaults.standard.stringArray(forKey: Self.key) {
            allowed = Set(saved).intersection(Self.types)
        } else {
            allowed = Set(Self.types)
        }
    }

    func allows(_ type: String) -> Bool { allowed.contains(type) || !Self.types.contains(type) }

    /// In a stable order, for the server.
    var list: [String] { Self.types.filter(allowed.contains) }

    func set(_ type: String, _ on: Bool) {
        if on { allowed.insert(type) } else { allowed.remove(type) }
        UserDefaults.standard.set(list, forKey: Self.key)
    }
}

struct ActionPermissionsSheet: View {
    @ObservedObject var perms: ActionPermissions
    let lang: Lang
    var onChange: () -> Void = {}
    @Environment(\.dismiss) private var dismiss

    var body: some View {
        NavigationStack {
            Form {
                Section {
                    ForEach(ActionPermissions.types, id: \.self) { type in
                        Toggle(isOn: Binding(get: { perms.allowed.contains(type) },
                                             set: { perms.set(type, $0); onChange() })) {
                            VStack(alignment: .leading, spacing: 2) {
                                Text(lang.t("perm_\(type)"))
                                Text(lang.t("perm_\(type)_hint")).font(.footnote).foregroundStyle(.secondary)
                            }
                        }
                    }
                } footer: {
                    Text(lang.t("perm_footer"))
                }
            }
            .navigationTitle(lang.t("perm_title"))
            .navigationBarTitleDisplayMode(.inline)
            .toolbar { ToolbarItem(placement: .confirmationAction) { Button(lang.t("seat_close")) { dismiss() } } }
        }
        .environment(\.layoutDirection, lang.isRTL ? .rightToLeft : .leftToRight)
    }
}
