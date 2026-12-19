import AppKit
import SwiftUI
import Combine

@main
enum AIQuotaHUDMain {
    static func main() {
        let app = NSApplication.shared
        app.setActivationPolicy(.accessory) // no Dock icon or application menu (LSUIElement)
        app.delegate = AppDelegate.shared   // NSApplication.delegate is weak: keep a strong ref
        app.run()
    }
}

final class AppDelegate: NSObject, NSApplicationDelegate {
    static let shared = AppDelegate()

    private var panel: NSPanel!
    private var hostingView: DraggableHostingView<HUDRootView>!
    private var statusItem: NSStatusItem?
    private let loader = DataLoader()
    private let state = HUDState()
    private let toolboxModel = ToolboxModel()
    private let daemonSettingsModel = DaemonSettingsModel()
    private let totpModel = MainActor.assumeIsolated {
        TOTPModel(store: CachingTOTPAccountStore(wrapping: AccountStore()))
    }
    private var cancellables = Set<AnyCancellable>()

    private static let windowVisibleKey = "aiqh.windowVisible"
    private static let statusItemAutosaveName = "ai-quota-hud"
    private static let preferredPosKey = "NSStatusItem Preferred Position ai-quota-hud"
    private static let legacyPreferredPosKey = "NSStatusItem Preferred Position Item-0"

    /// Sits above desktop file icons, below all normal app windows (like a native widget).
    private static let desktopLevel = NSWindow.Level(rawValue: Int(CGWindowLevelForKey(.desktopIconWindow)) + 1)

    static let expandedWidth: CGFloat = 356

