import SwiftUI

extension CardID {
    static let ao = CardID.plugin("ao-bridge")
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
    let channels: [String: ChannelQuota]
    @ObservedObject var loader: DataLoader
    let state: HUDState
    let editing: Bool

    private var canNavigate: Bool {
        !state.overview.editing && !state.collapsed && state.activePage == .overview
    }

    var body: some View {
        if case .channel(let key) = id, let channel = channels[key] {
            let waiting = loader.updatingAccount == key || (loader.manualRefreshing && loader.pendingChannels.contains(key))
            let reading = OverviewCards.resolve(channel: channel, widget: loader.widget, ao: loader.ao,
                                                aoOnline: loader.aoOnline)
            let content = ProviderCard(channel: reading.channel, subTextOverride: reading.credits?.compactText,
                                       tooltipOverride: reading.credits?.tooltipText, isRefreshing: waiting, alert: reading.alert)
            Group {
                if key == "workbuddy" && reading.alert?.badge == "需重登" {
                    if editing { content.allowsHitTesting(false) }
                    else {
                        content.overlay {
                            OverviewButton(label: "WorkBuddy 需重登", help: reading.alert?.detail) {
                                if canNavigate { state.onConnectWorkBuddy() }
                            }
                        }
                    }
                } else {
                    content
                }
            }.accountMenu(editing ? [] : [channel], loader: loader, state: state)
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
