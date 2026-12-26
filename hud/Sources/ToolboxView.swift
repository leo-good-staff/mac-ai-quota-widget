import SwiftUI
import AppKit
import UniformTypeIdentifiers

final class ToolboxModel: ObservableObject {
    @Published private(set) var tools: [WebToolItem] = []
    @Published var loadError: String?
    @Published var showingForm = false
    @Published var editingID: UUID?
    @Published var formName = ""
    @Published var formIcon = ""
    @Published var formURL = ""
    @Published var formSize: WebToolSize = .standard
    @Published var formError: String?
    @Published var formRuntime: ToolRuntimeKind = .webURL
    @Published var allowHTTP = false
    @Published var healthURL = ""
    @Published var launch = ""
    @Published var autoStart = false
    @Published var bundlePath = ""
    @Published var entry = ""
    @Published var command = ""
    @Published var cwd = ""
    @Published var timeout = ""

    let store: ToolboxStore

    init(store: ToolboxStore = ToolboxStore()) {
        self.store = store
    }

    func reload() {
        do {
            tools = try store.load()
            loadError = nil
        } catch {
            loadError = (error as? LocalizedError)?.errorDescription ?? "无法读取工具箱配置文件。"
        }
    }

    func tool(for id: UUID) -> WebToolItem? {
        tools.first { $0.id == id }
    }

    var customSectionTitle: String {
        guard showingForm else { return "自定义工具" }
        return editingID == nil ? "添加工具" : "编辑工具"
    }

    var formHint: String? {
        guard showingForm, !tools.isEmpty else { return nil }
        return "已有 \(tools.count) 个自定义工具，点「取消」或右上角 × 返回列表"
    }

    func beginAdd() {
        cancelForm()
        showingForm = true
    }

    func beginEdit(_ tool: WebToolItem) {
        editingID = tool.id
        formName = tool.name
        formIcon = tool.icon ?? ""
        formURL = tool.urlString ?? ""
        formSize = tool.size
        formRuntime = tool.runtime
        allowHTTP = tool.allowInsecureHTTP
        healthURL = tool.healthUrl ?? ""
        launch = ToolArguments.display(tool.startCmd)
        autoStart = tool.autoStart
        bundlePath = tool.bundlePath ?? ""
        entry = tool.entryFile ?? ""
        command = ToolArguments.display(tool.cmd)
        cwd = tool.cwd ?? ""
        timeout = tool.timeoutSec.map { String($0) } ?? ""
        formError = nil
        showingForm = true
    }

    func cancelForm() {
        editingID = nil
        formName = ""
        formIcon = ""
        formURL = ""
        formSize = .standard
        formRuntime = .webURL
        allowHTTP = false
        healthURL = ""
        launch = ""
        autoStart = false
        bundlePath = ""
        entry = ""
        command = ""
        cwd = ""
        timeout = ""
        formError = nil
        showingForm = false
    }

    @discardableResult
    func saveForm() -> Bool {
        if loadError != nil {
            formError = "配置文件格式损坏，请先修复后再保存。"
            return false
        }
        do {
            if let error = ToolIconResolver.validate(formIcon) {
                throw ToolboxValidationError.invalid(error)
            }
            var item = CustomToolItem(id: editingID ?? UUID(), name: formName, runtime: formRuntime, size: formSize)
            item.icon = ToolIconResolver.normalize(formIcon)
            switch formRuntime {
            case .webURL:
                item.urlString = formURL
                item.allowInsecureHTTP = allowHTTP
                item.healthUrl = healthURL.isEmpty ? nil : healthURL
                if !launch.isEmpty {
                    item.startCmd = try ToolArguments.parse(launch)
                    item.autoStart = autoStart
                }
            case .webBundle:
                item.bundlePath = bundlePath
                item.entryFile = entry.isEmpty ? nil : entry
            case .command:
                item.cmd = try ToolArguments.parse(command)
                item.cwd = cwd.isEmpty ? nil : cwd
                if !timeout.isEmpty {
                    guard let value = Double(timeout), (1...60).contains(value) else {
                        throw ToolboxValidationError.invalid("超时请填 1 到 60 秒。")
                    }
                    item.timeoutSec = value
                }
            }
            if editingID != nil {
                tools = try store.update(item)
            } else {
                tools = try store.add(item)
            }
            cancelForm()
            return true
        } catch {
            formError = (error as? LocalizedError)?.errorDescription ?? "保存失败，请检查输入。"
            return false
        }
    }