    func applicationDidFinishLaunching(_ notification: Notification) {
        NSApp.setActivationPolicy(.accessory)

        installEditMenu()
        state.onRefresh = { [weak self] in self?.loader.refreshNow() }
        state.onToggleAutoRefresh = { [weak self] in
            guard let self else { return }
            self.loader.setAutoRefresh(!self.loader.autoRefreshEnabled)
        }
        state.onTogglePacing = { [weak self] enabled in self?.loader.setPacingEnabled(enabled) }
        state.onToggleSurplusBoost = { [weak self] enabled in self?.loader.setSurplusBoostEnabled(enabled) }
        state.onOpenPacingConfig = { [weak self] in self?.openPacingConfig() }
        state.onOpenTUI = { Self.openTUI() }
        state.onOpenToolbox = { [weak self] in
            guard let self else { return }
            self.state.collapsed = false
            self.state.activePage = .toolbox
            if !self.panel.isVisible { self.snapBelowStatusItem() }
        }
        state.onOpenTOTP = { [weak self] in
            guard let self else { return }
            self.state.collapsed = false
            self.state.totpReturnPage = (self.state.activePage == .toolbox) ? .toolbox : .overview
            self.state.activePage = .totp
            if !self.panel.isVisible { self.snapBelowStatusItem() }
        }
        state.onOpenDaemonSettings = { [weak self] in
            guard let self else { return }
            self.state.collapsed = false
            self.daemonSettingsModel.reload(registry: self.loader.widget?.providerRegistry)
            self.state.activePage = .daemonSettings
            if !self.panel.isVisible { self.snapBelowStatusItem() }
        }
        state.clampedWebToolSize = { [weak self] raw in
            HUDWindowLayout.clampedWebToolSize(raw, visibleFrame: self?.activeScreen()?.visibleFrame)
        }
        state.onLayoutChange = { [weak self] in
            DispatchQueue.main.async {
                guard let self, self.state.collapsed || self.state.activePage != .overview else { return }
                let animated: Bool
                if case .tool = self.state.activePage { animated = true } else { animated = false }
                self.resizeToFit(animated: animated)
            }
        }
        state.onTogglePin = { [weak self] in self?.state.pinnedToDesktop.toggle() }
        state.onToggleCollapse = { [weak self] in self?.state.collapsed.toggle() }
        state.onConnectWorkBuddy = { [weak self] in
            guard let self else { return }
            self.state.collapsed = false
            self.state.activePage = .workbuddyAuth
            if !self.panel.isVisible { self.snapBelowStatusItem() }
        }
        state.onRestartDaemon = { [weak self] in self?.restart(.daemon) }
        state.onRestartBridge = { [weak self] in self?.restart(.bridge) }
        state.onSnapToMenuBar = { [weak self] in self?.snapBelowStatusItem() }
        state.onResetPosition = { [weak self] in self?.resetToDefault() }
        state.onHideWindow = { [weak self] in self?.hideWindow() }
        state.onQuit = { NSApp.terminate(nil) }

        // retire pre-v2 position keys so the new default location takes effect
        let d = UserDefaults.standard
        d.removeObject(forKey: "aiqh.pos.x")
        d.removeObject(forKey: "aiqh.pos.y")

        state.observeOverview(loader)
        state.overview.onLayout = { [weak self] in self?.scheduleOverviewLayout() }
        let rootView = HUDRootView(
            loader: loader,
            state: state,
            toolboxModel: toolboxModel,
            totpModel: totpModel,
            daemonSettingsModel: daemonSettingsModel
        )
        let hostingView = DraggableHostingView(rootView: rootView)
        self.hostingView = hostingView

        let panel = HUDPanel(
            contentRect: NSRect(x: 0, y: 0, width: Self.expandedWidth, height: 340),
            styleMask: [.borderless, .nonactivatingPanel],
            backing: .buffered,
            defer: false
        )
        panel.becomesKeyOnlyIfNeeded = true
        panel.isOpaque = false
        panel.backgroundColor = .clear
        panel.hasShadow = true
        panel.isMovableByWindowBackground = true
        panel.collectionBehavior = [.canJoinAllSpaces, .stationary, .ignoresCycle, .fullScreenAuxiliary]
        panel.hidesOnDeactivate = false
        panel.isReleasedWhenClosed = false
        panel.contentView = hostingView
        OverviewInput(session: state.overview, viewport: state.viewport).attach(to: panel)
        self.panel = panel
        panel.delegate = self

        applyLevel()
        restorePositionOrDefault()

        state.$collapsed
            .combineLatest(state.$activePage)
            .dropFirst()
            .receive(on: RunLoop.main)
            .sink { [weak self] _, page in
                guard let self else { return }
                if page == .aoPacing { self.loader.loadAOSnapshot() }
                if page == .toolbox { self.toolboxModel.reload() }
                let interactive: Bool
                switch page {
                case .tool, .workbuddyAuth: interactive = true
                default: interactive = false
                }
                self.panel.becomesKeyOnlyIfNeeded = !interactive && !self.state.overview.editing
                self.resizeToFit(animated: true)
                if interactive { self.panel.makeKey() }
            }
            .store(in: &cancellables)
        loader.$aoAvailable.removeDuplicates()
            .receive(on: RunLoop.main)
            .sink { [weak self] available in
                guard let self else { return }
                if !available && self.state.activePage == .aoPacing { self.state.activePage = .overview }
            }
            .store(in: &cancellables)
        loader.$ao.combineLatest(loader.$aoOnline, loader.$pacingConfigError)
            .map { snapshot, online, error in
                let roleCounts = online ? (snapshot?.rotationRoles.values.map(\.candidates.count) ?? []) : []
                return (online ? snapshot?.candidates.count ?? 0 : 0,
                        roleCounts.reduce(0, +),
                        online && snapshot?.previewModels.isEmpty == false,
                        error != nil)
            }
            .removeDuplicates(by: ==)
            .dropFirst()
            .receive(on: RunLoop.main)
            .sink { [weak self] _ in
                guard let self, self.state.activePage == .aoPacing else { return }
                self.resizeToFit(animated: true)
            }
            .store(in: &cancellables)
        state.$pinnedToDesktop
            .dropFirst()
            .receive(on: RunLoop.main)
            .sink { [weak self] _ in self?.applyLevel() }
            .store(in: &cancellables)

        setupStatusItem()
        toolboxModel.reload()
        loader.start()
        if d.object(forKey: Self.windowVisibleKey) as? Bool ?? true {
            panel.orderFrontRegardless()
        }
    }

    func applicationWillTerminate(_ notification: Notification) {
        state.leaveOverview()
        loader.stop()
    }

