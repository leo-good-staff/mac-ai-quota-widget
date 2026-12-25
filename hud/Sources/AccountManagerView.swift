import SwiftUI

struct AccountMenuItems: View {
    @ObservedObject var loader: DataLoader
    let channel: ChannelQuota

    var body: some View {
        Text(channel.accountModeLabel)
        ForEach(channel.accounts) { item in
            let error = loader.accountError(channel: channel.id, key: item.id)
            let name = [item.name.label(among: channel.accounts.map(\.name)), item.summary, error]
                .compactMap { $0 }.joined(separator: " · ")
            Button { loader.selectAccount(item.id, channel: channel.id) } label: {
                if item.id == channel.selectedKey { Label(name, systemImage: "checkmark") }
                else { Text(name) }
            }
        }
        Divider()
        Button("更新此账号") {
            if let key = channel.selectedKey {
                Task { await loader.refreshAccount(key, channel: channel.id) }
            }
        }
        .disabled(channel.selectedKey == nil || loader.updatingAccount != nil || loader.manualRefreshing)
    }
}

extension View {
    @ViewBuilder func accountMenu(_ channels: [ChannelQuota], loader: DataLoader, state: HUDState?) -> some View {
        let available = channels.filter(\.hasAccountMenu)
        if let first = available.first {
            self.contextMenu {
                Menu("账号") {
                    if channels.count == 1 {
                        AccountMenuItems(loader: loader, channel: first)
                    } else {
                        ForEach(available, id: \.id) { channel in
                            Menu(channel.name) { AccountMenuItems(loader: loader, channel: channel) }
                        }
                    }
                }
                if let state {
                    Divider()
                    HUDContextMenu(loader: loader, state: state)
                }
            }
        } else { self }
    }
}

struct AccountManagerView: View {
    @ObservedObject var loader: DataLoader
    let onBack: () -> Void
    @State private var providers: [AccountDirectory] = []
    @State private var message: String?
    @State private var editing: String?
    @State private var alias = ""
    @State private var busy = false

    private var registry: [DaemonProviderMeta] {
        let live = loader.widget?.providerRegistry ?? []
        return live.isEmpty ? DaemonProviderMeta.builtInDefaults : live
    }

