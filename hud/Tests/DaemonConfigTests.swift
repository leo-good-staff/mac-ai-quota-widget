import Foundation
import SwiftUI
import AppKit

@main
struct DaemonConfigTests {
    static func main() {
        var passed = 0
        func check(_ ok: Bool, _ name: String) {
            guard ok else {
                print("FAIL  \(name)")
                exit(1)
            }
            passed += 1
        }

        let root = URL(fileURLWithPath: NSTemporaryDirectory())
            .appendingPathComponent("daemon-config-tests-\(UUID().uuidString)")
        try? FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: root) }

        func store(_ name: String) -> DaemonConfigStore {
            DaemonConfigStore(fileURL: root.appendingPathComponent("\(name)/\(DaemonConfigStore.fileName)"))
        }

        func mode(_ url: URL) -> Int {
            let attrs = try? FileManager.default.attributesOfItem(atPath: url.path)
            return (attrs?[.posixPermissions] as? NSNumber)?.intValue ?? -1
        }

        func document(_ target: DaemonConfigStore) -> [String: Any] {
            guard let data = try? Data(contentsOf: target.fileURL),
                  let object = try? JSONSerialization.jsonObject(with: data),
                  let dict = object as? [String: Any] else { return [:] }
            return dict
        }

        func write(_ text: String, to target: DaemonConfigStore) {
            try? FileManager.default.createDirectory(
                at: target.fileURL.deletingLastPathComponent(), withIntermediateDirectories: true)
            try? Data(text.utf8).write(to: target.fileURL)
        }

        func number(_ raw: Any?) -> Double? {
            (raw as? NSNumber)?.doubleValue
        }

        // 1. Default constants match the Python daemon
        let defaults = DaemonSettings.defaults
        check(defaults.fastIntervalSec == 300, "default fast interval")
        check(defaults.slowIntervalSec == 600, "default slow interval")
        check(defaults.timeouts["codex"] == 15, "default codex timeout")
        check(defaults.timeouts["antigravity"] == 45, "default antigravity timeout")
        check(defaults.timeouts["alibabatokenplan"] == 30, "default bailian timeout")
        check(defaults.retries["antigravity"] == 1, "default antigravity retries")
        check(defaults.retries["codex"] == 0, "default codex retries")
        check(defaults.providerLanes["antigravity"] == "slow", "default antigravity lane slow")
        check(defaults.providerLanes["codex"] == "fast", "default codex lane fast")
        check(DaemonProviderMeta.builtInDefaults.count == 6, "six built-in providers")
        check(DaemonProvider.canonical("agy") == "antigravity", "agy alias")
        check(DaemonProvider.canonical("bailian") == "alibabatokenplan", "bailian alias")
        check(DaemonProvider.canonical("codebuddy") == "workbuddy", "codebuddy alias")
        check(DaemonProvider.canonical("kimi-code") == "kimi", "kimi-code alias")
        check(DaemonProvider.canonical("cursor") == "cursor", "valid dynamic plugin id accepted")
        check(DaemonProvider.canonical("bad id!") == nil, "invalid provider id rejected")
        check(DaemonProvider.canonical("") == nil, "empty provider id rejected")

        // 2. Missing file loads defaults without creating anything
        let missing = store("missing")
        check((try? missing.load()) == defaults, "missing file loads defaults")
        check(!FileManager.default.fileExists(atPath: missing.fileURL.path), "missing file not created")

        // 3. Save writes a private file plus the shared lock
        var custom = defaults
        custom.fastIntervalSec = 240
        custom.slowIntervalSec = 900
        custom.timeouts["antigravity"] = 50
        custom.retries["kimi"] = 2
        custom.providerLanes["alibabatokenplan"] = "slow"
        let saved = store("saved")
        check((try? saved.save(custom)) == custom, "save returns validated settings")
        check(FileManager.default.fileExists(atPath: saved.fileURL.path), "config file written")
        check(FileManager.default.fileExists(atPath: saved.lockURL.path), "lock file written")
        check(mode(saved.fileURL) == 0o600, "config file is 0600")
        check(mode(saved.fileURL.deletingLastPathComponent()) == 0o700, "config dir is 0700")
        check((try? saved.load()) == custom, "round trip")

        let savedDoc = document(saved)
        check(number(savedDoc["version"]) == 1, "version written")
        check(number(savedDoc["fast_interval_sec"]) == 240, "fast interval written")
        check((savedDoc["provider_lanes"] as? [String: Any])?["alibabatokenplan"] as? String == "slow",
              "provider lane written")

        // 4. Range & lane constraints are enforced on save
        func rejects(_ mutate: (inout DaemonSettings) -> Void, _ name: String) {
            var invalid = defaults
            mutate(&invalid)
            let target = store("invalid-\(name)")
            var threw = false
            do { _ = try target.save(invalid) } catch { threw = true }
            check(threw, "rejects \(name)")
            check(!FileManager.default.fileExists(atPath: target.fileURL.path), "no file written for \(name)")
        }
        rejects({ $0.fastIntervalSec = 59 }, "fast too small")
        rejects({ $0.fastIntervalSec = 3601 }, "fast too large")
        rejects({ $0.slowIntervalSec = 59 }, "slow too small")
        rejects({ $0.slowIntervalSec = 7201 }, "slow too large")
        rejects({ $0.timeouts["codex"] = 4 }, "timeout too small")
        rejects({ $0.timeouts["codex"] = 181 }, "timeout too large")
        rejects({ $0.retries["codex"] = -1 }, "retry negative")
        rejects({ $0.retries["codex"] = 4 }, "retry too large")
        rejects({ $0.providerLanes["codex"] = "turbo" }, "invalid lane")

        var edge = defaults
        edge.fastIntervalSec = 60
        edge.slowIntervalSec = 7200
        edge.timeouts["codex"] = 5
        edge.timeouts["kimi"] = 180
        edge.retries["codex"] = 3
        edge.providerLanes["codex"] = "slow"
        check((try? edge.validated()) == edge, "boundary values accepted")

        // 5. Stored out-of-range values fall back to defaults on read
        let wild = store("wild")
        write("""
        {"version":1,"fast_interval_sec":5,"slow_interval_sec":"soon",
         "provider_timeouts":{"codex":9999,"agy":60},"provider_retries":{"codex":99,"kimi":2},
         "provider_lanes":{"codex":"invalid","agy":"fast","bailian":"slow"}}
        """, to: wild)
        let wildSettings = try? wild.load()
        check(wildSettings?.fastIntervalSec == 300, "out-of-range fast falls back")
        check(wildSettings?.slowIntervalSec == 600, "non-numeric slow falls back")
        check(wildSettings?.timeouts["codex"] == 15, "out-of-range timeout falls back")
        check(wildSettings?.timeouts["antigravity"] == 60, "alias timeout honoured")
        check(wildSettings?.retries["codex"] == 0, "out-of-range retry falls back")
        check(wildSettings?.retries["kimi"] == 2, "valid retry honoured")
        check(wildSettings?.providerLanes["codex"] == "fast", "invalid lane falls back")
        check(wildSettings?.providerLanes["antigravity"] == "fast", "alias lane honoured")
        check(wildSettings?.providerLanes["alibabatokenplan"] == "slow", "bailian alias lane honoured")

        // 6. Unknown keys and future plugins survive save and reset without truncation
        let unknown = store("unknown")
        write("""
        {"version":1,"future_flag":{"keep":true},
         "provider_timeouts":{"codex":20,"future-provider":12},
         "provider_retries":{"codex":2,"future-provider":1},
         "provider_lanes":{"codex":"slow","future-provider":"slow"}}
        """, to: unknown)
        var updated = try? unknown.load()
        check(updated?.timeouts["future-provider"] == 12, "future plugin timeout loaded")
        check(updated?.providerLanes["future-provider"] == "slow", "future plugin lane loaded")
        updated?.fastIntervalSec = 180
        _ = try? unknown.save(updated ?? defaults)
        var unknownDoc = document(unknown)
        check(unknownDoc["future_flag"] != nil, "unknown top-level key preserved")
        check((unknownDoc["provider_timeouts"] as? [String: Any])?["future-provider"] != nil,
              "unknown provider timeout preserved")
        check((unknownDoc["provider_retries"] as? [String: Any])?["future-provider"] != nil,
              "unknown provider retry preserved")
        check((unknownDoc["provider_lanes"] as? [String: Any])?["future-provider"] as? String == "slow",
              "unknown provider lane preserved")
        check(number(unknownDoc["fast_interval_sec"]) == 180, "known key updated")
        check(number((unknownDoc["provider_timeouts"] as? [String: Any])?["codex"]) == 20,
              "existing canonical timeout kept")

        _ = try? unknown.reset()
        unknownDoc = document(unknown)
        check(unknownDoc["future_flag"] != nil, "reset keeps unknown keys")
        check(number(unknownDoc["fast_interval_sec"]) == 300, "reset restores fast interval")
        check(number((unknownDoc["provider_timeouts"] as? [String: Any])?["codex"]) == 15,
              "reset restores codex timeout")
        check((unknownDoc["provider_lanes"] as? [String: Any])?["codex"] as? String == "fast",
              "reset restores codex lane")
        check((unknownDoc["provider_lanes"] as? [String: Any])?["antigravity"] as? String == "slow",
              "reset restores antigravity lane")
        check((unknownDoc["provider_timeouts"] as? [String: Any])?["future-provider"] != nil,
              "reset preserves future plugin config")

        // 7. Corrupt files are never overwritten
        let corrupt = store("corrupt")
        write("{not json", to: corrupt)
        var loadThrew = false
        do { _ = try corrupt.load() } catch { loadThrew = true }
        check(loadThrew, "corrupt load throws")
        var saveThrew = false
        do { _ = try corrupt.save(defaults) } catch { saveThrew = true }
        check(saveThrew, "corrupt save throws")
        let corruptText = (try? Data(contentsOf: corrupt.fileURL)).flatMap { String(data: $0, encoding: .utf8) }
        check(corruptText == "{not json", "corrupt file untouched")

        let empty = store("empty")
        write("", to: empty)
        var emptyThrew = false
        do { _ = try empty.load() } catch { emptyThrew = true }
        check(emptyThrew, "empty file treated as corrupt")

        // 8. Parse provider_registry with a 7th dynamic plugin (cursor) & legacy fallback
        let snapWithCursor: [String: Any] = [
            "schema_version": 2,
            "generated_at": "2026-12-17T12:00:00Z",
            "auto_refresh": ["enabled": true, "screen_locked": false],
            "provider_registry": [
                [
                    "id": "codex", "display_name": "Codex", "channel_ids": ["codex"],
                    "default_lane": "fast", "default_timeout": 15, "default_retries": 0, "detected": true
                ],
                [
                    "id": "antigravity", "display_name": "Antigravity", "channel_ids": ["agy-gemini", "agy-claude"],
                    "default_lane": "slow", "default_timeout": 45, "default_retries": 1, "detected": true
                ],
                [
                    "id": "cursor", "display_name": "Cursor", "channel_ids": ["cursor"],
                    "default_lane": "fast", "default_timeout": 22, "default_retries": 2, "detected": true
                ],
            ],
            "channels": [],
        ]
        let parsedSnap = QuotaSnapshotV2Parser.parse(snapWithCursor)
        check(parsedSnap.providerRegistry.count == 3, "parsed 3 registry entries")
        check(parsedSnap.providerRegistry.last?.id == "cursor", "7th dynamic cursor parsed")
        check(parsedSnap.providerRegistry.last?.defaultTimeout == 22, "cursor default timeout parsed")
        check(parsedSnap.providerRegistry.last?.defaultRetries == 2, "cursor default retries parsed")

        let legacySnap = QuotaSnapshotV2Parser.parse([
            "schema_version": 2,
            "generated_at": "2026-12-17T12:00:00Z",
            "channels": [],
        ])
        check(legacySnap.providerRegistry.isEmpty, "legacy snapshot yields empty registry")

        // 9. Model: dynamic registry, minute stepping, lane toggle, slow-lane summary & 356pt view layout
        let modelDir = root.appendingPathComponent("model")
        try? FileManager.default.createDirectory(at: modelDir, withIntermediateDirectories: true)
        let modelSnapURL = modelDir.appendingPathComponent("quota-snapshot.json")
        if let snapData = try? JSONSerialization.data(withJSONObject: snapWithCursor) {
            try? snapData.write(to: modelSnapURL)
        }
        let modelStore = DaemonConfigStore(fileURL: modelDir.appendingPathComponent(DaemonConfigStore.fileName))
        let model = DaemonSettingsModel(store: modelStore, snapshotURL: modelSnapURL)
        model.reload()
        check(model.loadError == nil, "model loads clean config")
        check(model.providers.map(\.id) == ["codex", "antigravity", "cursor"], "model uses snapshot provider_registry")
        check(model.timeouts["cursor"] == 22, "model adopts dynamic cursor default timeout")
        check(model.retries["cursor"] == 2, "model adopts dynamic cursor default retries")
        check(model.slowLaneSummaryText == "当前：Antigravity", "slow lane subtitle starts with Antigravity")

        model.toggleLane("cursor")
        check(model.lane(for: "cursor") == "slow", "cursor toggled to slow")
        check(model.slowLaneSummaryText == "当前：Antigravity · Cursor", "slow lane subtitle includes Cursor")
        model.toggleLane("antigravity")
        model.toggleLane("cursor")
        check(model.slowLaneSummaryText == "当前：无", "all fast shows 当前：无")
        model.toggleLane("antigravity")
        model.toggleLane("cursor")

        model.stepFastMinutes(by: -10)
        check(model.fastMinutes == 1, "fast minutes clamp at 1")
        model.stepFastMinutes(by: 500)
        check(model.fastMinutes == 60, "fast minutes clamp at 60")
        model.stepSlowMinutes(by: 500)
        check(model.slowMinutes == 120, "slow minutes clamp at 120")
        model.stepTimeout("antigravity", by: -500)
        check(model.timeouts["antigravity"] == 5, "timeout clamps at 5s")
        model.stepTimeout("antigravity", by: 500)
        check(model.timeouts["antigravity"] == 180, "timeout clamps at 180s")
        model.stepRetries("cursor", by: 5)
        check(model.retries["cursor"] == 3, "retries clamp at 3")
        model.setFastMinutes(4)
        model.setSlowMinutes(20)
        check(model.save(), "model save succeeds")
        check(model.message == DaemonSettingsModel.savedHint, "save hint shown")
        let modelSettings = try? modelStore.load(registry: model.providers)
        check(modelSettings?.fastIntervalSec == 240, "model saved fast interval")
        check(modelSettings?.slowIntervalSec == 1200, "model saved slow interval")
        check(modelSettings?.retries["cursor"] == 3, "model saved cursor retries")
        check(modelSettings?.providerLanes["cursor"] == "slow", "model saved cursor lane")

        // Verify 356pt SwiftUI layout fits cleanly without horizontal overflow
        let view = DaemonSettingsView(model: model, onBack: {}, onLayoutChange: {})
            .padding(EdgeInsets(top: 10, leading: 12, bottom: 10, trailing: 12))
            .frame(width: 356)
        let host = NSHostingView(rootView: view)
        host.frame = NSRect(x: 0, y: 0, width: 356, height: 600)
        host.layoutSubtreeIfNeeded()
        check(host.fittingSize.width <= 356.5, "DaemonSettingsView fits within 356pt width")
        check(host.fittingSize.height > 200, "DaemonSettingsView renders non-zero height")

        model.restoreDefaults()
        check(model.fastMinutes == 5 && model.slowMinutes == 10, "restore defaults resets form")
        check(model.retries["cursor"] == 2, "restore defaults restores cursor default retries")
        check(model.lane(for: "cursor") == "fast", "restore defaults restores cursor default lane")
        check((try? modelStore.load(registry: model.providers))?.providerLanes["cursor"] == "slow",
              "restore defaults does not write until save")

        let corruptModel = DaemonSettingsModel(store: corrupt, snapshotURL: nil)
        corruptModel.reload()
        check(corruptModel.loadError != nil, "model surfaces corrupt error")
        check(corruptModel.save() == false, "model refuses to save over corrupt file")

        print("DaemonConfigTests passed: \(passed)")
        exit(0)
    }
}
