import AppKit
import SwiftUI
import WebKit

@MainActor
final class BundleSchemeHandler: NSObject, WKURLSchemeHandler {
    private let root: URL
    private let canonicalRoot: String?
    private let single: String?
    private let host: String?
    private var jobs: [ObjectIdentifier: Task<Void, Never>] = [:]

    private let onMissing: (URL) -> Void

    init(item: CustomToolItem, onMissing: @escaping (URL) -> Void = { _ in }) {
        self.onMissing = onMissing
        let location = item.bundleLocation
        let directory = item.bundleIsDirectory
        root = (directory ? location : location.deletingLastPathComponent()).standardizedFileURL.resolvingSymlinksInPath()
        canonicalRoot = Self.canonicalPath(root)
        single = directory ? nil : location.lastPathComponent
        host = item.url?.host
    }

    func file(for path: String) -> URL? {
        let encoded: String
        if let single, path == "/index.html" || path == "/" {
            guard let name = single.addingPercentEncoding(withAllowedCharacters: .alphanumerics) else { return nil }
            encoded = name
        } else {
            encoded = path
        }
        guard let url = resolveBundleFile(root: root, requestPath: encoded),
              url.path.hasPrefix(root.path + "/") else { return nil }
        return url
    }

    private static let mime = [
        "html": "text/html", "htm": "text/html", "css": "text/css", "js": "text/javascript",
        "mjs": "text/javascript", "json": "application/json", "svg": "image/svg+xml",
        "png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg", "webp": "image/webp",
        "gif": "image/gif", "woff": "font/woff", "woff2": "font/woff2", "txt": "text/plain"
    ]

    // Foundation can abbreviate /private/var to /var, itself a symlink on macOS.
    // Pin the physical root and verify the exact physical path before a no-follow open.
    nonisolated private static func canonicalPath(_ url: URL) -> String? {
        guard let buffer = realpath(url.path, nil) else { return nil }
        defer { free(buffer) }
        return String(validatingUTF8: buffer)
    }

    nonisolated private static func readFile(_ file: URL, within root: String?) async -> Data? {
        guard let root, let path = canonicalPath(file), path.utf8.starts(with: (root + "/").utf8) else { return nil }
        let fd = open(path, O_RDONLY | O_NOFOLLOW_ANY | O_NONBLOCK | O_CLOEXEC)
        guard fd >= 0 else { return nil }
        let handle = FileHandle(fileDescriptor: fd, closeOnDealloc: true)
        defer { try? handle.close() }
        var info = stat()
        guard fstat(fd, &info) == 0, info.st_mode & S_IFMT == S_IFREG else { return nil }
        do { return try handle.readToEnd() ?? Data() } catch { return nil }
    }

    func webView(_ webView: WKWebView, start task: WKURLSchemeTask) {
        guard let url = task.request.url else { task.didFailWithError(URLError(.badURL)); return }
        let key = ObjectIdentifier(task)
        let file = url.host == host ? file(for: url.path(percentEncoded: true)) : nil
        jobs[key] = Task { [weak self, canonicalRoot] in
            defer { self?.jobs[key] = nil }
            var data: Data?
            if let file { data = await Self.readFile(file, within: canonicalRoot) }
            guard !Task.isCancelled else { return }
            let ext = file?.pathExtension.lowercased() ?? ""
            let type = Self.mime[ext] ?? "application/octet-stream"
            let status = data == nil ? 404 : 200
            if data == nil { self?.onMissing(url) }
            let response = HTTPURLResponse(url: url, statusCode: status, httpVersion: "HTTP/1.1",
                headerFields: ["Content-Type": type, "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"])!
            task.didReceive(response)
            if let data { task.didReceive(data) }
            task.didFinish()
        }
    }

    func webView(_ webView: WKWebView, stop task: WKURLSchemeTask) {
        jobs.removeValue(forKey: ObjectIdentifier(task))?.cancel()
    }
}

