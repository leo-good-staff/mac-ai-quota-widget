import Foundation

enum HUDRestartTarget: Hashable, Sendable {
    case bridge, daemon

    var title: String {
        switch self {
        case .daemon: return "重启余量守护进程"
        case .bridge: return "重启后台桥接"
        }
    }

    typealias CommandRunner = (String, [String], TimeInterval) -> Int32?

    func perform(uid: uid_t, run: CommandRunner, wait: (TimeInterval) -> Void) -> TimeInterval {
        switch self {
        case .daemon:
            _ = run("/bin/launchctl", ["kickstart", "-k", "gui/\(uid)/tech.luban.ai-quota-daemon"], 5)
            return 1.5
        case .bridge:
            _ = run("/bin/launchctl", ["kickstart", "-k", "gui/\(uid)/tech.luban.ao-quota-bridge"], 5)
            return 1.5
        }
    }

    static func runCommand(_ executable: String, _ arguments: [String], _ timeout: TimeInterval) -> Int32? {
        let process = Process()
        process.executableURL = URL(fileURLWithPath: executable)
        process.arguments = arguments
        process.standardInput = FileHandle.nullDevice
        process.standardOutput = FileHandle.nullDevice
        process.standardError = FileHandle.nullDevice
        let finished = DispatchSemaphore(value: 0)
        process.terminationHandler = { _ in finished.signal() }
        do {
            try process.run()
        } catch {
            return nil
        }
        guard finished.wait(timeout: .now() + timeout) == .success else {
            if process.isRunning { process.terminate() }
            return nil
        }
        return process.terminationStatus
    }
}
