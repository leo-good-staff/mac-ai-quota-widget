import SwiftUI
import AppKit

struct CommandMetric: Decodable, Equatable {
    let label, value: String
    let tone: String?
}

struct CommandItem: Decodable, Equatable {
    let label, value: String
    let badge, tone: String?
    let progress: Double?
    let copy: String?
}

struct CommandAction: Decodable, Equatable {
    let label: String
    let tone, copy, openUrl: String?
    let cmd: [String]?
    let confirm: Bool?
}

struct CommandCardPayload: Decodable, Equatable {
    var title, subtitle, updatedAt: String?
    var metrics: [CommandMetric]?
    var items: [CommandItem]?
    var text: String?
    var actions: [CommandAction]?

    static func parse(_ output: String) -> Self {
        if let card = try? JSONDecoder().decode(Self.self, from: Data(output.utf8)), card != Self() {
            return card
        }
        return Self(text: output)
    }
}

enum CommandRunner {
    private static let limit = 256 * 1024

    private static func process(_ argv: [String], cwd: String?) throws -> Process {
        try ToolArguments.validate(argv)
        let job = Process()
        let folder = cwd.map { URL(fileURLWithPath: ($0 as NSString).expandingTildeInPath, isDirectory: true) }
        job.currentDirectoryURL = folder
        let program = (argv[0] as NSString).expandingTildeInPath
        let path = ProcessInfo.processInfo.environment["PATH"] ?? "/usr/bin:/bin"
        let candidates = program.contains("/") ? [URL(fileURLWithPath: program, relativeTo: folder).absoluteURL] :
            (path + ":/opt/homebrew/bin:/usr/local/bin").split(separator: ":").compactMap { dir -> URL? in
                guard dir.hasPrefix("/") else { return nil }
                return URL(fileURLWithPath: String(dir)).appendingPathComponent(program)
            }
        guard let executable = candidates.first(where: { FileManager.default.isExecutableFile(atPath: $0.path) }) else {
            throw ToolboxValidationError.invalid("找不到可执行程序，请检查路径和执行权限。")
        }
        job.executableURL = executable
        job.arguments = Array(argv.dropFirst())
        job.standardInput = FileHandle.nullDevice
        return job
    }

    // User-started web services outlive their views. Never pipe their output into the HUD.
    static func startService(_ argv: [String]) async throws {
        let service = try process(argv, cwd: nil)
        service.standardOutput = FileHandle.nullDevice
        service.standardError = FileHandle.nullDevice
        try Task.checkCancellation()
        try service.run()
    }

    static func run(_ argv: [String], cwd: String? = nil, timeoutSec: Double = 10) async throws -> String {
        let job = try process(argv, cwd: cwd)
        let out = Pipe(), err = Pipe()
        job.standardOutput = out
        job.standardError = err
        let readers = [out, err].map { $0.fileHandleForReading.fileDescriptor }
        for fd in readers {
            guard fcntl(fd, F_SETFL, O_NONBLOCK) == 0 else { throw POSIXError(.EIO) }
        }
        try Task.checkCancellation()
        try job.run()
        defer {
            if job.isRunning {
                let pid = job.processIdentifier
                // Only signal a group if Foundation made this child its leader.
                if pid > 1 { kill(getpgid(pid) == pid ? -pid : pid, SIGKILL) }
                // Foundation reaps the child asynchronously. Do not block the cooperative executor.
            }
        }
        let deadline = ContinuousClock.now.advanced(by: .seconds(min(60, max(1, timeoutSec))))
        var buffers = [Data(), Data()]
        var block = [UInt8](repeating: 0, count: 16384)
        // Drain both pipes without waiting for EOF from a grandchild holding a descriptor.
        while true {
            try Task.checkCancellation()
            if ContinuousClock.now >= deadline { throw ToolboxValidationError.invalid("命令执行超时，已停止。") }
            let ended = !job.isRunning
            var received = false
            for i in readers.indices {
                let n = read(readers[i], &block, block.count)
                if n > 0 {
                    guard buffers[0].count + buffers[1].count + n <= limit else {
                        throw ToolboxValidationError.invalid("命令输出超过 256 KB，已停止。")
                    }
                    buffers[i].append(contentsOf: block.prefix(n))
                    received = true
                } else if n < 0 && errno != EAGAIN && errno != EINTR {
                    throw POSIXError(.EIO)
                }
            }
            if !received {
                if ended { break }
                try await Task.sleep(for: .milliseconds(15))
            }
        }
        guard job.terminationStatus == 0 else {
            let summary = String(decoding: buffers[1].prefix(1024), as: UTF8.self)
            throw ToolboxValidationError.invalid("命令执行失败（退出码 \(job.terminationStatus)）\n\(summary)")
        }
        return String(decoding: buffers[0], as: UTF8.self)
    }
}

