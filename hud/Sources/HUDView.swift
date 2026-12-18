import SwiftUI
import AppKit

// MARK: - Shared UI state (actions wired by the AppKit host)

enum HUDPage: Equatable {
    case overview, aoPacing, toolbox, totp, workbuddyAuth, daemonSettings, tool(UUID)
}

final class HUDState: ObservableObject {
    @Published var collapsed: Bool {
        didSet {
            UserDefaults.standard.set(collapsed, forKey: "aiqh.collapsed")
            if collapsed && activePage != .overview { activePage = .overview }
        }
    }
    @Published var activePage: HUDPage = .overview
    @Published var totpReturnPage: HUDPage = .overview
    @Published var restartsInProgress: Set<HUDRestartTarget> = []
    @Published var pinnedToDesktop: Bool {
        didSet { UserDefaults.standard.set(pinnedToDesktop, forKey: "aiqh.pinnedV2") }
    }

    var onRefresh: () -> Void = {}
    var onToggleAutoRefresh: () -> Void = {}
    var onTogglePacing: (Bool) -> Void = { _ in }
    var onToggleSurplusBoost: (Bool) -> Void = { _ in }
    var onOpenPacingConfig: () -> Void = {}
    var onOpenToolbox: () -> Void = {}
    var onOpenTOTP: () -> Void = {}
    var onOpenDaemonSettings: () -> Void = {}
    var onOpenTUI: () -> Void = {}
    var onLayoutChange: () -> Void = {}
    var clampedWebToolSize: (CGSize) -> CGSize = { $0 }
    var onTogglePin: () -> Void = {}
    var onToggleCollapse: () -> Void = {}
    var onConnectWorkBuddy: () -> Void = {}
    var onRestartDaemon: () -> Void = {}
    var onRestartBridge: () -> Void = {}
    var onSnapToMenuBar: () -> Void = {}
    var onResetPosition: () -> Void = {}
    var onHideWindow: () -> Void = {}
    var onQuit: () -> Void = {}

    init() {
        let d = UserDefaults.standard
        self.collapsed = d.bool(forKey: "aiqh.collapsed")
        // v2 default: pinned to the desktop-icon level like a native widget;
        // tapping the pin switches to always-on-top floating.
        self.pinnedToDesktop = d.object(forKey: "aiqh.pinnedV2") as? Bool ?? true
    }
}

// MARK: - Colors

enum QuotaColors {
    static func color(for remaining: Double?) -> Color {
        guard let r = remaining else { return .secondary }
        if r >= 50 { return Color(red: 0.20, green: 0.80, blue: 0.45) } // 翠绿
        if r >= 20 { return Color(red: 0.95, green: 0.65, blue: 0.15) } // 琥珀橙
        return Color(red: 0.96, green: 0.38, blue: 0.34)                // 珊瑚红
    }

    static func watchdogColor(_ state: String?, online: Bool) -> Color {
        guard online, let state else { return .gray }
        switch state {
        case "healthy": return Color(red: 0.20, green: 0.80, blue: 0.45)
        case "degraded", "warning", "busy": return Color(red: 0.95, green: 0.65, blue: 0.15)
        default: return Color(red: 0.96, green: 0.38, blue: 0.34)
        }
    }
}

// MARK: - Blur background

struct VisualEffectBackground: NSViewRepresentable {
    func makeNSView(context: Context) -> NSVisualEffectView {
        let v = NSVisualEffectView()
        v.material = .hudWindow
        v.blendingMode = .behindWindow
        v.state = .active
        return v
    }
    func updateNSView(_ nsView: NSVisualEffectView, context: Context) {}
}

/// Soft backing tint on top of the blur so text and bars stay readable
/// on bright wallpapers: white veil in light mode, dark veil in dark mode.
enum HUDPalette {
    static let backingTint: Color = Color(nsColor: NSColor(name: nil, dynamicProvider: { appearance in
        let dark = appearance.bestMatch(from: [.darkAqua, .vibrantDark]).map { $0 != .aqua } ?? false
        return dark
            ? NSColor.black.withAlphaComponent(0.42)
            : NSColor.white.withAlphaComponent(0.68)
    }))

    /// Hex color that resolves to `light` in light mode and `dark` in dark mode.
    private static func adaptive(light: UInt32, dark: UInt32) -> Color {
        Color(nsColor: NSColor(name: nil, dynamicProvider: { appearance in
            let hex = appearance.bestMatch(from: [.aqua, .darkAqua]) == .darkAqua ? dark : light
            return NSColor(
                red: CGFloat((hex >> 16) & 0xFF) / 255,
                green: CGFloat((hex >> 8) & 0xFF) / 255,
                blue: CGFloat(hex & 0xFF) / 255,
                alpha: 1)
        }))
    }

    /// Reset time of an hourly window (#0F766E light / #2DD4BF dark)
    static let hourlyReset = adaptive(light: 0x0F766E, dark: 0x2DD4BF)

    /// Compact credits line (#B45309 light / #FBBF24 dark)
    static let credits = adaptive(light: 0xB45309, dark: 0xFBBF24)

    /// Refresh accent used by the spinning icon, progress text and per-card dot
    /// (#0284C7 light / #38BDF8 dark)
    static let refreshAccent = adaptive(light: 0x0284C7, dark: 0x38BDF8)
    static let guardEnabled = adaptive(light: 0x32776D, dark: 0x83CEC0)
    static let pacingEnabled = adaptive(light: 0x15803D, dark: 0x4ADE80)
    static let pacingProtection = adaptive(light: 0xB91C1C, dark: 0xFB923C)
}

