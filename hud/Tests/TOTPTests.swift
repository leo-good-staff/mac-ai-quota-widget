import AppKit
import CoreImage
import Security

private actor MemoryStore: TOTPAccountStoring {
    var accounts: [SavedTOTPAccount] = []
    var denied = false
    var reads: [UUID] = []

    func deny(_ flag: Bool) { denied = flag }
    func resetReads() { reads.removeAll() }
    func list() -> [SavedTOTPAccountSummary] {
        accounts.map { SavedTOTPAccountSummary(id: $0.id, label: $0.label) }
    }
    func load(id: UUID) throws -> SavedTOTPAccount? {
        reads.append(id)
        if denied { throw AccountStoreError.keychain(operation: "读取账户", status: errSecAuthFailed) }
        return accounts.first { $0.id == id }
    }
    func save(_ account: SavedTOTPAccount) { accounts.append(account) }
    func delete(id: UUID) { accounts.removeAll { $0.id == id } }
    func seed(_ account: SavedTOTPAccount) {
        accounts.removeAll { $0.id == account.id }
        accounts.append(account)
    }
    func removeDirectly(id: UUID) {
        accounts.removeAll { $0.id == id }
    }
}

@main
struct TOTPTests {
    @MainActor static func main() async {
        var passed = 0
        func check(_ ok: Bool, _ name: String) {
            guard ok else {
                print("FAIL  \(name)")
                exit(1)
            }
            passed += 1
        }
        do {
            // RFC 6238 Appendix B. Never display inputs, QR data or generated codes.
            let sample = String(repeating: "1234567890", count: 7)
            let vectors: [(Int, [String])] = [
                (59, ["94287082", "46119246", "90693936"]),
                (1111111109, ["07081804", "68084774", "25091201"]),
                (1111111111, ["14050471", "67062674", "99943326"]),
                (1234567890, ["89005924", "91819424", "93441116"]),
                (2000000000, ["69279037", "90698825", "38618901"]),
                (20000000000, ["65353130", "77737706", "47863826"])
            ]
            for (index, algorithm) in [TOTPAlgorithm.sha1, .sha256, .sha512].enumerated() {
                let key = Data(sample.utf8.prefix([20, 32, 64][index]))
                for (time, expected) in vectors {
                    let code = try TOTP.generate(secret: key, configuration: .init(algorithm: algorithm, digits: 8),
                                                 at: Date(timeIntervalSince1970: Double(time)))
                    check(code == expected[index], "RFC 6238 \(algorithm.rawValue) at \(time)")
                }
            }
            let base = String(repeating: "gezdgnbvgy3tqojq", count: 2)
            let bytes = Data(sample.utf8.prefix(20))
            check(try TOTP.decodeBase32(" \(base.prefix(8)) \(base.dropFirst(8))\n") == bytes, "Base32 normalization")
            check(try TOTP.decodeBase32("MY======") == Data("f".utf8), "Base32 padding")
            for bad in ["", " ", "A", "A0", "MY=", "M=Y", "MZ", "🔐"] {
                check((try? TOTP.decodeBase32(bad)) == nil, "invalid Base32")
            }
            let uri = "otpauth://totp/RFC%20Test?secret=\(base)&algorithm=sha256&digits=8&period=60"
            let parsed = try QRImport.parse(uri)
            check(parsed == TOTPProvisioning(secret: base, label: "RFC Test", algorithm: "SHA256", digits: 8, period: 60),
                  "parse provisioning fields")
            for bad in ["", "https://totp/X?secret=AA", "otpauth://hotp/X?secret=AA", "otpauth://totp/X",
                        "otpauth://totp/?secret=AA", "otpauth://totp/X?secret=0", uri + "&SECRET=AA",
                        uri + "#fragment", uri.replacingOccurrences(of: "sha256", with: "md5"),
                        uri.replacingOccurrences(of: "digits=8", with: "digits=7"),
                        uri.replacingOccurrences(of: "period=60", with: "period=0")] {
                check((try? QRImport.parse(bad)) == nil, "reject invalid URI")
            }
            let qr = CIFilter(name: "CIQRCodeGenerator", parameters: ["inputMessage": Data(uri.utf8)])!
                .outputImage!.transformed(by: CGAffineTransform(scaleX: 10, y: 10))
            let extent = qr.extent.insetBy(dx: -40, dy: -40)
            let image = CIContext().createCGImage(qr.composited(over: CIImage(color: .white)), from: extent)!
            check(try QRImport.recognize(image) == parsed, "Vision QR recognition")

            let store = MemoryStore()
            let model = TOTPModel(store: store)
            await model.reload()
            check(model.accounts.isEmpty && model.selected == nil, "empty store")
            model.form.input = base
            await model.save()
            check(model.message != nil && model.accounts.isEmpty, "reject blank name")
            model.form.label = "Test"
            model.form.period = "0"
            await model.save()
            check(model.accounts.isEmpty, "reject period zero")
            model.form.period = "30"
            await model.save()
            guard let first = model.selected else { throw AccountStoreError.invalidSecret }
            check(first.secret == bytes && first.configuration == .init(), "manual save and select")
            check(model.form.input.isEmpty && model.message == nil, "clear after save")
            let lastSecond = Date(timeIntervalSince1970: 59)
            check(first.code(at: lastSecond) == "287082", "six digits")
            check(first.secondsRemaining(at: lastSecond) == 1, "countdown")
            check(first.secondsRemaining(at: lastSecond.addingTimeInterval(1)) == 30, "countdown rollover")
            check(TOTPModel.grouped("012345") == "012 345" && TOTPModel.grouped("01234567") == "0123 4567", "grouping")
            let item = TOTPModel.clipboardItem("287082")
            check(item.string(forType: .string) == "287082" &&
                  item.types.contains(.init("org.nspasteboard.ConcealedType")), "concealed copy")

            check(AccountStore.productionService == "tech.luban.local-totp.saved-accounts", "shared service")
            let payload = try JSONEncoder().encode(StoredPayload(account: first))
            let json = try JSONSerialization.jsonObject(with: payload) as! [String: Any]
            check(Set(json.keys) == ["version","label","secret","algorithm","period","digits"] &&
                  json["version"] as? Int == 1 && json["secret"] as? String == bytes.base64EncodedString() &&
                  json["label"] as? String == "Test" && json["algorithm"] as? String == "SHA1" &&
                  json["digits"] as? Int == 6 && json["period"] as? Int == 30, "LocalTOTP v1 JSON")
            check(try AccountStore.decodeAccount([kSecAttrAccount as String: first.id.uuidString.lowercased(),
                                                  kSecValueData as String: payload], expectedID: first.id) == first, "v1 decode")
            let attrs: [String: Any] = [kSecAttrAccount as String: first.id.uuidString.lowercased(),
                                        kSecValueData as String: payload]
            check((try? AccountStore.decodeAccount(attrs, expectedID: UUID())) == nil, "reject mismatched ID")
            var invalid = json
            invalid["version"] = 2
            var corrupt = attrs
            corrupt[kSecValueData as String] = try JSONSerialization.data(withJSONObject: invalid)
            check((try? AccountStore.decodeAccount(corrupt, expectedID: first.id)) == nil, "reject unknown payload version")
            for status in [errSecUserCanceled, errSecInteractionNotAllowed] {
                let error = AccountStoreError.keychain(operation: "读取账户", status: status)
                check(error.localizedDescription.contains("授权"), "authorization guidance")
            }
            model.setInput(uri + "&secret=AA")
            check(model.message != nil, "invalid paste guidance")
            await model.save()
            check(model.accounts.count == 1, "invalid paste not saved")
            model.setInput(uri)
            check(model.form.label == parsed.label && model.form.input == base && model.form.period == "60" &&
                  model.form.algorithm == .sha256 && model.form.digits == 8, "paste populates fields")
            await model.save()
            guard let second = model.selected else { throw AccountStoreError.invalidSecret }
            check(second.id != first.id && model.accounts.count == 2, "select new account")
            let fresh = TOTPModel(store: store)
            await fresh.reload()
            check(fresh.selected == first, "default first account")
            check(await store.reads == [first.id, second.id, first.id], "load selected only")
            await store.deny(true)
            await fresh.select(second.id)
            check(fresh.selected == nil && fresh.message?.contains("授权") == true, "authorization failure clears stale code")
            await store.deny(false)
            await fresh.reload()
            check(fresh.selected == second, "retry failed selection")
            await fresh.delete(second.id)
            check(fresh.selected == first && fresh.accounts.count == 1, "delete selected")
            await fresh.delete(first.id)
            check(fresh.selected == nil && fresh.accounts.isEmpty, "delete last")
            fresh.setInput(uri)
            fresh.cancelForm()
            check(fresh.form.input.isEmpty, "cancel clears input")

            // CachingTOTPAccountStore tests
            let backing = MemoryStore()
            let cachedStore = CachingTOTPAccountStore(wrapping: backing)
            let acctA = try SavedTOTPAccount(label: "Account A", secret: bytes, configuration: .init())
            let acctB = try SavedTOTPAccount(label: "Account B", secret: bytes, configuration: .init(algorithm: .sha256, digits: 8, period: 60))
            await backing.seed(acctA)
            await backing.seed(acctB)

            // 1. Repeated load(id:) hits underlying store only once
            let loadedA1 = try await cachedStore.load(id: acctA.id)
            let loadedA2 = try await cachedStore.load(id: acctA.id)
            let loadedA3 = try await cachedStore.load(id: acctA.id)
            check(loadedA1 == acctA && loadedA2 == acctA && loadedA3 == acctA, "cache returns equal account")
            check(await backing.reads == [acctA.id], "repeated load triggers underlying load once")

            // 2. Switching A -> B -> A triggers underlying load once for A and once for B
            let loadedB1 = try await cachedStore.load(id: acctB.id)
            let loadedA4 = try await cachedStore.load(id: acctA.id)
            let loadedB2 = try await cachedStore.load(id: acctB.id)
            check(loadedB1 == acctB && loadedA4 == acctA && loadedB2 == acctB, "switch A->B->A returns expected accounts")
            check(await backing.reads == [acctA.id, acctB.id], "switch A->B->A reads A and B once each")

            // 3. save(account) populates cache so subsequent load(account.id) triggers 0 underlying loads
            let acctC = try SavedTOTPAccount(label: "Account C", secret: bytes, configuration: .init())
            try await cachedStore.save(acctC)
            let loadedC = try await cachedStore.load(id: acctC.id)
            check(loadedC == acctC, "save write-through returns saved account")
            check(await backing.reads == [acctA.id, acctB.id], "load after save hits cache with zero extra reads")

            // 4. delete(id:) evicts cache; clearCache() forces re-read on next load(id:)
            try await cachedStore.delete(id: acctC.id)
            check(try await cachedStore.load(id: acctC.id) == nil, "deleted account returns nil")
            await backing.seed(acctC)
            let loadedCAfterDelete = try await cachedStore.load(id: acctC.id)
            check(loadedCAfterDelete == acctC, "load after delete+reseed reads from backing store")
            check(await backing.reads == [acctA.id, acctB.id, acctC.id, acctC.id], "delete evicted cache entry")

            // list() prunes externally deleted accounts from cache
            await backing.removeDirectly(id: acctC.id)
            _ = try await cachedStore.list()
            await backing.seed(acctC)
            _ = try await cachedStore.load(id: acctC.id)
            check(await backing.reads.filter { $0 == acctC.id }.count == 3, "list prunes externally deleted account from cache")

            // 5. clearCache() forces underlying read on next load(id:)
            await backing.resetReads()
            await cachedStore.clearCache()
            let reloadedA = try await cachedStore.load(id: acctA.id)
            let readsAfterClear = await backing.reads
            check(reloadedA == acctA && readsAfterClear == [acctA.id], "clearCache forces underlying re-read")

            // 6. TOTPModel integration: re-entering view (reload) uses cache, force reload clears cache
            await backing.resetReads()
            let cachedModelStore = CachingTOTPAccountStore(wrapping: backing)
            let sharedModel = TOTPModel(store: cachedModelStore)
            await sharedModel.reload()
            let initialModelReads = await backing.reads
            check(sharedModel.selected == acctA && initialModelReads == [acctA.id], "initial model load reads selected once")
            await sharedModel.select(acctB.id)
            await sharedModel.select(acctA.id)
            await sharedModel.reload() // simulate leaving TOTPView and coming back
            let cachedModelReads = await backing.reads
            check(sharedModel.selected == acctA && cachedModelReads == [acctA.id, acctB.id], "re-entering TOTPView hits cache with zero extra reads")
            await sharedModel.reload(clearingCache: true) // simulate manual refresh button
            let forceReloadReads = await backing.reads
            check(sharedModel.selected == acctA && forceReloadReads == [acctA.id, acctB.id, acctA.id], "manual refresh clears cache and re-reads")

            print("TOTP TESTS PASSED: \(passed)")
        } catch {
            print("FAIL  unexpected TOTP test error (details withheld)")
            exit(1)
        }
    }
}