    private func hideWindow() {
        state.leaveOverview()
        panel.orderOut(nil)
        switch state.activePage {
        case .totp, .toolbox, .tool, .workbuddyAuth, .daemonSettings:
            state.activePage = .overview
        case .overview, .aoPacing:
            break
        }
        UserDefaults.standard.set(false, forKey: Self.windowVisibleKey)
    }

    private func toggleWindowVisibility() {
        if panel.isVisible {
            hideWindow()
        } else {
            snapBelowStatusItem()
        }
    }

    private func snapBelowStatusItem() {
        state.pinnedToDesktop = false
        panel.level = .floating
        positionBelowStatusItem()
        panel.orderFrontRegardless()
        UserDefaults.standard.set(true, forKey: Self.windowVisibleKey)
    }

    private func positionBelowStatusItem() {
        state.overview.interrupt()
        let button = statusItem?.button
        let rect = button.flatMap { item in
            item.window?.convertToScreen(item.convert(item.bounds, to: nil))
        }
        targetScreen = button?.window?.screen
            ?? NSScreen.screens.first(where: { $0.frame.intersects(rect ?? .null) })
            ?? activeScreen()
        guard let screen = activeScreen() else { return }
        let safe = safeRect(screen)
        resizeToFit(animated: false)
        let size = panel.frame.size
        let fallback = CGRect(x: safe.maxX - size.width / 2 - 12, y: safe.maxY, width: 0, height: 0)
        let origin = MenuBarAnchorLayout.originBelowStatusItem(
            buttonScreenFrame: rect.flatMap { $0.isEmpty ? nil : $0 } ?? fallback,
            panelSize: size, visibleFrame: safe
        )
        position.top = CGPoint(x: origin.x, y: origin.y + size.height)
        resizeToFit(animated: false)
        recordPosition()
    }

    // MARK: - Menu bar