private struct ExpandedHUDSurface: ViewModifier {
    func body(content: Content) -> some View {
        let shape = RoundedRectangle(cornerRadius: 22, style: .continuous)
        content
            .padding(EdgeInsets(top: 10, leading: 12, bottom: 10, trailing: 12))
            .frame(width: 356)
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
}

// MARK: - Refresh affordances

struct SpinningRefreshButton: View {
    let isRefreshing: Bool
    let action: () -> Void

    var body: some View {
        Button(action: action) {
            Group {
                if isRefreshing {
                    SpinningRefreshIcon()
                } else {
                    Image(systemName: "arrow.clockwise")
                        .foregroundStyle(.secondary)
                }
            }
                .id(isRefreshing)
                .transition(.identity)
                .font(.system(size: 11, weight: .medium))
                .frame(width: 18, height: 18)
                .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .disabled(isRefreshing)
        .help(isRefreshing ? "刷新中…" : "真实刷新全部渠道")
    }
}

/// The repeating animation belongs to a view that is removed when refresh ends.
private struct SpinningRefreshIcon: View {
    @State private var spinning = false

    var body: some View {
        Image(systemName: "arrow.clockwise")
            .foregroundStyle(HUDPalette.refreshAccent)
            .rotationEffect(.degrees(spinning ? 360 : 0))
            .animation(.linear(duration: 0.9).repeatForever(autoreverses: false), value: spinning)
            .onAppear { spinning = true }
    }
}

/// 5pt breathing dot on a card that is still waiting for its provider to finish.
struct BreathingDot: View {
    @State private var bright = false

    var body: some View {
        Circle()
            .fill(HUDPalette.refreshAccent)
            .frame(width: 5, height: 5)
            .opacity(bright ? 0.85 : 0.25)
            .animation(.easeInOut(duration: 1.1).repeatForever(autoreverses: true), value: bright)
            .onAppear { bright = true }
            .help("刷新中")
    }
}

// MARK: - Root

struct HUDRootView: View {
    @ObservedObject var loader: DataLoader
    @ObservedObject var state: HUDState
    @ObservedObject var toolboxModel: ToolboxModel
    @ObservedObject var totpModel: TOTPModel
    @ObservedObject var daemonSettingsModel: DaemonSettingsModel

    var body: some View {
        Group {
            if state.collapsed {
                CollapsedCapsule(loader: loader, state: state)
            } else if state.activePage == .workbuddyAuth {
                WorkBuddyAuthView(onBack: { state.activePage = .overview }, onRefresh: loader.refresh)
            } else if state.activePage == .aoPacing {
                AORoutingPacingView(loader: loader, state: state)
            } else if state.activePage == .toolbox {
                ToolboxView(
                    model: toolboxModel,
                    onBack: { state.activePage = .overview },
                    onOpenTOTP: {
                        state.totpReturnPage = .toolbox
                        state.activePage = .totp
                    },
                    onConnectWorkBuddy: state.onConnectWorkBuddy,
                    onOpenDaemonSettings: state.onOpenDaemonSettings,
                    onOpenTool: { id in
                        state.activePage = .tool(id)
                    },
                    onLayoutChange: state.onLayoutChange
                )
                .modifier(ExpandedHUDSurface())
            } else if state.activePage == .daemonSettings {
                DaemonSettingsView(
                    model: daemonSettingsModel,
                    onBack: { state.activePage = .overview },
                    onLayoutChange: state.onLayoutChange
                )
                .modifier(ExpandedHUDSurface())
            } else if state.activePage == .totp {
                TOTPView(
                    model: totpModel,
                    onBack: { state.activePage = state.totpReturnPage },
                    onLayoutChange: state.onLayoutChange
                )
                .modifier(ExpandedHUDSurface())
            } else if case .tool(let id) = state.activePage {
                let tool = toolboxModel.tool(for: id)
                let rawSize = tool?.size.cgSize ?? WebToolSize.standard.cgSize
                ToolShell(
                    tool: tool,
                    windowSize: state.clampedWebToolSize(rawSize),
                    onBack: { state.activePage = .toolbox },
                    onResize: { size in
                        toolboxModel.resize(id, to: size)
                        state.onLayoutChange()
                    }
                )
                .id(id)
            } else {
                ExpandedCard(loader: loader, state: state)
            }
        }
        .fixedSize()
        .contextMenu { contextMenu }
    }