    func delete(id: UUID) {
        do {
            tools = try store.delete(id: id)
            if editingID == id {
                cancelForm()
            }
            loadError = nil
        } catch {
            loadError = (error as? LocalizedError)?.errorDescription ?? "删除失败。"
        }
    }

    @discardableResult
    func cycleSize(for id: UUID) -> WebToolItem? {
        guard let current = tool(for: id) else { return nil }
        return resize(id, to: current.size.next)
    }

    @discardableResult
    func resize(_ id: UUID, to size: WebToolSize) -> CustomToolItem? {
        guard var current = tool(for: id) else { return nil }
        if current.size == size { return current }
        current.size = size
        do {
            tools = try store.update(current)
            loadError = nil
            return current
        } catch {
            loadError = (error as? LocalizedError)?.errorDescription ?? "更新窗口尺寸失败。"
            return nil
        }
    }

    func openConfigFile() {
        do {
            if !FileManager.default.fileExists(atPath: store.fileURL.path) {
                try store.save([])
            }
            if !NSWorkspace.shared.open(store.fileURL) {
                throw CocoaError(.fileReadUnknown, userInfo: [NSURLErrorKey: store.fileURL])
            }
        } catch {
            NSApp.presentError(error)
        }
    }
}

struct ToolIconView: View {
    let icon: String?
    let runtime: ToolRuntimeKind
    var size: CGFloat = 14

    static func loadImage(_ url: URL) -> NSImage? {
        guard (try? url.resourceValues(forKeys: [.isRegularFileKey]))?.isRegularFile == true,
              let image = NSImage(contentsOf: url), image.isValid else { return nil }
        return image
    }

    var body: some View {
        Group {
            switch ToolIconResolver.resolve(icon, runtime: runtime) {
            case .symbol(let name):
                Image(systemName: name)
            case .emoji(let character):
                Text(character).font(.system(size: size)).fixedSize()
            case .imageFile(let url):
                if let image = Self.loadImage(url) {
                    Image(nsImage: image)
                        .renderingMode(.original)
                        .resizable()
                        .aspectRatio(contentMode: .fill)
                        .frame(width: size, height: size)
                        .clipShape(RoundedRectangle(cornerRadius: size / 5))
                } else {
                    Image(systemName: ToolIconResolver.defaultSymbol(for: runtime))
                }
            }
        }
        .font(.system(size: size, weight: .medium))
        .frame(width: size + 4, height: size + 4)
        .accessibilityHidden(true)
    }
}

// MARK: - Toolbox directory view (356pt compact HUD card)

struct ToolboxView: View {
    @ObservedObject var loader: DataLoader
    @State private var showingAccounts = false
    @ObservedObject var model: ToolboxModel
    @ObservedObject var overview: OverviewSession
    let onBack: () -> Void
    let onOpenTOTP: () -> Void
    let onConnectWorkBuddy: () -> Void
    let onOpenDaemonSettings: () -> Void
    let onOpenTool: (UUID) -> Void
    let onLayoutChange: () -> Void

    @State private var pendingDeletion: WebToolItem?

    var body: some View {
        Group {
            if showingAccounts {
                AccountManagerView(loader: loader, overviewLayout: overview.layout, onBack: { showingAccounts = false })
            } else { tools }
        }.onChange(of: showingAccounts) { _, _ in onLayoutChange() }
    }