struct CommandToolView: View {
    let tool: CustomToolItem
    let refresh: Int
    @State private var card: CommandCardPayload?
    @State private var error: String?
    @State private var toast: String?
    @State private var pending: CommandAction?
    @State private var busy = false
    @State private var request = UUID()
    @State private var action: [String]?
    @State private var toastID = UUID()

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 12) {
                if busy { ProgressView().controlSize(.small).frame(maxWidth: .infinity) }
                if let error {
                    Text(error).foregroundStyle(.red).textSelection(.enabled)
                    Button("重试") { reload() }
                } else if let card {
                    content(card)
                }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            .padding(14)
        }
        .overlay(alignment: .bottom) {
            if let toast {
                Text(toast).lineLimit(4).padding(10).background(.regularMaterial, in: RoundedRectangle(cornerRadius: 12))
                    .padding().allowsHitTesting(false)
            }
        }
        .task(id: toastID) {
            guard toast != nil else { return }
            try? await Task.sleep(for: .seconds(2))
            if !Task.isCancelled { toast = nil }
        }
        .onChange(of: refresh) { reload() }
        .task(id: request) { await run() }
        .alert("确认执行此操作？", isPresented: Binding(get: { pending != nil }, set: { if !$0 { pending = nil } }),
               presenting: pending) { item in
            Button("取消", role: .cancel) {}
            Button("执行") { reload(item.cmd) }
        } message: { item in
            Text(item.label + "\n" + ToolArguments.display(item.cmd))
        }
    }

    @ViewBuilder private func content(_ card: CommandCardPayload) -> some View {
        if let title = card.title { Text(title).font(.title3.bold()) }
        if let subtitle = card.subtitle { Text(subtitle).foregroundStyle(.secondary) }
        if let date = card.updatedAt { Text(date).font(.caption).foregroundStyle(.secondary) }
        if let metrics = card.metrics, !metrics.isEmpty {
            let columns = min(metrics.count, tool.size == .compact ? 2 : 3)
            LazyVGrid(columns: Array(repeating: GridItem(.flexible()), count: columns)) {
                ForEach(metrics.indices, id: \.self) { i in
                    let metric = metrics[i]
                    VStack(alignment: .leading, spacing: 4) {
                        Text(metric.label).font(.caption).foregroundStyle(.secondary)
                        Text(metric.value).font(.title2.bold()).monospacedDigit().foregroundStyle(color(metric.tone))
                    }
                    .frame(maxWidth: .infinity, alignment: .leading).padding(12)
                    .background(.thinMaterial, in: RoundedRectangle(cornerRadius: 12))
                }
            }
        }
        if let rows = card.items, !rows.isEmpty {
            LazyVStack(alignment: .leading, spacing: 10) {
                ForEach(rows.indices, id: \.self) { i in
                    let row = rows[i]
                    HStack {
                        Text(row.label)
                        Spacer()
                        Text(row.value).foregroundStyle(color(row.tone)).monospacedDigit()
                        if let badge = row.badge {
                            Text(badge).font(.caption).padding(4).background(color(row.tone).opacity(0.12), in: Capsule())
                        }
                        if let value = row.copy {
                            Button { copy(value) } label: { Image(systemName: "doc.on.doc") }.help("复制")
                        }
                    }
                    if let value = row.progress { ProgressView(value: min(1, max(0, value))).tint(color(row.tone)) }
                    if i != rows.count - 1 { Divider() }
                }
            }
            .padding(12).background(.thinMaterial, in: RoundedRectangle(cornerRadius: 12))
        }
        if let text = card.text {
            Text(verbatim: text.isEmpty ? "命令没有输出" : text)
                .font(.system(.body, design: .monospaced)).textSelection(.enabled)
                .frame(maxWidth: .infinity, alignment: .leading).padding(10)
                .background(.black.opacity(0.08), in: RoundedRectangle(cornerRadius: 10))
        }
        if let actions = card.actions {
            LazyVGrid(columns: [GridItem(.adaptive(minimum: 100))]) {
                ForEach(actions.indices, id: \.self) { i in
                    let item = actions[i]
                    Button { perform(item) } label: {
                        Text(item.label).foregroundStyle(color(item.tone)).frame(maxWidth: .infinity)
                    }.disabled(busy)
                }
            }
        }
    }

    private func color(_ tone: String?) -> Color {
        switch tone {
        case "ok": return .green
        case "warn": return .orange
        case "error": return .red
        case "info": return .blue
        default: return .primary
        }
    }

    private func notify(_ message: String) {
        toast = message
        toastID = UUID()
    }

    private func copy(_ value: String) {
        NSPasteboard.general.clearContents()
        NSPasteboard.general.setString(value, forType: .string)
        notify("已复制")
    }

    private func perform(_ item: CommandAction) {
        if let value = item.copy {
            copy(value)
        } else if let raw = item.openUrl {
            guard let valid = try? WebToolValidator.validateURL(raw, allowInsecureHTTP: true),
                  let url = URL(string: valid), NSWorkspace.shared.open(url) else {
                notify("无法打开链接，仅支持 HTTP 或 HTTPS。")
                return
            }
        } else if let cmd = item.cmd {
            if item.confirm == true { pending = item } else { reload(cmd) }
        }
    }

    private func reload(_ cmd: [String]? = nil) {
        action = cmd
        request = UUID()
    }

    private func run() async {
        busy = true
        error = nil
        let selected = action
        action = nil
        defer { if !Task.isCancelled { busy = false } }
        if let selected {
            do {
                _ = try await CommandRunner.run(selected, cwd: tool.cwd, timeoutSec: tool.timeoutSec ?? 10)
                guard !Task.isCancelled else { return }
                notify("操作成功")
            } catch {
                guard !Task.isCancelled else { return }
                notify(error.localizedDescription)
            }
        }
        do {
            let output = try await CommandRunner.run(tool.cmd ?? [], cwd: tool.cwd, timeoutSec: tool.timeoutSec ?? 10)
            if !Task.isCancelled { card = CommandCardPayload.parse(output) }
        } catch {
            if !Task.isCancelled { self.error = error.localizedDescription }
        }
    }
}