    @ViewBuilder
    private var contextMenu: some View {
        Button("隐藏窗口") { state.onHideWindow() }
        Divider()
        Button("刷新") { state.onRefresh() }
            .disabled(loader.manualRefreshing)
        Button(loader.autoRefreshEnabled ? "暂停自动刷新" : "开启自动刷新") {
            state.onToggleAutoRefresh()
        }
        .disabled(loader.togglingAutoRefresh)
        Button("在终端打开 TUI") { state.onOpenTUI() }
        Button("工具箱", action: state.onOpenToolbox)
        Button("2FA 验证码", action: state.onOpenTOTP)
        Button("采集设置…", action: state.onOpenDaemonSettings)
        Divider()
        Button(state.pinnedToDesktop ? "切换为始终置顶" : "贴到桌面层") { state.onTogglePin() }
        Button(state.collapsed ? "展开卡片" : "折叠为胶囊") { state.onToggleCollapse() }
        Divider()
        Button("连接 WorkBuddy", action: state.onConnectWorkBuddy)
        Button(HUDRestartTarget.daemon.title, action: state.onRestartDaemon)
            .disabled(state.restartsInProgress.contains(.daemon))
        if loader.aoAvailable {
            Button(HUDRestartTarget.bridge.title, action: state.onRestartBridge)
                .disabled(state.restartsInProgress.contains(.bridge))
        }
        Button("贴靠菜单栏下方") { state.onSnapToMenuBar() }
        Button("重置到左上角") { state.onResetPosition() }
        Divider()
        Button("退出 AIQuotaHUD") { state.onQuit() }
    }
}

// MARK: - Expanded card

struct ExpandedCard: View {
    @ObservedObject var loader: DataLoader
    @ObservedObject var state: HUDState

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            header
            if loader.widget?.channels.isEmpty == true {
                Text("未检测到已配置的 AI 工具")
                    .font(.callout).frame(maxWidth: .infinity).padding(.vertical, 20)
                    .background(Color.primary.opacity(0.05), in: RoundedRectangle(cornerRadius: 12))
            }
            LazyVGrid(columns: Array(repeating: GridItem(.flexible(), spacing: 8), count: 2),
                      alignment: .center, spacing: 8) {
                ForEach(loader.widget?.channels ?? [], id: \.id) { channel in
                    let waiting = loader.manualRefreshing && loader.pendingChannels.contains(channel.id)
                    let alert = loader.aoOnline ? loader.ao?.channelAlerts[channel.id] : nil
                    if channel.id == "workbuddy" && (channel.alert ?? alert)?.badge == "需重登" {
                        Button(action: state.onConnectWorkBuddy) {
                            ProviderCard(channel: channel, isRefreshing: waiting, alert: channel.alert ?? alert)
                        }
                        .buttonStyle(.plain)
                    } else if loader.widget?.autoRefreshEnabled != nil {
                        ProviderCard(channel: channel, isRefreshing: waiting, alert: channel.alert)
                    } else if channel.id == "alibabatokenplan", channel.subText == nil,
                       let credits = loader.ao?.bailianCredits {
                        ProviderCard(channel: channel,
                                     subTextOverride: credits.compactText,
                                     tooltipOverride: credits.tooltipText,
                                     isRefreshing: waiting,
                                     alert: alert)
                    } else if channel.id == "kimi" {
                        ProviderCard(channel: channel.applyingKimiMonthlyResetFallback(loader.ao?.kimiMonthlyResetAt),
                                     isRefreshing: waiting,
                                     alert: alert)
                    } else if loader.aoOnline && (channel.id == "agy-gemini" || channel.id == "agy-claude") {
                        ProviderCard(channel: channel.applyingAntigravityWeeklyFallback(loader.ao?.agyWeeklyFallback[channel.id]),
                                     isRefreshing: waiting,
                                     alert: alert)
                    } else {
                        ProviderCard(channel: channel, isRefreshing: waiting, alert: alert)
                    }
                }
                if loader.aoAvailable {
                    Button(action: { state.activePage = .aoPacing }) {
                        AOCard(loader: loader)
                    }
                    .buttonStyle(.plain)
                    .accessibilityLabel("AO 路由 · 升降档")
                }
            }
        }
        .modifier(ExpandedHUDSurface())
    }