    private var tools: some View {
        VStack(alignment: .leading, spacing: 10) {
            header
            builtInSection
            customSection
        }
        .font(.system(size: 12))
        .controlSize(.small)
        .background {
            GeometryReader { proxy in
                Color.clear.onChange(of: proxy.size.height, initial: true) { _, _ in onLayoutChange() }
            }
        }
        .onAppear { model.reload() }
        .alert("删除工具？", isPresented: Binding(
            get: { pendingDeletion != nil },
            set: { if !$0 { pendingDeletion = nil } }
        ), presenting: pendingDeletion) { item in
            Button("取消", role: .cancel) {}
            Button("删除", role: .destructive) { model.delete(id: item.id) }
        } message: { item in
            Text("将从工具箱移除“\(item.name)”，此操作仅删除快捷入口，不影响目标服务。")
        }
    }

    private var header: some View {
        HStack(spacing: 10) {
            Button(action: onBack) {
                Label("返回", systemImage: "chevron.left")
                    .foregroundStyle(.secondary)
                    .font(.system(size: 11))
            }
            Text("工具箱").font(.system(size: 13, weight: .semibold))
            Spacer()
            Button {
                if model.showingForm {
                    model.cancelForm()
                } else {
                    model.beginAdd()
                }
            } label: {
                Image(systemName: model.showingForm ? "xmark" : "plus")
                    .frame(width: 20, height: 20)
                    .contentShape(Rectangle())
            }
            .help(model.showingForm ? "取消" : "添加工具")
            Button {
                model.openConfigFile()
            } label: {
                Image(systemName: "doc.text")
                    .frame(width: 20, height: 20)
                    .contentShape(Rectangle())
            }
            .help("打开 toolbox.json")
        }
        .buttonStyle(.plain)
    }

    private var builtInSection: some View {
        VStack(alignment: .leading, spacing: 6) {
            sectionTitle("内置工具")
            builtInCard("2FA 验证码", "本地钥匙串 TOTP · 与 LocalTOTP 互通",
                        symbol: "key.fill", action: onOpenTOTP)
            builtInCard("WorkBuddy 账号连接", "内置网页登录 · 自动续期账单会话",
                        symbol: "person.crop.circle.fill", action: onConnectWorkBuddy)
            builtInCard("账号管理", "按渠道查看、更新余量与编辑别名",
                        symbol: "person.2.fill", action: { showingAccounts = true })
            builtInCard("采集设置", "刷新周期 · 渠道超时与重试 · 热生效",
                        symbol: "slider.horizontal.3", action: onOpenDaemonSettings)
        }
    }

    private func builtInCard(_ title: String, _ subtitle: String, symbol: String, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            HStack(spacing: 10) {
                ZStack {
                    RoundedRectangle(cornerRadius: 8, style: .continuous)
                        .fill(Color.accentColor.opacity(0.14))
                        .frame(width: 28, height: 28)
                    Image(systemName: symbol)
                        .font(.system(size: 12, weight: .semibold))
                        .foregroundStyle(Color.accentColor)
                }
                VStack(alignment: .leading, spacing: 1) {
                    Text(title)
                        .font(.system(size: 12, weight: .medium))
                        .foregroundStyle(.primary)
                    Text(subtitle)
                        .font(.system(size: 10))
                        .foregroundStyle(.secondary)
                        .lineLimit(1)
                }
                Spacer(minLength: 4)
                Image(systemName: "chevron.right")
                    .font(.system(size: 10, weight: .medium))
                    .foregroundStyle(.tertiary)
            }
            .padding(.horizontal, 10)
            .padding(.vertical, 8)
            .background(Color.primary.opacity(0.06), in: RoundedRectangle(cornerRadius: 12, style: .continuous))
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
    }

