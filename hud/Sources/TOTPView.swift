import SwiftUI
import AppKit
import UniformTypeIdentifiers

struct TOTPForm {
    var label = ""
    var input = ""
    var algorithm = TOTPAlgorithm.sha1
    var digits = 6
    var period = "30"

    func account() throws -> SavedTOTPAccount {
        guard let seconds = Int(period), seconds > 0 else { throw QRImportError.invalidPeriod("") }
        guard !label.lowercased().contains("otpauth://") else { throw AccountStoreError.invalidLabel }
        return try SavedTOTPAccount(label: label, secret: TOTP.decodeBase32(input),
                                    configuration: .init(algorithm: algorithm, digits: digits, period: seconds))
    }
}

@MainActor
final class TOTPModel: ObservableObject {
    @Published private(set) var accounts: [SavedTOTPAccountSummary] = []
    @Published private(set) var selected: SavedTOTPAccount?
    @Published private(set) var busy = false
    @Published var message: String?
    @Published var form = TOTPForm()
    @Published var adding = false
    @Published var advanced = false
    @Published private(set) var copied = false

    private let store: any TOTPAccountStoring
    private var preferred: UUID?
    private var copyFeedback: Task<Void, Never>?

    init(store: any TOTPAccountStoring) {
        self.store = store
    }

    // Allow only one operation while a system authorization dialog is pending.
    private func perform(_ action: () async throws -> Void) async {
        guard !busy else { return }
        busy = true
        message = nil
        defer { busy = false }
        do {
            try await action()
        } catch is TOTPError {
            message = "请输入有效的 Base32 密钥或 otpauth:// 链接。"
        } catch {
            message = (error as? LocalizedError)?.errorDescription ?? "操作失败，请重试。"
        }
    }

    func reload(clearingCache: Bool = false) async {
        await perform {
            if clearingCache {
                await store.clearCache()
            }
            try await refreshAccounts()
        }
    }

    private func refreshAccounts() async throws {
        selected = nil
        copied = false
        accounts = try await store.list()
        let id = accounts.first { $0.id == preferred }?.id ?? accounts.first?.id
        if let id, !Task.isCancelled {
            try await read(id)
        }
    }

    func select(_ id: UUID) async {
        await perform { try await read(id) }
    }

    private func read(_ id: UUID) async throws {
        preferred = id
        selected = nil
        copied = false
        selected = try await store.load(id: id)
        if selected == nil { message = "账户已被移除，请重新读取钥匙串。" }
    }

    func delete(_ id: UUID) async {
        await perform {
            try await store.delete(id: id)
            try await refreshAccounts()
        }
    }

    func setInput(_ value: String) {
        message = nil
        form.input = value
        guard value.contains("://") else { return }
        do {
            apply(try QRImport.parse(value))
        } catch {
            message = error.localizedDescription
        }
    }

    func importImage(_ url: URL) async {
        await perform {
            let data = try await Task.detached(priority: .userInitiated) {
                try QRImport.load(from: url)
            }.value
            apply(data)
        }
    }

    private func apply(_ data: TOTPProvisioning) {
        guard let algorithm = TOTPAlgorithm(rawValue: data.algorithm) else { return }
        form = TOTPForm(label: data.label, input: data.secret, algorithm: algorithm,
                        digits: data.digits, period: String(data.period))
        advanced = true
    }

    func cancelForm() {
        form = TOTPForm()
        adding = false
        advanced = false
        message = nil
    }

    func save() async {
        await perform {
            let account = try form.account()
            try await store.save(account)
            cancelForm()
            preferred = account.id
            try await refreshAccounts()
        }
    }

    static func grouped(_ code: String) -> String {
        let half = code.count / 2
        return "\(code.prefix(half)) \(code.suffix(half))"
    }

    static func clipboardItem(_ code: String) -> NSPasteboardItem {
        let item = NSPasteboardItem()
        item.setString(code, forType: .string)
        item.setData(Data(), forType: .init("org.nspasteboard.ConcealedType"))
        return item
    }