    private var header: some View {
        HStack(spacing: 6) {
            if loader.aoAvailable {
                Circle()
                    .fill(QuotaColors.watchdogColor(loader.ao?.watchdogState, online: loader.aoOnline))
                    .frame(width: 7, height: 7)
            }
            Text("AI 余量")
                .font(.system(size: 13, weight: .semibold))
            // 刷新进行中：时间戳位置换成等宽进度「刷新 3/6…」，结束后平滑切回时间戳
            if loader.manualRefreshing {
                Text(RefreshStreamParser.progressText(done: loader.refreshDone, total: loader.refreshTotal))
                    .font(.system(size: 10, weight: .medium).monospacedDigit())
                    .lineLimit(1)
                    .fixedSize()
                    .foregroundStyle(HUDPalette.refreshAccent)
                    .transition(.opacity)
            } else {
                Text(ParserUtil.headerTimestamp(loader.widget?.generatedAt ?? loader.lastUpdated))
                    .font(.system(size: 10))
                    .monospacedDigit()
                    .lineLimit(1)
                    .foregroundStyle(.secondary)
                    .transition(.opacity)
            }
            if !loader.autoRefreshEnabled {
                Text("已暂停")
                    .font(.system(size: 9, weight: .semibold))
                    .foregroundStyle(Color(red: 0.95, green: 0.65, blue: 0.15))
                    .lineLimit(1)
            }
            Spacer(minLength: 4)
            Button(action: { state.onToggleAutoRefresh() }) {
                Image(systemName: loader.autoRefreshEnabled ? "pause.circle" : "play.circle.fill")
                    .font(.system(size: 11, weight: .medium))
                    .foregroundStyle(loader.autoRefreshEnabled ? AnyShapeStyle(.secondary) : AnyShapeStyle(Color(red: 0.95, green: 0.65, blue: 0.15)))
                    .frame(width: 18, height: 18)
                    .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .disabled(loader.togglingAutoRefresh)
            .opacity(loader.togglingAutoRefresh ? 0.4 : 1.0)
            .help(loader.autoRefreshEnabled ? "暂停自动刷新" : "开启自动刷新")
            iconButton("terminal", help: "在终端打开 TUI") { state.onOpenTUI() }
            iconButton("square.grid.2x2", help: "工具箱", action: state.onOpenToolbox)
            SpinningRefreshButton(isRefreshing: loader.manualRefreshing) { state.onRefresh() }
            iconButton(state.pinnedToDesktop ? "pin" : "pin.fill", help: "贴桌面层 / 始终置顶") { state.onTogglePin() }
            iconButton("chevron.up", help: "折叠") { state.onToggleCollapse() }
        }
        .animation(.easeInOut(duration: 0.25), value: loader.manualRefreshing)
    }

    private func iconButton(_ systemName: String, help: String, disabled: Bool = false, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            Image(systemName: systemName)
                .font(.system(size: 11, weight: .medium))
                .foregroundStyle(.secondary)
                .frame(width: 18, height: 18)
                .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .disabled(disabled)
        .opacity(disabled ? 0.4 : 1.0)
        .help(help)
    }
}

// MARK: - Gauge cells

enum Formatters {
    static func percent(_ remaining: Double?) -> String {
        guard let r = remaining else { return "--" }
        if r < 10, r != r.rounded() {
            return String(format: "%.1f%%", r)
        }
        return "\(Int(r.rounded()))%"
    }
}

/// 270° bottom-open gauge (battery-widget style). Period label sits in the opening.
struct GaugeView: View {
    let remaining: Double?   // nil = unknown ("--")
    let period: String       // 周 / 5h / 月 / AO
    var diameter: CGFloat = 50
    var ringWidth: CGFloat = 5
    var fontSize: CGFloat = 13
    var forceFullOK = false  // AO online but quota unknown: full green ring with "OK"

    var body: some View {
        ZStack {
            Circle()
                .trim(from: 0, to: 0.75)
                .stroke(Color.primary.opacity(0.10),
                        style: StrokeStyle(lineWidth: ringWidth, lineCap: .round))
                .rotationEffect(.degrees(135))
            if forceFullOK || remaining != nil {
                let fraction = forceFullOK ? 1.0 : max(0, min(1, (remaining ?? 0) / 100))
                Circle()
                    .trim(from: 0, to: 0.75 * fraction)
                    .stroke(arcColor,
                            style: StrokeStyle(lineWidth: ringWidth, lineCap: .round))
                    .rotationEffect(.degrees(135))
            }
            Text(centerText)
                .font(.system(size: fontSize, weight: .bold).monospacedDigit())
                .foregroundStyle(centerColor)
                .offset(y: -diameter * 0.07)
            Text(period)
                .font(.system(size: max(7.5, fontSize - 4), weight: .medium))
                .foregroundStyle(.secondary)
                .offset(y: diameter * 0.32)
        }
        .frame(width: diameter, height: diameter)
    }

    private var arcColor: Color {
        if forceFullOK { return QuotaColors.color(for: 100) }
        return QuotaColors.color(for: remaining)
    }

    private var centerText: String {
        if forceFullOK { return "OK" }
        return Formatters.percent(remaining)
    }

    private var centerColor: Color {
        if forceFullOK { return QuotaColors.color(for: 100) }
        return remaining == nil ? .secondary : .primary
    }
}

/// One provider sub-card (~162 x 94pt): channel name on the top left, rings centered
/// with each period's reset time directly under its ring.
struct ProviderCard: View {
    let channel: ChannelQuota
    var subTextOverride: String?
    var tooltipOverride: String?
    var isRefreshing: Bool = false
    var alert: ChannelAlert? = nil

    private var subText: String? { subTextOverride ?? channel.subText }
    private var tooltip: String? { tooltipOverride ?? channel.detailTooltip }

    private var gaugeCount: Int { channel.gauges.count }
    private var gaugeDiameter: CGFloat { gaugeCount >= 3 ? 38 : 44 }
    private var ringWidth: CGFloat { gaugeCount >= 3 ? 3.8 : (gaugeCount == 2 ? 4.3 : 4.5) }
    private var gaugeFont: CGFloat { gaugeCount >= 3 ? 9.5 : (gaugeCount == 2 ? 10.5 : 11.5) }
    private var gaugeSpacing: CGFloat { gaugeCount >= 3 ? 4 : (gaugeCount == 2 ? 10 : 0) }

    var body: some View {
        if let help = ChannelAlert.mergedTooltip(base: tooltip, detail: alert?.detail) {
            cardContent.help(help)
        } else {
            cardContent
        }
    }

    private func alertColor(_ alert: ChannelAlert) -> Color {
        alert.isError ? Color(red: 0.96, green: 0.38, blue: 0.34)
                      : Color(red: 0.95, green: 0.65, blue: 0.15)
    }

