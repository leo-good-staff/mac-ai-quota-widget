import SwiftUI
import AppKit
import Combine

// MARK: - Shared UI state (actions wired by the AppKit host)

enum HUDPage: Equatable {
    case overview, aoPacing, toolbox, totp, workbuddyAuth, daemonSettings, tool(UUID)
}

final class HUDState: ObservableObject {
    @Published var collapsed: Bool {
        didSet {
            if collapsed { leaveOverview() }
            defaults.set(collapsed, forKey: "aiqh.collapsed")
            if collapsed && activePage != .overview { activePage = .overview }
        }
    }
    @Published var activePage: HUDPage = .overview {
        didSet { if activePage != .overview { leaveOverview() } }
    }
    @Published var totpReturnPage: HUDPage = .overview
    @Published var restartsInProgress: Set<HUDRestartTarget> = []
    @Published var pinnedToDesktop: Bool {
        didSet { defaults.set(pinnedToDesktop, forKey: "aiqh.pinnedV2") }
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

    private var overviewSource: AnyCancellable?
    func observeOverview(_ loader: DataLoader) {
        overviewSource = loader.$widget.combineLatest(loader.$aoAvailable)
            .sink { [weak overview] widget, ao in
                overview?.receive(OverviewCards(widget, ao: ao).ids, loaded: widget != nil)
            }
    }

    let viewport = OverviewViewport()
    let overview: OverviewSession
    private let defaults: UserDefaults

    func leaveOverview() { overview.cancel() }

    init(defaults d: UserDefaults = .standard) {
        defaults = d
        overview = OverviewSession(defaults: d)
        self.collapsed = d.bool(forKey: "aiqh.collapsed")
        // v2 default: pinned to the desktop-icon level like a native widget;
        // tapping the pin switches to always-on-top floating.
        self.pinnedToDesktop = d.object(forKey: "aiqh.pinnedV2") as? Bool ?? true
    }
}

// MARK: - Colors

enum QuotaColors {
    static let green = Color(red: 0.20, green: 0.80, blue: 0.45)
    static let orange = Color(red: 0.95, green: 0.65, blue: 0.15)
    static let red = Color(red: 0.96, green: 0.38, blue: 0.34)

    static func alertColor(_ alert: ChannelAlert) -> Color { alert.isError ? red : orange }

