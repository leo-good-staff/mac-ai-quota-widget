import SwiftUI

// SwiftUI can still read a form's bindings while removing it. Each opening
// owns its draft, even when the next form edits the very same index.
@Observable private final class AOPoolEditSession {
    var draft: AOPoolDraft
    var saving = false
    var error: String?

    init(_ draft: AOPoolDraft) { self.draft = draft }
}

struct AOPoolEditorView: View {
    @ObservedObject var loader: DataLoader
    let pools: AOPoolsPayload
    let onLayoutChange: () -> Void

    @State private var role = "worker"
    @State private var showDisabled = true
    @State private var session: AOPoolEditSession?
    private var draft: AOPoolDraft? { session?.draft }

    private var rows: [AOPoolRoleEntry] {
        (pools.roles[role] ?? []).filter { showDisabled || $0.enabled }
    }

    var body: some View {
        VStack(spacing: 7) {
            Picker("角色", selection: $role) {
                ForEach(["worker", "planner", "reviewer"], id: \.self) { key in
                    Text(key.capitalized).tag(key)
                }
            }
            .labelsHidden().pickerStyle(.segmented)
            HStack {
                Toggle("显示已禁用", isOn: $showDisabled).toggleStyle(.checkbox)
                Spacer()
                Button { edit(nil) } label: { Label("新增", systemImage: "plus") }
            }
            ScrollViewReader { proxy in
                ScrollView {
                    VStack(spacing: 5) {
                        if draft != nil && draft?.index == nil { form.id(-1) }
                        ForEach(rows) { row in
                            if row.index == draft?.index {
                                form.id(row.index)
                            } else {
                                summary(row).id(row.index)
                            }
                        }
                        if rows.isEmpty && draft == nil {
                            Text("暂无候选").foregroundStyle(.secondary).padding()
                        }
                    }
                    .padding(.trailing, 4)
                }
                .frame(height: min(380, CGFloat(rows.count) * 44 + (draft == nil ? 58 : 275)))
                .onChange(of: draft.map { $0.index ?? -1 }) { _, id in
                    if let id { withAnimation { proxy.scrollTo(id, anchor: .center) } }
                    onLayoutChange()
                }
            }
        }
        .controlSize(.small)
        .font(.system(size: 11))
        .disabled(session?.saving == true)
        .onChange(of: role) { _, _ in cancel() }
        .onChange(of: showDisabled) { _, _ in cancel() }
        .onChange(of: rows.count) { _, _ in onLayoutChange() }
    }

    private func edit(_ row: AOPoolRoleEntry?) {
        withAnimation(.easeInOut(duration: 0.15)) {
            session = AOPoolEditSession(AOPoolDraft(row: row, pools: pools))
        }
    }

    private func cancel() {
        session = nil
        onLayoutChange()
    }

    private func summary(_ row: AOPoolRoleEntry) -> some View {
        Button { edit(row) } label: {
            HStack(spacing: 5) {
                Image(systemName: row.enabled ? "checkmark.circle.fill" : "pause.circle")
                    .foregroundStyle(row.enabled ? Color.accentColor : Color.secondary)
                VStack(alignment: .leading, spacing: 2) {
                    Text(row.model).fontWeight(.medium).lineLimit(1).truncationMode(.middle)
                    Text([row.channel, row.effort, row.fast ? "Fast" : nil].compactMap { $0 }
                        .joined(separator: " · ")).foregroundStyle(.secondary).lineLimit(1)
                }
                Spacer(minLength: 2)
                Text("×\(row.weight.formatted())").monospacedDigit()
                Image(systemName: "chevron.down").foregroundStyle(.secondary)
            }
            .padding(6)
            .background(.primary.opacity(0.045), in: RoundedRectangle(cornerRadius: 7))
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .opacity(row.enabled ? 1 : 0.55)
        .help(row.note ?? row.model)
    }

    @ViewBuilder private var form: some View {
        if let current = session {
            @Bindable var edit = current
            AOPoolEntryForm(loader: loader, pools: pools, draft: $edit.draft, error: current.error,
                            save: { submit(current, delete: $0) },
                            cancel: { if session === current { cancel() } })
                .id(ObjectIdentifier(current))
        }
    }

    private func submit(_ current: AOPoolEditSession, delete: Bool) {
        guard session === current, !current.saving else { return }
        let request = current.draft.request(role: role, delete: delete)
        current.saving = true
        Task { @MainActor in
            let message = await loader.updatePoolEntry(request)
            guard session === current else { return }
            current.saving = false
            if let message {
                current.error = message
                onLayoutChange()
            } else {
                cancel()
            }
        }
    }
}

struct AOPoolEntryForm: View {
    let loader: DataLoader
    let pools: AOPoolsPayload
    @Binding var draft: AOPoolDraft
    let error: String?
    let save: (Bool) -> Void
    let cancel: () -> Void
    @State private var custom: (channel: String, model: String, capability: AOModelCapability)?
    @State private var querying = false
    @State private var confirming = false