    private var cardContent: some View {
        VStack(spacing: 2) {
            HStack {
                Text(channel.name)
                    .font(.system(size: 10.5, weight: .semibold))
                    .lineLimit(1)
                Spacer(minLength: 2)
                if isRefreshing {
                    BreathingDot()
                        .transition(.identity)
                } else if let alert {
                    Text(alert.badge)
                        .font(.system(size: 8.5, weight: .medium))
                        .foregroundStyle(alertColor(alert))
                        .lineLimit(1)
                        .fixedSize()
                        .padding(.horizontal, 4)
                        .padding(.vertical, 1)
                        .background(alertColor(alert).opacity(0.13), in: Capsule())
                }
            }
            HStack(alignment: .top, spacing: gaugeSpacing) {
                ForEach(Array(channel.gauges.enumerated()), id: \.offset) { _, g in
                    VStack(spacing: 1) {
                        GaugeView(remaining: g.remaining, period: g.period,
                                  diameter: gaugeDiameter, ringWidth: ringWidth, fontSize: gaugeFont)
                        if let text = g.resetText {
                            Text(text)
                                .font(.system(size: 8.5).monospacedDigit())
                                .foregroundStyle(resetColor(g.resetStyle))
                                .lineLimit(1)
                        }
                        if gaugeCount == 1, let sub = subText {
                            Text(sub)
                                .font(.system(size: 8.5).monospacedDigit())
                                .foregroundStyle(HUDPalette.credits)
                                .lineLimit(1)
                        }
                    }
                }
            }
            .frame(maxWidth: .infinity)
        }
        .padding(EdgeInsets(top: 5, leading: 9, bottom: 4, trailing: 9))
        .frame(maxWidth: .infinity, minHeight: 94, maxHeight: 94)
        .background(Color.primary.opacity(0.05))
        .clipShape(RoundedRectangle(cornerRadius: 12, style: .continuous))
        .opacity(channel.isStale ? 0.45 : 1)
    }

    private func resetColor(_ style: ResetStyle) -> Color {
        switch style {
        case .hourly: return HUDPalette.hourlyReset
        case .normal: return .secondary
        case .muted: return Color.secondary.opacity(0.55)
        }
    }
}

/// 8th card: AO routing bridge — next candidate quota gauge, model name on the top right.
struct AOCard: View {
    @ObservedObject var loader: DataLoader

    private var remaining: Double? { loader.ao?.nextModelRemaining }
    private var online: Bool { loader.aoOnline }

    private var forceOK: Bool {
        online && remaining == nil && loader.ao?.watchdogState == "healthy"
    }

    private var modelName: String {
        guard online else { return "--" }
        return loader.ao?.nextModel ?? "--"
    }

    var body: some View {
        VStack(spacing: 2) {
            HStack(spacing: 4) {
                Text("AO 路由")
                    .font(.system(size: 10.5, weight: .semibold))
                    .lineLimit(1)
                Spacer(minLength: 2)
                Text(modelName)
                    .font(.system(size: 9))
                    .foregroundStyle(.secondary)
                    .lineLimit(1)
                    .minimumScaleFactor(0.7)
                if online && loader.ao?.nextBoostPreview != nil {
                    Text("↑")
                        .font(.system(size: 9, weight: .semibold))
                        .foregroundStyle(HUDPalette.hourlyReset)
                }
                Image(systemName: "chevron.right")
                    .font(.system(size: 8, weight: .medium))
                    .foregroundStyle(.tertiary)
            }
            VStack(spacing: 1) {
                GaugeView(remaining: online ? remaining : nil, period: "AO",
                          diameter: 44, ringWidth: 4.5, fontSize: 11.5,
                          forceFullOK: forceOK)
                if let status = RolePoolFormatter.watchdogLabels(snapshot: loader.ao).card {
                    Text(status)
                        .font(.system(size: 8.5, weight: .semibold))
                        .foregroundStyle(loader.ao == nil ? Color.secondary : Color.orange)
                        .lineLimit(1)
                }
            }
            .frame(maxWidth: .infinity)
        }
        .padding(EdgeInsets(top: 5, leading: 9, bottom: 4, trailing: 9))
        .frame(maxWidth: .infinity, minHeight: 94, maxHeight: 94)
        .background(Color.primary.opacity(0.05))
        .clipShape(RoundedRectangle(cornerRadius: 12, style: .continuous))
        .contentShape(RoundedRectangle(cornerRadius: 12, style: .continuous))
    }
}

// MARK: - AO routing and pacing

struct DeficitGuardGrid: View {
    let providers: [PacingProvider]
    let settings: AOPacingSettings
    let setGuard: (String, Bool) -> Void

    var body: some View {
        LazyVGrid(columns: Array(repeating: GridItem(.flexible(), spacing: 4), count: 4), spacing: 4) {
            ForEach(providers, id: \.self) { provider in
                let enabled = !settings.deficitGuardDisabledProviders.contains(provider.rawValue)
                let tint: Color = enabled ? HUDPalette.guardEnabled : .secondary
                Button {
                    setGuard(provider.rawValue, !enabled)
                } label: {
                    HStack(spacing: 2) {
                        Image(systemName: enabled ? "shield.fill" : "shield.slash")
                        Text(provider.title).lineLimit(1).minimumScaleFactor(0.9)
                    }
                    .font(.system(size: 9, weight: .medium))
                    .foregroundStyle(tint)
                    .frame(maxWidth: .infinity)
                    .padding(.vertical, 3)
                    .background(tint.opacity(enabled ? 0.09 : 0.025), in: Capsule())
                    .overlay(Capsule().strokeBorder(tint.opacity(enabled ? 0 : 0.35), lineWidth: 0.7))
                    .contentShape(Capsule())
                }
                .buttonStyle(.plain)
                .help("\(provider.title) 降速保护：" + (enabled ? "已开启（点击关闭）" : "已关闭（点击开启）"))
                .accessibilityLabel("\(provider.title) 降速保护")
                .accessibilityValue(enabled ? "已开启" : "已关闭")
            }
        }
    }
}

struct AORoutingPacingView: View {
    @ObservedObject var loader: DataLoader
    @ObservedObject var state: HUDState
    @State private var editingPools = false
    @State private var showDeficitControls = false
    @State private var selectedRole: String = "worker"