    private var customSection: some View {
        VStack(alignment: .leading, spacing: 6) {
            sectionTitle(model.customSectionTitle)
            if model.showingForm {
                if let hint = model.formHint {
                    Text(hint)
                        .font(.system(size: 10))
                        .foregroundStyle(.secondary)
                        .fixedSize(horizontal: false, vertical: true)
                }
                toolForm
            }
            if let loadError = model.loadError {
                VStack(alignment: .leading, spacing: 6) {
                    Text(loadError)
                        .font(.system(size: 11))
                        .foregroundStyle(.orange)
                        .fixedSize(horizontal: false, vertical: true)
                    HStack {
                        Button("重试读取") { model.reload() }
                        Button("打开 toolbox.json") { model.openConfigFile() }
                    }
                }
                .padding(10)
                .background(Color.orange.opacity(0.10), in: RoundedRectangle(cornerRadius: 10, style: .continuous))
            } else if model.tools.isEmpty && !model.showingForm {
                Text("点击右上角 + 添加本地或网页小工具")
                    .font(.system(size: 11))
                    .foregroundStyle(.secondary)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .padding(.vertical, 10)
                    .padding(.horizontal, 10)
                    .background(Color.primary.opacity(0.04), in: RoundedRectangle(cornerRadius: 10, style: .continuous))
            } else if !model.tools.isEmpty && !model.showingForm {
                toolList
            }
        }
    }

    @ViewBuilder
    private var toolList: some View {
        let rows = VStack(spacing: 6) {
            ForEach(model.tools) { tool in
                toolRow(tool)
            }
        }
        if model.tools.count > 5 {
            ScrollView {
                rows
            }
            .frame(height: 245)
        } else {
            rows
        }
    }

    private func toolRow(_ tool: WebToolItem) -> some View {
        HStack(spacing: 8) {
            Button {
                onOpenTool(tool.id)
            } label: {
                HStack(spacing: 10) {
                    ZStack {
                        RoundedRectangle(cornerRadius: 8, style: .continuous)
                            .fill(HUDPalette.refreshAccent.opacity(0.14))
                            .frame(width: 28, height: 28)
                        ToolIconView(icon: tool.icon, runtime: tool.runtime, size: 14)
                            .foregroundStyle(HUDPalette.refreshAccent)
                    }
                    VStack(alignment: .leading, spacing: 2) {
                        HStack(spacing: 5) {
                            Text(tool.name)
                                .font(.system(size: 12, weight: .medium))
                                .foregroundStyle(.primary)
                                .lineLimit(1)
                            Text("\(tool.runtime.label) · \(tool.size.label)")
                                .font(.system(size: 8.5, weight: .medium))
                                .foregroundStyle(.secondary)
                                .padding(.horizontal, 5)
                                .padding(.vertical, 1)
                                .background(Color.primary.opacity(0.07), in: Capsule())
                        }
                        Text(tool.displayEndpoint)
                            .font(.system(size: 10))
                            .foregroundStyle(.secondary)
                            .lineLimit(1)
                            .truncationMode(.middle)
                    }
                    Spacer(minLength: 2)
                }
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)

            HStack(spacing: 2) {
                Button {
                    model.beginEdit(tool)
                } label: {
                    Image(systemName: "pencil")
                        .font(.system(size: 11))
                        .foregroundStyle(.secondary)
                        .frame(width: 22, height: 22)
                        .contentShape(Rectangle())
                }
                .help("编辑")

                Button {
                    pendingDeletion = tool
                } label: {
                    Image(systemName: "trash")
                        .font(.system(size: 11))
                        .foregroundStyle(.secondary)
                        .frame(width: 22, height: 22)
                        .contentShape(Rectangle())
                }
                .help("删除")
            }
            .buttonStyle(.plain)
        }
        .padding(.horizontal, 10)
        .padding(.vertical, 8)
        .background(Color.primary.opacity(0.06), in: RoundedRectangle(cornerRadius: 12, style: .continuous))
    }

