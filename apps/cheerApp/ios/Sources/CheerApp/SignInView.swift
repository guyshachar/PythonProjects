import SwiftUI

/// Signed-in line + entry point on the Join screen. Signing in is optional.
struct AccountRow: View {
    @ObservedObject var vm: ShowViewModel
    @ObservedObject var auth: AuthStore
    let lang: Lang
    @State private var showSignIn = false

    var body: some View {
        HStack(spacing: 10) {
            if let a = auth.account {
                Text(lang.t("signed_in_as", a.name ?? "+\(a.mobileNo)"))
                    .font(.footnote).foregroundStyle(.white.opacity(0.75))
                Spacer()
                if a.role == "admin", let url = URL(string: vm.serverUrl + "/web/admin.html") {
                    Link(lang.t("admin_screen"), destination: url)
                        .font(.footnote.weight(.semibold)).foregroundStyle(accent)
                }
                Button(lang.t("sign_out")) { Task { await auth.signOut(vm.api) } }
                    .font(.footnote).foregroundStyle(.white.opacity(0.6))
            } else {
                Button(lang.t("sign_in_optional")) { showSignIn = true }
                    .font(.footnote.weight(.semibold)).foregroundStyle(accent)
                Spacer()
            }
        }
        .sheet(isPresented: $showSignIn) { SignInSheet(vm: vm, auth: auth, lang: lang) }
    }
}

struct SignInSheet: View {
    @ObservedObject var vm: ShowViewModel
    @ObservedObject var auth: AuthStore
    let lang: Lang
    @Environment(\.dismiss) private var dismiss
    @Environment(\.openURL) private var openURL
    @Environment(\.scenePhase) private var scenePhase
    @State private var mobile = ""
    @State private var code = ""
    @State private var codeSent = false
    @State private var waiting = false
    @State private var busy = false
    @State private var error: String?
    @State private var pollTask: Task<Void, Never>?

    var body: some View {
        NavigationStack {
            Form {
                Section {
                    Text(lang.t("sign_in_hint")).font(.footnote).foregroundStyle(.secondary)
                    Button {
                        startWhatsApp()
                    } label: {
                        Label(lang.t("sign_in_whatsapp"), systemImage: "message.fill").frame(maxWidth: .infinity)
                    }
                    .buttonStyle(.borderedProminent)
                    .disabled(busy)
                    if waiting {
                        HStack(spacing: 8) {
                            ProgressView()
                            Text(lang.t("sign_in_waiting")).font(.footnote)
                        }
                    }
                }
                Section(lang.t("sign_in_or_code")) {
                    TextField(lang.t("sign_in_mobile"), text: $mobile)
                        .keyboardType(.phonePad)
                        .textContentType(.telephoneNumber)
                    Button(lang.t("sign_in_send_code")) { sendCode() }
                        .disabled(busy || mobile.filter(\.isNumber).count < 9)
                    if codeSent {
                        TextField(lang.t("sign_in_code"), text: $code)
                            .keyboardType(.numberPad)
                            .textContentType(.oneTimeCode)
                        Button(lang.t("sign_in_verify")) { verify() }
                            .disabled(busy || code.trimmingCharacters(in: .whitespaces).count < 4)
                    }
                }
                if let error {
                    Section { Text(error).foregroundStyle(Color(red: 1, green: 0.42, blue: 0.42)) }
                }
            }
            .navigationTitle(lang.t("sign_in_title"))
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) { Button(lang.t("seat_close")) { dismiss() } }
            }
        }
        .environment(\.layoutDirection, lang.isRTL ? .rightToLeft : .leftToRight)
        .onDisappear { pollTask?.cancel() }
        // Back from WhatsApp: check right away instead of waiting for the next poll.
        .onChange(of: scenePhase) { _, phase in
            if phase == .active && waiting { Task { await pollOnce() } }
        }
        .onChange(of: auth.account) { _, account in
            if account != nil { dismiss() }
        }
    }

    private func startWhatsApp() {
        error = nil
        busy = true
        Task {
            defer { busy = false }
            do {
                let r = try await auth.startPairing(vm.api)
                guard let url = URL(string: r.url) else { return }
                waiting = true
                openURL(url)
                pollTask?.cancel()
                pollTask = Task {
                    let deadline = Date().addingTimeInterval(TimeInterval(r.expiresIn))
                    while !Task.isCancelled && Date() < deadline && waiting {
                        try? await Task.sleep(nanoseconds: 2_000_000_000)
                        await pollOnce()
                    }
                    if waiting {
                        waiting = false
                        error = lang.t("sign_in_expired")
                    }
                }
            } catch {
                self.error = error.localizedDescription
            }
        }
    }

    private func pollOnce() async {
        do {
            if try await auth.pollPairing(vm.api) { waiting = false }
        } catch SignInError.expired {
            waiting = false
            error = lang.t("sign_in_expired")
        } catch {
            // transient (offline): keep waiting
        }
    }

    private func sendCode() {
        error = nil
        busy = true
        Task {
            defer { busy = false }
            do {
                try await auth.requestCode(vm.api, mobile: mobile)
                codeSent = true
            } catch {
                self.error = error.localizedDescription
            }
        }
    }

    private func verify() {
        error = nil
        busy = true
        Task {
            defer { busy = false }
            do {
                try await auth.verifyCode(vm.api, mobile: mobile, code: code.trimmingCharacters(in: .whitespaces))
            } catch {
                self.error = error.localizedDescription
            }
        }
    }
}
