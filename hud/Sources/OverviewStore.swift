import Foundation

struct OverviewStore {
    static let key = "aiqh.overviewLayoutV1"
    let defaults: UserDefaults

    // nil means quarantined bytes. A fresh installation has a valid, empty model.
    func read() -> OverviewLayout? {
        guard let raw = defaults.object(forKey: Self.key) else { return OverviewLayout() }
        guard let bytes = raw as? Data,
              let decoded = try? JSONDecoder().decode(OverviewLayout.self, from: bytes) else { return nil }
        return decoded.normalized()
    }

    func write(_ layout: OverviewLayout) -> Bool {
        guard layout.normalized() == layout,
              let data = try? JSONEncoder().encode(layout) else { return false }
        defaults.set(data, forKey: Self.key)
        return defaults.object(forKey: Self.key) as? Data == data
    }
}