    private var toolForm: some View {
        VStack(alignment: .leading, spacing: 8) {
            Picker("类型", selection: $model.formRuntime) {
                ForEach(ToolRuntimeKind.allCases, id: \.self) { kind in Text(kind.label).tag(kind) }
            }
            .labelsHidden().pickerStyle(.segmented)
            .onChange(of: model.formRuntime) { model.formError = nil }
            TextField("工具名称", text: $model.formName)
            iconEditor
            switch model.formRuntime {
            case .webURL:
                TextField("链接（HTTPS 或本机 / 局域网 HTTP）", text: $model.formURL)
                Toggle("允许其他地址使用明文 HTTP", isOn: $model.allowHTTP)
                DisclosureGroup("服务启动（可选）") {
                    VStack(alignment: .leading, spacing: 6) {
                        TextField("健康检查 URL（默认检查工具链接）", text: $model.healthURL)
                        TextField("启动命令和参数", text: $model.launch, axis: .vertical).lineLimit(1...3)
                        Toggle("打开时自动拉起", isOn: $model.autoStart).disabled(model.launch.isEmpty)
                        argumentHint
                    }
                }
            case .webBundle:
                HStack {
                    TextField("本地目录或 HTML 文件路径", text: $model.bundlePath)
                    Button("选择…") {
                        let panel = NSOpenPanel()
                        panel.canChooseFiles = true
                        panel.canChooseDirectories = true
                        panel.allowedContentTypes = [.html]
                        if panel.runModal() == .OK, let url = panel.url {
                            model.bundlePath = url.path
                            model.entry = ""
                        }
                    }
                }
                TextField("目录入口（默认 index.html）", text: $model.entry)
                Text("仅选择可信页面。单文件页面可读取所在目录的资源。").font(.caption).foregroundStyle(.secondary)
            case .command:
                TextField("执行命令和参数", text: $model.command, axis: .vertical).lineLimit(1...4)
                argumentHint
                TextField("工作目录（可选）", text: $model.cwd)
                TextField("超时秒数（1–60，默认 10）", text: $model.timeout)
            }
            Picker("窗口尺寸", selection: $model.formSize) {
                ForEach(WebToolSize.allCases, id: \.self) { size in
                    Text(size.pickerLabel).tag(size)
                }
            }
            .pickerStyle(.segmented)

            if let formError = model.formError {
                Text(formError)
                    .font(.system(size: 11))
                    .foregroundStyle(.orange)
                    .fixedSize(horizontal: false, vertical: true)
            }
            HStack {
                Spacer()
                Button("取消") { model.cancelForm() }
                Button("保存") { _ = model.saveForm() }
                    .buttonStyle(.borderedProminent)
            }
        }
        .textFieldStyle(.roundedBorder)
        .padding(10)
        .background(Color.primary.opacity(0.05), in: RoundedRectangle(cornerRadius: 12, style: .continuous))
    }

    private var iconEditor: some View {
        let current = ToolIconResolver.normalize(model.formIcon)
        return VStack(alignment: .leading, spacing: 5) {
            sectionTitle("图标（可选）")
            HStack(spacing: 5) {
                ToolIconView(icon: current, runtime: model.formRuntime, size: 16)
                    .foregroundStyle(HUDPalette.refreshAccent)
                TextField("SF Symbol（如 iphone）、Emoji 或图片路径", text: $model.formIcon)
                    .font(.system(size: 10))
                    .onChange(of: model.formIcon) { model.formError = nil }
                Group {
                    Button("选图…", action: chooseIcon)
                    Button("重置") { model.formIcon = "" }.disabled(model.formIcon.isEmpty)
                }
                .buttonStyle(.plain)
                .font(.system(size: 11))
                .padding(.horizontal, 4)
                .frame(height: 21)
                .background(Color.primary.opacity(0.06), in: RoundedRectangle(cornerRadius: 5))
            }
            LazyVGrid(columns: Array(repeating: GridItem(.flexible(), spacing: 4), count: 7), spacing: 4) {
                ForEach(ToolIconResolver.presets, id: \.symbol) { preset in
                    let selected = current == preset.symbol
                    Button {
                        model.formIcon = selected ? "" : preset.symbol
                    } label: {
                        Image(systemName: preset.symbol)
                            .font(.system(size: 13))
                            .foregroundStyle(selected ? Color.white : Color.primary)
                            .frame(maxWidth: .infinity, minHeight: 24)
                            .background(selected ? Color.accentColor : Color.primary.opacity(0.06),
                                        in: RoundedRectangle(cornerRadius: 6))
                            .contentShape(Rectangle())
                    }
                    .buttonStyle(.plain)
                    .help("\(preset.title) · \(preset.symbol)")
                    .accessibilityLabel(preset.title)
                    .accessibilityAddTraits(selected ? .isSelected : [])
                }
            }
        }
    }