    static func watchdogColor(_ state: String?, online: Bool) -> Color {
        guard online, let state else { return .gray }
        switch state {
        case "healthy": return green
        case "degraded", "warning", "busy": return orange
        default: return red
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

    private static func adaptive(light: UInt32, dark: UInt32) -> Color {
        PeriodColorStore.adaptive(light: light, dark: dark)
    }

    // Capsule period labels are independent of the remaining-quota scale.
    static let capsuleMonth = PeriodColorStore.builtInColor(forKey: "month")
    static let capsuleWeek = PeriodColorStore.builtInColor(forKey: "week")
    static let capsuleDay = PeriodColorStore.builtInColor(forKey: "day")
    static let capsuleHours = PeriodColorStore.builtInColor(forKey: "5h")

    // Small percentage text needs more contrast than the wider quota arcs.
    static let capsuleGreen = adaptive(light: 0x006535, dark: 0x53DE8A)
    static let capsuleOrange = adaptive(light: 0x924400, dark: 0xFFC056)
    static let capsuleRed = adaptive(light: 0xB12923, dark: 0xFF8980)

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
    var width: CGFloat = 356
    var inset = true
    func body(content: Content) -> some View {
        let shape = RoundedRectangle(cornerRadius: 22, style: .continuous)
        content
            .padding(inset ? EdgeInsets(top: 10, leading: 12, bottom: 10, trailing: 12) : EdgeInsets())
            .frame(width: width)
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
    var helpText: String? = nil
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
        .help(helpText ?? (isRefreshing ? "刷新中…" : "真实刷新全部渠道"))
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
    @StateObject var icons = ChannelIconStore()
    @StateObject var periodColors = PeriodColorStore()

    var body: some View {
        Group {
            if state.collapsed {
                CollapsedCapsule(loader: loader, state: state, icons: icons, periodColors: periodColors)
            } else if state.activePage == .workbuddyAuth {
                WorkBuddyAuthView(onBack: { state.activePage = .overview }, onRefresh: loader.refresh)
            } else if state.activePage == .aoPacing {
                AORoutingPacingView(loader: loader, state: state)
            } else if state.activePage == .toolbox {
                ToolboxView(
                    loader: loader,
                    model: toolboxModel,
                    overview: state.overview,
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
                .environment(\.channelIcons, icons)
                .modifier(ExpandedHUDSurface())
            } else if state.activePage == .daemonSettings {
                DaemonSettingsView(
                    model: daemonSettingsModel,
                    icons: icons,
                    periodColors: periodColors,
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
                ExpandedCard(loader: loader, state: state).environment(\.channelIcons, icons)
            }
        }
        .fixedSize()
        .contextMenu { HUDContextMenu(loader: loader, state: state) }
    }
}

struct HUDContextMenu: View {
    @ObservedObject var loader: DataLoader
    @ObservedObject var state: HUDState

    var body: some View {
        if state.activePage == .overview && !state.collapsed {
            OverviewContextMenu(session: state.overview)
        }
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

    @ObservedObject private var session: OverviewSession

    init(loader: DataLoader, state: HUDState) {
        self.loader = loader
        self.state = state
        self.session = state.overview
    }

    var body: some View {
        let plan = session.plan
        Group {
            if plan.scrollWhole {
                OverviewScroll(viewport: state.viewport, cursors: session.draggableFrames, size: plan.fullSize, inset: plan.bodyOrigin,
                               content: VStack(spacing: OverviewPlan.gap) {
                                   toolbar(plan)
                                   document(plan)
                               }.padding(.vertical, OverviewPlan.paddingY).padding(.horizontal, OverviewPlan.paddingX))
                    .frame(width: plan.size.width, height: plan.size.height)
            } else {
                VStack(spacing: OverviewPlan.gap) {
                    if plan.viewportWidth < plan.contentWidth {
                        OverviewToolbarScroll(viewport: state.viewport,
                                              size: CGSize(width: plan.contentWidth, height: plan.headerHeight),
                                              content: toolbar(plan))
                            .frame(width: plan.viewportWidth, height: plan.headerHeight)
                    } else {
                        toolbar(plan)
                    }
                    if plan.contentHeight > plan.bodyHeight || plan.viewportWidth < plan.contentWidth {
                        OverviewScroll(viewport: state.viewport, cursors: session.draggableFrames,
                                       size: CGSize(width: plan.contentWidth, height: plan.contentHeight),
                                       content: document(plan))
                            .frame(width: plan.viewportWidth, height: plan.bodyHeight)
                    } else {
                        document(plan)
                            .background(OverviewDocument(viewport: state.viewport, cursors: session.draggableFrames))
                            .frame(height: plan.bodyHeight, alignment: .top)
                    }
                }
            }
        }
        .modifier(ExpandedHUDSurface(width: plan.size.width, inset: !plan.scrollWhole))
    }

    private func toolbar(_ plan: OverviewPlan) -> some View {
        VStack(spacing: 4) {
            if let token = session.editID {
                OverviewToolbar(session: session, token: token).id(token).frame(height: 24)
            } else {
                header.frame(height: 18)
            }
            if let notice = session.notice {
                Text(notice).font(.caption).foregroundStyle(.orange).lineLimit(1).frame(height: 18)
            }
        }
        .frame(width: plan.contentWidth, height: plan.headerHeight)
    }

    private func document(_ plan: OverviewPlan) -> some View {
        let cards = OverviewCards(loader.widget, ao: loader.aoAvailable)
        return ZStack(alignment: .topLeading) {
            if plan.emptyMessage {
                Text("未检测到已配置的 AI 工具")
                    .font(.callout).frame(width: plan.contentWidth, height: OverviewPlan.messageHeight)
                    .background(Color.primary.opacity(0.05), in: RoundedRectangle(cornerRadius: 12))
            }
            ForEach(plan.headings) { heading in
                OverviewHeading(session: session, heading: heading)
                    .frame(width: heading.frame.width, height: heading.frame.height)
                    .position(x: heading.frame.midX, y: heading.frame.midY)
            }
            ForEach(plan.slots) { slot in
                OverviewCard(id: slot.id, pairedID: slot.pairedID, channels: cards.channels,
                             loader: loader, state: state, editing: session.editing)
                    .frame(width: slot.frame.width, height: slot.frame.height)
                    .overlay {
                        if session.editing {
                            RoundedRectangle(cornerRadius: 12)
                                .strokeBorder(Color.accentColor.opacity(0.45), lineWidth: 1)
                                .allowsHitTesting(false)
                        }
                    }
                    .position(x: slot.frame.midX, y: slot.frame.midY)
            }
            ForEach(plan.tails.filter(\.empty), id: \.group) { tail in
                Text("拖到此处").font(.caption).foregroundStyle(.secondary)
                    .frame(width: tail.frame.width, height: tail.frame.height)
                    .background(RoundedRectangle(cornerRadius: 9)
                        .strokeBorder(Color.secondary.opacity(0.5), style: StrokeStyle(dash: [4, 4])))
                    .position(x: tail.frame.midX, y: tail.frame.midY)
            }
            if let line = session.preview {
                Capsule().fill(Color.accentColor)
                    .frame(width: line.width, height: line.height)
                    .position(x: line.midX, y: line.midY)
                    .allowsHitTesting(false)
            }
        }
        .frame(width: plan.contentWidth, height: plan.contentHeight, alignment: .topLeading)
    }

    private var header: some View {
        HStack(spacing: 6) {
            HStack(spacing: 4) {
                if loader.aoAvailable {
                    Circle()
                        .fill(QuotaColors.watchdogColor(loader.ao?.watchdogState, online: loader.aoOnline))
                        .frame(width: 7, height: 7)
                }
                Text("AI 余量")
                    .font(.system(size: 13, weight: .semibold)).fixedSize()
                // 刷新进行中：时间戳位置换成等宽进度「刷新 3/6…」，结束后平滑切回时间戳
                if loader.manualRefreshing {
                    Text(RefreshStreamParser.progressText(done: loader.refreshDone, total: loader.refreshTotal))
                        .font(.system(size: 10, weight: .medium).monospacedDigit())
                        .lineLimit(1)
                        .fixedSize()
                        .foregroundStyle(HUDPalette.refreshAccent)
                        .transition(.opacity)
                } else {
                    let timestamp = ParserUtil.headerTimestamp(loader.widget?.generatedAt ?? loader.lastUpdated)
                    Text(session.plan.columns == 2 ? String(timestamp.suffix(8)) : timestamp)
                        .help(timestamp)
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
            }
            .lineLimit(1)
            .frame(maxWidth: .infinity, alignment: .leading)
            OverviewButton(label: "编辑布局", title: "编辑布局", help: "切换列数、分组、拖动排序") {
                if !state.collapsed && state.activePage == .overview { session.begin() }
            }
            .frame(width: 44, height: 18)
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

/// Use the unrounded reading for both the arc length and its color.
struct QuotaDisplay: Equatable {
    let remaining: Double?

    init(_ value: Double?) {
        remaining = value.flatMap { (0...100).contains($0) ? $0 : nil }
    }

    var fraction: CGFloat { (remaining ?? 0) / 100 }
    var isUnknown: Bool { remaining == nil }

    var color: Color {
        guard let r = remaining, r > 0 else { return .secondary }
        if r >= 50 { return QuotaColors.green }
        if r >= 20 { return QuotaColors.orange }
        return QuotaColors.red
    }

    var capsuleTextColor: Color {
        switch color {
        case QuotaColors.green: return HUDPalette.capsuleGreen
        case QuotaColors.orange: return HUDPalette.capsuleOrange
        case QuotaColors.red: return HUDPalette.capsuleRed
        default: return .primary
        }
    }

    var percent: String? {
        guard let r = remaining else { return nil }
        if r > 0 && r < 0.1 { return "<0.1%" }
        let rounded = r.rounded()
        // Preserve precision when whole-percent rounding would cross a boundary.
        if r < rounded && [20, 50, 100].contains(rounded) {
            if (r * 10).rounded() >= rounded * 10 { return "<\(Int(rounded))%" }
            return String(format: "%.1f%%", r)
        }
        if r < 10 && r != rounded { return String(format: "%.1f%%", r) }
        return "\(Int(rounded))%"
    }
}

struct QuotaArc: View {
    let reading: QuotaDisplay
    let sweep: CGFloat
    let line: CGFloat
    var tint: Color? = nil

    var body: some View {
        ZStack {
            Circle().trim(from: 0, to: sweep)
                .stroke(Color.primary.opacity(reading.isUnknown ? 0.35 : 0.20),
                        style: StrokeStyle(lineWidth: line, lineCap: reading.isUnknown ? .butt : .round,
                                           dash: reading.isUnknown ? [line, line] : []))
            if reading.fraction > 0 {
                Circle().trim(from: 0, to: sweep * reading.fraction)
                    .stroke(tint ?? reading.color, style: StrokeStyle(lineWidth: line, lineCap: .round))
            }
        }
    }
}

private struct ChannelIconsKey: EnvironmentKey {
    static let defaultValue: ChannelIconStore? = nil
}

extension EnvironmentValues {
    var channelIcons: ChannelIconStore? {
        get { self[ChannelIconsKey.self] }
        set { self[ChannelIconsKey.self] = newValue }
    }
}

/// Keep the title and dials anchored even when the reset or credits line is absent.
private struct QuotaCard<Trailing: View, Dials: View>: View {
    let title: String
    var credits: String? = nil
    var channel: ChannelQuota? = nil
    var merged = false
    @Environment(\.channelIcons) var icons
    @ViewBuilder let trailing: () -> Trailing
    @ViewBuilder let dials: () -> Dials

    var body: some View {
        VStack(spacing: 0) {
            HStack(spacing: 3) {
                if let icons, let channel {
                    ChannelIcon(channelID: merged ? "antigravity" : channel.id, icons: icons,
                                defaultIcon: merged ? nil : channel.defaultIcon, size: 12)
                }
                Text(title)
                    .font(.system(size: 10.5, weight: .semibold))
                    .minimumScaleFactor(0.75)
                    .layoutPriority(1)
                Spacer(minLength: 0)
                trailing()
            }
            .frame(height: 16)
            dials()
                .padding(.top, 2)
            if let credits {
                Text(credits)
                    .foregroundStyle(HUDPalette.credits)
                    .frame(height: 11)
            }
        }
        .lineLimit(1)
        .font(.system(size: 8.5).monospacedDigit())
        .padding(.horizontal, 9)
        .padding(.top, 6)
        .frame(maxWidth: .infinity, minHeight: OverviewPlan.card.height,
               maxHeight: OverviewPlan.card.height, alignment: .top)
        .background(Color.primary.opacity(0.05))
        .clipShape(RoundedRectangle(cornerRadius: 12, style: .continuous))
    }
}

/// 270° bottom-open gauge. Three 44pt dials with two 6pt gaps fit the 144pt content width.
struct GaugeView: View {
    let remaining: Double?   // nil = unknown ("--")
    let period: String       // 周 / 5h / 月 / AO
    var caption: Text? = nil
    var compact = false

    var body: some View {
        let reading = QuotaDisplay(remaining)
        VStack(spacing: 1) {
            ZStack {
                QuotaArc(reading: reading, sweep: 0.75, line: 4)
                    .rotationEffect(.degrees(135))
                Text(reading.percent ?? "--")
                    .font(.system(size: compact ? 9.5 : 10.5, weight: .bold).monospacedDigit())
                    .foregroundStyle(reading.isUnknown ? Color.secondary : .primary)
                    .offset(y: -3)
                Text(period)
                    .font(.system(size: 8, weight: .medium).monospacedDigit())
                    .foregroundStyle(.secondary)
                    .offset(y: compact ? 12 : 14)
            }
            .frame(width: compact ? 40 : 44, height: compact ? 40 : 44)
            caption
        }
        .frame(height: compact ? 52 : 55, alignment: .top) // Reserve the reset line even without a caption.
    }
}

/// A single channel or two Antigravity channels sharing a header.
struct ProviderCard: View {
    let channel: ChannelQuota
    var subTextOverride: String?
    var tooltipOverride: String?
    var isRefreshing: Bool = false
    var alert: ChannelAlert? = nil
    var account: OverviewAccount?
    var paired: OverviewCards.Reading?
    var pairedAccount: OverviewAccount?
    var onCycle: ((Int) -> Void)?
    @Environment(\.channelIcons) private var icons

    private var subText: String? { subTextOverride ?? channel.subText }
    private var separateAccounts: Bool {
        guard let paired else { return false }
        return paired.channel.selectedKey != channel.selectedKey
    }
    private var title: String {
        let name = paired == nil ? channel.name : "Antigravity"
        guard !separateAccounts, let label = account?.compactAccountLabel(maxPrefix: paired == nil ? 8 : 12)
        else { return name }
        return "\(name) · \(label)"
    }

    private var tooltip: String? {
        let parts = [account?.email, separateAccounts ? pairedAccount?.email : nil,
                     tooltipOverride ?? channel.detailTooltip, paired?.channel.detailTooltip, paired?.alert?.detail]
        return ChannelAlert.mergedTooltip(base: parts.compactMap { $0 }.joined(separator: "\n"), detail: alert?.detail)
    }

    var body: some View {
        if let help = tooltip {
            cardContent.help(help)
        } else {
            cardContent
        }
    }

    private var cardContent: some View {
        QuotaCard(title: title, credits: paired == nil && channel.gauges.count <= 1 ? subText : nil,
                  channel: channel, merged: paired != nil) {
            if isRefreshing {
                BreathingDot()
                    .transition(.identity)
            } else if let alert = alert ?? paired?.alert {
                let compact = paired == nil && (account?.count ?? 0) > 1 && onCycle != nil
                Text(compact ? "!" : alert.badge)
                    .font(.system(size: 8.5, weight: .medium))
                    .foregroundStyle(QuotaColors.alertColor(alert))
                    .fixedSize()
                    .padding(.horizontal, 4)
                    .padding(.vertical, 1)
                    .background(QuotaColors.alertColor(alert).opacity(0.13), in: Capsule())
                    .help(alert.detail)
            }
            if let account, account.count > 1, let onCycle {
                AccountSwitcher(account: account, cycle: onCycle)
            }
        } dials: {
            if let paired {
                HStack(spacing: 0) {
                    column(channel, account: account, alert: alert)
                    Rectangle().fill(Color.primary.opacity(0.08)).frame(width: 1, height: 62)
                    column(paired.channel, account: pairedAccount, alert: paired.alert)
                }
            } else {
                ProviderDials(channel: channel, alert: alert)
            }
        }
        .opacity(paired == nil && channel.isStale ? 0.45 : 1)
    }

    private func column(_ card: ChannelQuota, account: OverviewAccount?, alert: ChannelAlert?) -> some View {
        VStack(spacing: 2) {
            HStack(spacing: 3) {
                if let icons {
                    ChannelIcon(channelID: card.id, icons: icons, defaultIcon: card.defaultIcon, size: 10)
                }
                Text(card.name)
                if separateAccounts, let label = account?.compactAccountLabel(maxPrefix: 8) {
                    Text("· " + label)
                }
            }
            .font(.system(size: 9, weight: .semibold))
            .frame(height: 12)
            ProviderDials(channel: card, alert: alert, compact: true)
        }
        .frame(maxWidth: .infinity)
        .opacity(card.isStale ? 0.45 : 1)
    }
}

private struct ProviderDials: View {
    let channel: ChannelQuota
    let alert: ChannelAlert?
    var compact = false

    var body: some View {
        if channel.gauges.isEmpty && (channel.hasAccountMenu || channel.selectedKey != nil || compact) {
            Text(channel.accountIssue ?? alert?.detail ?? "暂无额度窗口")
                .foregroundStyle(.secondary).frame(height: compact ? 52 : 55)
        } else if channel.gauges.count > 3 {
            ScrollView(.horizontal, showsIndicators: false) { dials }
                .frame(width: 144, height: compact ? 52 : 55)
        } else {
            dials
        }
    }

    private var dials: some View {
        HStack(spacing: channel.gauges.count >= 3 ? 6 : 10) {
            ForEach(Array(channel.gauges.enumerated()), id: \.offset) { _, g in
                GaugeView(remaining: g.remaining, period: g.period,
                          caption: g.resetText.map { Text($0).foregroundColor(resetColor(g.resetStyle)) },
                          compact: compact)
            }
        }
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
    var showsDisclosure: Bool = true

    private var remaining: Double? { loader.ao?.nextModelRemaining }
    private var online: Bool { loader.aoOnline }

    private var modelName: String {
        guard online else { return "--" }
        return loader.ao?.nextModel ?? "--"
    }

    var body: some View {
        QuotaCard(title: "AO 路由") {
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
            if showsDisclosure {
                Image(systemName: "chevron.right")
                    .font(.system(size: 8, weight: .medium))
                    .foregroundStyle(.tertiary)
            }
        } dials: {
            let status = RolePoolFormatter.watchdogLabels(snapshot: loader.ao).card
            GaugeView(remaining: online ? remaining : nil, period: "AO",
                      caption: status.map {
                          Text($0).fontWeight(.semibold).foregroundColor(loader.ao == nil ? .secondary : .orange)
                      })
        }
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
                    Text([candidate.shortName, candidate.accountLabel].compactMap { $0 }.joined(separator: " · "))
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
        if let label = candidate.accountLabel { parts.append(label) }
        if let effort = RolePoolFormatter.effortTag(for: candidate) { parts.append(effort) }
        if let ch = candidate.channel, !ch.isEmpty {
            parts.append(ch)
        }
        if let pacing = candidate.pacing {
            let days = pacing.daysLeft.map { String(format: "%.1f 天", $0) } ?? "未知"
            parts.append("剩余 \(days)")
            if let rho = pacing.rho {
                var runway = String(format: "跑道比 ρ=%.2f · 配速 ×%.2f", rho, pacing.mult ?? 1.0)
                if let burst = pacing.burstMult, burst < 1.0 {
                    runway += String(format: " · 5h ×%.2f", burst)
                }
                parts.append(runway)
            } else {
                let delta = String(format: "%+.2f", pacing.scoreDelta)
                parts.append("分数调整 \(delta)")
            }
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

// MARK: - Collapsed capsule

struct CollapsedCapsule: View {
    @ObservedObject var loader: DataLoader
    @ObservedObject var state: HUDState
    let icons: ChannelIconStore
    var periodColors = PeriodColorStore()

    var body: some View {
        HStack(spacing: 4) {
            if loader.aoAvailable {
                Circle()
                    .fill(QuotaColors.watchdogColor(loader.ao?.watchdogState, online: loader.aoOnline))
                    .frame(width: 6, height: 6)
                    .help(RolePoolFormatter.watchdogLabels(snapshot: loader.aoOnline ? loader.ao : nil).detail)
            }
            CapsuleRings(loader: loader, overview: state.overview, icons: icons, periodColors: periodColors, state: state)
            Spacer(minLength: 2)
            SpinningRefreshButton(isRefreshing: loader.manualRefreshing) { state.onRefresh() }
                .accessibilityLabel("刷新全部渠道")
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
        .padding(.vertical, CapsuleLayout.padding)
        .frame(width: CapsuleLayout.size.width)
        .frame(minHeight: HUDWindowLayout.collapsedSize.height)
        .background {
            GeometryReader { proxy in
                Color.clear.onChange(of: proxy.size.height, initial: true) { _, _ in state.onLayoutChange() }
            }
        }
        .background(
            ZStack {
                VisualEffectBackground()
                HUDPalette.backingTint
            }
            .clipShape(RoundedRectangle(cornerRadius: CapsuleLayout.radius, style: .continuous))
        )
        .overlay(
            RoundedRectangle(cornerRadius: CapsuleLayout.radius, style: .continuous)
                .strokeBorder(Color.white.opacity(0.16), lineWidth: 0.5)
        )
    }
}