enum HostBridge {
    static let script = #"""
    (() => {
      const local = ['127.0.0.1','localhost','[::1]'].includes(location.hostname) &&
                    ['http:','https:'].includes(location.protocol);
      if (!local && location.protocol !== 'aihud-bundle:') return;
      const media = matchMedia('(prefers-color-scheme: dark)');
      const send = body => window.webkit.messageHandlers.aihud.postMessage(body);
      window.AIHUD = Object.freeze({
        get theme() { return media.matches ? 'dark' : 'light'; },
        copy(text, opts) { send({op:'copy', text:String(text), concealed:opts?.concealed === true}); },
        resize(size) { send({op:'resize', size}); },
        close() { send({op:'close'}); }
      });
      media.addEventListener('change', () => window.dispatchEvent(
        new CustomEvent('aihud-theme-change', {detail:{theme:window.AIHUD.theme}})));
    })();
    """#
}

private final class ProbeDelegate: NSObject, URLSessionTaskDelegate {
    // A redirect already proves the endpoint responded. Never follow it to a different server.
    func urlSession(_ session: URLSession, task: URLSessionTask, willPerformHTTPRedirection response: HTTPURLResponse,
                    newRequest request: URLRequest, completionHandler: @escaping (URLRequest?) -> Void) {
        completionHandler(nil)
    }
}

enum WebServiceProbe {
    static func reachable(_ url: URL, timeout: TimeInterval = 2) async -> Bool {
        let config = URLSessionConfiguration.ephemeral
        config.connectionProxyDictionary = [:]
        config.timeoutIntervalForRequest = timeout
        config.timeoutIntervalForResource = timeout
        config.requestCachePolicy = .reloadIgnoringLocalCacheData
        let session = URLSession(configuration: config, delegate: ProbeDelegate(), delegateQueue: nil)
        defer { session.invalidateAndCancel() }
        guard let (_, response) = try? await session.bytes(from: url),
              let http = response as? HTTPURLResponse else { return false }
        return (200..<400).contains(http.statusCode) || [401, 403].contains(http.statusCode)
    }

    static func waitForStartup(_ url: URL) async throws -> Bool {
        let deadline = ContinuousClock.now.advanced(by: .seconds(8))
        while ContinuousClock.now < deadline {
            try Task.checkCancellation()
            let remaining = ContinuousClock.now.duration(to: deadline).components
            let seconds = Double(remaining.seconds) + Double(remaining.attoseconds) / 1e18
            guard seconds > 0 else { break }
            if await reachable(url, timeout: min(2, seconds)) { return true }
            try await Task.sleep(until: min(deadline, ContinuousClock.now.advanced(by: .milliseconds(350))), clock: .continuous)
        }
        return false
    }
}

@MainActor
final class WebToolController: ObservableObject {
    @Published var isLoading = false
    @Published var estimatedProgress: Double = 0
    @Published var loadError: String?
    weak var webView: WKWebView?

    func openInBrowser(_ tool: CustomToolItem) {
        guard tool.runtime == .webURL, let target = webView?.url ?? tool.url,
              ["https", "http"].contains(target.scheme ?? "") else { return }
        NSWorkspace.shared.open(target)
    }
}

struct WebToolView: View {
    let tool: CustomToolItem
    @ObservedObject var controller: WebToolController
    let refresh: Int
    let onBack: () -> Void
    let onResize: (WebToolSize) -> Void
    @State private var phase: Phase = .checking
    @State private var attempt = 0
    @State private var manual = false
    @State private var attemptedAutoStart = false

    private enum Phase { case checking, starting, ready, offline(String) }

    var body: some View {
        VStack(spacing: 0) {
            if controller.isLoading {
                ProgressView(value: max(0.08, controller.estimatedProgress)).progressViewStyle(.linear)
            }
            switch phase {
            case .checking: ProgressView("正在检查服务…")
            case .starting: ProgressView("正在启动服务…")
            case .offline(let reason): issue("服务未运行", reason, canStart: tool.startCmd != nil)
            case .ready:
                ZStack {
                    WebToolWebView(tool: tool, controller: controller, onBack: onBack, onResize: onResize)
                    if let error = controller.loadError { issue("无法打开页面", error, canStart: false) }
                }
            }
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .clipShape(RoundedRectangle(cornerRadius: 14, style: .continuous))
        .padding([.horizontal, .bottom], 8)
        .task(id: attempt) { await prepare() }
        .onChange(of: refresh) { retry() }
    }

    private func retry() {
        if case .ready = phase, controller.loadError == nil, let web = controller.webView {
            web.reload()
        } else {
            phase = .checking
            attempt += 1
        }
    }

    private func issue(_ title: String, _ message: String, canStart: Bool) -> some View {
        VStack(spacing: 12) {
            Image(systemName: "wifi.exclamationmark").font(.title)
            Text(title).font(.headline)
            Text(message).foregroundStyle(.secondary).multilineTextAlignment(.center)
            if canStart {
                Button("一键启动服务") { manual = true; retry() }.buttonStyle(.borderedProminent)
            }
            HStack {
                Button("重试") { retry() }
                if tool.runtime == .webURL {
                    Button("在浏览器打开") { controller.openInBrowser(tool) }
                }
            }
        }
        .padding().frame(maxWidth: .infinity, maxHeight: .infinity).background(.regularMaterial)
    }

    private func prepare() async {
        controller.loadError = nil
        let requested = manual
        manual = false
        guard tool.runtime == .webURL, tool.healthUrl != nil || tool.startCmd != nil,
              let probe = tool.healthUrl.flatMap({ URL(string: $0) }) ?? tool.url else { phase = .ready; return }
        let online = await WebServiceProbe.reachable(probe)
        guard !Task.isCancelled else { return }
        if online { phase = .ready; return }
        guard let argv = tool.startCmd, requested || (tool.autoStart && !attemptedAutoStart) else {
            phase = .offline("健康检查未通过，请确认服务已启动。")
            return
        }
        attemptedAutoStart = true
        phase = .starting
        do {
            try await CommandRunner.startService(argv)
            let ready = try await WebServiceProbe.waitForStartup(probe)
            if !Task.isCancelled { phase = ready ? .ready : .offline("启动后 8 秒内未响应，请检查启动命令或重试。") }
        } catch {
            if !Task.isCancelled { phase = .offline(error.localizedDescription) }
        }
    }
}

struct WebToolWebView: NSViewRepresentable {
    let tool: CustomToolItem
    @ObservedObject var controller: WebToolController
    let onBack: () -> Void
    let onResize: (WebToolSize) -> Void

    func makeCoordinator() -> Coordinator {
        Coordinator(parent: self)
    }

    func makeNSView(context: Context) -> WKWebView {
        let web = makeWebView(coordinator: context.coordinator)
        if let url = tool.url { web.load(URLRequest(url: url)) }
        return web
    }

    func makeWebView(coordinator: Coordinator) -> WKWebView {
        let config = WKWebViewConfiguration()
        config.websiteDataStore = tool.runtime == .webBundle ? .nonPersistent() : .default()
        if tool.runtime == .webBundle {
            let handler = BundleSchemeHandler(item: tool) { [weak controller] url in
                if url == tool.url || url == controller?.webView?.url {
                    controller?.loadError = "找不到本地入口文件，请检查文件和目录权限。"
                }
            }
            config.setURLSchemeHandler(handler, forURLScheme: "aihud-bundle")
        }
        if HostBridgePolicy.isTrustedOrigin(for: tool, loadedURL: tool.url) {
            let bridge = config.userContentController
            bridge.addUserScript(WKUserScript(source: HostBridge.script, injectionTime: .atDocumentStart, forMainFrameOnly: true))
            bridge.add(coordinator, name: "aihud")
        }
        config.preferences.javaScriptCanOpenWindowsAutomatically = false

        let webView = WKWebView(frame: .zero, configuration: config)
        webView.navigationDelegate = coordinator
        webView.uiDelegate = coordinator
        webView.allowsBackForwardNavigationGestures = true

        controller.webView = webView
        coordinator.observe(webView)
        return webView
    }

    func updateNSView(_ webView: WKWebView, context: Context) {}

    static func dismantleNSView(_ webView: WKWebView, coordinator: Coordinator) {
        coordinator.invalidate()
        webView.configuration.userContentController.removeScriptMessageHandler(forName: "aihud")
        webView.configuration.userContentController.removeAllUserScripts()
        webView.stopLoading()
        webView.navigationDelegate = nil
        webView.uiDelegate = nil
        Task { @MainActor in
            if coordinator.controller.webView === webView {
                coordinator.controller.webView = nil
            }
        }
    }

    @MainActor final class Coordinator: NSObject, WKNavigationDelegate, WKUIDelegate, WKScriptMessageHandler {
        let controller: WebToolController
        let parent: WebToolWebView
        private var tool: CustomToolItem { parent.tool }
        private var loadingObservation: NSKeyValueObservation?
        private var progressObservation: NSKeyValueObservation?

        init(parent: WebToolWebView) {
            self.parent = parent
            self.controller = parent.controller
        }

        private func permits(_ url: URL) -> Bool {
            if tool.runtime == .webBundle {
                return url.scheme == "aihud-bundle" && url.host == tool.url?.host
            }
            guard (try? WebToolValidator.validateURL(url.absoluteString, allowInsecureHTTP: tool.allowInsecureHTTP)) != nil else {
                return false
            }
            // Never carry a privileged configuration across the local/public boundary.
            return HostBridgePolicy.isTrustedOrigin(for: tool, loadedURL: tool.url) ==
                   HostBridgePolicy.isTrustedOrigin(for: tool, loadedURL: url)
        }

        func userContentController(_ userContentController: WKUserContentController, didReceive message: WKScriptMessage) {
            let frame = message.frameInfo
            guard frame.isMainFrame, message.name == "aihud", let web = controller.webView,
                  message.webView === web, let url = web.url, permits(url),
                  HostBridgePolicy.isTrustedOrigin(for: tool, loadedURL: url),
                  frame.securityOrigin.protocol == url.scheme,
                  frame.securityOrigin.host.lowercased().trimmingCharacters(in: CharacterSet(charactersIn: "[]")) ==
                    url.host?.lowercased().trimmingCharacters(in: CharacterSet(charactersIn: "[]")),
                  let body = message.body as? [String: Any], let op = body["op"] as? String else { return }
            switch op {
            case "copy":
                guard let text = body["text"] as? String else { return }
                let board = NSPasteboard.general
                board.clearContents()
                board.setString(text, forType: .string)
                if body["concealed"] as? Bool == true {
                    board.setData(Data(), forType: NSPasteboard.PasteboardType("org.nspasteboard.ConcealedType"))
                }
            case "resize":
                if let raw = body["size"] as? String, let size = WebToolSize(rawValue: raw) { parent.onResize(size) }
            case "close": parent.onBack()
            default: break
            }
        }

        func observe(_ webView: WKWebView) {
            loadingObservation = webView.observe(\.isLoading, options: [.initial, .new]) { [weak self] view, _ in
                let loading = view.isLoading
                Task { @MainActor [weak self] in
                    self?.controller.isLoading = loading
                }
            }
            progressObservation = webView.observe(\.estimatedProgress, options: [.initial, .new]) { [weak self] view, _ in
                let progress = view.estimatedProgress
                Task { @MainActor [weak self] in
                    self?.controller.estimatedProgress = progress
                }
            }
        }

        func invalidate() {
            loadingObservation?.invalidate()
            loadingObservation = nil
            progressObservation?.invalidate()
            progressObservation = nil
        }

        // MARK: WKNavigationDelegate

        func webView(_ webView: WKWebView, didStartProvisionalNavigation navigation: WKNavigation!) {
            Task { @MainActor in
                controller.loadError = nil
            }
        }

        func webView(_ webView: WKWebView, didFail navigation: WKNavigation!, withError error: Error) {
            handleFailure(error)
        }

        func webView(_ webView: WKWebView, didFailProvisionalNavigation navigation: WKNavigation!, withError error: Error) {
            handleFailure(error)
        }

        private func handleFailure(_ error: Error) {
            let nsError = error as NSError
            if nsError.domain == NSURLErrorDomain && nsError.code == NSURLErrorCancelled {
                return
            }
            if nsError.domain == "WebKitErrorDomain" && nsError.code == 102 {
                return
            }
            Task { @MainActor in
                controller.loadError = error.localizedDescription
            }
        }

        func webView(
            _ webView: WKWebView,
            decidePolicyFor navigationAction: WKNavigationAction,
            decisionHandler: @escaping (WKNavigationActionPolicy) -> Void
        ) {
            guard let url = navigationAction.request.url else { decisionHandler(.cancel); return }
            if navigationAction.targetFrame == nil || (navigationAction.targetFrame?.isMainFrame == true && !permits(url)) {
                if navigationAction.navigationType == .linkActivated && ["http", "https", "mailto", "tel"].contains(url.scheme) {
                    NSWorkspace.shared.open(url)
                } else if navigationAction.targetFrame != nil {
                    controller.loadError = "已阻止跨信任范围的跳转。"
                }
                decisionHandler(.cancel)
                return
            }
            decisionHandler(.allow)
        }

        func webView(_ webView: WKWebView, decidePolicyFor response: WKNavigationResponse,
                     decisionHandler: @escaping (WKNavigationResponsePolicy) -> Void) {
            if response.isForMainFrame {
                guard let url = response.response.url, permits(url) else {
                    controller.loadError = "已阻止跨信任范围的重定向。"
                    decisionHandler(.cancel)
                    return
                }
                if tool.runtime == .webBundle, (response.response as? HTTPURLResponse)?.statusCode == 404 {
                    controller.loadError = "找不到本地入口文件，请检查文件和目录权限。"
                    decisionHandler(.cancel)
                    return
                }
            }
            decisionHandler(.allow)
        }

        // MARK: WKUIDelegate

        func webView(
            _ webView: WKWebView,
            createWebViewWith configuration: WKWebViewConfiguration,
            for navigationAction: WKNavigationAction,
            windowFeatures: WKWindowFeatures
        ) -> WKWebView? {
            if let targetURL = navigationAction.request.url {
                let scheme = targetURL.scheme?.lowercased() ?? ""
                if scheme == "http" || scheme == "https" {
                    NSWorkspace.shared.open(targetURL)
                }
            }
            return nil
        }

        func webView(
            _ webView: WKWebView,
            runJavaScriptAlertPanelWithMessage message: String,
            initiatedByFrame frame: WKFrameInfo,
            completionHandler: @escaping () -> Void
        ) {
            presentAlert(title: frame.request.url?.host ?? "网页提示", message: message, buttons: ["好"])
            completionHandler()
        }

        func webView(
            _ webView: WKWebView,
            runJavaScriptConfirmPanelWithMessage message: String,
            initiatedByFrame frame: WKFrameInfo,
            completionHandler: @escaping (Bool) -> Void
        ) {
            let response = presentAlert(
                title: frame.request.url?.host ?? "网页确认",
                message: message,
                buttons: ["确定", "取消"]
            )
            completionHandler(response == .alertFirstButtonReturn)
        }

        func webView(
            _ webView: WKWebView,
            runJavaScriptTextInputPanelWithPrompt prompt: String,
            defaultText: String?,
            initiatedByFrame frame: WKFrameInfo,
            completionHandler: @escaping (String?) -> Void
        ) {
            let alert = NSAlert()
            alert.messageText = frame.request.url?.host ?? "网页输入"
            alert.informativeText = prompt
            alert.addButton(withTitle: "确定")
            alert.addButton(withTitle: "取消")
            let field = NSTextField(frame: NSRect(x: 0, y: 0, width: 240, height: 24))
            field.stringValue = defaultText ?? ""
            alert.accessoryView = field
            let previous = NSWorkspace.shared.frontmostApplication
            NSApp.activate(ignoringOtherApps: true)
            defer {
                if previous?.processIdentifier != ProcessInfo.processInfo.processIdentifier {
                    previous?.activate()
                }
            }
            let response = alert.runModal()
            completionHandler(response == .alertFirstButtonReturn ? field.stringValue : nil)
        }

        @discardableResult
        private func presentAlert(title: String, message: String, buttons: [String]) -> NSApplication.ModalResponse {
            let alert = NSAlert()
            alert.messageText = title
            alert.informativeText = message
            for title in buttons {
                alert.addButton(withTitle: title)
            }
            let previous = NSWorkspace.shared.frontmostApplication
            NSApp.activate(ignoringOtherApps: true)
            defer {
                if previous?.processIdentifier != ProcessInfo.processInfo.processIdentifier {
                    previous?.activate()
                }
            }
            return alert.runModal()
        }
    }
}