    private let rowHeight: CGFloat = 34
    private let rowSpacing: CGFloat = 4
    private var snapshot: AOSnapshot? { loader.aoOnline ? loader.ao : nil }

    private var activePool: RoleRotationPool? {
        guard let snapshot else { return nil }
        if let pool = snapshot.pool(for: selectedRole) {
            return pool
        }
        if selectedRole == "worker" {
            return RoleRotationPool(
                role: "worker",
                state: "ok",
                candidates: snapshot.candidates,
                previewModels: snapshot.previewModels,
                omittedCount: 0
            )
        }
        return nil
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            header
            if editingPools, loader.aoOnline, let pools = loader.pools {
                AOPoolEditorView(loader: loader, pools: pools, onLayoutChange: state.onLayoutChange)
            } else {
                HStack(spacing: 6) {
                    toggleChip("配速路由", enabled: loader.pacingSettings.enabled,
                               color: HUDPalette.pacingEnabled, action: state.onTogglePacing)
                    toggleChip("盈余升档", enabled: loader.pacingSettings.surplusBoostEnabled,
                               color: HUDPalette.hourlyReset, action: state.onToggleSurplusBoost)
                }
                if !guardProviders.isEmpty {
                    deficitControls
                }
                roleSelector
                if selectedRole != "worker" {
                    Text("顶档池：生效配速加减权，不触发额外升档")
                        .font(.system(size: 9.5))
                        .foregroundStyle(.secondary)
                        .lineLimit(1)
                }
                if let error = loader.pacingConfigError {
                    Text(error)
                        .font(.system(size: 9.5))
                        .foregroundStyle(HUDPalette.pacingProtection)
                }
                candidateList
                footer
            }
        }
        .modifier(ExpandedHUDSurface())
        .onChange(of: editingPools) { _, _ in state.onLayoutChange() }
        .onChange(of: loader.pools != nil) { _, available in
            if !available { editingPools = false }
        }
        .onChange(of: showDeficitControls) { _, _ in state.onLayoutChange() }
        .onChange(of: guardProviders) { _, _ in state.onLayoutChange() }
        .onChange(of: selectedRole) { _, _ in
            state.onLayoutChange()
        }
    }

    private var guardProviders: [PacingProvider] {
        PacingProvider.present(in: snapshot?.rotationRoles ?? [:])
    }

