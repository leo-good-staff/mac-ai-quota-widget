import Foundation
import CoreGraphics

@main
struct ToolboxTests {
    @MainActor static func main() async {
        var passed = 0
        func check(_ ok: Bool, _ name: String) {
            guard ok else {
                print("FAIL  \(name)")
                exit(1)
            }
            passed += 1
        }

        // 1. WebToolSize mapping & cycling
        check(WebToolSize.compact.cgSize == CGSize(width: 380, height: 520), "compact size")
        check(WebToolSize.standard.cgSize == CGSize(width: 520, height: 640), "standard size")
        check(WebToolSize.wide.cgSize == CGSize(width: 720, height: 680), "wide size")
        check(WebToolSize.compact.next == .standard, "cycle compact -> standard")
        check(WebToolSize.standard.next == .wide, "cycle standard -> wide")
        check(WebToolSize.wide.next == .compact, "cycle wide -> compact")

        // 2. WebToolValidator: valid URLs
        let validURLs = [
            ("  https://example.com/tool  ", "https://example.com/tool"),
            ("HTTPS://example.com:8443/path?a=1", "https://example.com:8443/path?a=1"),
            ("http://127.0.0.1:19999/demo", "http://127.0.0.1:19999/demo"),
            ("http://127.0.1.5:8080/ui", "http://127.0.1.5:8080/ui"),
            ("http://localhost:3000/app", "http://localhost:3000/app"),
            ("http://[::1]:8080/health", "http://[::1]:8080/health"),
            ("http://devbox.local/status", "http://devbox.local/status"),
            ("http://10.0.0.5:8000", "http://10.0.0.5:8000"),
            ("http://172.16.0.1/panel", "http://172.16.0.1/panel"),
            ("http://172.31.255.254:9000", "http://172.31.255.254:9000"),
            ("http://10.0.0.42:8080", "http://10.0.0.42:8080")
        ]
        for (input, expected) in validURLs {
            let normalized = try? WebToolValidator.validateURL(input)
            check(normalized == expected, "accept valid URL: \(input)")
        }

        // 3. WebToolValidator: invalid & unsafe URLs
        let invalidURLs = [
            "",
            "   ",
            "example.com/tool",
            "127.0.0.1:19999/demo",
            "javascript:alert(1)",
            "file:///etc/passwd",
            "data:text/html,<h1>hi</h1>",
            "ftp://example.com/file",
            "https://",
            "http:///only-path",
            "http://example.com/tool",
            "http://8.8.8.8/admin",
            "http://172.15.255.255/panel",
            "http://172.32.0.1/panel",
            "http://192.169.1.1/panel",
            "http://localhost.evil.com/phish",
            "http://badlocal/path",
            "http://127.0.0.1" + "@example.com/spoof"
        ]
        for bad in invalidURLs {
            do {
                _ = try WebToolValidator.validateURL(bad)
                check(false, "should reject invalid URL: \(bad)")
            } catch let err as LocalizedError {
                check((err.errorDescription ?? "").isEmpty == false, "rejected URL returns Chinese message: \(bad)")
            } catch {
                check(false, "unexpected error type for \(bad)")
            }
        }

        // 4. Name validation & displayEndpoint
        check((try? WebToolValidator.validateName("  Demo Tool  ")) == "Demo Tool", "trim name")
        check((try? WebToolValidator.validateName("   ")) == nil, "reject blank name")
        check((try? WebToolValidator.validateName(String(repeating: "a", count: 41))) == nil, "reject >40 char name")

        let endpointItem1 = WebToolItem(name: "Demo", urlString: "http://127.0.0.1:19999/demo", size: .standard)
        check(endpointItem1.displayEndpoint == "127.0.0.1:19999/demo", "displayEndpoint local port+path")
        let endpointItem2 = WebToolItem(name: "Root", urlString: "https://example.com/", size: .compact)
        check(endpointItem2.displayEndpoint == "example.com", "displayEndpoint strips trailing slash")
        let endpointItem3 = WebToolItem(name: "Query", urlString: "https://example.com/tool?x=1", size: .wide)
        check(endpointItem3.displayEndpoint == "example.com/tool?x=1", "displayEndpoint keeps query")

        // 5. ToolboxStore: isolation, missing file, atomic save + 0600, corrupt preservation, CRUD & ordering
        let fm = FileManager.default
        let tempRoot = fm.temporaryDirectory.appendingPathComponent("aiqh-toolbox-tests-\(UUID().uuidString)")
        defer { try? fm.removeItem(at: tempRoot) }
        let configURL = tempRoot.appendingPathComponent("nested/toolbox.json")
        let store = ToolboxStore(fileURL: configURL)

        do {
            let empty = try store.load()
            check(empty.isEmpty, "missing config returns empty list")
            check(!fm.fileExists(atPath: configURL.path), "missing load does not create file")

            let itemA = try WebToolValidator.validateItem(
                name: "Local Demo",
                urlString: "http://127.0.0.1:19999/demo",
                size: .standard
            )
            let itemB = try WebToolValidator.validateItem(
                name: "Web Tool",
                urlString: "https://example.com/tool",
                size: .wide
            )

            let afterAddA = try store.add(itemA)
            check(afterAddA == [itemA], "add first item")
            let afterAddB = try store.add(itemB)
            check(afterAddB == [itemA, itemB], "add second item")

            let attrs = try fm.attributesOfItem(atPath: configURL.path)
            let mode = (attrs[.posixPermissions] as? NSNumber)?.intValue ?? 0
            check((mode & 0o777) == 0o600, "saved config has 0600 permissions")

            let loaded = try store.load()
            check(loaded == [itemA, itemB], "reload preserves order and fields")

            var updatedA = itemA
            updatedA.name = "Local Demo Updated"
            updatedA.size = .compact
            let afterUpdate = try store.update(updatedA)
            check(afterUpdate == [updatedA, itemB], "update preserves order")

            let afterMove = try store.move(id: itemB.id, by: -1)
            check(afterMove == [itemB, updatedA], "move item up")

            let afterReorder = try store.reorder(ids: [updatedA.id, itemB.id])
            check(afterReorder == [updatedA, itemB], "reorder by id list")

            let afterDelete = try store.delete(id: updatedA.id)
            check(afterDelete == [itemB], "delete item")

            // Update missing ID fails cleanly
            do {
                _ = try store.update(updatedA)
                check(false, "update missing id should throw")
            } catch {
                check(true, "update missing id throws")
            }
        } catch {
            check(false, "unexpected store error: \(error)")
        }

        // 6. Corrupt JSON preserves original file untouched
        let corruptURL = tempRoot.appendingPathComponent("corrupt/toolbox.json")
        let corruptStore = ToolboxStore(fileURL: corruptURL)
        let corruptPayload = "{ invalid json !!"
        do {
            try fm.createDirectory(at: corruptURL.deletingLastPathComponent(), withIntermediateDirectories: true)
            try corruptPayload.write(to: corruptURL, atomically: true, encoding: .utf8)
            do {
                _ = try corruptStore.load()
                check(false, "corrupt JSON should fail")
            } catch let err as LocalizedError {
                check((err.errorDescription ?? "").contains("损坏"), "corrupt JSON returns Chinese error")
                let onDisk = try String(contentsOf: corruptURL, encoding: .utf8)
                check(onDisk == corruptPayload, "corrupt JSON is preserved without overwriting")
            }
        } catch {
            check(false, "corrupt test setup failed: \(error)")
        }

        // Unsafe URL inside JSON file is also rejected without overwriting
        let unsafeURLFile = tempRoot.appendingPathComponent("unsafe/toolbox.json")
        let unsafeStore = ToolboxStore(fileURL: unsafeURLFile)
        let unsafePayload = #"[{"name":"Bad","url":"http://example.com/plain"}]"#
        do {
            try fm.createDirectory(at: unsafeURLFile.deletingLastPathComponent(), withIntermediateDirectories: true)
            try unsafePayload.write(to: unsafeURLFile, atomically: true, encoding: .utf8)
            check((try? unsafeStore.load()) == nil, "reject insecure http url in config")
            let onDisk = try String(contentsOf: unsafeURLFile, encoding: .utf8)
            check(onDisk == unsafePayload, "preserve file when config entry invalid")
        } catch {
            check(false, "unsafe config test failed: \(error)")
        }

        // 7. ToolboxModel UI flow & corrupt protection
        let modelURL = tempRoot.appendingPathComponent("model/toolbox.json")
        let model = ToolboxModel(store: ToolboxStore(fileURL: modelURL))
        model.reload()
        check(model.tools.isEmpty && model.loadError == nil, "model starts empty")
        check(model.customSectionTitle == "自定义工具" && model.formHint == nil, "collapsed title")
        model.beginAdd()
        check(model.customSectionTitle == "添加工具" && model.formHint == nil, "empty add")
        model.formName = "Demo Panel"
        model.formURL = "http://example.com/bad"
        check(model.saveForm() == false && model.formError != nil && model.showingForm, "model rejects invalid URL")
        model.formURL = "http://127.0.0.1:19999/demo"
        model.formSize = .standard
        check(model.saveForm() == true && model.tools.count == 1 && !model.showingForm, "model saves valid tool")
        let savedID = model.tools[0].id
        let cycled = model.cycleSize(for: savedID)
        check(cycled?.size == .wide && model.tool(for: savedID)?.size == .wide, "model cycles size and persists")
        model.beginAdd()
        check(model.customSectionTitle == "添加工具" && model.formHint == "已有 1 个自定义工具，点「取消」或右上角 × 返回列表", "add preserves list context")
        model.cancelForm()
        check(model.customSectionTitle == "自定义工具" && model.formHint == nil, "cancel restores title")
        model.beginEdit(model.tools[0])
        check(model.customSectionTitle == "编辑工具" && model.formHint != nil, "editing title and hint")
        model.formName = "Demo Panel v2"
        check(model.saveForm() == true && model.tools[0].name == "Demo Panel v2", "model edits existing tool")
        model.delete(id: savedID)
        check(model.tools.isEmpty, "model deletes tool")

        let corruptModel = ToolboxModel(store: corruptStore)
        corruptModel.reload()
        check(corruptModel.loadError != nil, "corrupt model records loadError")
        corruptModel.beginAdd()
        corruptModel.formName = "Safe"
        corruptModel.formURL = "https://example.com/tool"
        check(corruptModel.saveForm() == false, "corrupt model refuses to overwrite broken file")

        // 8. HUDWindowLayout geometry & clamping
        let screenVF = CGRect(x: 0, y: 25, width: 1440, height: 875) // maxY = 900
        let start356 = CGRect(x: 100, y: 560, width: 356, height: 320) // maxY = 880
        let expandedStandard = HUDWindowLayout.resizedFrame(
            currentFrame: start356,
            targetSize: WebToolSize.standard.cgSize,
            visibleFrame: screenVF
        )
        check(expandedStandard.size == CGSize(width: 520, height: 640), "expanded standard size")
        check(expandedStandard.maxY == 880, "top-anchored maxY preserved")
        check(expandedStandard.origin.x == 100, "x preserved when inside screen")

        // Expanding near right edge clamps inside visibleFrame
        let nearRight = CGRect(x: 1076, y: 560, width: 356, height: 320)
        let expandedWideRight = HUDWindowLayout.resizedFrame(
            currentFrame: nearRight,
            targetSize: WebToolSize.wide.cgSize,
            visibleFrame: screenVF
        )
        check(expandedWideRight.size == CGSize(width: 720, height: 680), "wide size kept")
        check(expandedWideRight.maxX == screenVF.maxX - 8, "clamped to right edge minus margin")
        check(expandedWideRight.maxY == 880, "top edge kept when clamped right")

        // Expanding near bottom edge clamps bottom inside visibleFrame
        let nearBottom = CGRect(x: 100, y: 40, width: 356, height: 320) // maxY = 360
        let expandedTallBottom = HUDWindowLayout.resizedFrame(
            currentFrame: nearBottom,
            targetSize: WebToolSize.wide.cgSize,
            visibleFrame: screenVF
        )
        check(expandedTallBottom.minY >= screenVF.minY + 4, "clamped above bottom edge")
        check(expandedTallBottom.maxY <= screenVF.maxY - 4, "stays below top edge")

        // Returning to 356pt shrinks cleanly top-anchored
        let shrunk = HUDWindowLayout.resizedFrame(
            currentFrame: expandedStandard,
            targetSize: CGSize(width: 356, height: 300),
            visibleFrame: screenVF
        )
        check(shrunk.size == CGSize(width: 356, height: 300) && shrunk.maxY == 880, "shrinks back to 356pt top-anchored")

        // Secondary display with non-zero origin & small bounds clamps size
        let smallVF = CGRect(x: 1440, y: 50, width: 640, height: 500)
        let smallResult = HUDWindowLayout.resizedFrame(
            currentFrame: CGRect(x: 1500, y: 200, width: 356, height: 300),
            targetSize: WebToolSize.wide.cgSize,
            visibleFrame: smallVF
        )
        check(smallResult.width <= smallVF.width - 16 && smallResult.height <= smallVF.height - 8,
              "clamps oversized tool to small screen visibleFrame")
        check(smallResult.minX >= smallVF.minX + 8 && smallResult.maxX <= smallVF.maxX - 8,
              "respects non-zero secondary display origin")

        print("TOOLBOX TESTS PASSED: \(passed)")
    }
}
