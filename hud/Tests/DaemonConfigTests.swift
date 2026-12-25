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
        check(defaults.pollingLanes[0].intervalSec == 300, "default fast interval")
        check(defaults.pollingLanes[1].intervalSec == 600, "default slow interval")
        check(defaults.timeouts["codex"] == 30, "default codex timeout")
        check(defaults.timeouts["antigravity"] == 75, "default antigravity timeout")
        check(defaults.timeouts["alibabatokenplan"] == 30, "default bailian timeout")
        check(defaults.retries["antigravity"] == 1, "default antigravity retries")
        check(defaults.retries["codex"] == 1, "default codex retries")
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
        custom.pollingLanes[0].intervalSec = 240
        custom.pollingLanes[1].intervalSec = 900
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
        rejects({ $0.pollingLanes[0].intervalSec = 59 }, "fast too small")
        rejects({ $0.pollingLanes[0].intervalSec = 7201 }, "fast too large")
        rejects({ $0.pollingLanes[1].intervalSec = 59 }, "slow too small")
        rejects({ $0.pollingLanes[1].intervalSec = 7201 }, "slow too large")
        rejects({ $0.timeouts["codex"] = 4 }, "timeout too small")
        rejects({ $0.timeouts["codex"] = 181 }, "timeout too large")
        rejects({ $0.retries["codex"] = -1 }, "retry negative")
        rejects({ $0.retries["codex"] = 4 }, "retry too large")
        rejects({ $0.providerLanes["codex"] = "turbo" }, "invalid lane")

        var edge = defaults
        edge.pollingLanes[0].intervalSec = 60
        edge.pollingLanes[1].intervalSec = 7200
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
        check(wildSettings?.pollingLanes[0].intervalSec == 300, "out-of-range fast falls back")
        check(wildSettings?.pollingLanes[1].intervalSec == 600, "non-numeric slow falls back")
        check(wildSettings?.timeouts["codex"] == 30, "out-of-range timeout falls back")
        check(wildSettings?.timeouts["antigravity"] == 60, "alias timeout honoured")
        check(wildSettings?.retries["codex"] == 1, "out-of-range retry falls back")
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
        updated?.pollingLanes[0].intervalSec = 180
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
        check(number((unknownDoc["provider_timeouts"] as? [String: Any])?["codex"]) == 30,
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

        let race = store("race")
        let deleting = DaemonSettingsModel(store: race, snapshotURL: nil)
        deleting.reload()
        deleting.addLane()
        check(deleting.save(), "third lane saved")
        let third = deleting.pollingLanes[2].id
        deleting.deleteLane("fast", reassignTo: "slow")
        let other = DaemonSettingsModel(store: race, snapshotURL: nil)
        other.reload()
        other.setLane("codex", to: third)
        other.setLane("antigravity", to: "fast")
        check(other.save() && deleting.save(), "merge concurrent assignments")
        check(deleting.lane(for: "codex") == third && deleting.lane(for: "antigravity") == "slow",
              "reassign only members still in deleted lane")

        let lanes = store("lanes")
        write("""
        {"polling_lanes":[{"id":"a","name":"甲","interval_sec":61.5},
          {"id":"b","name":"乙","interval_sec":7200},{"id":"c","name":"丙","interval_sec":119.5,"next":42}],
          "provider_lanes":{"offline":"a","codex":"b","agy":"b","antigravity":"a"},
          "provider_timeouts":{"antigravity":78,"agy":22,"offline":77}}
        """, to: lanes)
        let editor = DaemonSettingsModel(store: lanes, snapshotURL: nil)
        editor.reload()
        check(editor.lane(for: "antigravity") == "a" && editor.timeouts["antigravity"] == 78,
              "valid canonical provider wins")
        check(editor.lane(for: "kimi") == "a", "first lane when both defaults deleted")
        let concurrent = DaemonSettingsModel(store: lanes, snapshotURL: nil)
        concurrent.reload()
        editor.deleteLane("a", reassignTo: "b")
        editor.deleteLane("b", reassignTo: "c")
        editor.deleteLane("c", reassignTo: nil)
        check(editor.save(), "chain deletes leave last lane")
        let merged = document(lanes)
        check((merged["provider_lanes"] as? [String:String])?["offline"] == "c", "offline chain")
        check((merged["provider_lanes"] as? [String:String])?["agy"] == nil, "alias removed")
        check(merged["fast_interval_sec"] == nil && merged["slow_interval_sec"] == nil, "no stale mirrors")
        let rows = merged["polling_lanes"] as? [[String:Any]]
        check(rows?.count == 1 && number(rows?.first?["next"]) == 42 &&
              number(rows?.first?["interval_sec"]) == 119.5, "surviving row lossless")
        concurrent.setLane("codex", to: "a")
        let original = try? Data(contentsOf: lanes.fileURL)
        check(!concurrent.save() && concurrent.lane(for: "codex") == "a", "deleted target conflict")
        check(original == (try? Data(contentsOf: lanes.fileURL)), "conflict does not write")
        concurrent.reload()
        concurrent.stepTimeout("codex", by: 5)
        check(concurrent.save(), "timeout edit")
        editor.beginRename("c")
        editor.renameText = "  "
        check(!editor.save() && editor.renameText == "  ", "invalid pending edit retained")
        editor.renameText = " 自定义 "
        check(editor.save() && editor.timeouts["codex"] == 35, "merge latest timeout")
        for _ in 1...19 { editor.addLane() }
        check(editor.save() && (try? lanes.load())?.pollingLanes.count == 20, "20 lanes round trip")
        check(editor.pollingLanes.first?.name == "自定义", "pending rename trimmed")
        concurrent.setMinutes("c", 8)
        check(!concurrent.save(), "lane collection conflict")
        editor.restoreDefaults()
        editor.setMinutes("fast", 120)
        check(editor.save(), "explicit reset then edit")
        let resetDoc = document(lanes)
        check(number(resetDoc["fast_interval_sec"]) == 7200 &&
              (resetDoc["provider_lanes"] as? [String:String])?["offline"] == "fast" &&
              number((resetDoc["provider_timeouts"] as? [String:Any])?["offline"]) == 77, "reset fallback")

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

        // 9. Model: dynamic registry, minute stepping, lane assignment, counts & 356pt view layout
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
        check(model.count("slow") == 1, "one slow provider")
        model.setLane("cursor", to: "slow")
        check(model.lane(for: "cursor") == "slow" && model.count("slow") == 2, "cursor assigned")
        model.setMinutes("fast", -10)
        check(model.pollingLanes[0].minutes == 1, "fast minutes clamp at 1")
        model.setMinutes("fast", 500)
        check(model.pollingLanes[0].minutes == 120, "fast minutes clamp at 120")
        model.setMinutes("slow", 500)
        check(model.pollingLanes[1].minutes == 120, "slow minutes clamp at 120")
        model.stepTimeout("antigravity", by: -500)
        check(model.timeouts["antigravity"] == 5, "timeout clamps at 5s")
        model.stepTimeout("antigravity", by: 500)
        check(model.timeouts["antigravity"] == 180, "timeout clamps at 180s")
        model.stepRetries("cursor", by: 5)
        check(model.retries["cursor"] == 3, "retries clamp at 3")
        model.setMinutes("fast", 4)
        model.setMinutes("slow", 20)
        check(model.save(), "model save succeeds")
        check(model.message == DaemonSettingsModel.savedHint, "save hint shown")
        let modelSettings = try? modelStore.load(registry: model.providers)
        check(modelSettings?.pollingLanes[0].intervalSec == 240, "model saved fast interval")
        check(modelSettings?.pollingLanes[1].intervalSec == 1200, "model saved slow interval")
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
        check(model.pollingLanes == DaemonSettings.initialLanes, "restore defaults resets form")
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