    private var deficitControls: some View {
        let settings = loader.pacingSettings
        return VStack(spacing: 7) {
            Button {
                withAnimation(.easeInOut(duration: 0.18)) {
                    showDeficitControls.toggle()
                }
            } label: {
                HStack(spacing: 5) {
                    Image(systemName: "shield")
                        .foregroundStyle(.secondary)
                    Text("降速保护")
                        .fontWeight(.medium)
                    Spacer(minLength: 4)
                    Text(settings.guardSummary)
                        .foregroundStyle(settings.deficitGuardDisabledProviders.isEmpty ? Color.secondary : HUDPalette.credits)
                    Image(systemName: showDeficitControls ? "chevron.up" : "chevron.down")
                        .font(.system(size: 8, weight: .semibold))
                        .foregroundStyle(.secondary)
                }
                .font(.system(size: 10))
                .padding(.horizontal, 2)
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .accessibilityValue(showDeficitControls ? "已展开" : "已收起")
            if showDeficitControls {
                DeficitGuardGrid(providers: guardProviders, settings: settings,
                                 setGuard: loader.setProviderDeficitGuard)
                    .transition(.opacity)
            }
        }
        .padding(8)
        .background(.primary.opacity(0.045), in: RoundedRectangle(cornerRadius: 10, style: .continuous))
        .disabled(!settings.enabled)
        .opacity(settings.enabled ? 1 : 0.45)
    }

    private var roleSelector: some View {
        let roles = snapshot.map { RolePoolFormatter.orderedRoleKeys(in: $0.rotationRoles) }
            ?? RolePoolFormatter.primaryRoles
        return HStack(spacing: 5) {
            ForEach(roles, id: \.self) { role in
                roleChip(role, count: snapshot?.pool(for: role)?.candidates.count ?? 0)
            }
            Spacer(minLength: 0)
        }
    }

    private func roleChip(_ role: String, count: Int) -> some View {
        let selected = selectedRole == role
        let tint: Color = selected ? HUDPalette.refreshAccent : .secondary
        return Button(action: {
            withAnimation(.easeInOut(duration: 0.15)) {
                selectedRole = role
            }
        }) {
            Text("\(RolePoolFormatter.displayName(for: role)) (\(count))")
                .font(.system(size: 10, weight: selected ? .semibold : .medium).monospacedDigit())
                .foregroundStyle(tint)
                .padding(.horizontal, 8)
                .padding(.vertical, 4)
                .background(tint.opacity(selected ? 0.16 : 0.08), in: Capsule())
                .contentShape(Capsule())
        }
        .buttonStyle(.plain)
        .accessibilityLabel("\(RolePoolFormatter.displayName(for: role)) 模型池")
        .accessibilityValue("\(count) 项")
    }

    private var header: some View {
        HStack(spacing: 8) {
            Button(action: { state.activePage = .overview }) {
                Label("返回", systemImage: "chevron.left")
                    .font(.system(size: 10, weight: .medium))
                    .foregroundStyle(.secondary)
                    .padding(.vertical, 3)
                    .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .help("返回主面板")
            Text(editingPools ? "AO 路由 · 模型池" : "AO 路由 · 升降档")
                .font(.system(size: 13, weight: .semibold))
            Spacer(minLength: 0)
            if loader.aoOnline && loader.pools != nil {
                Button { editingPools.toggle() } label: {
                    Image(systemName: editingPools ? "list.bullet" : "slider.horizontal.3")
                        .font(.system(size: 12)).frame(width: 20, height: 18)
                }
                .buttonStyle(.plain)
                .help(editingPools ? "返回配速" : "配置池")
                .accessibilityLabel(editingPools ? "返回配速" : "配置池")
            }
            Button(action: state.onOpenPacingConfig) {
                Image(systemName: "doc.text")
                    .font(.system(size: 11, weight: .medium))
                    .foregroundStyle(.secondary)
                    .frame(width: 18, height: 18)
                    .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .help("打开 quota-pacing.json")
            .accessibilityLabel("打开配置")
            SpinningRefreshButton(isRefreshing: loader.manualRefreshing, action: state.onRefresh)
        }
    }

    private func toggleChip(_ title: String, enabled: Bool, color: Color,
                            action: @escaping (Bool) -> Void) -> some View {
        let tint = enabled ? color : .secondary
        return Button(action: { action(!enabled) }) {
            HStack(spacing: 4) {
                Image(systemName: enabled ? "checkmark.circle.fill" : "circle")
                    .font(.system(size: 9))
                Text(title)
                    .font(.system(size: 10, weight: .medium))
            }
            .foregroundStyle(tint)
            .padding(.horizontal, 8)
            .padding(.vertical, 4)
            .background(tint.opacity(0.13), in: Capsule())
            .contentShape(Capsule())
        }
        .buttonStyle(.plain)
        .accessibilityLabel(title)
        .accessibilityValue(enabled ? "已开启" : "已关闭")
    }

    @ViewBuilder
    private var candidateList: some View {
        if let pool = activePool, !pool.candidates.isEmpty {
            let ranks = pool.priorityRanks
            let visibleRows = CGFloat(min(pool.candidates.count, 8))
            ScrollView {
                LazyVStack(spacing: rowSpacing) {
                    ForEach(pool.candidates) { candidate in
                        CandidatePacingRow(candidate: candidate, rank: ranks[candidate.id])
                            .frame(height: rowHeight)
                    }
                }
            }
            .scrollIndicators(.hidden)
            .frame(height: visibleRows * (rowHeight + rowSpacing) - rowSpacing)
        } else {
            let emptyText: String = {
                if snapshot == nil { return "AO 桥接离线" }
                if activePool == nil {
                    return "当前桥接未提供 \(RolePoolFormatter.displayName(for: selectedRole)) 池"
                }
                return "当前快照没有候选模型"
            }()
            Text(emptyText)
                .font(.system(size: 10))
                .foregroundStyle(.secondary)
                .frame(maxWidth: .infinity, minHeight: 42)
                .background(.primary.opacity(0.05), in: RoundedRectangle(cornerRadius: 8))
        }
    }

    private var footer: some View {
        HStack(spacing: 5) {
            Circle()
                .fill(QuotaColors.watchdogColor(snapshot?.watchdogState, online: snapshot != nil))
                .frame(width: 6, height: 6)
            Text(RolePoolFormatter.watchdogLabels(snapshot: snapshot).detail)
                .font(.system(size: 9.5))
                .foregroundStyle(.secondary)
                .lineLimit(1)
            Spacer(minLength: 4)
            Button(action: state.onOpenTUI) {
                HStack(spacing: 3) {
                    Text("打开 TUI")
                    Image(systemName: "chevron.right").font(.system(size: 8))
                }
                .font(.system(size: 10, weight: .medium))
                .foregroundStyle(.secondary)
                .padding(.vertical, 3)
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .help("在终端打开 TUI")
        }
    }

}

private struct CandidatePacingRow: View {
    let candidate: AOCandidate
    let rank: Int?

    var body: some View {
        let badge = PacingBadgeFormatter.badge(for: candidate)
        let tint = color(for: badge.category)
        let weight = RolePoolFormatter.weightText(candidate.weight)
        HStack(spacing: 6) {
            if let rank {
                let accent: Color = rank == 1 ? HUDPalette.refreshAccent : .secondary
                Text(String(rank))
                    .font(.system(size: 9, weight: .semibold).monospacedDigit())
                    .foregroundStyle(accent)
                    .frame(width: 16, height: 16)
                    .background(accent.opacity(0.13), in: Circle())
                    .help("优先顺位 #\(rank)")
                    .accessibilityLabel("优先顺位 #\(rank)")
            } else {
                Color.clear.frame(width: 16)
            }
            VStack(alignment: .leading, spacing: 1) {
                HStack(spacing: 4) {
                    Text(candidate.shortName)
                        .font(.system(size: 10.5, weight: .semibold))
                        .lineLimit(1)
                        .minimumScaleFactor(0.85)
                        .help(tooltip)
                    Text(weight)
                        .font(.system(size: 8.5, weight: .semibold).monospacedDigit())
                        .foregroundStyle(.secondary)
                        .padding(.horizontal, 3)
                        .frame(minWidth: 13, minHeight: 13)
                        .background(.primary.opacity(0.08), in: RoundedRectangle(cornerRadius: 4))
                        .fixedSize()
                        .help("权重 \(weight)")
                        .accessibilityLabel("权重 \(weight)")
                    if let effort = RolePoolFormatter.effortTag(for: candidate) {
                        Text(effort)
                            .font(.system(size: 8.5, weight: .medium))
                            .foregroundStyle(.secondary)
                            .padding(.horizontal, 4)
                            .padding(.vertical, 1)
                            .background(.primary.opacity(0.055), in: Capsule())
                            .fixedSize()
                    }
                }
                Text(metadata)
                    .font(.system(size: 9).monospacedDigit())
                    .foregroundStyle(.secondary)
                    .lineLimit(1)
                    .minimumScaleFactor(0.85)
                    .help(tooltip)
            }
            Spacer(minLength: 0)
            Text(badge.label)
                .font(.system(size: 9.5, weight: .medium).monospacedDigit())
                .lineLimit(1)
                .foregroundStyle(tint)
                .padding(.horizontal, 7)
                .padding(.vertical, 3)
                .background(tint.opacity(0.13), in: Capsule())
                .fixedSize()
        }
        .padding(.horizontal, 8)
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .background(.primary.opacity(0.05), in: RoundedRectangle(cornerRadius: 8))
    }

    private var metadata: String {
        let channel = RolePoolFormatter.channelLabel(for: candidate)
        let score = String(format: "%.2f", candidate.score)
        let quota = candidate.quotaPct.map { String(format: "%.0f%%", $0) } ?? "—"
        return "\(channel) · 得分 \(score) · 余量 \(quota)"
    }

    private var tooltip: String {
        var parts = [candidate.model, "权重 \(RolePoolFormatter.weightText(candidate.weight))"]
        if let effort = RolePoolFormatter.effortTag(for: candidate) { parts.append(effort) }
        if let ch = candidate.channel, !ch.isEmpty {
            parts.append(ch)
        }
        if let pacing = candidate.pacing {
            let days = pacing.daysLeft.map { String(format: "%.1f 天", $0) } ?? "未知"
            let delta = String(format: "%+.2f", pacing.scoreDelta)
            parts.append("剩余 \(days)")
            parts.append("分数调整 \(delta)")
        }
        return parts.joined(separator: " · ")
    }

    private func color(for category: PacingBadgeFormatter.Category) -> Color {
        switch category {
        case .boost: return HUDPalette.hourlyReset
        case .protect: return HUDPalette.pacingProtection
        case .skip: return HUDPalette.credits
        case .neutral: return .secondary
        }
    }
}

// MARK: - Collapsed capsule (~240 x 34)

struct CollapsedCapsule: View {
    @ObservedObject var loader: DataLoader
    @ObservedObject var state: HUDState

    private var summary: String {
        guard let channels = loader.widget?.channels, !channels.isEmpty else {
            return "AI 余量 · --"
        }
        let known = channels.compactMap { c -> (String, Double)? in
            guard let r = c.minRemaining else { return nil }
            return (shortName(c.id), r)
        }
        let scarce = known.sorted { $0.1 < $1.1 }.prefix(2)
        guard !scarce.isEmpty else { return "AI 余量 · --" }
        let parts = scarce.map { "\($0.0) \(Formatters.percent($0.1))" }
        return "AI 余量 · " + parts.joined(separator: " · ")
    }

    private func shortName(_ id: String) -> String {
        switch id {
        case "codex": return "Codex"
        case "agy-gemini": return "Gem"
        case "agy-claude": return "Claude"
        case "kimi": return "Kimi"
        case "alibabatokenplan": return "百炼"
        case "minimax": return "MM"
        case "workbuddy": return "WB"
        default: return id
        }
    }

    var body: some View {
        HStack(spacing: 6) {
            if loader.aoAvailable {
                Circle()
                    .fill(QuotaColors.watchdogColor(loader.ao?.watchdogState, online: loader.aoOnline))
                    .frame(width: 6, height: 6)
            }
            Text(summary)
                .font(.system(size: 11, weight: .medium).monospacedDigit())
                .lineLimit(1)
            Spacer(minLength: 2)
            Button(action: { state.onToggleCollapse() }) {
                Image(systemName: "chevron.down")
                    .font(.system(size: 10, weight: .medium))
                    .foregroundStyle(.secondary)
                    .frame(width: 16, height: 16)
                    .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .help("展开")
        }
        .padding(.horizontal, 12)
        .frame(width: 240, height: 34)
        .background(
            ZStack {
                VisualEffectBackground()
                HUDPalette.backingTint
            }
            .clipShape(RoundedRectangle(cornerRadius: 17, style: .continuous))
        )
        .overlay(
            RoundedRectangle(cornerRadius: 17, style: .continuous)
                .strokeBorder(Color.white.opacity(0.16), lineWidth: 0.5)
        )
    }
}
