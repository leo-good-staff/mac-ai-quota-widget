import SwiftUI

extension CardID {
    static let ao = CardID.plugin("ao-bridge")
}

struct OverviewAccount {
    let email: String?
    let count: Int
    let index: Int?
    private let alias: String?
    private let organization: String?

    init(channel: ChannelQuota, directory: AccountDirectory?) {
        let accounts = channel.accounts.filter { !$0.removed }
        let members = directory?.members.filter { !$0.removed } ?? []
        let selected = accounts.firstIndex { $0.id == channel.selectedKey }
        let snapshotName = selected.map { accounts[$0].name }
        let member = channel.accounts.isEmpty && channel.accountIssue == nil && members.count == 1
            ? members.first : members.first { $0.id == snapshotName?.key }
        count = accounts.count
        index = selected
        func readable(_ value: String?) -> String? {
            guard let value, !value.lowercased().hasPrefix("acc_") else { return nil }
            return value
        }
        alias = readable(member?.name.alias) ?? readable(snapshotName?.alias)
        email = member?.email
        organization = readable(member?.name.organization) ?? readable(snapshotName?.organization)
    }

    func compactAccountLabel(maxPrefix: Int) -> String? {
        func shortened(_ text: String) -> String {
            text.count > maxPrefix ? String(text.prefix(maxPrefix)) + "..." : text
        }
        if let alias { return shortened(alias) }
        if let email, !email.lowercased().hasPrefix("acc_") {
            let local = email.prefix { $0 != "@" }
            return local.count < email.count ? String(local.prefix(maxPrefix)) + "..." : shortened(email)
        }
        if let organization { return shortened(organization) }
        guard count > 1, let index else { return nil }
        return "账号\(index + 1)"
    }
}

/// Snapshot IDs determine presence. Online state determines only the contents.
struct OverviewCards {
    private(set) var ids: [CardID] = []
    private(set) var channels: [String: ChannelQuota] = [:]

    init(_ widget: WidgetSnapshot?, ao: Bool) {
        for channel in widget?.channels ?? [] where channels[channel.id] == nil {
            guard !channel.id.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else { continue }
            ids.append(.channel(channel.id))
            channels[channel.id] = channel
        }
        if ao { ids.append(.ao) }
    }

    struct Reading {
        let channel: ChannelQuota
        let alert: ChannelAlert?
        var credits: ProviderCredits?
    }

    static func resolve(channel: ChannelQuota, widget: WidgetSnapshot?, ao: AOSnapshot?, aoOnline: Bool) -> Reading {
        if channel.hasAccountMenu || !channel.accounts.isEmpty {
            return Reading(channel: channel, alert: channel.alert)
        }
        let key = channel.id
        let alert = aoOnline ? ao?.channelAlerts[key] : nil
        if key == "workbuddy", let login = channel.alert ?? alert, login.badge == "需重登" {
            return Reading(channel: channel, alert: login)
        }
        if widget?.autoRefreshEnabled != nil {
            return Reading(channel: channel, alert: channel.alert)
        }
        if key == "alibabatokenplan", channel.subText == nil {
            return Reading(channel: channel, alert: alert, credits: ao?.bailianCredits)
        }
        if key == "kimi" {
            return Reading(channel: channel.applyingKimiMonthlyResetFallback(ao?.kimiMonthlyResetAt), alert: alert)
        }
        if aoOnline && (key == "agy-gemini" || key == "agy-claude") {
            return Reading(channel: channel.applyingAntigravityWeeklyFallback(ao?.agyWeeklyFallback[key]), alert: alert)
        }
        return Reading(channel: channel, alert: alert)
    }
}

struct OverviewCard: View {
    let id: CardID
    var pairedID: CardID?
    let channels: [String: ChannelQuota]
    @ObservedObject var loader: DataLoader
    let state: HUDState
    let editing: Bool

    private var canNavigate: Bool {
        !state.overview.editing && !state.collapsed && state.activePage == .overview
    }

    private func reading(for card: CardID) -> OverviewCards.Reading? {
        guard case .channel(let key) = card, let channel = channels[key] else { return nil }
        return OverviewCards.resolve(channel: channel, widget: loader.widget, ao: loader.ao, aoOnline: loader.aoOnline)
    }

    var body: some View {
        if let reading = reading(for: id) {
            let channel = reading.channel
            let paired = pairedID.flatMap { self.reading(for: $0) }
            let members = [channel, paired?.channel].compactMap { $0 }
            let waiting = members.contains {
                loader.updatingAccount == $0.id || (loader.manualRefreshing && loader.pendingChannels.contains($0.id))
            }
            let content = ProviderCard(channel: reading.channel, subTextOverride: reading.credits?.compactText,
                                       tooltipOverride: reading.credits?.tooltipText, isRefreshing: waiting, alert: reading.alert,
                                       account: loader.overviewAccount(for: channel), paired: paired,
                                       pairedAccount: paired.map { loader.overviewAccount(for: $0.channel) },
                                       onCycle: editing ? nil : { step in
                                           if canNavigate { loader.cycleAccount(channels: members.map(\.id), step: step) }
                                       })
            Group {
                if channel.id == "workbuddy" && reading.alert?.badge == "需重登" {
                    if editing { content.allowsHitTesting(false) }
                    else {
                        content.overlay {
                            OverviewButton(label: "WorkBuddy 需重登", help: reading.alert?.detail) {
                                if canNavigate { state.onConnectWorkBuddy() }
                            }
                            .padding(.top, channel.accounts.count > 1 ? 22 : 0)
                        }
                    }
                } else {
                    content
                }
            }.accountMenu(editing ? [] : members, loader: loader, state: state)
        } else if id == .ao && loader.aoAvailable {
            if editing {
                AOCard(loader: loader, showsDisclosure: false)
            } else {
                AOCard(loader: loader).overlay {
                    OverviewButton(label: "AO 路由 · 升降档") {
                        if canNavigate && loader.aoAvailable { state.activePage = .aoPacing }
                    }
                }
            }
        } else {
            Text("暂不可用").font(.caption).foregroundStyle(.secondary)
        }
    }
}