    func copy() {
        guard let code = selected?.code(at: Date()) else { return }
        let pasteboard = NSPasteboard.general
        pasteboard.clearContents()
        guard pasteboard.writeObjects([Self.clipboardItem(code)]) else {
            message = "复制失败，请重试。"
            return
        }
        copied = true
        copyFeedback?.cancel()
        copyFeedback = Task { [weak self] in
            try? await Task.sleep(for: .seconds(2))
            if !Task.isCancelled { self?.copied = false }
        }
    }
}

struct TOTPView: View {
    @ObservedObject var model: TOTPModel
    let onBack: () -> Void
    let onLayoutChange: () -> Void
    @State private var pendingDeletion: SavedTOTPAccountSummary?

    var body: some View {
        VStack(alignment: .leading, spacing: 9) {
            header
            if model.adding {
                form
            } else {
                if let selected = model.selected {
                    codeCard(selected)
                } else if model.busy {
                    Text("正在读取钥匙串…").foregroundStyle(.secondary)
                } else if model.accounts.isEmpty && model.message == nil {
                    Text("尚未保存 2FA 账户，点击右上角 + 添加或导入二维码")
                        .foregroundStyle(.secondary)
                        .fixedSize(horizontal: false, vertical: true)
                        .padding(.vertical, 14)
                }
                if !model.accounts.isEmpty { accountList }
            }
            if let message = model.message {
                HStack {
                    Text(message)
                        .foregroundStyle(.orange)
                        .fixedSize(horizontal: false, vertical: true)
                    if !model.adding {
                        Button("重试读取") { Task { await model.reload(clearingCache: true) } }
                            .fixedSize()
                    }
                }
            }
        }
        .font(.system(size: 12))
        .controlSize(.small)
        .disabled(model.busy)
        .background {
            GeometryReader { proxy in
                Color.clear.onChange(of: proxy.size.height, initial: true) { _, _ in onLayoutChange() }
            }
        }
        .task { await model.reload() }
        .alert("删除共享账户？", isPresented: Binding(
            get: { pendingDeletion != nil },
            set: { if !$0 { pendingDeletion = nil } }
        ), presenting: pendingDeletion) { account in
            Button("取消", role: .cancel) {}
            Button("删除", role: .destructive) { Task { await model.delete(account.id) } }
        } message: { account in
            Text("“\(account.label)”也会从 LocalTOTP 中删除。请确保已备份密钥，此操作无法撤销。")
        }
    }

    private var header: some View {
        HStack(spacing: 10) {
            Button(action: onBack) {
                Label("返回", systemImage: "chevron.left")
                    .foregroundStyle(.secondary)
                    .font(.system(size: 11))
            }
            Text("2FA 验证码").font(.system(size: 13, weight: .semibold))
            Spacer()
            Button {
                if model.adding {
                    model.cancelForm()
                } else {
                    model.message = nil
                    model.adding = true
                }
            } label: {
                Image(systemName: model.adding ? "xmark" : "plus").frame(width: 20, height: 20)
            }
            .help(model.adding ? "取消添加" : "添加账户")
            Button {
                Task { await model.reload(clearingCache: true) }
            } label: {
                Image(systemName: "arrow.clockwise").frame(width: 20, height: 20)
            }
            .help("重新读取钥匙串")
        }
        .buttonStyle(.plain)
    }

