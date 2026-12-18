import SwiftUI
import Foundation
import WebKit

@main
struct UnifiedRuntimeTests {
    @MainActor static func testIcons(_ web: CustomToolItem, temp: URL, check: (Bool, String) -> Void) throws {
        typealias Icons = ToolIconResolver
        check(web.icon == nil && Icons.resolve(web.icon, runtime: web.runtime) == .symbol("globe"), "legacy icon")
        check(Icons.resolve(" \n", runtime: .webBundle) == .symbol("folder"), "blank icon")
        check(Icons.resolve(nil, runtime: .command) == .symbol("terminal"), "command default")
        check(Icons.validate(" ") == nil && Icons.validate(nil) == nil, "optional icon")
        check(Icons.presets.count == 14 && Icons.presets.allSatisfy { Icons.validate($0.symbol) == nil }, "system presets")
        check(Icons.resolve(" iphone ", runtime: .webURL) == .symbol("iphone"), "trim system symbol")
        check(Icons.validate("unknown.symbol", symbolExists: { _ in false })?.contains("SF Symbol") == true, "unknown symbol")
        check(Icons.resolve("unknown.symbol", runtime: .webBundle, symbolExists: { _ in false }) == .symbol("folder"), "unknown fallback")
        check(Icons.validate("bad name", symbolExists: { _ in true }) != nil, "invalid ASCII syntax")
        check(Icons.resolve("bad!", runtime: .command) == .symbol("terminal"), "ASCII punctuation fallback")
        for value in ["🖥️", "🖨️", "👨‍💻", "⚡"] {
            check(Icons.resolve(value + "📱", runtime: .webURL) == .emoji(value), "complete grapheme")
            check(Icons.validate(value + "📱") == nil, "two graphemes")
        }
        check(Icons.validate("📱📱📱") != nil, "long emoji")

        let png = temp.appendingPathComponent("test icon.PNG")
        let bitmap = NSBitmapImageRep(bitmapDataPlanes: nil, pixelsWide: 2, pixelsHigh: 2, bitsPerSample: 8,
                                      samplesPerPixel: 4, hasAlpha: true, isPlanar: false, colorSpaceName: .deviceRGB,
                                      bytesPerRow: 0, bitsPerPixel: 0)!
        bitmap.setColor(NSColor(deviceRed: 1, green: 0, blue: 0, alpha: 1), atX: 0, y: 0)
        try bitmap.representation(using: .png, properties: [:])!.write(to: png)
        check(Icons.displayPath(png, homeDirectory: temp) == "~/test icon.PNG", "home abbreviation")
        check(Icons.displayPath(png, homeDirectory: temp.appendingPathComponent("other")) == png.path, "outside home")
        for path in ["~/test icon.PNG", png.path, png.absoluteString] {
            check(Icons.validate(path, homeDirectory: temp) == nil, "accept image")
            check(Icons.resolve(path, runtime: .webURL, homeDirectory: temp) == .imageFile(png.standardizedFileURL), "local path")
        }
        check(ToolIconView.loadImage(png) != nil, "decode real PNG")
        check(Icons.validate("/sample.txt", fileExists: { _ in true }) != nil, "unsupported extension")
        check(Icons.validate("file://remote.invalid/icon.png", fileExists: { _ in true }) != nil, "local images only")
        check(Icons.validate("test.webp", fileExists: { _ in true }) == nil, "relative image")
        let store = ToolboxStore(fileURL: temp.appendingPathComponent("icons.json"))
        let model = ToolboxModel(store: store)
        model.beginAdd()
        model.formName = web.name
        model.formURL = web.urlString!
        model.formIcon = "missing.symbol.name"
        check(!model.saveForm() && model.formError != nil && model.tools.isEmpty, "invalid form icon")
        model.formIcon = " iphone "
        check(model.saveForm(), "save icon")
        var item = try store.load()[0]
        check(item.icon == "iphone" && item == model.tools[0], "persist normalized icon")
        model.beginEdit(item)
        check(model.formIcon == "iphone", "edit loads icon")
        model.formIcon = png.path
        item.icon = png.path
        check(model.saveForm(), "edit icon")
        try Data("broken".utf8).write(to: png)
        check(ToolIconView.loadImage(png) == nil, "decode failure")
        try FileManager.default.removeItem(at: png)
        check(try store.load() == [item], "missing image does not invalidate manifest")
        check(Icons.validate(png.path)?.contains("不存在") == true, "missing file error")
        check(Icons.resolve(png.path, runtime: .command) == .symbol("terminal"), "missing image fallback")
        model.beginEdit(item)
        model.formIcon = ""
        check(model.saveForm(), "reset icon")
        item.icon = nil
        check(try store.load() == [item], "reset leaves other fields intact")
        check(!String(decoding: try Data(contentsOf: store.fileURL), as: UTF8.self).contains("\"icon\""), "omit nil icon")
    }