    private func chooseIcon() {
        let panel = NSOpenPanel()
        panel.allowedContentTypes = ToolIconResolver.imageExtensions.compactMap { UTType(filenameExtension: $0) }
        panel.canChooseDirectories = false
        panel.allowsMultipleSelection = false
        if panel.runModal() == .OK, let url = panel.url {
            model.formIcon = ToolIconResolver.displayPath(url)
        }
    }

    private var argumentHint: some View {
        Text("仅运行可信命令。空格或换行分隔参数，含空格的路径请加引号。")
            .font(.caption).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
    }

    private func sectionTitle(_ title: String) -> some View {
        Text(title)
            .font(.system(size: 10.5, weight: .semibold))
            .foregroundStyle(.secondary)
    }
}

struct ToolShell: View {
    let tool: WebToolItem?
    let windowSize: CGSize
    let onBack: () -> Void
    let onResize: (WebToolSize) -> Void
    @State private var refresh = 0

    @StateObject private var controller = WebToolController()

    var body: some View {
        let shape = RoundedRectangle(cornerRadius: 22, style: .continuous)
        VStack(spacing: 0) {
            header
            if let tool {
                switch tool.runtime {
                case .command: CommandToolView(tool: tool, refresh: refresh)
                case .webURL, .webBundle:
                    WebToolView(tool: tool, controller: controller, refresh: refresh, onBack: onBack, onResize: onResize)
                }
            } else {
                Text("找不到该工具，请返回工具箱。").frame(maxHeight: .infinity)
            }
        }
        .frame(width: windowSize.width, height: windowSize.height)
        .background {
            ZStack {
                VisualEffectBackground()
                HUDPalette.backingTint
            }
            .clipShape(shape)
        }
        .overlay {
            shape.strokeBorder(Color.white.opacity(0.16), lineWidth: 0.5)
                .allowsHitTesting(false)
        }
    }

    private var header: some View {
        HStack(spacing: 8) {
            Button(action: onBack) {
                Label("返回", systemImage: "chevron.left")
                    .foregroundStyle(.secondary)
                    .font(.system(size: 11))
            }
            .buttonStyle(.plain)

            if let tool {
                ToolIconView(icon: tool.icon, runtime: tool.runtime)
            }
            Text(tool?.name ?? "工具")
                .font(.system(size: 13, weight: .semibold))
                .lineLimit(1)
                .truncationMode(.tail)

            Spacer(minLength: 6)

            if let tool {
                Button(action: { onResize(tool.size.next) }) {
                    HStack(spacing: 4) {
                        Image(systemName: "arrow.up.left.and.arrow.down.right")
                            .font(.system(size: 9.5, weight: .medium))
                        Text(tool.size.label)
                            .font(.system(size: 10, weight: .medium))
                    }
                    .foregroundStyle(.secondary)
                    .padding(.horizontal, 7)
                    .padding(.vertical, 3)
                    .background(Color.primary.opacity(0.07), in: Capsule())
                    .contentShape(Capsule())
                }
                .buttonStyle(.plain)
                .help("切换窗口尺寸（当前 \(tool.size.label) \(Int(tool.size.width))×\(Int(tool.size.height))）")

                Button {
                    refresh += 1
                } label: {
                    Image(systemName: "arrow.clockwise")
                        .font(.system(size: 11, weight: .medium))
                        .foregroundStyle(.secondary)
                        .frame(width: 20, height: 20)
                        .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .help("刷新")

                if tool.runtime == .webURL {
                    Button { controller.openInBrowser(tool) } label: {
                        Image(systemName: "arrow.up.forward.app").frame(width: 20, height: 20)
                    }
                    .buttonStyle(.plain)
                    .help("在默认浏览器打开")
                }
            }
        }
        .padding(.horizontal, 12)
        .padding(.top, 10)
        .padding(.bottom, 8)
    }

}