    private func codeCard(_ account: SavedTOTPAccount) -> some View {
        TimelineView(.periodic(from: Date(timeIntervalSince1970: 0), by: 1)) { context in
            let remaining = account.secondsRemaining(at: context.date)
            VStack(alignment: .leading, spacing: 5) {
                Text(account.label).lineLimit(1).fontWeight(.medium)
                HStack {
                    Button(action: model.copy) {
                        Text(TOTPModel.grouped(account.code(at: context.date) ?? "------"))
                            .font(.system(size: 30, weight: .semibold, design: .monospaced))
                            .privacySensitive()
                    }
                    .buttonStyle(.plain)
                    .help("复制验证码")
                    Spacer()
                    Button(model.copied ? "已复制 ✓" : "复制", action: model.copy)
                        .buttonStyle(.borderedProminent)
                }
                HStack(spacing: 10) {
                    ProgressView(value: Double(remaining), total: Double(account.configuration.period))
                        .tint(remaining <= 5 ? .orange : .accentColor)
                    Text("剩余 \(remaining)s")
                        .monospacedDigit().foregroundStyle(.secondary)
                }
            }
            .padding(10)
            .background(Color.primary.opacity(0.06), in: RoundedRectangle(cornerRadius: 12))
        }
    }

    private var accountList: some View {
        ScrollView {
            LazyVStack(spacing: 0) {
                ForEach(model.accounts) { account in
                    let active = account.id == model.selected?.id
                    HStack(spacing: 8) {
                        Button {
                            Task { await model.select(account.id) }
                        } label: {
                            HStack {
                                Image(systemName: active ? "checkmark.circle.fill" : "circle")
                                    .foregroundStyle(active ? Color.accentColor : .secondary)
                                Text(account.label).lineLimit(1)
                                Spacer()
                            }
                            .contentShape(Rectangle())
                        }
                        Button { pendingDeletion = account } label: {
                            Image(systemName: "trash").foregroundStyle(.secondary)
                                .frame(width: 22, height: 22)
                        }
                        .help("删除账户")
                    }
                    .padding(.horizontal, 6)
                    .frame(height: 30)
                    .background(active ? Color.accentColor.opacity(0.11) : .clear,
                                in: RoundedRectangle(cornerRadius: 8))
                }
            }
        }
        .buttonStyle(.plain)
        .frame(height: CGFloat(min(6, model.accounts.count) * 30))
    }

    private var form: some View {
        VStack(alignment: .leading, spacing: 9) {
            Button(action: chooseImage) {
                Label("导入二维码图片…", systemImage: "qrcode.viewfinder")
            }
            TextField("账户名称（如 GitHub / OpenAI）", text: $model.form.label)
            SecureField("Base32 密钥 或 otpauth:// 链接", text: Binding(
                get: { model.form.input }, set: model.setInput
            ))
            DisclosureGroup("高级参数", isExpanded: $model.advanced) {
                VStack(spacing: 6) {
                    Picker("算法", selection: $model.form.algorithm) {
                        ForEach(TOTPAlgorithm.allCases, id: \.self) { algorithm in
                            Text(algorithm.rawValue.replacingOccurrences(of: "SHA", with: "SHA-")).tag(algorithm)
                        }
                    }
                    HStack {
                        Picker("位数", selection: $model.form.digits) {
                            Text("6").tag(6)
                            Text("8").tag(8)
                        }
                        Text("周期")
                        TextField("30", text: $model.form.period).frame(width: 54)
                        Text("秒")
                    }
                }
                .pickerStyle(.segmented)
                .padding(.top, 5)
            }
            HStack {
                Text("与 LocalTOTP 共用钥匙串").font(.caption).foregroundStyle(.secondary)
                Spacer()
                Button("取消", action: model.cancelForm)
                Button("保存账户") { Task { await model.save() } }
                    .buttonStyle(.borderedProminent)
            }
        }
        .textFieldStyle(.roundedBorder)
    }

    private func chooseImage() {
        let panel = NSOpenPanel()
        panel.allowedContentTypes = [.image]
        panel.allowsMultipleSelection = false
        panel.canChooseDirectories = false
        panel.prompt = "导入"
        panel.level = .modalPanel
        let previous = NSWorkspace.shared.frontmostApplication
        NSApp.activate(ignoringOtherApps: true)
        defer {
            if previous?.processIdentifier != ProcessInfo.processInfo.processIdentifier {
                previous?.activate()
            }
        }
        guard panel.runModal() == .OK, let url = panel.url else { return }
        Task { await model.importImage(url) }
    }
}