    @MainActor static func testLogin(_ temp: URL, check: (Bool, String) -> Void) async throws {
        let store = WorkBuddySessionStore(url: temp.appendingPathComponent("test-session.json"))
        let tool = temp.appendingPathComponent("test-daemon")
        let script = """
        #!/bin/sh
        [ "$*" = "refresh-now --provider workbuddy --json" ] || exit 1
        echo '{"channels":[{"id":"workbuddy","status":"ok","gauges":[{"period":"月","remaining_pct":0}]}]}'
        """
        try Data(script.utf8).write(to: tool)
        try FileManager.default.setAttributes([.posixPermissions: 0o700], ofItemAtPath: tool.path)
        let config = WKWebViewConfiguration()
        config.websiteDataStore = .nonPersistent()
        let browser = WKWebView(frame: .zero, configuration: config)
        let login = WorkBuddyLogin(store: store, daemonPath: tool.path)
        login.web = browser
        var reloads = 0
        login.onRefresh = { reloads += 1 }
        browser.navigationDelegate = login
        let jar = config.websiteDataStore.httpCookieStore
        func cookie(_ value: String) -> HTTPCookie {
            HTTPCookie(properties: [.domain: ".workbuddy.cn", .name: "fixture", .value: value, .path: "/"])!
        }
        await jar.setCookie(cookie("first"))
        browser.loadHTMLString("<title>fixture</title>", baseURL: URL(string: "https://www.workbuddy.cn"))
        for _ in 0..<150 where reloads == 0 { try await Task.sleep(for: .milliseconds(30)) }
        check(login.connected && reloads == 1, "navigation verifies even exhausted quota")
        check(try store.read()["cookie"] == "fixture=first", "isolated WebKit cookie stored")
        try Data(script.replacingOccurrences(of: "ok", with: "auth_required").utf8).write(to: tool)
        await jar.setCookie(cookie("anonymous"))
        login.sync()
        for _ in 0..<150 where login.syncing { try await Task.sleep(for: .milliseconds(30)) }
        check(!login.connected && login.message == WorkBuddyLogin.prompt && reloads == 2, "login prompt on auth failure")
        check(try store.read()["cookie"] == "fixture=first", "failed landing page preserves prior session")
    }