    private func installEditMenu() {
        let main = NSMenu()
        let appMenu = NSMenu(title: "AIQuotaHUD")
        main.addItem(withTitle: appMenu.title, action: nil, keyEquivalent: "").submenu = appMenu
        let edit = NSMenu(title: "编辑")
        main.addItem(withTitle: edit.title, action: nil, keyEquivalent: "").submenu = edit
        edit.addItem(withTitle: "撤销", action: Selector(("undo:")), keyEquivalent: "z")
        edit.addItem(.separator())
        edit.addItem(withTitle: "剪切", action: #selector(NSText.cut(_:)), keyEquivalent: "x")
        edit.addItem(withTitle: "复制", action: #selector(NSText.copy(_:)), keyEquivalent: "c")
        edit.addItem(withTitle: "粘贴", action: #selector(NSText.paste(_:)), keyEquivalent: "v")
        edit.addItem(withTitle: "全选", action: #selector(NSText.selectAll(_:)), keyEquivalent: "a")
        NSApp.mainMenu = main
    }

    private func setupStatusItem() {
        let d = UserDefaults.standard
        if d.object(forKey: Self.preferredPosKey) == nil {
            if let legacy = d.object(forKey: Self.legacyPreferredPosKey) {
                d.set(legacy, forKey: Self.preferredPosKey)
            } else {
                d.set(390.0, forKey: Self.preferredPosKey)
            }
        }
        let item = NSStatusBar.system.statusItem(withLength: NSStatusItem.squareLength)
        item.autosaveName = Self.statusItemAutosaveName
        statusItem = item
        guard let button = item.button else { return }
        button.imagePosition = .imageOnly
        button.target = self
        button.action = #selector(handleStatusItemClick(_:))
        button.sendAction(on: [.leftMouseUp, .rightMouseUp])

        let minimum = loader.$widget.map { $0?.channels.compactMap(\.minRemaining).min() }
        let status = Publishers.CombineLatest4(loader.$manualRefreshing, loader.$autoRefreshEnabled,
                                               loader.$aoAvailable.combineLatest(loader.$aoOnline).map { !$0 || $1 }, minimum)
        let progress = loader.$refreshDone.combineLatest(loader.$refreshTotal)
        status.combineLatest(progress)
            .map { status, progress in
                StatusIconChoice(manualRefreshing: status.0, autoRefreshEnabled: status.1,
                                 aoOnline: status.2, minRemaining: status.3,
                                 refreshDone: progress.0, refreshTotal: progress.1)
            }
            .removeDuplicates()
            .sink { [weak button] choice in
                guard let button else { return }
                let icon = choice.symbolNames.lazy.compactMap {
                    NSImage(systemSymbolName: $0, accessibilityDescription: nil)
                }.first ?? NSImage(named: NSImage.actionTemplateName)
                icon?.isTemplate = true
                button.image = icon
                button.toolTip = choice.summary
                button.setAccessibilityLabel(choice.summary)
            }
            .store(in: &cancellables)
    }

    @objc private func handleStatusItemClick(_ button: NSStatusBarButton) {
        let event = NSApp.currentEvent
        if event?.type == .rightMouseUp || event?.modifierFlags.contains(.control) == true {
            guard let statusItem else { return }
            statusItem.menu = makeStatusMenu()
            defer { statusItem.menu = nil }
            button.performClick(nil)
        } else {
            toggleWindowVisibility()
        }
    }

    private func makeStatusMenu() -> NSMenu {
        let choice = StatusIconChoice(manualRefreshing: loader.manualRefreshing,
                                     autoRefreshEnabled: loader.autoRefreshEnabled,
                                     aoOnline: !loader.aoAvailable || loader.aoOnline,
                                     minRemaining: loader.widget?.channels.compactMap(\.minRemaining).min(),
                                     refreshDone: loader.refreshDone, refreshTotal: loader.refreshTotal)
        let menu = NSMenu()
        menu.autoenablesItems = false
        let headline = NSMenuItem(title: choice.summary, action: nil, keyEquivalent: "")
        headline.isEnabled = false
        menu.addItem(headline)
        menu.addItem(.separator())

        func add(_ title: String, enabled: Bool = true, action: @escaping () -> Void) {
            let item = NSMenuItem(title: title, action: #selector(runStatusMenuAction(_:)), keyEquivalent: "")
            item.target = self
            item.isEnabled = enabled
            item.representedObject = action
            menu.addItem(item)
        }

        add(panel.isVisible ? "隐藏余量窗口" : "显示余量窗口") { [weak self] in self?.toggleWindowVisibility() }
        add(state.pinnedToDesktop ? "始终置顶" : "贴到桌面层", action: state.onTogglePin)
        add(state.collapsed ? "展开卡片" : "折叠为胶囊", action: state.onToggleCollapse)
        menu.addItem(.separator())
        add(choice.refreshTitle, enabled: !loader.manualRefreshing, action: state.onRefresh)
        add(loader.autoRefreshEnabled ? "暂停自动刷新" : "开启自动刷新",
            enabled: !loader.togglingAutoRefresh, action: state.onToggleAutoRefresh)
        add("在终端打开 TUI", action: state.onOpenTUI)
        add("工具箱", action: state.onOpenToolbox)
        add("2FA 验证码", action: state.onOpenTOTP)
        add("采集设置…", action: state.onOpenDaemonSettings)
        menu.addItem(.separator())
        add("贴靠菜单栏下方", action: state.onSnapToMenuBar)
        add("重置到左上角", action: state.onResetPosition)
        add("连接 WorkBuddy", action: state.onConnectWorkBuddy)
        add(HUDRestartTarget.daemon.title, enabled: !state.restartsInProgress.contains(.daemon),
            action: state.onRestartDaemon)
        if loader.aoAvailable {
            add(HUDRestartTarget.bridge.title, enabled: !state.restartsInProgress.contains(.bridge),
                action: state.onRestartBridge)
        }
        menu.addItem(.separator())
        add("退出 AIQuotaHUD", action: state.onQuit)
        return menu
    }

    @objc private func runStatusMenuAction(_ item: NSMenuItem) {
        (item.representedObject as? () -> Void)?()
    }

    // MARK: - Window level (desktop-icon level <-> always-on-top floating)

    private func applyLevel() {
        panel.level = state.pinnedToDesktop ? Self.desktopLevel : .floating
    }

    // MARK: - Screen selection and placement

    private var position = HUDWindowPosition(defaults: .standard)
    private var targetScreen: NSScreen?
    private var layoutQueued = false
    private var settingFrame = false
    private var trackingMove = false
    private var movedWindow = false

    private func activeScreen() -> NSScreen? {
        if let targetScreen, NSScreen.screens.contains(targetScreen) { return targetScreen }
        return NSScreen.main ?? NSScreen.screens.first
    }

    private func safeRect(_ screen: NSScreen) -> CGRect {
        let insets = screen.safeAreaInsets
        let frame = screen.frame
        let safe = CGRect(x: frame.minX + insets.left, y: frame.minY + insets.bottom,
                          width: frame.width - insets.left - insets.right,
                          height: frame.height - insets.top - insets.bottom)
        let r = screen.visibleFrame.intersection(safe)
        return CGRect(x: ceil(r.minX), y: ceil(r.minY),
                      width: floor(r.maxX) - ceil(r.minX), height: floor(r.maxY) - ceil(r.minY))
    }

    private func restorePositionOrDefault() {
        if let point = position.legacy ?? position.top {
            targetScreen = NSScreen.screens.first(where: { $0.frame.contains(point) })
                ?? NSScreen.screens.first(where: { $0.frame.insetBy(dx: -40, dy: -40).contains(point) })
            if targetScreen == nil { position = HUDWindowPosition() }
        }
        targetScreen = activeScreen()
        resizeToFit(animated: false)
    }

    private func resetToDefault() {
        state.overview.interrupt()
        targetScreen = NSScreen.main
        position = HUDWindowPosition()
        resizeToFit(animated: false)
        recordPosition()
    }

    private func recordPosition() {
        position.top = CGPoint(x: panel.frame.minX, y: panel.frame.maxY)
        position.persist(panel.frame, defaults: .standard)
    }

    // willMove is the beginning of an AppKit window drag, not an arbitrary didMove.
    // performDrag may consume mouse-up, so also check the button after tracking.
    func windowWillMove(_ notification: Notification) {
        guard !settingFrame, !trackingMove, !state.overview.editing,
              NSEvent.pressedMouseButtons & 1 != 0 else { return }
        trackingMove = true
        movedWindow = false
        waitForMoveEnd()
    }

    func windowDidMove(_ notification: Notification) {
        if trackingMove && !settingFrame { movedWindow = true }
    }

    private func waitForMoveEnd() {
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.05) { [weak self] in
            guard let self, self.trackingMove else { return }
            if NSEvent.pressedMouseButtons & 1 != 0 { self.waitForMoveEnd(); return }
            self.trackingMove = false
            if self.movedWindow {
                self.targetScreen = self.panel.screen ?? NSScreen.main
                self.position.top = CGPoint(x: self.panel.frame.minX, y: self.panel.frame.maxY)
            }
            self.resizeToFit(animated: false)
            if self.movedWindow { self.recordPosition() }
        }
    }

    func applicationDidChangeScreenParameters(_ notification: Notification) {
        state.overview.interrupt()
        targetScreen = activeScreen()
        resizeToFit(animated: false)
    }

    func windowDidChangeScreen(_ notification: Notification) {
        guard !settingFrame, !trackingMove, let screen = panel?.screen, screen != targetScreen else { return }
        state.overview.interrupt()
        targetScreen = screen
        resizeToFit(animated: false)
    }

    private func scheduleOverviewLayout() {
        guard !layoutQueued else { return }
        layoutQueued = true
        DispatchQueue.main.async { [weak self] in
            guard let self else { return }
            self.layoutQueued = false
            guard self.state.activePage == .overview && !self.state.collapsed else { return }
            self.resizeToFit(animated: false)
        }
    }

    private func resizeToFit(animated: Bool) {
        guard !trackingMove, !state.overview.pressed, let screen = activeScreen() else { return }
        let safe = safeRect(screen)
        state.overview.setSafe(safe)
        let target: CGSize
        if state.collapsed {
            target = hostingView.fittingSize
            if position.top == nil, let origin = position.legacy {
                position.top = CGPoint(x: origin.x, y: origin.y + HUDWindowLayout.collapsedSize.height)
            }
        } else if state.activePage == .overview {
            target = state.overview.plan.size
        } else if state.activePage == .workbuddyAuth {
            target = NSSize(width: 520, height: 640)
        } else if case .tool(let id) = state.activePage {
            let raw = toolboxModel.tool(for: id)?.size.cgSize ?? WebToolSize.standard.cgSize
            target = HUDWindowLayout.clampedWebToolSize(raw, visibleFrame: screen.visibleFrame)
        } else {
            panel.layoutIfNeeded()
            hostingView.layoutSubtreeIfNeeded()
            target = NSSize(width: Self.expandedWidth, height: max(hostingView.fittingSize.height, 120))
        }
        let frame = position.frame(size: target, safe: safe)
        if position.top == nil, let origin = position.legacy, state.overview.loaded,
           !state.collapsed && state.activePage == .overview {
            position.top = CGPoint(x: origin.x, y: origin.y + target.height)
        }
        if frame != panel.frame {
            settingFrame = true
            panel.setFrame(frame, display: true, animate: animated && state.activePage != .overview)
            settingFrame = false
        }
    }

    private func openPacingConfig() {
        let url = loader.pacingConfigURL
        do {
            if !FileManager.default.fileExists(atPath: url.path) {
                try PacingConfigStore.updateToggle(at: url, enabled: nil, surplusBoostEnabled: nil)
            }
            if !NSWorkspace.shared.open(url) {
                throw CocoaError(.fileReadUnknown, userInfo: [NSURLErrorKey: url])
            }
        } catch {
            NSApp.presentError(error)
        }
    }

    // MARK: - Service restarts

    private func restart(_ target: HUDRestartTarget) {
        guard !state.restartsInProgress.contains(target) else { return }
        state.restartsInProgress.insert(target)
        DispatchQueue.global(qos: .userInitiated).async { [weak self] in
            let delay = target.perform(uid: getuid(), run: HUDRestartTarget.runCommand,
                                       wait: Thread.sleep(forTimeInterval:))
            DispatchQueue.main.asyncAfter(deadline: .now() + delay) { [weak self] in
                guard let self else { return }
                self.loader.refresh()
                self.state.restartsInProgress.remove(target)
            }
        }
    }

    // MARK: - Open TUI in Terminal

    private static func openTUI() {
        let home = FileManager.default.homeDirectoryForCurrentUser.path
        let tuiPath = (home as NSString).appendingPathComponent(".local/bin/ai-quota-tui")
        let escapedShellPath = tuiPath.replacingOccurrences(of: "'", with: "'\\''")
        let shellCmd = "clear && '\(escapedShellPath)'"

        let envTerminal = ProcessInfo.processInfo.environment["AI_QUOTA_TUI_TERMINAL"]?
            .trimmingCharacters(in: .whitespacesAndNewlines)
        let terminalApp = (envTerminal?.isEmpty == false) ? envTerminal! : "Terminal"

        let asEscapedCmd = shellCmd
            .replacingOccurrences(of: "\\", with: "\\\\")
            .replacingOccurrences(of: "\"", with: "\\\"")
        let asEscapedApp = terminalApp
            .replacingOccurrences(of: "\\", with: "\\\\")
            .replacingOccurrences(of: "\"", with: "\\\"")

        let script: String
        if terminalApp.caseInsensitiveCompare("iTerm") == .orderedSame
            || terminalApp.caseInsensitiveCompare("iTerm2") == .orderedSame {
            script = """
            tell application "\(asEscapedApp)"
                activate
                try
                    create window with default profile command "\(asEscapedCmd)"
                on error
                    tell current window
                        create tab with default profile command "\(asEscapedCmd)"
                    end tell
                end try
            end tell
            """
        } else {
            script = """
            tell application "\(asEscapedApp)"
                activate
                do script "\(asEscapedCmd)"
                try
                    set number of columns of front window to 108
                    set number of rows of front window to 34
                end try
            end tell
            """
        }

        DispatchQueue.global(qos: .userInitiated).async {
            let proc = Process()
            proc.executableURL = URL(fileURLWithPath: "/usr/bin/osascript")
            proc.arguments = ["-e", script]
            proc.standardInput = FileHandle.nullDevice
            proc.standardOutput = FileHandle.nullDevice
            proc.standardError = FileHandle.nullDevice
            try? proc.run()
            proc.waitUntilExit()
        }
    }
}

extension AppDelegate: NSWindowDelegate {}