    private var capability: AOModelCapability? {
        if let cap = pools.capability(draft.channel, draft.model) { return cap }
        guard let custom, custom.channel == draft.channel, custom.model == draft.model else { return nil }
        return custom.capability
    }

    private var modelSelection: Binding<String> {
        Binding(get: { draft.model }, set: { draft.selectModel($0, in: pools) })
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 7) {
            HStack(spacing: 6) {
                Text("来源").fixedSize()
                Picker("来源", selection: Binding(get: { draft.channel }, set: { draft.selectChannel($0, in: pools) })) {
                    ForEach(pools.channels, id: \.channel) { Text($0.channel).tag($0.channel) }
                }
                .labelsHidden().pickerStyle(.menu)
            }
            HStack(spacing: 6) {
                Text("模型").fixedSize()
                if draft.isCustomModel {
                    TextField("输入模型名", text: modelSelection)
                    Button("返回列表") { draft.setCustomModel(false, in: pools) }
                        .fixedSize()
                } else {
                    Menu {
                        ForEach(draft.modelChoices(in: pools), id: \.self) { name in
                            Button { draft.selectModel(name, in: pools) } label: {
                                if name == draft.model { Label(name, systemImage: "checkmark") }
                                else { Text(name) }
                            }
                        }
                        Divider()
                        Button("自定义模型…") { draft.setCustomModel(true, in: pools) }
                    } label: {
                        Text(draft.model.isEmpty ? "选择模型" : draft.model)
                            .lineLimit(1).truncationMode(.middle)
                            .frame(maxWidth: .infinity, alignment: .leading)
                    }
                    .help(draft.model)
                }
            }
            if let cap = capability {
                effortControls(cap)
            } else {
                Text(querying ? "正在查询思考选项…" : "请选择模型或输入有效的自定义模型名")
                    .foregroundStyle(.secondary)
            }
            HStack(spacing: 6) {
                Text("权重")
                Button("−") { draft.weight = max(0.5, draft.weight - 0.5) }.disabled(draft.weight <= 0.5)
                Text(draft.weight.formatted()).monospacedDigit().frame(minWidth: 26)
                Button("+") { draft.weight = min(10, draft.weight + 0.5) }.disabled(draft.weight >= 10)
                Spacer()
                if capability?.supportsFast == true {
                    Toggle("Fast", isOn: $draft.fast).toggleStyle(.switch)
                }
            }
            if let error {
                Text(error).foregroundStyle(.red).fixedSize(horizontal: false, vertical: true)
            }
            HStack {
                Toggle("启用", isOn: $draft.enabled).toggleStyle(.switch).fixedSize()
                if draft.index != nil {
                    Button(confirming ? "确认删除" : "删除", role: .destructive) {
                        if confirming { save(true) } else { confirming = true }
                    }
                }
                Spacer()
                Button("取消", action: cancel)
                Button("保存") { save(false) }
                    .buttonStyle(.borderedProminent)
                    .disabled(capability == nil || querying)
            }
        }
        .padding(8)
        .background(Color.accentColor.opacity(0.08), in: RoundedRectangle(cornerRadius: 9))
        .task(id: [draft.channel, draft.model]) {
            let channel = draft.channel, model = draft.model
            custom = nil
            querying = false
            guard !model.isEmpty, pools.capability(channel, model) == nil else { return }
            querying = true
            do { try await Task.sleep(for: .milliseconds(250)) } catch { return }
            let cap = await loader.customCapability(channel: channel, model: model)
            guard !Task.isCancelled, draft.channel == channel, draft.model == model else { return }
            if let cap { custom = (channel, model, cap) }
            draft.adapt(to: cap)
            querying = false
        }
    }

    @ViewBuilder private func effortControls(_ cap: AOModelCapability) -> some View {
        if cap.effortMode == "none" {
            Text(cap.effortHint).foregroundStyle(.secondary)
        } else {
            Text("思考强度").foregroundStyle(.secondary)
            ScrollView(.horizontal, showsIndicators: false) {
                HStack(spacing: 3) {
                    ForEach(cap.allowedEfforts, id: \.self) { level in
                        Button { draft.effort = level } label: {
                            Text(level).font(.system(size: 10)).padding(.horizontal, 6).padding(.vertical, 4)
                                .background(draft.effort == level ? Color.accentColor.opacity(0.25)
                                            : Color.primary.opacity(0.06), in: Capsule())
                        }
                        .buttonStyle(.plain)
                        .accessibilityAddTraits(draft.effort == level ? .isSelected : [])
                    }
                }
            }
        }
    }
}