    @MainActor static func main() async throws {
        var count = 0
        func check(_ ok: Bool, _ label: String) {
            if !ok { print("FAIL \(label)"); exit(1) }
            count += 1
        }

        let fm = FileManager.default
        let temp = fm.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        defer { try? fm.removeItem(at: temp) }
        let root = temp.appendingPathComponent("site")
        try fm.createDirectory(at: root, withIntermediateDirectories: true)
        let store = ToolboxStore(fileURL: temp.appendingPathComponent("tools.json"))
        let v1 = #"{"version":1,"tools":[{"id":"EDDA2216-36DD-4F40-8455-843444DDEDCF","name":"Test","url":"http://localhost/ui","size":"compact"}]}"#
        try Data(v1.utf8).write(to: store.fileURL)
        let web = try store.load()[0]
        check(web.runtime == .webURL && web.size == .compact && web.urlString == "http://localhost/ui", "v1")
        check(!web.autoStart && !web.allowInsecureHTTP && web.startCmd == nil, "safe defaults")
        check(try Data(contentsOf: store.fileURL) == Data(v1.utf8), "read does not migrate")
        for url in ["javascript:alert(1)", "data:text/html,X", "file:///tmp/x", "", "https://bad..test",
                    "http://host:99999", "https://user@localhost", "https://bad host", "http://-invalid.test"] {
            check((try? WebToolValidator.validateURL(url, allowInsecureHTTP: true)) == nil, "reject \(url)")
        }
        check((try? WebToolValidator.validateURL("https://example.org")) != nil, "external HTTPS")
        check((try? WebToolValidator.validateURL("http://example.org")) == nil, "deny plain")
        check((try? WebToolValidator.validateURL("http://example.org", allowInsecureHTTP: true)) != nil, "opt in")
        for host in ["localhost", "127.0.0.1", "[::1]"] {
            check(HostBridgePolicy.isTrustedOrigin(for: web, loadedURL: URL(string: "http://\(host)")), "trust \(host)")
        }
        for url in ["https://example.org", "https://localhost.example.org", "http://dev.local", "http://10.0.0.1",
                    "http://sub.localhost", "file://localhost/x", "aihud-bundle://local/index.html"] {
            check(!HostBridgePolicy.isTrustedOrigin(for: web, loadedURL: URL(string: url)), "no bridge \(url)")
        }
        let page = root.appendingPathComponent("home.html")
        try Data("Hello".utf8).write(to: page)
        let bundle = CustomToolItem(name: "Local", runtime: .webBundle, bundlePath: page.path)
        check(HostBridgePolicy.isTrustedOrigin(for: bundle, loadedURL: bundle.url), "local bridge")
        check(!HostBridgePolicy.isTrustedOrigin(for: bundle, loadedURL: web.url), "bundle scheme only")
        let directory = CustomToolItem(name: "Directory", runtime: .webBundle, bundlePath: root.path)
        check(directory.url?.path == "/index.html", "default directory entry")
        var nested = directory
        nested.entryFile = "pages/home.html"
        check(nested.url?.path == "/pages/home.html", "custom directory entry")
        let nonHTML = root.appendingPathComponent("notes.txt")
        try Data("notes".utf8).write(to: nonHTML)
        let invalidFile = CustomToolItem(name: "Other", runtime: .webBundle, bundlePath: nonHTML.path)
        check((try? invalidFile.validated()) == nil, "reject non-HTML standalone file")
        let handler = BundleSchemeHandler(item: bundle)
        check(handler.file(for: "/index.html")?.lastPathComponent == "home.html", "single file")
        check(handler.file(for: "/app.js")?.deletingLastPathComponent().path == root.resolvingSymlinksInPath().path, "siblings")
        let outside = temp.appendingPathComponent("site-other")
        try fm.createDirectory(at: outside, withIntermediateDirectories: true)
        try Data().write(to: outside.appendingPathComponent("private.txt"))
        try fm.createSymbolicLink(at: root.appendingPathComponent("link"), withDestinationURL: outside)
        for path in ["../etc/passwd", "/../site-other/private.txt", "link/private.txt", "/%2e%2e/etc/passwd",
                     "/..%2fsecret", "/a/../../b", "/..\\hidden", "/%00"] {
            check(resolveBundleFile(root: root, requestPath: path) == nil, "reject \(path)")
        }
        check(resolveBundleFile(root: root, requestPath: "/assets/a%20b.js")?.lastPathComponent == "a b.js", "relative path")
        for entry in ["", "../home.html", "dir/../home.html", "/etc/passwd"] {
            var bad = bundle
            bad.entryFile = entry
            check((try? store.add(bad)) == nil, "invalid entry")
        }
        let command = CustomToolItem(name: "Demo", runtime: .command, cmd: ["echo", "a b", "", "'"], cwd: temp.path, timeoutSec: 4)
        var service = web
        service.startCmd = ["echo", "ok"]
        service.autoStart = true
        service.healthUrl = "http://localhost/health"
        try store.update(service)
        try store.add(command)
        try store.add(bundle)
        check(try store.load() == [service, command, bundle], "mixed manifest")
        let model = ToolboxModel(store: store)
        model.reload()
        for var item in [service, command, bundle] {
            model.beginEdit(item)
            check(model.saveForm() && model.tool(for: item.id) == item, "edit round trip")
            item.size = item.size.next
            check(model.cycleSize(for: item.id) == item, "resize preserves runtime fields")
        }
        for args in [[], ["  "], ["echo", "a\u{0}b"]] {
            var bad = command
            bad.cmd = args
            check((try? store.add(bad)) == nil, "bad argv")
        }
        var bad = service
        bad.healthUrl = "file:///tmp/x"
        check((try? store.update(bad)) == nil, "validate health")
        bad = service
        bad.startCmd = []
        check((try? store.update(bad)) == nil, "validate start")
        for (input, expected) in [(0.5, 1.0), (120.0, 60.0)] {
            var bounded = command
            bounded.timeoutSec = input
            check(try bounded.validated().timeoutSec == expected, "timeout bounds")
        }
        for value in [0, -1, Double.infinity, Double.nan] {
            var invalid = command
            invalid.timeoutSec = value
            check((try? store.add(invalid)) == nil, "bad timeout")
        }
        check(try ToolArguments.parse(#"echo "one two" 'a;b' x\ y $(id) """#) == ["echo","one two","a;b","x y","$(id)",""], "literal arguments")
        check((try? ToolArguments.parse("echo 'oops")) == nil, "unmatched quote")

        let json = #"{"title":"Status","subtitle":"Test","updatedAt":"today","metrics":[{"label":"Jobs","value":"3","tone":"ok"}],"items":[{"label":"A","value":"B","progress":0.3,"badge":"new","tone":"warn","copy":"abc"}],"actions":[{"label":"Go","cmd":["echo","x"],"confirm":true},{"label":"Open","openUrl":"https://example.org"},{"label":"Copy","copy":"ok"}],"text":"tail"}"#
        let output = try await CommandRunner.run(["/bin/echo", json])
        let card = CommandCardPayload.parse(output)
        check(card.title == "Status" && card.subtitle == "Test" && card.updatedAt == "today", "JSON header")
        check(card.metrics?.first?.tone == "ok" && card.items?.first?.badge == "new" && card.items?.first?.progress == 0.3, "JSON rows")
        check(card.actions?.first?.cmd == ["echo", "x"] && card.actions?.first?.confirm == true && card.actions?.count == 3, "JSON actions")
        check(CommandCardPayload.parse("log line").text == "log line", "plain fallback")
        check(try await CommandRunner.run(["echo", "$(id); *"]).hasPrefix("$(id); *"), "no shell")
        check(try await CommandRunner.run(["pwd"], cwd: root.path).contains(root.lastPathComponent), "cwd")
        do { _ = try await CommandRunner.run(["/bin/ls", root.appendingPathComponent("missing").path]); check(false, "exit") }
        catch { check(error.localizedDescription.contains("missing"), "stderr") }
        do { _ = try await CommandRunner.run(["/usr/bin/yes"]); check(false, "overflow") }
        catch { check(error.localizedDescription.contains("256"), "output limit") }
        let start = ContinuousClock.now
        do { _ = try await CommandRunner.run(["/bin/sleep","8"], timeoutSec: 1); check(false, "timeout") }
        catch { check(error.localizedDescription.contains("超时") && start.duration(to: .now) < .seconds(3), "timeout") }
        let task = Task { try await CommandRunner.run(["/bin/sleep","8"]) }
        try await Task.sleep(for: .milliseconds(100))
        task.cancel()
        do { _ = try await task.value; check(false, "cancel") }
        catch { check(error is CancellationError, "cancelled") }
        // Real WebKit, synthetic pages. No network requests, pasteboard use or user files.
        _ = NSApplication.shared.setActivationPolicy(.prohibited)
        try await testPools(check)
        try await testPoolEditorClosing(check)
        try await testLogin(temp, check: check)
        let quota = temp.appendingPathComponent("quota.json")
        let legacy = temp.appendingPathComponent("widget.json")
        try Data(#"{"entries":[]}"#.utf8).write(to: legacy)
        try Data(#"{"schema_version":2,"channels":[],"auto_refresh":{"enabled":false}}"#.utf8).write(to: quota)
        let loader = DataLoader(quotaURL: quota, snapshotURL: legacy, manualSnapshotURL: legacy,
                                aoURL: URL(string: "http://127.0.0.1:1/v1/snapshot")!,
                                pacingConfigURL: temp.appendingPathComponent("pacing.json"))
        loader.start()
        for _ in 0..<100 where loader.widget == nil || loader.aoOnline {
            try await Task.sleep(for: .milliseconds(20))
            if loader.aoOnline { loader.loadAOSnapshot() }
        }
        check(loader.widget?.channels.isEmpty == true && !loader.autoRefreshEnabled, "v2 wins over legacy")
        check(!loader.aoAvailable && !loader.aoOnline, "missing bridge hides routes")
        try fm.removeItem(at: quota)
        loader.refresh()
        for _ in 0..<100 where loader.widget?.channels.isEmpty == true {
            try await Task.sleep(for: .milliseconds(20))
        }
        check(loader.widget?.channels.count == 7, "v2 removal falls back to legacy")
        loader.stop()
        try testIcons(web, temp: temp, check: check)
        let html = #"<meta charset="utf-8"><script src="app.js"></script>"#
        try Data(html.utf8).write(to: page)
        try Data("window.testTheme = AIHUD.theme; AIHUD.resize('wide'); AIHUD.close()".utf8)
            .write(to: root.appendingPathComponent("app.js"))
        var resized: WebToolSize?
        var closed = false
        let local = WebToolWebView(tool: bundle, controller: WebToolController(),
                                   onBack: { closed = true }, onResize: { resized = $0 })
        let coordinator = local.makeCoordinator()
        let browser = local.makeWebView(coordinator: coordinator)
        defer { WebToolWebView.dismantleNSView(browser, coordinator: coordinator) }
        browser.load(URLRequest(url: bundle.url!))
        for _ in 0..<200 where !closed && local.controller.loadError == nil {
            try await Task.sleep(for: .milliseconds(40))
        }
        check(local.controller.loadError == nil, "WebKit loads local page")
        check(try await browser.evaluateJavaScript("['dark','light'].includes(window.testTheme)") as? Bool == true, "resource MIME + theme")
        let ua = try await WorkBuddyLogin.userAgent(browser)
        check(ua?.isEmpty == false, "WebKit current user agent")
        check(resized == .wide && closed, "trusted main frame messages")
        let remote = WebToolWebView(tool: CustomToolItem(name: "Remote", urlString: "https://example.org"),
                                    controller: WebToolController(), onBack: {}, onResize: { _ in })
        let remoteCoordinator = remote.makeCoordinator()
        let external = remote.makeWebView(coordinator: remoteCoordinator)
        defer { WebToolWebView.dismantleNSView(external, coordinator: remoteCoordinator) }
        check(external.configuration.userContentController.userScripts.isEmpty, "no remote scripts")
        external.loadHTMLString("<title>synthetic</title>", baseURL: remote.tool.url)
        for _ in 0..<200 where external.isLoading { try await Task.sleep(for: .milliseconds(40)) }
        check(try await external.evaluateJavaScript("typeof window.AIHUD === 'undefined' && !window.webkit?.messageHandlers?.aihud && document.title === 'synthetic'") as? Bool == true, "no remote handler")
        try fm.removeItem(at: page)
        browser.reload()
        for _ in 0..<100 where local.controller.loadError == nil { try await Task.sleep(for: .milliseconds(40)) }
        check(local.controller.loadError != nil, "missing entry returns 404")
        print("UNIFIED RUNTIME TESTS PASSED: \(count)")
    }
}

private final class PoolProtocol: URLProtocol {
    static let payload = #"""
    {"ok":true,"revision":"v1","roles":{"worker":[
      {"index":0,"channel":"alpha","model":"model_one","enabled":true,"weight":1.5,"fast":false,
       "effort_mode":"none","allowed_efforts":[],"supports_fast":false,"effort_hint":"由模型决定"}
    ],"planner":[],"reviewer":[]},"channels":[{"channel":"alpha","models":["model_one","two","three"]},
      {"channel":"beta","models":["four","two"]},{"channel":"empty","models":[]}],
    "model_capabilities":{"alpha":{
      "model_one":{"effort_mode":"none","allowed_efforts":[],"supports_fast":false,"effort_hint":"由模型决定"},
      "two":{"effort_mode":"binary","allowed_efforts":["disabled","enabled"],"supports_fast":false,"effort_hint":""},
      "three":{"effort_mode":"levels","allowed_efforts":["A","B","C"],"supports_fast":true,"effort_hint":""}
    },"beta":{
      "four":{"effort_mode":"binary","allowed_efforts":["off","on"],"supports_fast":false,"effort_hint":""},
      "two":{"effort_mode":"levels","allowed_efforts":["X","Y"],"supports_fast":true,"effort_hint":""}
    }}}
    """#
    static var status = 200
    static var revision = "v1"
    override class func canInit(with request: URLRequest) -> Bool { true }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }
    override func startLoading() {
        let url = request.url!
        let status = url.path.hasPrefix("/v1/pools") ? Self.status : 200
        let body: String
        switch (url.path, request.httpMethod) {
        case ("/v1/pools/update", "POST") where status == 400:
            body = #"{"ok":false,"error":"档位不支持"}"#
        case ("/v1/pools/update", "POST"):
            Self.revision = "v2"
            body = #"{"ok":true,"pools":"# + Self.payload.replacingOccurrences(of: "v1", with: "v2") + "}"
        case ("/v1/pools", "GET"):
            body = Self.payload.replacingOccurrences(of: "v1", with: Self.revision)
        case ("/health", "GET"), ("/v1/snapshot", "GET"):
            body = #"{"ok":true,"rotation":{}}"#
        default:
            body = "{}"
        }
        let response = HTTPURLResponse(url: url, statusCode: status, httpVersion: nil, headerFields: nil)!
        client?.urlProtocol(self, didReceive: response, cacheStoragePolicy: .notAllowed)
        client?.urlProtocol(self, didLoad: Data(body.utf8))
        client?.urlProtocolDidFinishLoading(self)
    }
    override func stopLoading() {}
}

// Keep real SwiftUI button actions available after their views disappear.
// AppKit does not expose a native NSButton for every SwiftUI button on every SDK.
private struct EditorButtonStyle: PrimitiveButtonStyle {
    final class Action: NSView {
        var trigger: () -> Void = {}
        var enabled = true
    }

    private struct Marker: NSViewRepresentable {
        @Environment(\.isEnabled) var enabled
        let trigger: () -> Void
        func makeNSView(context: Context) -> Action { Action() }
        func updateNSView(_ view: Action, context: Context) {
            view.enabled = enabled
            view.trigger = trigger
        }
    }

    func makeBody(configuration: Configuration) -> some View {
        configuration.label.background(Marker(trigger: { configuration.trigger() }))
    }
}

extension UnifiedRuntimeTests {
    // Constant drafts miss the binding updates during teardown of a mounted editor.
    @MainActor static func testPoolEditorClosing(_ check: (Bool, String) -> Void) async throws {
        let pools = try JSONDecoder().decode(AOPoolsPayload.self, from: Data(PoolProtocol.payload.utf8))
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [PoolProtocol.self]
        let loader = DataLoader(aoURL: URL(string: "http://fixture.invalid/v1/snapshot")!,
                                injectedSession: URLSession(configuration: config))
        let panel = NSPanel(contentRect: NSRect(x: 0, y: 0, width: 332, height: 500),
                            styleMask: [.borderless, .nonactivatingPanel], backing: .buffered, defer: true)
        let host = NSHostingView(rootView: AOPoolEditorView(loader: loader, pools: pools, onLayoutChange: {})
            .buttonStyle(EditorButtonStyle()).frame(width: 332))
        panel.contentView = host
        defer { panel.contentView = nil }
        func actions(_ view: NSView) -> [EditorButtonStyle.Action] {
            if let action = view as? EditorButtonStyle.Action { return [action] }
            return view.subviews.flatMap { actions($0) }
        }
        func waitForActions(_ count: Int, minusEnabled: Bool? = nil) async throws -> [EditorButtonStyle.Action] {
            for _ in 0..<200 {
                try await Task.sleep(for: .milliseconds(15))
                host.layoutSubtreeIfNeeded()
                let items = actions(host)
                guard items.count == count else { continue }
                if let minusEnabled, items[1].enabled != minusEnabled { continue }
                return items
            }
            check(false, "expected \(count) actions, minus enabled: \(String(describing: minusEnabled))")
            return []
        }

        // Only add, minus, plus and cancel inherit our style. Save has its own.
        let header = try await waitForActions(1)
        header[0].trigger()
        let first = try await waitForActions(4, minusEnabled: true)
        let oldPlus = first[2].trigger
        let oldCancel = first[3].trigger
        oldCancel()
        let closed = try await waitForActions(1)
        closed[0].trigger()
        let reopened = try await waitForActions(4, minusEnabled: true)
        reopened[1].trigger() // The new draft is now at the minimum weight, 0.5.
        oldPlus()
        oldCancel()
        let active = try await waitForActions(4, minusEnabled: false)
        check(!active[1].enabled, "stale actions cannot change or close reopened draft")
        active[3].trigger()
        _ = try await waitForActions(1)
        check(!panel.isVisible && !NSApp.isActive, "offscreen editor stays inactive")
    }

    @MainActor static func testPools(_ check: (Bool, String) -> Void) async throws {
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [PoolProtocol.self]
        let loader = DataLoader(injectedSession: URLSession(configuration: config))
        await loader.loadPools()
        guard let pools = loader.pools, let row = pools.roles["worker"]?.first else {
            check(false, "load optional pools")
            return
        }
        check(row.index == 0 && row.weight == 1.5 && row.capability.effortMode == "none", "decode pool row")
        check(pools.capability("alpha", "model_one")?.effortHint == "由模型决定", "no effort")
        check(pools.capability("alpha", "two")?.allowedEfforts == ["disabled","enabled"], "binary options")
        check(pools.capability("alpha", "three")?.supportsFast == true, "level fast")
        check(pools.capability("alpha", "custom") == nil, "unknown model requires discovery")
        var picker = AOPoolDraft(row: nil, pools: pools)
        check(!picker.isCustomModel && picker.model == "model_one" &&
              picker.modelChoices(in: pools) == ["model_one", "two", "three"], "dynamic add picker")
        let missing = try JSONDecoder().decode(AOPoolsPayload.self, from: Data(PoolProtocol.payload
            .replacingOccurrences(of: #""models":["model_one","#, with: #""models":["#).utf8))
        picker = AOPoolDraft(row: row, pools: missing)
        check(!picker.isCustomModel && picker.modelChoices(in: missing) == ["model_one", "two", "three"],
              "keep missing original first in edit picker")
        picker.selectModel("three", in: missing)
        check(picker.modelChoices(in: missing).first == "model_one" && picker.effort == "A",
              "original is still selectable after changing model")
        picker.fast = true
        picker.selectChannel("beta", in: pools)
        check(picker.model == "four" && picker.modelChoices(in: pools) == ["four", "two"] &&
              picker.effort == "off" && !picker.fast, "new channel picks first and resets effort and Fast")
        picker.selectModel("two", in: pools)
        check(picker.effort == "X", "level effort after model change")
        picker.fast = true
        picker.selectChannel("alpha", in: pools)
        check(picker.model == "two" && picker.effort == "disabled" && !picker.fast,
              "same model name uses new channel capabilities")
        picker.setCustomModel(true, in: pools)
        check(picker.isCustomModel && picker.model == "two", "custom input starts with current value")
        picker.selectModel("typed", in: pools)
        picker.selectChannel("beta", in: pools)
        check(picker.isCustomModel && picker.model == "typed" && picker.effort == nil,
              "changing channel preserves custom input")
        picker.setCustomModel(false, in: pools)
        check(!picker.isCustomModel && picker.modelChoices(in: pools) == ["typed", "four", "two"],
              "return to list preserves custom choice")
        picker.selectChannel("empty", in: pools)
        check(picker.model.isEmpty && picker.modelChoices(in: pools).isEmpty && !picker.isCustomModel,
              "empty channel leaves custom input opt-in")
        picker.setCustomModel(true, in: pools)
        picker.selectChannel("alpha", in: pools)
        picker.setCustomModel(false, in: pools)
        check(picker.model == "model_one" && !picker.isCustomModel, "empty input returns to first model")
        var draft = AOPoolDraft(row: row, pools: pools)
        draft.model = "three"
        draft.adapt(to: pools.capability("alpha", "three"))
        draft.fast = true
        check(draft.effort == "A", "first valid option")
        let request = draft.request(role: "worker")
        let body = try JSONSerialization.jsonObject(with: JSONEncoder().encode(request)) as! [String: Any]
        check(body["action"] as? String == "update" && body["index"] as? Int == 0 &&
              body["fast"] as? Bool == true && body["revision"] as? String == "v1", "write payload")
        draft.model = "model_one"
        draft.adapt(to: row.capability)
        check(!draft.fast && draft.effort == nil, "clear unsupported options")
        let deletion = draft.request(role: "worker", delete: true)
        let keys = try JSONSerialization.jsonObject(with: JSONEncoder().encode(deletion)) as! [String: Any]
        check(Set(keys.keys) == ["role","action","index","revision"], "delete fields")
        check(AOPoolDraft(row: nil, pools: pools).request(role: "planner").action == "add", "add action")
        for scheme in [ColorScheme.light, .dark] {
            let view = AOPoolEditorView(loader: loader, pools: pools, onLayoutChange: {})
                .environment(\.colorScheme, scheme).frame(width: 332)
            let host = NSHostingView(rootView: view)
            host.frame = NSRect(x: 0, y: 0, width: 332, height: 380)
            host.layoutSubtreeIfNeeded()
            check(host.fittingSize.width <= 332.5 && host.fittingSize.height > 90, "compact editor size")
            for name in pools.channels[0].models {
                draft.model = name
                draft.adapt(to: pools.capability(draft.channel, name))
                let form = AOPoolEntryForm(loader: loader, pools: pools, draft: .constant(draft),
                                           error: "请刷新后重试", save: { _ in }, cancel: {})
                    .controlSize(.small).font(.system(size: 11)).environment(\.colorScheme, scheme)
                let measured = NSHostingController(rootView: form)
                    .sizeThatFits(in: CGSize(width: 328, height: 380))
                check(measured.width <= 328.5 && measured.height > 100 && measured.height <= 380,
                      "expanded pool form fits in card")
            }
        }
        PoolProtocol.status = 400
        let error = await loader.updatePoolEntry(request)
        check(error == "档位不支持" && loader.pools != nil, "inline server error")
        PoolProtocol.status = 200
        let success = await loader.updatePoolEntry(request)
        check(success == nil && loader.pools?.revision == "v2", "POST returns new version")
        for _ in 0..<100 where loader.ao == nil { try await Task.sleep(for: .milliseconds(10)) }
        check(loader.ao != nil, "POST triggers routing refresh")
        PoolProtocol.status = 404
        await loader.loadPools()
        check(loader.pools == nil && loader.ao != nil && loader.aoOnline, "legacy bridge stays read-only")
    }
}