    private var activeProviders: [DaemonProviderMeta] {
        let ids = Set(loader.widget?.channels.map(\.id) ?? [])
        return registry.filter { $0.detected || !ids.isDisjoint(with: $0.channelIDs) }
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 9) {
            HStack {
                Button(action: onBack) { Label("返回", systemImage: "chevron.left") }
                Spacer()
                Text("账号管理").fontWeight(.semibold)
                Spacer()
                Button("重新读取") { Task { await reload() } }.disabled(busy)
            }
            Text("切看不改变登录、默认账号或派单。").foregroundStyle(.secondary)
            if let message { Text(message).foregroundStyle(.secondary) }
            ScrollView {
                LazyVStack(alignment: .leading, spacing: 12) {
                    ForEach(providers, id: \.providerID) { provider in
                        section(provider)
                    }
                }.padding(.trailing, 4)
            }.frame(height: 350)
        }
        .font(.system(size: 12)).controlSize(.small)
        .task(id: activeProviders.map(\.id)) { await reload() }
    }

    @MainActor private func reload() async {
        busy = true
        defer { busy = false }
        message = nil
        editing = nil
        var results: [AccountDirectory] = []
        var unavailable: [String] = []
        for provider in activeProviders {
            guard !Task.isCancelled else { return }
            do { results.append(try await loader.accounts(provider: provider.id)) }
            catch { unavailable.append(provider.displayName) }
        }
        guard !Task.isCancelled else { return }
        providers = results
        if !unavailable.isEmpty { message = "暂时无法读取 " + unavailable.joined(separator: "、") }
        else if results.isEmpty { message = "暂无已检测到的来源" }
    }

    private func section(_ provider: AccountDirectory) -> some View {
        let meta = registry.first { $0.id == provider.providerID }
        let channels = loader.widget?.channels.filter { meta?.channelIDs.contains($0.id) == true } ?? []
        let isolationFailed = provider.error == "isolation_unverified" ||
            (!provider.members.isEmpty && provider.quota.isolation_verified == false)
        let mode = isolationFailed ? "逐号查看" : (channels.first?.accountModeLabel ?? provider.capability.label)
        return VStack(alignment: .leading, spacing: 6) {
            HStack {
                Text(meta?.displayName ?? provider.providerID).fontWeight(.semibold)
                Spacer()
                Text(mode).foregroundStyle(.secondary).font(.system(size: 10))
            }
            Text(provider.quota.supports_add_remove == true ? "本地来源 · 可通过 ai-quota-daemon 添加或移除账号" : "本地来源 · 账号由来源管理")
                .font(.system(size: 10)).foregroundStyle(.secondary)
            if isolationFailed { Text("隔离未证") }
            else if provider.failed { Text("账号列表异常，请重试") }
            else if provider.members.isEmpty && !provider.standalone && channels.isEmpty { Text("暂无账号") }
            ForEach(provider.members) { member in
                memberRow(member, provider: provider, channels: channels)
            }
        }
    }

    private func memberRow(_ member: AccountDirectory.Member, provider: AccountDirectory,
                           channels: [ChannelQuota]) -> some View {
        let id = provider.providerID + "/" + member.id
        let name = member.name.label(among: provider.members.map(\.name))
        return VStack(alignment: .leading, spacing: 6) {
            HStack {
                if editing == id {
                    TextField("别名", text: $alias)
                    Button("取消") { editing = nil }
                    Button("保存") { Task { await save(provider.providerID, key: member.id) } }
                        .disabled(!alias.isEmpty && AccountText.safe(alias) == nil)
                } else {
                    Text(name).fontWeight(.medium).truncationMode(.middle).help(name)
                    if member.removed { Text("已移除").foregroundStyle(.secondary) }
                    else if member.is_default == true { Text("默认").foregroundStyle(.secondary) }
                    Spacer(minLength: 2)
                    Button("别名") { alias = member.name.alias ?? ""; editing = id }
                        .help("本地来源 · " + member.id)
                }
            }.lineLimit(1).disabled(busy)
            HStack(spacing: 6) {
                ForEach(channels, id: \.id) { channel in
                    let item = member.removed ? nil : channel.accounts.first { $0.id == member.id }
                    let selected = !member.removed && channel.selectedKey == member.id
                    VStack(alignment: .leading, spacing: 3) {
                        HStack(spacing: 4) {
                            Text(channel.name).lineLimit(1)
                            Spacer(minLength: 0)
                            Text(member.removed ? "已移除" : (item?.summary ?? "未知")).monospacedDigit()
                                .help([item?.reading.detailTooltip, item?.updatedAt.map { ParserUtil.headerTimestamp($0) },
                                       item?.round.map { "第 " + String($0) + " 轮" }].compactMap { $0 }.joined(separator: " · "))
                        }
                        HStack(spacing: 5) {
                            Button(selected ? "正在查看" : "切看") { loader.selectAccount(member.id, channel: channel.id) }
                                .disabled(selected || item == nil)
                            Button("更新") { Task { await loader.refreshAccount(member.id, channel: channel.id) } }
                                .disabled(loader.updatingAccount != nil || loader.manualRefreshing)
                        }
                        .disabled(member.removed)
                        if let error = loader.accountError(channel: channel.id, key: member.id) { Text(error).foregroundStyle(.secondary) }
                    }
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .padding(5).background((selected ? Color.accentColor : .primary).opacity(0.07), in: RoundedRectangle(cornerRadius: 6))
                }
            }.font(.system(size: 10))
        }
        .padding(7).background(.primary.opacity(0.045), in: RoundedRectangle(cornerRadius: 9))
    }

    @MainActor private func save(_ provider: String, key: String) async {
        busy = true
        defer { busy = false }
        do {
            let updated = try await loader.accounts(provider: provider, alias: (key, alias))
            guard !updated.failed, let index = providers.firstIndex(where: { $0.providerID == provider }) else {
                throw CocoaError(.fileReadCorruptFile)
            }
            providers[index] = updated
            editing = nil
            message = nil
        } catch { message = "别名未确认保存，请重新读取后检查" }
    }
}
