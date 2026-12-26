import Foundation
import CoreGraphics

private var failures = 0

private func check(_ cond: Bool, _ name: String) {
    if cond {
        print("PASS  \(name)")
    } else {
        print("FAIL  \(name)")
        failures += 1
    }
}

private func checkClose(_ a: Double?, _ b: Double, _ eps: Double = 0.01, _ name: String) {
    if let a, abs(a - b) <= eps {
        print("PASS  \(name)")
    } else {
        print("FAIL  \(name) (got \(String(describing: a)), want \(b))")
        failures += 1
    }
}

private func checkReset(_ g: GaugeDatum?, _ text: String, _ style: ResetStyle, _ name: String) {
    guard let g else {
        print("FAIL  \(name) (gauge missing)")
        failures += 1
        return
    }
    if g.resetText == text, g.resetStyle == style {
        print("PASS  \(name)")
    } else {
        print("FAIL  \(name) (got \(String(describing: g.resetText)) \(g.resetStyle), want \(text) \(style))")
        failures += 1
    }
}

private func dict(_ json: String) -> [String: Any] {
    let data = json.data(using: .utf8)!
    return (try! JSONSerialization.jsonObject(with: data)) as! [String: Any]
}

private func channel(_ snap: WidgetSnapshot, _ id: String) -> ChannelQuota? {
    snap.channels.first { $0.id == id }
}

private func gauge(_ c: ChannelQuota?, _ period: String) -> GaugeDatum? {
    c?.gauges.first { $0.period == period }
}

// MARK: - Fixed clock
//
// Every parser test runs against `fixedNow`, so reset labels never depend on the
// wall clock. Expected strings are formatted in the test machine's time zone,
// which keeps the suite valid in any time zone.

private let fixedNow = ISO8601DateFormatter().date(from: "2099-01-01T00:00:00Z")!
private let NOW = ISO8601DateFormatter().string(from: fixedNow)

private func iso(_ d: Date) -> String { ISO8601DateFormatter().string(from: d) }

/// ISO timestamp at `fixedNow` plus the given offset.
private func at(days: Int = 0, hours: Int = 0, minutes: Int = 0, seconds: Int = 0) -> String {
    iso(fixedNow.addingTimeInterval(TimeInterval(days * 86400 + hours * 3600 + minutes * 60 + seconds)))
}

/// `iso` rendered in the local time zone with the given format (same rule as the HUD).
private func local(_ iso: String, _ format: String) -> String {
    let f = DateFormatter()
    f.locale = Locale(identifier: "en_US_POSIX")
    f.dateFormat = format
    return f.string(from: ISO8601DateFormatter().date(from: iso)!)
}

private func hhmm(_ iso: String) -> String { local(iso, "HH:mm") }
private func mmdd(_ iso: String) -> String { local(iso, "MM-dd") }

// Reset instants relative to `fixedNow`; the layout mirrors the live
private let tCodexWeek = at(days: 10, hours: 11, minutes: 1, seconds: 18)
private let tBailianMonth = at(days: 27, hours: 16)
private let tGemini5h = at(hours: 7, minutes: 8, seconds: 25)
private let tGeminiWeekRow = at(days: 12, hours: 15, minutes: 53, seconds: 9)
private let tAgyWeek = at(days: 10, hours: 16, minutes: 37, seconds: 36)
private let tMiniMax5h = at(hours: 7, minutes: 47, seconds: 25)
private let tMiniMaxWeek = at(days: 13, hours: 2, minutes: 35, seconds: 5)
private let tKimiWeek = at(days: 9, hours: 4, minutes: 44, seconds: 43)
private let tKimi5h = at(hours: 7, minutes: 44, seconds: 43)
private let tWorkBuddy = at(days: 23, hours: 9, minutes: 34, seconds: 20)

private let sampleWidget = """
{
  "enabledProviders": ["codex","alibabatokenplan","antigravity","minimax","kimi","workbuddy"],
  "generatedAt": "\(NOW)",
  "usageBarsShowUsed": true,
  "entries": [
    {"provider": "codex", "updatedAt": "\(NOW)",
     "secondary": {"resetDescription": "1月11日 19:01", "resetsAt": "\(tCodexWeek)", "usedPercent": 31, "windowMinutes": 10080},
     "usageRows": [{"id": "weekly", "title": "每周", "percentLeft": 69,
                    "window": {"resetsAt": "\(tCodexWeek)", "usedPercent": 31, "windowMinutes": 10080}}]},
    {"provider": "alibabatokenplan", "updatedAt": "\(NOW)",
     "primary": {"resetsAt": "\(tBailianMonth)", "usedPercent": 51.69460372820978, "windowMinutes": 43200},
     "usageRows": [{"id": "primary", "title": "Credits", "percentLeft": 48.30539627179022}]},
    {"provider": "antigravity", "updatedAt": "\(NOW)",
     "primary": {"resetDescription": "5-hour limit", "resetsAt": "\(tGemini5h)", "usedPercent": 4.044300317764282, "windowMinutes": 300},
     "secondary": {"resetDescription": "weekly limit", "resetsAt": "\(tAgyWeek)", "usedPercent": 50, "windowMinutes": 10080},
     "usageRows": [
       {"id": "antigravity-quota-summary-gemini-5h", "title": "Gemini 5-hour", "percentLeft": 95.95569968223572,
        "window": {"resetsAt": "\(tGemini5h)", "usedPercent": 4.044300317764282, "windowMinutes": 300}},
       {"id": "antigravity-quota-summary-gemini-weekly", "title": "Gemini weekly", "percentLeft": 97.87708520889282,
        "window": {"resetsAt": "\(tGeminiWeekRow)", "usedPercent": 2.12291479110718, "windowMinutes": 10080}},
       {"id": "antigravity-quota-summary-3p-5h", "title": "Claude/GPT 5-hour", "percentLeft": 100,
        "window": {"resetsAt": "1970-01-01T00:00:00Z", "usedPercent": 0, "windowMinutes": 300}},
       {"id": "antigravity-quota-summary-3p-weekly", "title": "Claude/GPT weekly", "percentLeft": 50,
        "window": {"resetsAt": "\(tAgyWeek)", "usedPercent": 50, "windowMinutes": 10080}}]},
    {"provider": "minimax", "updatedAt": "\(NOW)",
     "primary": {"resetDescription": "Resets in 5 hours", "resetsAt": "\(tMiniMax5h)", "usedPercent": 0, "windowMinutes": 300},
     "secondary": {"resetDescription": "Resets in 6 days", "resetsAt": "\(tMiniMaxWeek)", "usedPercent": 6, "windowMinutes": 10080},
     "usageRows": [{"id": "primary", "title": "Prompts", "percentLeft": 100},
                   {"id": "secondary", "title": "Window", "percentLeft": 94}]},
    {"provider": "kimi", "updatedAt": "\(NOW)",
     "primary": {"resetsAt": "\(tKimiWeek)", "usedPercent": 32.14, "windowMinutes": 10080},
     "secondary": {"resetsAt": "\(tKimi5h)", "usedPercent": 0, "windowMinutes": 300},
     "usageRows": [{"id": "primary", "title": "7-day usage", "percentLeft": 67.86},
                   {"id": "secondary", "title": "5-hour usage", "percentLeft": 100},
                   {"id": "kimi-monthly", "title": "Total usage", "percentLeft": 63.94}]},
    {"provider": "workbuddy", "updatedAt": "\(NOW)",
     "primary": {"resetDescription": "1,050.43 / 52,100 credits left", "resetsAt": "\(tWorkBuddy)", "usedPercent": 98.12419230707692},
     "usageRows": [{"id": "primary", "title": "Credits", "percentLeft": 1.8758076929230754}]}
  ]
}
"""

private let sampleAO = """
{
  "api_version": 1,
  "generated_at": "2099-01-01T00:00:00Z",
  "rotation": {
    "role": "worker", "state": "ok",
    "candidates": [],
    "preview": [
      {"step": 1, "model": "gpt-6.2-sol", "provider": "codex", "score": 2.0, "quota_pct": 69.0, "quota_state": "measured", "tie_band_size": 2},
      {"step": 2, "model": "kimi-code/k3.1-pro", "provider": "kimi-code", "score": 2.0, "quota_pct": 67.9, "quota_state": "measured", "tie_band_size": 1}
    ]
  },
  "watchdog": {"state": "healthy", "label": "tech.luban.ao-pool-watchdog", "pid": 1234, "launchd_loaded": true, "last_check_age_s": 5.7},
  "codex": {"alignment": "aligned", "remaining_pct": 69.0, "quota_state": "measured", "plan": "pro"},
  "channels": [
    {"identity_id": "codex", "kind": "routing", "fp8": "aaaaaaaa", "fp_status": "ok", "last_action": "ao_pool_refresh", "last_action_state": "done"},
    {"identity_id": "minimax_exec", "kind": "exec", "fp8": "bbbbbbbb", "fp_status": "ok", "last_action": "minimax_sync", "last_action_state": "app_unobserved"},
    {"identity_id": "workbuddy_chrome", "kind": "monitor", "fp8": null, "fp_status": "unreachable", "needs_app_refresh": true}
  ]
}
"""

func runParserTests() -> Int32 {
    testStandaloneQuota()
    let snap = WidgetSnapshotParser.parse(dict(sampleWidget), now: fixedNow)

    // MARK: widget snapshot — full 7-channel happy path from usageRows
    check(snap.channels.count == 7, "parses 7 provider channels")
    check(snap.channels.map(\.id) == ["codex", "agy-gemini", "agy-claude", "kimi", "alibabatokenplan", "minimax", "workbuddy"],
          "channels in display order")

    // Codex: 1 gauge (周)
    let codex = channel(snap, "codex")
    check(codex?.gauges.count == 1, "codex has 1 gauge")
    checkClose(gauge(codex, "周")?.remaining, 69, 0.01, "codex weekly remaining from usageRows")
    checkReset(gauge(codex, "周"), mmdd(tCodexWeek), .normal, "codex 周 reset = MM-dd")

    // Gemini: 2 gauges (周 + 5h); the weekly row carries its own reset, distinct from the secondary window
    let gemini = channel(snap, "agy-gemini")
    check(gemini?.gauges.map(\.period) == ["周", "5h"], "gemini gauges sorted 周 -> 5h")
    checkClose(gauge(gemini, "周")?.remaining, 97.877, 0.001, "gemini weekly from summary row")
    checkClose(gauge(gemini, "5h")?.remaining, 95.9557, 0.001, "gemini 5h from summary row")
    checkReset(gauge(gemini, "周"), mmdd(tGeminiWeekRow), .normal, "gemini 周 reset = MM-dd from the row's own window")
    check(mmdd(tGeminiWeekRow) != mmdd(tAgyWeek), "gemini weekly row time differs from the secondary window time")
    checkReset(gauge(gemini, "5h"), hhmm(tGemini5h), .hourly, "gemini 5h reset = HH:mm (within 24h)")

    // Claude: 2 gauges (周 + 5h); a full 5h window reports epoch-0
    let claude = channel(snap, "agy-claude")
    check(claude?.gauges.map(\.period) == ["周", "5h"], "claude gauges sorted 周 -> 5h")
    checkClose(gauge(claude, "周")?.remaining, 50, 0.01, "claude weekly from 3p summary row")
    checkClose(gauge(claude, "5h")?.remaining, 100, 0.01, "claude 5h from 3p summary row")
    checkReset(gauge(claude, "周"), mmdd(tAgyWeek), .normal, "claude 周 reset = MM-dd")
    checkReset(gauge(claude, "5h"), "满额", .muted, "claude 5h epoch-0 at 100% reads 满额")

    // A provider sometimes replaces all four summaries with two untyped 100% windows.
    let degradedRoot = dict("""
    {"generatedAt":"\(at(minutes: 1))","entries":[{"provider":"antigravity","updatedAt":"\(at(minutes: 1))",
      "primary":{"usedPercent":0,"resetsAt":"\(at(days: 7))"},
      "secondary":{"usedPercent":0,"resetsAt":"\(at(days: 7))"},
      "usageRows":[{"id":"primary","title":"Gemini Models","percentLeft":100},
                   {"id":"secondary","title":"Claude and GPT","percentLeft":100}]}]}
    """)
    let degraded = WidgetSnapshotParser.parse(degradedRoot, now: fixedNow)
    let later = fixedNow.addingTimeInterval(60)
    let roots = WidgetSnapshotParser.orderedRoots(degradedRoot, dict(sampleWidget))
    let latest = WidgetSnapshotParser.parse(roots[0], now: later)
    let other = WidgetSnapshotParser.parse(roots[1], now: later)
    let merged = latest.preservingAntigravity(from: other, previous: nil, now: later)
    let history = degraded.preservingAntigravity(from: nil, previous: merged, now: later)
    let expired = degraded.preservingAntigravity(from: nil, previous: history,
                                                now: later.addingTimeInterval(86400))
    check(merged.generatedAt == later && channel(merged, "codex") == channel(degraded, "codex"),
          "new native timestamp and other cards survive AGY repair")
    check(expired == degraded, "repeated merges never renew the original 24h deadline")
    check(snap.preservingAntigravity(from: degraded, previous: degraded, now: later) == snap,
          "fresh summaries win immediately after recovery")
    let weekly = AOSnapshotParser.parse(dict("""
    {"rotation_roles":{
      "worker":{"candidates":[{"provider":"agy-gemini","quota_state":"stale","quota_pct":90}]},
      "planner":{"candidates":[{"provider":"agy-gemini","quota_state":"measured","quota_pct":61.6},
                               {"provider":"agy-claude","quota_state":"measured","quota_pct":4.5}]}},
     "rotation":{"candidates":[{"provider":"agy-claude","quota_state":"stale","quota_pct":99}]}}
    """)).agyWeeklyFallback
    check(weekly == ["agy-gemini": 61.6, "agy-claude": 4.5], "measured wins across roles and top rotation")
    let legacyWeekly = AOSnapshotParser.parse(dict("""
    {"rotation":{"candidates":[{"provider":"agy-gemini","quota_state":"stale","quota_pct":0},
                               {"provider":"agy-gemini","quota_state":"measured","quota_pct":101},
                               {"provider":"agy-claude","quota_state":"unknown","quota_pct":100},
                               {"provider":"agy-claude","quota_state":"measured","quota_pct":true}]}}
    """)).agyWeeklyFallback
    check(legacyWeekly == ["agy-gemini": 0], "legacy top rotation accepts stale zero and rejects invalid data")
    for id in ["agy-gemini", "agy-claude"] {
        let card = channel(degraded, id)
        let full = channel(snap, id)
        check(card?.isDegradedAntigravity == true && full?.isDegradedAntigravity == false,
              "\(id) distinguishes two rows from four summaries")
        check(card?.gauges.map(\.period) == ["周", "5h"], "\(id) untyped window keeps weekly slot")
        check(card?.gauges.first?.remaining == 100 && card?.gauges.last?.remaining == nil,
              "\(id) untyped window never fills 5h")
        check(channel(merged, id) == full && channel(history, id) == full, "\(id) retains manual then memory")
        let repaired = card?.applyingAntigravityWeeklyFallback(weekly[id])
        check(repaired?.gauges.first?.remaining == weekly[id] && repaired?.gauges.last == card?.gauges.last,
              "\(id) bridge repairs only weekly percentage")
        check(full?.applyingAntigravityWeeklyFallback(weekly[id]) == full &&
              card?.applyingAntigravityWeeklyFallback(.nan) == card, "\(id) protects valid readings")
    }

    // Kimi: 3 gauges (月 + 周 + 5h)
    let kimi = channel(snap, "kimi")
    check(kimi?.gauges.map(\.period) == ["月", "周", "5h"], "kimi gauges sorted 月 -> 周 -> 5h")
    checkClose(gauge(kimi, "月")?.remaining, 63.94, 0.01, "kimi monthly from kimi-monthly row")
    checkClose(gauge(kimi, "周")?.remaining, 67.86, 0.001, "kimi weekly from primary row")
    checkClose(gauge(kimi, "5h")?.remaining, 100, 0.01, "kimi 5h from secondary row")
    checkReset(gauge(kimi, "月"), "—", .muted, "kimi 月 has no reset time (—)")
    checkReset(gauge(kimi, "周"), mmdd(tKimiWeek), .normal, "kimi 周 reset = MM-dd")
    checkReset(gauge(kimi, "5h"), hhmm(tKimi5h), .hourly, "kimi 5h reset = HH:mm")

    // 百炼: 1 gauge (月)
    let bailian = channel(snap, "alibabatokenplan")
    check(bailian?.gauges.count == 1, "bailian has 1 gauge")
    checkClose(gauge(bailian, "月")?.remaining, 48.305, 0.001, "bailian monthly from primary row")
    checkReset(gauge(bailian, "月"), mmdd(tBailianMonth), .normal, "bailian 月 reset = MM-dd (local tz)")

    // MiniMax: 2 gauges (周 throttling + 5h)
    let mm = channel(snap, "minimax")
    check(mm?.gauges.map(\.period) == ["周", "5h"], "minimax gauges sorted 周 -> 5h")
    checkClose(gauge(mm, "周")?.remaining, 94, 0.01, "minimax weekly (throttling window)")
    checkClose(gauge(mm, "5h")?.remaining, 100, 0.01, "minimax 5h")
    checkReset(gauge(mm, "周"), mmdd(tMiniMaxWeek), .normal, "minimax 周 reset = MM-dd")
    checkReset(gauge(mm, "5h"), hhmm(tMiniMax5h), .hourly, "minimax 5h reset = HH:mm")

    // WorkBuddy: 1 gauge (月) + compact credits line
    let wb = channel(snap, "workbuddy")
    check(wb?.gauges.count == 1, "workbuddy has 1 gauge")
    checkClose(gauge(wb, "月")?.remaining, 1.876, 0.001, "workbuddy remaining from primary row")
    checkReset(gauge(wb, "月"), mmdd(tWorkBuddy), .normal, "workbuddy 月 reset = MM-dd")
    check(wb?.subText == "1,050/52.1k分", "workbuddy subText = 1,050/52.1k分")
    check(wb?.detailTooltip == "剩余 1,050 / 52,100 积分", "workbuddy detailTooltip = 剩余 1,050 / 52,100 积分")
    check(snap.channels.filter { $0.id != "workbuddy" }.allSatisfy { $0.subText == nil && $0.detailTooltip == nil },
          "other channels carry no credits line")

    check(snap.channels.allSatisfy { !$0.isStale }, "fresh entries are not stale")

    // MARK: Claude 5h once consumed: a real reset time replaces 满额
    let consumed = """
    {"entries": [
      {"provider": "antigravity", "updatedAt": "\(NOW)",
       "usageRows": [
         {"id": "antigravity-quota-summary-3p-5h", "percentLeft": 62.5,
          "window": {"resetsAt": "\(at(hours: 2, minutes: 30))", "usedPercent": 37.5, "windowMinutes": 300}},
         {"id": "antigravity-quota-summary-gemini-5h", "percentLeft": 100,
          "window": {"resetsAt": "\(at(hours: 4))", "usedPercent": 0, "windowMinutes": 300}}
       ]}
    ]}
    """
    let co = WidgetSnapshotParser.parse(dict(consumed), now: fixedNow)
    checkReset(gauge(channel(co, "agy-claude"), "5h"), hhmm(at(hours: 2, minutes: 30)), .hourly,
               "claude 5h shows HH:mm once the window is consumed")
    checkReset(gauge(channel(co, "agy-gemini"), "5h"), hhmm(at(hours: 4)), .hourly,
               "a full hourly window with a valid reset time shows the time, not 满额")

    // MARK: epoch-0 placeholders never leak
    let epoch = """
    {"entries": [
      {"provider": "antigravity", "updatedAt": "\(NOW)",
       "primary": {"resetsAt": "1970-01-01T00:00:00Z", "usedPercent": 0, "windowMinutes": 300},
       "usageRows": [
         {"id": "antigravity-quota-summary-gemini-5h", "percentLeft": 100},
         {"id": "antigravity-quota-summary-3p-5h", "percentLeft": 40,
          "window": {"resetsAt": "1969-12-31T23:59:59Z", "usedPercent": 60, "windowMinutes": 300}},
         {"id": "antigravity-quota-summary-gemini-weekly", "percentLeft": 80,
          "window": {"resetsAt": "1970-01-01T00:00:00Z"}}
       ]}
    ]}
    """
    let ep = WidgetSnapshotParser.parse(dict(epoch), now: fixedNow)
    checkReset(gauge(channel(ep, "agy-gemini"), "5h"), "满额", .muted,
               "epoch-0 in the fallback window + 100% reads 满额")
    checkReset(gauge(channel(ep, "agy-claude"), "5h"), "—", .muted,
               "epoch-0 with a partly used hourly window reads —")
    checkReset(gauge(channel(ep, "agy-gemini"), "周"), "—", .muted,
               "epoch-0 on a long window reads —")

    // MARK: hourly reset farther than 24h falls back to the date
    let far = """
    {"entries": [
      {"provider": "minimax", "updatedAt": "\(NOW)",
       "usageRows": [{"id": "primary", "percentLeft": 50,
                      "window": {"resetsAt": "\(at(days: 1, hours: 6))", "usedPercent": 50, "windowMinutes": 300}}]}
    ]}
    """
    let fr = WidgetSnapshotParser.parse(dict(far), now: fixedNow)
    checkReset(gauge(channel(fr, "minimax"), "5h"), mmdd(at(days: 1, hours: 6)), .normal,
               "hourly reset >= 24h away reads MM-dd")

    // MARK: resetLabel rules
    func lbl(period: String, date: Date?, remaining: Double?, now: Date) -> (text: String, style: ResetStyle) {
        ParserUtil.resetLabel(period: period, date: date, remaining: remaining, now: now)
    }
    check(lbl(period: "5h", date: fixedNow.addingTimeInterval(3600), remaining: 50, now: fixedNow)
          == (hhmm(at(hours: 1)), .hourly), "resetLabel: hourly within 24h -> HH:mm .hourly")
    check(lbl(period: "5h", date: fixedNow.addingTimeInterval(24 * 3600), remaining: 50, now: fixedNow)
          == (mmdd(at(days: 1)), .normal), "resetLabel: hourly exactly 24h away -> MM-dd .normal")
    check(lbl(period: "5h", date: fixedNow.addingTimeInterval(24 * 3600 - 60), remaining: 50, now: fixedNow)
          == (hhmm(at(hours: 23, minutes: 59)), .hourly), "resetLabel: hourly 23h59m away -> HH:mm .hourly")
    check(lbl(period: "1h", date: fixedNow.addingTimeInterval(600), remaining: 50, now: fixedNow)
          == (hhmm(at(minutes: 10)), .hourly), "resetLabel: 1h period follows the hourly rule")
    check(lbl(period: "5h", date: nil, remaining: 100, now: fixedNow) == ("满额", .muted),
          "resetLabel: full hourly window without a time -> 满额")
    check(lbl(period: "5h", date: nil, remaining: 99.95, now: fixedNow) == ("满额", .muted),
          "resetLabel: 99.95% counts as full")
    check(lbl(period: "5h", date: nil, remaining: 99.94, now: fixedNow) == ("—", .muted),
          "resetLabel: hourly window below 99.95% without a time -> —")
    check(lbl(period: "5h", date: nil, remaining: nil, now: fixedNow) == ("—", .muted),
          "resetLabel: unknown hourly remaining without a time -> —")
    check(lbl(period: "周", date: fixedNow.addingTimeInterval(3600), remaining: 50, now: fixedNow)
          == (mmdd(at(hours: 1)), .normal), "resetLabel: long window always reads MM-dd .normal")
    check(lbl(period: "月", date: nil, remaining: 50, now: fixedNow) == ("—", .muted),
          "resetLabel: long window without a time -> —")
    check(lbl(period: "周", date: ParserUtil.parseISO("1970-01-01T00:00:00Z"), remaining: 100, now: fixedNow)
          == ("—", .muted), "resetLabel: epoch-0 on a long window is dropped")

    // MARK: validResetDate
    check(ParserUtil.validResetDate(nil) == nil, "validResetDate: nil stays nil")
    check(ParserUtil.validResetDate(ParserUtil.parseISO("1970-01-01T00:00:00Z")) == nil,
          "validResetDate: epoch-0 is a placeholder")
    check(ParserUtil.validResetDate(ParserUtil.parseISO("1999-12-31T23:59:59Z")) == nil,
          "validResetDate: dates before 2000-01-01 are placeholders")
    let y2k = ParserUtil.parseISO("2000-01-01T00:00:00Z")
    check(ParserUtil.validResetDate(y2k) == y2k, "validResetDate: 2000-01-01T00:00:00Z is valid")
    check(ParserUtil.validResetDate(fixedNow) == fixedNow, "validResetDate: a real date passes through")

    // MARK: WorkBuddy credits
    check(WidgetSnapshotParser.abbreviatedCredits(52100) == "52.1k", "abbreviatedCredits: 52100 -> 52.1k")
    check(WidgetSnapshotParser.abbreviatedCredits(50000) == "50k", "abbreviatedCredits: 50000 -> 50k")
    check(WidgetSnapshotParser.abbreviatedCredits(10000) == "10k", "abbreviatedCredits: 10000 -> 10k")
    check(WidgetSnapshotParser.abbreviatedCredits(9999) == "9,999", "abbreviatedCredits: 9999 stays in full")
    check(WidgetSnapshotParser.abbreviatedCredits(5250) == "5,250", "abbreviatedCredits: 5250 stays in full")

    func wbCredits(_ desc: String?) -> ChannelQuota? {
        var primary: [String: Any] = ["usedPercent": 97.9, "windowMinutes": 43200]
        if let desc { primary["resetDescription"] = desc }
        let root: [String: Any] = ["entries": [[
            "provider": "workbuddy", "updatedAt": NOW,
            "primary": primary,
            "usageRows": [["id": "primary", "title": "Credits", "percentLeft": 2.09]]
        ]]]
        return channel(WidgetSnapshotParser.parse(root, now: fixedNow), "workbuddy")
    }
    let c1 = wbCredits("975.42 / 52,000 credits left")
    check(c1?.subText == "975/52k分" && c1?.detailTooltip == "剩余 975 / 52,000 积分",
          "credits: 975.42 / 52,000 -> 975/52k分")
    let c2 = wbCredits("975.42 / 5,000 credits left")
    check(c2?.subText == "975/5,000分" && c2?.detailTooltip == "剩余 975 / 5,000 积分",
          "credits: total below 10,000 stays in full")
    let c3 = wbCredits("12 / 1,050 credits left")
    check(c3?.subText == "12/1,050分" && c3?.detailTooltip == "剩余 12 / 1,050 积分",
          "credits: small values are not abbreviated")
    let c4 = wbCredits(nil)
    check(c4?.subText == nil && c4?.detailTooltip == nil, "credits: missing description -> no credits line")
    let c5 = wbCredits("credits left")
    check(c5?.subText == nil && c5?.detailTooltip == nil, "credits: description without a pair -> no credits line")
    let c6 = wbCredits("1,050.43 / 52,100 credits left")
    check(c6?.gauges.first?.period == "余" && c6?.gauges.first?.resetText == "—",
          "workbuddy without a reset time: period 余, reset —")

    // MARK: window fallback when usageRows are absent
    let noRows = """
    {"entries": [
      {"provider": "codex", "updatedAt": "\(NOW)", "secondary": {"usedPercent": 31, "windowMinutes": 10080, "resetsAt": "\(tCodexWeek)"}},
      {"provider": "minimax", "updatedAt": "\(NOW)",
       "primary": {"usedPercent": 12, "windowMinutes": 300},
       "secondary": {"usedPercent": 6, "windowMinutes": 10080}},
      {"provider": "kimi", "updatedAt": "\(NOW)",
       "primary": {"usedPercent": 32.14, "windowMinutes": 10080, "resetsAt": "\(tKimiWeek)"},
       "secondary": {"usedPercent": 4, "windowMinutes": 300, "resetsAt": "\(tKimi5h)"}}
    ]}
    """
    let nr = WidgetSnapshotParser.parse(dict(noRows), now: fixedNow)
    checkClose(gauge(channel(nr, "codex"), "周")?.remaining, 69, 0.01, "codex falls back to secondary window")
    checkReset(gauge(channel(nr, "codex"), "周"), mmdd(tCodexWeek), .normal, "codex reset falls back to the window")
    checkClose(gauge(channel(nr, "minimax"), "周")?.remaining, 94, 0.01, "minimax weekly falls back to secondary window")
    checkClose(gauge(channel(nr, "minimax"), "5h")?.remaining, 88, 0.01, "minimax 5h falls back to primary window")
    checkReset(gauge(channel(nr, "minimax"), "5h"), "—", .muted, "minimax 5h without any reset time reads —")
    check(gauge(channel(nr, "kimi"), "月")?.remaining == nil, "kimi monthly nil without row (no window fallback)")
    checkClose(gauge(channel(nr, "kimi"), "周")?.remaining, 67.86, 0.01, "kimi weekly falls back to primary window")
    checkClose(gauge(channel(nr, "kimi"), "5h")?.remaining, 96, 0.01, "kimi 5h falls back to secondary window")
    checkReset(gauge(channel(nr, "kimi"), "周"), mmdd(tKimiWeek), .normal, "kimi 周 reset falls back to the primary window")
    checkReset(gauge(channel(nr, "kimi"), "5h"), hhmm(tKimi5h), .hourly, "kimi 5h reset falls back to the secondary window")

    // MARK: period label mapping
    check(WidgetSnapshotParser.periodLabel(windowMinutes: nil) == "剩", "period nil -> 剩")
    check(WidgetSnapshotParser.periodLabel(windowMinutes: 30) == "1h", "period 30m -> 1h")
    check(WidgetSnapshotParser.periodLabel(windowMinutes: 60) == "1h", "period 60m -> 1h")
    check(WidgetSnapshotParser.periodLabel(windowMinutes: 300) == "5h", "period 300m -> 5h")
    check(WidgetSnapshotParser.periodLabel(windowMinutes: 1440) == "24h", "period 1440m -> 24h")
    check(WidgetSnapshotParser.periodLabel(windowMinutes: 10080) == "周", "period 10080m -> 周")
    check(WidgetSnapshotParser.periodLabel(windowMinutes: 43200) == "月", "period 43200m -> 月")

    // MARK: clamping / out-of-range protection
    let clamped = """
    {"entries": [
      {"provider": "codex", "updatedAt": "\(NOW)", "secondary": {"usedPercent": 145, "windowMinutes": 10080}},
      {"provider": "kimi", "updatedAt": "\(NOW)", "primary": {"usedPercent": -8, "windowMinutes": 10080}},
      {"provider": "workbuddy", "updatedAt": "\(NOW)", "primary": {"usedPercent": "not-a-number"}}
    ]}
    """
    let cs = WidgetSnapshotParser.parse(dict(clamped), now: fixedNow)
    checkClose(gauge(channel(cs, "codex"), "周")?.remaining, 0, 0.01, "usedPercent > 100 clamps to 0% remaining")
    checkClose(gauge(channel(cs, "kimi"), "周")?.remaining, 100, 0.01, "negative usedPercent clamps to 100% remaining")
    check(gauge(channel(cs, "workbuddy"), "余")?.remaining == nil, "unparseable usedPercent -> nil (shows --)")
    check(gauge(channel(cs, "workbuddy"), "月") == nil, "workbuddy without a reset time is not labelled 月")
    check(channel(cs, "minimax")?.gauges.allSatisfy { $0.remaining == nil } == true,
          "absent provider -> all gauges nil (shows --)")
    check(channel(cs, "minimax")?.gauges.allSatisfy { $0.resetText == "—" && $0.resetStyle == .muted } == true,
          "absent provider -> every reset line reads —")
    check(cs.channels.count == 7, "missing providers still produce 7 placeholder channels")

    // MARK: missing windows degrade gracefully
    let sparse = """
    {"entries": [
      {"provider": "codex", "updatedAt": "\(NOW)"},
      {"provider": "antigravity", "updatedAt": "\(NOW)", "primary": {"usedPercent": 20, "windowMinutes": 300}}
    ]}
    """
    let sp = WidgetSnapshotParser.parse(dict(sparse), now: fixedNow)
    check(gauge(channel(sp, "codex"), "周")?.remaining == nil, "codex without any window -> nil")
    checkClose(gauge(channel(sp, "agy-gemini"), "5h")?.remaining, 80, 0.01, "gemini 5h falls back to primary window")
    check(gauge(channel(sp, "agy-gemini"), "周")?.remaining == nil, "gemini weekly nil without summary row")
    check(gauge(channel(sp, "agy-claude"), "周")?.remaining == nil, "claude weekly nil without secondary window")
    let filled = channel(sp, "agy-gemini")?.applyingAntigravityWeeklyFallback(weekly["agy-gemini"])
    check(filled?.gauges.map(\.remaining) == [61.6, 80], "bridge fills missing week alongside true 5h")
    let partial = sp.preservingAntigravity(from: snap, previous: nil, now: later)
    check(channel(partial, "agy-claude") == claude && channel(partial, "agy-gemini") == channel(sp, "agy-gemini"),
          "only the empty card is replaced")
    let typed = WidgetSnapshotParser.parse(dict("""
    {"entries":[{"provider":"antigravity","primary":{"usedPercent":30,"windowMinutes":10080},
               "secondary":{"usedPercent":20,"windowMinutes":300}}]}
    """), now: fixedNow)
    check(channel(typed, "agy-gemini")?.gauges.map(\.remaining) == [70, nil] &&
          channel(typed, "agy-claude")?.gauges.map(\.remaining) == [nil, 80], "typed windows choose their own slots")

    // MARK: staleness
    let oldDate = iso(fixedNow.addingTimeInterval(-16 * 60))
    let staleJSON = """
    {"entries": [
      {"provider": "codex", "updatedAt": "\(oldDate)", "secondary": {"usedPercent": 31, "windowMinutes": 10080}},
      {"provider": "kimi", "secondary": {"usedPercent": 1, "windowMinutes": 300}, "primary": {"usedPercent": 2, "windowMinutes": 10080}}
    ]}
    """
    let st = WidgetSnapshotParser.parse(dict(staleJSON), now: fixedNow)
    check(channel(st, "codex")?.isStale == true, "updatedAt older than 15 min -> stale")
    check(channel(st, "kimi")?.isStale == true, "missing updatedAt -> stale")

    // MARK: entries keyed as an object (defensive variant)
    let objEntries = """
    {"entries": {"codex": {"updatedAt": "\(NOW)", "secondary": {"usedPercent": 31, "windowMinutes": 10080}}}}
    """
    let oe = WidgetSnapshotParser.parse(dict(objEntries), now: fixedNow)
    checkClose(gauge(channel(oe, "codex"), "周")?.remaining, 69, 0.01, "entries as provider-keyed object still parses")

    // MARK: AO snapshot
    let ao = AOSnapshotParser.parse(dict(sampleAO))
    check(ao.nextModel == "gpt-6.2-sol", "AO next model from rotation.preview[0]")
    checkClose(ao.nextModelRemaining, 69.0, 0.01, "AO next model remaining")
    check(ao.watchdogState == "healthy", "AO watchdog state")
    check(ao.codexAlignment == "aligned", "AO codex alignment")
    check(ao.alerts.contains { $0.hasPrefix("minimax_exec") }, "AO alert: minimax_exec app_unobserved")
    check(!ao.alerts.contains { $0.hasPrefix("workbuddy_chrome") },
          "monitor-channel fp flapping (workbuddy_chrome unreachable) is not an alert")
    check(ao.candidates.isEmpty && ao.nextBoostPreview == nil,
          "AO snapshot without pacing stays compatible")

    testAOPacing()
    testRoutingLabels()
    testProviderGuard()
    testChannelAlerts()
    testRolePools()
    testPacingConfig()
    testRunwayRatioPacing()
    testPacingConfigVersionCompatibility()

    // MARK: AO degradation cases
    let drift = """
    {"rotation": {"preview": [{"model": "bailian/qwen4-max", "quota_pct": 48.3}]},
     "watchdog": {"state": "degraded"},
     "codex": {"alignment": "drift"},
     "channels": []}
    """
    let da = AOSnapshotParser.parse(dict(drift))
    check(da.nextModel == "qwen4-max", "provider prefix stripped from model name")
    check(da.alerts.contains("Codex drift"), "codex drift surfaces as alert")

    let empty = AOSnapshotParser.parse([:])
    check(empty.nextModel == nil && empty.watchdogState == nil && empty.alerts.isEmpty,
          "empty AO payload parses to empty snapshot without crash")

    let transient = """
    {"rotation": {"preview": []}, "watchdog": {"state": "healthy"}, "codex": {"alignment": "aligned"},
     "channels": [
       {"identity_id": "bailian", "fp_status": "ok", "last_action_state": "running"},
       {"identity_id": "minimax", "fp_status": "ok", "last_action_state": "queued"},
       {"identity_id": "minimax_exec", "fp_status": "ok", "last_action_state": "app_user_confirmed"}
     ]}
    """
    check(AOSnapshotParser.parse(dict(transient)).alerts.isEmpty,
          "transient running/queued/app_user_confirmed action states are not alerts")

    let billingMissing = """
    {"rotation": {"preview": []}, "watchdog": {"state": "healthy"}, "codex": {"alignment": "aligned"},
     "channels": [
       {"identity_id": "workbuddy_billing", "kind": "routing", "fp_status": "missing"},
       {"identity_id": "codex", "kind": "routing", "fp_status": "missing"},
       {"identity_id": "workbuddy_chrome", "kind": "monitor", "fp_status": "unreachable", "needs_app_refresh": true}
     ]}
    """
    let bm = AOSnapshotParser.parse(dict(billingMissing))
    check(!bm.alerts.contains { $0.hasPrefix("workbuddy_billing") },
          "workbuddy_billing missing credential is expected, not an alert")
    check(bm.alerts.contains { $0.hasPrefix("codex") },
          "routing channels with missing fp still alert")
    check(!bm.alerts.contains { $0.hasPrefix("workbuddy_chrome") },
          "monitor-channel needs_app_refresh flapping is not an alert")

    // MARK: - header timestamp (MM-dd HH:mm:ss)

    check(ParserUtil.headerTimestamp(nil) == "", "header timestamp is empty without a date")

    let tsInstant = ISO8601DateFormatter().date(from: "2026-12-07T03:04:05Z")!
    check(ParserUtil.headerTimestamp(tsInstant, timeZone: TimeZone(identifier: "UTC")!) == "12-07 03:04:05",
          "header timestamp formats MM-dd HH:mm:ss in UTC")
    check(ParserUtil.headerTimestamp(tsInstant, timeZone: TimeZone(identifier: "Asia/Shanghai")!) == "12-07 11:04:05",
          "header timestamp respects the given time zone")
    check(ParserUtil.headerTimestamp(tsInstant) == local("2026-12-07T03:04:05Z", "MM-dd HH:mm:ss"),
          "header timestamp defaults to the local time zone")

    let snapWithGeneratedAt = WidgetSnapshotParser.parse(dict("""
    {"generatedAt": "2026-12-07T03:04:05Z", "channels": []}
    """))
    check(ParserUtil.headerTimestamp(snapWithGeneratedAt.generatedAt, timeZone: TimeZone(identifier: "UTC")!) == "12-07 03:04:05",
          "header timestamp renders the snapshot generatedAt")

    // MARK: - auto_refresh.enabled parsing

    check(ao.autoRefreshEnabled == true, "AO payload without auto_refresh defaults autoRefreshEnabled to true")
    check(empty.autoRefreshEnabled == true, "empty AO payload defaults autoRefreshEnabled to true")

    let arTrue = AOSnapshotParser.parse(dict("""
    {"auto_refresh": {"enabled": true}}
    """))
    check(arTrue.autoRefreshEnabled == true, "auto_refresh.enabled = true parses to true")

    let arFalse = AOSnapshotParser.parse(dict("""
    {"auto_refresh": {"enabled": false}}
    """))
    check(arFalse.autoRefreshEnabled == false, "auto_refresh.enabled = false parses to false")

    // MARK: - provider_credits.bailian (real absolute credits)

    let blCredits = AOSnapshotParser.parse(dict("""
    {"provider_credits": {"bailian": {"remaining": 74786.151906, "used": 96448.848094,
                                      "total": 171235, "unit": "credits",
                                      "observed_at": "2026-12-07T11:43:34Z"}}}
    """))
    check(blCredits.bailianCredits != nil, "provider_credits.bailian parses")
    check(blCredits.bailianCredits?.compactText == "74,786/171.2k分",
          "bailian compact text is 74,786/171.2k分")
    check(blCredits.bailianCredits?.tooltipText == "剩余 74,786 / 171,235 积分",
          "bailian tooltip is 剩余 74,786 / 171,235 积分")

    check(ProviderCredits(remaining: 1050, total: 52100).compactText == "1,050/52.1k分",
          "credits total 52,100 abbreviates to 52.1k")
    check(ProviderCredits(remaining: 1, total: 50000).compactText == "1/50k分",
          "credits total 50,000 abbreviates to 50k")
    check(ProviderCredits(remaining: 900, total: 9500).compactText == "900/9,500分",
          "credits total below 10,000 stays grouped")

    check(AOSnapshotParser.parse(dict("""
    {"provider_credits": {"bailian": {"remaining": 100, "used": 0, "total": 0, "unit": "credits"}}}
    """)).bailianCredits == nil, "zero total is rejected")
    check(AOSnapshotParser.parse(dict("""
    {"provider_credits": {"bailian": {"remaining": 100, "unit": "credits"}}}
    """)).bailianCredits == nil, "missing total is rejected")
    check(AOSnapshotParser.parse(dict("{\"provider_credits\": {}}")).bailianCredits == nil,
          "empty provider_credits yields nil")
    check(AOSnapshotParser.parse([:]).bailianCredits == nil,
          "payload without provider_credits yields nil")

    // MARK: - provider_resets.kimi_monthly (fallback monthly reset)

    let kimiResetAO = AOSnapshotParser.parse(dict("""
    {"provider_resets": {"kimi_monthly": "2026-12-28T04:44:44Z"}}
    """))
    check(kimiResetAO.kimiMonthlyResetAt != nil, "provider_resets.kimi_monthly parses")
    check(ParserUtil.mmdd(kimiResetAO.kimiMonthlyResetAt) == local("2026-12-28T04:44:44Z", "MM-dd"),
          "provider_resets.kimi_monthly formats MM-dd")

    check(AOSnapshotParser.parse(dict("""
    {"provider_resets": {"kimi_monthly": "1970-01-01T00:00:00Z"}}
    """)).kimiMonthlyResetAt == nil, "epoch-0 kimi_monthly is filtered out")
    check(AOSnapshotParser.parse(dict("""
    {"provider_resets": {}}
    """)).kimiMonthlyResetAt == nil, "empty provider_resets yields nil")

    // Fallback applies when widget snapshot kimi-monthly has no resetText ("—" .muted)
    let kimiNoResetSnap = WidgetSnapshotParser.parse(dict("""
    {"generatedAt": "2026-12-08T00:00:00Z", "entries": [
      {"provider": "kimi", "updatedAt": "2026-12-08T00:00:00Z",
       "primary": {"usedPercent": 96, "windowMinutes": 10080, "resetsAt": "2026-12-10T04:44:44Z"},
       "secondary": {"usedPercent": 9, "windowMinutes": 300, "resetsAt": "2026-12-08T05:00:00Z"},
       "usageRows": [
         {"id": "kimi-monthly", "percentLeft": 50.4},
         {"id": "primary", "percentLeft": 4.0},
         {"id": "secondary", "percentLeft": 91.0}
       ]}
    ]}
    """), now: ISO8601DateFormatter().date(from: "2026-12-08T00:00:00Z")!)
    let kimiCard = channel(kimiNoResetSnap, "kimi")!
    checkReset(kimiCard.gauges.first { $0.period == "月" }, "—", .muted, "kimi monthly starts muted when snapshot lacks resetsAt")
    let kimiMerged = kimiCard.applyingKimiMonthlyResetFallback(kimiResetAO.kimiMonthlyResetAt)
    checkReset(kimiMerged.gauges.first { $0.period == "月" }, local("2026-12-28T04:44:44Z", "MM-dd"), .normal,
               "kimi monthly falls back to provider_resets.kimi_monthly")

    // When widget snapshot already carries a valid resetsAt, snapshot wins over AO fallback
    let kimiWithResetSnap = WidgetSnapshotParser.parse(dict("""
    {"generatedAt": "2026-12-08T00:00:00Z", "entries": [
      {"provider": "kimi", "updatedAt": "2026-12-08T00:00:00Z",
       "usageRows": [
         {"id": "kimi-monthly", "percentLeft": 50.4, "window": {"resetsAt": "2026-12-30T04:44:44Z"}}
       ]}
    ]}
    """), now: ISO8601DateFormatter().date(from: "2026-12-08T00:00:00Z")!)
    let kimiSnapWins = channel(kimiWithResetSnap, "kimi")!.applyingKimiMonthlyResetFallback(kimiResetAO.kimiMonthlyResetAt)
    checkReset(kimiSnapWins.gauges.first { $0.period == "月" }, local("2026-12-30T04:44:44Z", "MM-dd"), .normal,
               "widget-snapshot kimi-monthly resetsAt wins over AO fallback")

    // MARK: - dual snapshot selection (newer generatedAt wins)

    let nativeRoot = dict("""
    {"generatedAt": "2026-12-09T03:00:00Z", "entries": [
      {"provider": "codex", "updatedAt": "2026-12-09T03:00:00Z",
       "usageRows": [{"id": "weekly", "percentLeft": 60}]}
    ]}
    """)
    let manualRoot = dict("""
    {"generatedAt": "2026-12-09T03:05:00Z", "entries": [
      {"provider": "codex", "updatedAt": "2026-12-09T03:05:00Z",
       "usageRows": [{"id": "weekly", "percentLeft": 42}]}
    ]}
    """)
    func codexLeft(_ root: [String: Any]?) -> Double? {
        guard let root else { return nil }
        let s = WidgetSnapshotParser.parse(root, now: fixedNow)
        return gauge(channel(s, "codex"), "周")?.remaining
    }
    checkClose(codexLeft(WidgetSnapshotParser.pickNewerRoot(nativeRoot, manualRoot)), 42, 0.01,
               "newer manual snapshot wins over native")
    checkClose(codexLeft(WidgetSnapshotParser.pickNewerRoot(manualRoot, nativeRoot)), 42, 0.01,
               "newer generatedAt wins regardless of argument order")
    checkClose(codexLeft(WidgetSnapshotParser.pickNewerRoot(nativeRoot, nil)), 60, 0.01,
               "missing manual snapshot falls back to native")
    checkClose(codexLeft(WidgetSnapshotParser.pickNewerRoot(nil, manualRoot)), 42, 0.01,
               "missing native snapshot falls back to manual")
    check(WidgetSnapshotParser.pickNewerRoot(nil, nil) == nil, "both snapshots missing yields nil")
    let manualNoDate = dict("""
    {"entries": [{"provider": "codex", "usageRows": [{"id": "weekly", "percentLeft": 42}]}]}
    """)
    checkClose(codexLeft(WidgetSnapshotParser.pickNewerRoot(nativeRoot, manualNoDate)), 60, 0.01,
               "manual without generatedAt loses to dated native")
    checkClose(codexLeft(WidgetSnapshotParser.pickNewerRoot(manualNoDate, manualRoot)), 42, 0.01,
               "dated manual wins over undated native")
    let manualBadDate = dict("""
    {"generatedAt": "not-a-date", "entries": []}
    """)
    checkClose(codexLeft(WidgetSnapshotParser.pickNewerRoot(nativeRoot, manualBadDate)), 60, 0.01,
               "corrupt manual generatedAt falls back to native")
    checkClose(codexLeft(WidgetSnapshotParser.pickNewerRoot(nativeRoot, nativeRoot)), 60, 0.01,
               "equal generatedAt keeps the first (native) snapshot")

    // MARK: - refresh-now --stream NDJSON 进度解析

    let startEv = RefreshStreamParser.parse(line:
        #"{"event":"start","done":0,"total":6,"pending":["codex","alibabatokenplan","antigravity","minimax","kimi","workbuddy"]}"#)
    check(startEv?.event == "start", "stream start event parsed")
    check(startEv?.done == 0 && startEv?.total == 6, "stream start carries done/total")
    check(startEv?.pending?.count == 6, "stream start lists 6 pending providers")

    let provEv = RefreshStreamParser.parse(line:
        #"{"event":"provider","provider":"antigravity","ok":true,"done":3,"total":6,"pending":["minimax","kimi","workbuddy"],"ms":1120}"#)
    check(provEv?.event == "provider" && provEv?.provider == "antigravity", "provider event parsed")
    check(provEv?.ok == true && provEv?.done == 3 && provEv?.total == 6, "provider event carries ok/done/total")
    check(provEv?.pending == ["minimax", "kimi", "workbuddy"], "provider event carries remaining pending")

    let fastEv = RefreshStreamParser.parse(line: #"{"event":"ao_pool_fast","ok":true,"ms":820}"#)
    check(fastEv?.event == "ao_pool_fast" && fastEv?.ok == true, "ao_pool_fast event parsed")
    check(fastEv?.provider == nil && fastEv?.pending == nil, "ao_pool_fast has no provider/pending")

    for name in ["ao_pool", "ao_pool_fast", "ao_pool_agy"] {
        let event = RefreshStreamParser.parse(line: "{\"event\":\"\(name)\",\"ok\":true}")
        check(event?.reloadsAOOnly == true, "\(name) triggers an AO snapshot reload")
    }
    check(provEv?.reloadsAOOnly == false, "provider event still reloads both snapshots")
    check(startEv?.reloadsAOOnly == false, "start event does not trigger an AO-only reload")

    let busyEv = RefreshStreamParser.parse(line:
        #"{"event":"done","ok":false,"busy":true,"error":"refresh_in_progress"}"#)
    check(busyEv?.event == "done" && busyEv?.ok == false, "busy done event parsed")

    check(RefreshStreamParser.parse(line: "") == nil, "empty line ignored")
    check(RefreshStreamParser.parse(line: "not json") == nil, "non-JSON line ignored")
    check(RefreshStreamParser.parse(line: "{\"done\":1}") == nil, "JSON without event ignored")
    check(RefreshStreamParser.parse(line: "[1,2,3]") == nil, "JSON array ignored")

    // MARK: - pending provider -> HUD channel 映射

    check(RefreshStreamParser.channelIDs(forProvider: "antigravity") == ["agy-gemini", "agy-claude"],
          "antigravity maps to both agy cards")
    for one in ["codex", "alibabatokenplan", "minimax", "kimi", "workbuddy"] {
        check(RefreshStreamParser.channelIDs(forProvider: one) == [one], "\(one) maps 1:1")
    }
    check(RefreshStreamParser.channelIDs(forProvider: "unknown").isEmpty, "unknown provider maps to nothing")
    check(Set(RefreshStreamParser.allChannelIDs) == [
        "codex", "agy-gemini", "agy-claude", "kimi", "alibabatokenplan", "minimax", "workbuddy",
    ], "all 7 channel ids derived from the 6 providers")
    check(RefreshStreamParser.allProviders.count == 6, "6 providers are refreshed concurrently")

    let pendingAfterAgy = RefreshStreamParser.pendingChannelIDs(
        fromProviders: ["minimax", "kimi", "workbuddy"])
    check(pendingAfterAgy == ["minimax", "kimi", "workbuddy"],
          "finished antigravity clears both agy cards")
    let pendingAll = RefreshStreamParser.pendingChannelIDs(fromProviders: RefreshStreamParser.allProviders)
    check(pendingAll.count == 7, "all providers pending means 7 waiting cards")
    check(RefreshStreamParser.pendingChannelIDs(fromProviders: []).isEmpty, "no pending means no waiting cards")

    // MARK: - 顶栏进度文字

    check(RefreshStreamParser.progressText(done: 3, total: 6) == "刷新 3/6…", "progress text shows done/total")
    check(RefreshStreamParser.progressText(done: 0, total: 6) == "刷新 0/6…", "progress text at start")
    check(RefreshStreamParser.progressText(done: 0, total: 0) == "刷新中…", "progress text without total")

    // MARK: - Menu bar presentation and bridge health

    let refreshing = StatusIconChoice(manualRefreshing: true, autoRefreshEnabled: false,
                                      aoOnline: false, minRemaining: 3, refreshDone: 3, refreshTotal: 6)
    check(refreshing.symbolNames == ["arrow.triangle.2.circlepath", "arrow.clockwise"],
          "menu bar refresh icon takes priority and has a fallback")
    check(refreshing.summary == "AI 余量 · 刷新中 3/6…", "menu bar summary shows refresh progress")
    let waiting = StatusIconChoice(manualRefreshing: true, autoRefreshEnabled: true,
                                  aoOnline: true, minRemaining: nil)
    check(waiting.summary == "AI 余量 · 刷新中…", "menu bar summary supports unknown progress total")

    let paused = StatusIconChoice(manualRefreshing: false, autoRefreshEnabled: false,
                                  aoOnline: false, minRemaining: 3)
    check(paused.symbolNames == ["pause.circle"], "menu bar paused icon takes priority over low quota")
    check(paused.summary == "AI 余量 · 自动刷新已暂停", "menu bar summary reports paused refresh")

    let low = StatusIconChoice(manualRefreshing: false, autoRefreshEnabled: true,
                               aoOnline: true, minRemaining: 9.9)
    check(low.symbolNames == ["gauge.with.dots.needle.0percent", "gauge.low", "gauge"],
          "menu bar uses low-quota icon below 10 percent, with fallbacks")
    check(low.summary == "AI 余量 · 余量不足 10%", "menu bar summary reports low quota")

    let normal = StatusIconChoice(manualRefreshing: false, autoRefreshEnabled: true,
                                  aoOnline: true, minRemaining: 10)
    check(normal.symbolNames == ["gauge.with.dots.needle.67percent", "gauge.medium", "gauge"],
          "menu bar uses normal icon at exactly 10 percent, with fallbacks")
    check(normal.summary == "AI 余量 · 正常", "menu bar summary reports normal quota")

    let offline = StatusIconChoice(manualRefreshing: false, autoRefreshEnabled: true,
                                   aoOnline: false, minRemaining: nil)
    check(offline.symbolNames == normal.symbolNames, "menu bar uses normal icon with no known quota")
    check(offline.summary == "AI 余量 · AO 桥离线", "menu bar summary reports bridge offline")
    let offlineWithLowQuota = StatusIconChoice(manualRefreshing: false, autoRefreshEnabled: true,
                                               aoOnline: false, minRemaining: 3)
    check(offlineWithLowQuota.symbolNames == low.symbolNames && offlineWithLowQuota.summary == offline.summary,
          "offline summary preserves the low-quota icon")

    var bridge = AOBridgeHealthTracker()
    check(bridge.record(success: false), "first bridge failure at launch does not mark it offline")
    check(!bridge.record(success: false), "second consecutive bridge failure marks it offline")
    check(!bridge.record(success: false), "subsequent bridge failures keep it offline")
    check(bridge.record(success: true), "successful bridge request restores online immediately")
    check(bridge.record(success: false), "one failure after recovery keeps the bridge online")
    check(bridge.record(success: true), "successful bridge request clears a partial failure streak")
    check(bridge.record(success: false), "failure after a cleared streak keeps the bridge online")
    check(!bridge.record(success: false), "two failures after a cleared streak mark it offline again")

    // MARK: - Restart commands shared by both menus
    check(HUDRestartTarget.bridge.title == "重启后台桥接", "restart menu uses the bridge label")

    var commands: [[String]] = []
    func runRestartCommand(_ executable: String, _ arguments: [String], _ timeout: TimeInterval) -> Int32? {
        commands.append([executable] + arguments)
        return 0
    }
    let bridgeDelay = HUDRestartTarget.bridge.perform(uid: 501, run: runRestartCommand, wait: { _ in })
    check(commands == [["/bin/launchctl", "kickstart", "-k", "gui/501/tech.luban.ao-quota-bridge"]]
          && bridgeDelay == 1.5, "bridge restarts in the current GUI domain and refreshes after 1.5 seconds")

    // MARK: - MenuBarAnchorLayout.originBelowStatusItem

    let primaryScreen = CGRect(x: 0, y: 40, width: 1512, height: 900)
    let hudSize = CGSize(width: 356, height: 420)

    let centeredOrigin = MenuBarAnchorLayout.originBelowStatusItem(
        buttonScreenFrame: CGRect(x: 700, y: 942, width: 28, height: 24),
        panelSize: hudSize,
        visibleFrame: primaryScreen
    )
    check(centeredOrigin == CGPoint(x: 536, y: 514),
          "menu bar anchor: centers horizontally below status item with 6pt top gap")

    let roundedOrigin = MenuBarAnchorLayout.originBelowStatusItem(
        buttonScreenFrame: CGRect(x: 700, y: 942, width: 27, height: 24),
        panelSize: hudSize,
        visibleFrame: primaryScreen
    )
    check(roundedOrigin == CGPoint(x: 536, y: 514),
          "menu bar anchor: rounds half-point midpoint cleanly")

    let rightClampedOrigin = MenuBarAnchorLayout.originBelowStatusItem(
        buttonScreenFrame: CGRect(x: 1420, y: 942, width: 28, height: 24),
        panelSize: hudSize,
        visibleFrame: primaryScreen
    )
    check(rightClampedOrigin == CGPoint(x: 1148, y: 514),
          "menu bar anchor: clamps to right visible edge minus 8pt margin")

    let leftClampedOrigin = MenuBarAnchorLayout.originBelowStatusItem(
        buttonScreenFrame: CGRect(x: 20, y: 942, width: 28, height: 24),
        panelSize: hudSize,
        visibleFrame: primaryScreen
    )
    check(leftClampedOrigin == CGPoint(x: 8, y: 514),
          "menu bar anchor: clamps to left visible edge plus 8pt margin")

    let secondaryScreen = CGRect(x: 1512, y: 25, width: 1920, height: 1030)
    let secondaryLeftClamped = MenuBarAnchorLayout.originBelowStatusItem(
        buttonScreenFrame: CGRect(x: 1516, y: 1055, width: 24, height: 25),
        panelSize: hudSize,
        visibleFrame: secondaryScreen
    )
    check(secondaryLeftClamped == CGPoint(x: 1520, y: 629),
          "menu bar anchor: respects non-zero visibleFrame origin on secondary screen")

    let tallPanelOrigin = MenuBarAnchorLayout.originBelowStatusItem(
        buttonScreenFrame: CGRect(x: 700, y: 942, width: 28, height: 24),
        panelSize: CGSize(width: 356, height: 950),
        visibleFrame: primaryScreen
    )
    check(tallPanelOrigin == CGPoint(x: 536, y: 48),
          "menu bar anchor: protects bottom edge when panel exceeds visibleFrame height")

    let narrowScreenOrigin = MenuBarAnchorLayout.originBelowStatusItem(
        buttonScreenFrame: CGRect(x: 250, y: 942, width: 28, height: 24),
        panelSize: hudSize,
        visibleFrame: CGRect(x: 0, y: 40, width: 300, height: 900)
    )
    check(narrowScreenOrigin == CGPoint(x: 8, y: 514),
          "menu bar anchor: keeps left margin when visibleFrame is narrower than panel")

    print(failures == 0 ? "\nALL TESTS PASSED" : "\n\(failures) TEST(S) FAILED")
    return failures == 0 ? 0 : 1
}

private func testChannelAlerts() {
    // MARK: 桥接通道 -> HUD 卡片映射
    check(AOSnapshotParser.cardIDs(forBridgeChannel: "codex") == ["codex"]
          && AOSnapshotParser.cardIDs(forBridgeChannel: "codex_device") == ["codex"],
          "codex 与 codex_device 映射到 codex 卡")
    check(AOSnapshotParser.cardIDs(forBridgeChannel: "antigravity").contains("agy-gemini")
          && AOSnapshotParser.cardIDs(forBridgeChannel: "antigravity").contains("agy-claude"),
          "antigravity 同时映射到 Gemini / Claude 两张卡")
    check(AOSnapshotParser.cardIDs(forBridgeChannel: "kimi") == ["kimi"], "kimi 映射到 kimi 卡")
    check(AOSnapshotParser.cardIDs(forBridgeChannel: "bailian") == ["alibabatokenplan"],
          "bailian 映射到百炼卡")
    check(AOSnapshotParser.cardIDs(forBridgeChannel: "minimax") == ["minimax"]
          && AOSnapshotParser.cardIDs(forBridgeChannel: "minimax_exec") == ["minimax"],
          "minimax 与 minimax_exec 映射到 minimax 卡")
    check(AOSnapshotParser.cardIDs(forBridgeChannel: "workbuddy_billing") == ["workbuddy"]
          && AOSnapshotParser.cardIDs(forBridgeChannel: "workbuddy_chrome") == ["workbuddy"],
          "workbuddy_billing 与 workbuddy_chrome 映射到 workbuddy 卡")
    check(AOSnapshotParser.cardIDs(forBridgeChannel: "minimax_harness").isEmpty,
          "未登记的通道不产生卡片提示")

    // MARK: 异常判定与中文文案
    let timeout = AOSnapshotParser.channelAlerts(from: [
        ["identity_id": "antigravity", "kind": "routing",
         "last_action_state": "failed", "last_error_class": "timeout"]
    ])
    check(timeout["agy-gemini"] == ChannelAlert(badge: "刷新超时",
                                                 detail: "上次同步超时，当前展示缓存数据",
                                                 isError: false),
          "timeout 失败 -> 刷新超时（琥珀橙）")
    check(timeout["agy-claude"]?.badge == "刷新超时", "antigravity 超时同时标记 Claude 卡")

    for errorClass in ["auth", "unauthorized", "token_expired", "login_required", "access_denied"] {
        let auth = AOSnapshotParser.channelAlerts(from: [
            ["identity_id": "kimi", "kind": "routing",
             "last_action_state": "failed", "last_error_class": errorClass]
        ])
        check(auth["kimi"] == ChannelAlert(badge: "需重登",
                                           detail: "账号登录态异常，请重新登录",
                                           isError: true),
              "鉴权类错误 \(errorClass) -> 需重登（红色）")
    }

    let other = AOSnapshotParser.channelAlerts(from: [
        ["identity_id": "bailian", "kind": "routing",
         "last_action_state": "failed", "last_error_class": "network"]
    ])
    check(other["alibabatokenplan"] == ChannelAlert(badge: "同步异常",
                                                     detail: "上次同步失败，稍后自动重试",
                                                     isError: false),
          "其他失败 -> 同步异常（琥珀橙）")

    let noClass = AOSnapshotParser.channelAlerts(from: [
        ["identity_id": "minimax", "kind": "routing", "last_action_state": "failed"]
    ])
    check(noClass["minimax"]?.badge == "同步异常", "失败但无 error_class -> 同步异常")

    let needsRefresh = AOSnapshotParser.channelAlerts(from: [
        ["identity_id": "workbuddy_billing", "kind": "routing", "sync_state": "needs_refresh"]
    ])
    check(needsRefresh["workbuddy"] == ChannelAlert(badge: "待同步",
                                                    detail: "检测到账号切换，正在等待同步",
                                                    isError: false),
          "sync_state=needs_refresh -> 待同步")

    let appRefresh = AOSnapshotParser.channelAlerts(from: [
        ["identity_id": "workbuddy_chrome", "kind": "routing", "needs_app_refresh": true]
    ])
    check(appRefresh["workbuddy"]?.badge == "待同步",
          "routing 通道 needs_app_refresh -> 待同步")

    let monitorFlap = AOSnapshotParser.channelAlerts(from: [
        ["identity_id": "workbuddy_chrome", "kind": "monitor", "needs_app_refresh": true]
    ])
    check(monitorFlap.isEmpty, "monitor 通道 needs_app_refresh 抖动不产生卡片提示")

    let healthy = AOSnapshotParser.channelAlerts(from: [
        ["identity_id": "codex", "kind": "routing", "last_action_state": "done"],
        ["identity_id": "kimi", "kind": "routing", "last_action_state": "running"],
        ["identity_id": "bailian", "kind": "routing", "last_action_state": "queued"]
    ])
    check(healthy.isEmpty, "done / running / queued 不产生卡片提示")

    // MARK: 同一张卡多个通道的优先级：需重登 > 其他失败 > 待同步
    let authWins = AOSnapshotParser.channelAlerts(from: [
        ["identity_id": "codex", "kind": "routing", "last_action_state": "failed",
         "last_error_class": "token_expired"],
        ["identity_id": "codex_device", "kind": "monitor", "last_action_state": "failed",
         "last_error_class": "network"]
    ])
    check(authWins["codex"]?.badge == "需重登", "鉴权失败优先于其他失败")

    let failedWins = AOSnapshotParser.channelAlerts(from: [
        ["identity_id": "minimax", "kind": "routing", "last_action_state": "failed",
         "last_error_class": "network"],
        ["identity_id": "minimax_exec", "kind": "exec", "sync_state": "needs_refresh"]
    ])
    check(failedWins["minimax"]?.badge == "同步异常", "失败优先于待同步")

    let refreshWins = AOSnapshotParser.channelAlerts(from: [
        ["identity_id": "workbuddy_billing", "kind": "routing", "sync_state": "needs_refresh"],
        ["identity_id": "workbuddy_chrome", "kind": "routing", "sync_state": "needs_refresh"]
    ])
    check(refreshWins["workbuddy"]?.badge == "待同步", "两条待同步合并为一条待同步")

    // MARK: 解析入口与向后兼容
    let parsed = AOSnapshotParser.parse(dict("""
    {"rotation": {"preview": []}, "watchdog": {"state": "healthy"}, "codex": {"alignment": "aligned"},
     "channels": [
       {"identity_id": "antigravity", "kind": "routing", "last_action_state": "failed",
        "last_error_class": "timeout"},
       {"identity_id": "codex", "kind": "routing", "last_action_state": "done"}
     ]}
    """))
    check(parsed.channelAlerts["agy-gemini"]?.badge == "刷新超时"
          && parsed.channelAlerts["agy-claude"]?.badge == "刷新超时",
          "AOSnapshot 解析产出 channelAlerts")
    check(AOSnapshotParser.parse([:]).channelAlerts.isEmpty, "空载荷不产生卡片提示")

    // MARK: tooltip 合并（积分提示与异常说明换行拼接）
    check(ChannelAlert.mergedTooltip(base: "剩余 74,786 / 171,235 积分",
                                     detail: "上次同步失败，稍后自动重试")
          == "剩余 74,786 / 171,235 积分\n上次同步失败，稍后自动重试",
          "积分 tooltip 与异常说明换行合并")
    check(ChannelAlert.mergedTooltip(base: "剩余 1 积分", detail: nil) == "剩余 1 积分",
          "无异常时保留原积分 tooltip")
    check(ChannelAlert.mergedTooltip(base: nil, detail: "账号登录态异常，请重新登录")
          == "账号登录态异常，请重新登录", "无积分 tooltip 时只显示异常说明")
    check(ChannelAlert.mergedTooltip(base: nil, detail: nil) == nil, "两者皆无时不挂 help")
}

private func testRoutingLabels() {
    let offline = RolePoolFormatter.watchdogLabels(snapshot: nil)
    check(offline.card == "离线" && offline.detail == "Watchdog 未知", "missing AO snapshot is offline")
    for alignment in ["aligned", "unknown", nil, "drift"] {
        let drift = alignment == "drift"
        for (state, status, card, driftCard) in [
            ("healthy", "正常", nil, "未对齐"),
            ("failed", "异常", "守护异常", "守护异常 · 未对齐"),
            ("unknown", "异常", "守护异常", "守护异常 · 未对齐"),
            (nil, "未知", "守护异常", "守护异常 · 未对齐")
        ] {
            let snapshot = AOSnapshotParser.parse([
                "watchdog": ["state": state].compactMapValues { $0 },
                "codex": ["alignment": alignment].compactMapValues { $0 }
            ])
            let labels = RolePoolFormatter.watchdogLabels(snapshot: snapshot)
            let scenario = "\(state ?? "missing") / \(alignment ?? "missing")"
            check(labels.card == (drift ? driftCard : card), "card alerts: \(scenario)")
            check(labels.detail == "Watchdog " + status + (drift ? " · Codex 未对齐" : ""), "detail only flags drift")
        }
    }
    var settings = AOPacingSettings(enabled: true, surplusBoostEnabled: true)
    check(settings.guardSummary == "全部开启", "default guard summary")
    settings.deficitGuardDisabledProviders = ["codex"]
    check(settings.guardSummary == "已豁免 Codex", "single exemption uses provider title")
    settings.deficitGuardDisabledProviders.insert("kimi-code")
    check(settings.guardSummary == "已豁免 2 项", "multiple exemptions use count")

    let pool = AOSnapshotParser.parse(dict("""
    {"rotation":{"candidates":[
        {"model":"blocked","eligible":false},
        {"model":"skipped","eligible":true,"skip_reason":"cooldown"},
        {"model":"one","eligible":true,"fast":true,"weight":1.5},
        {"model":"two","eligible":true},{"model":"three","eligible":true},{"model":"four","eligible":true}
    ]}}
    """)).pool(for: "worker")
    check(pool?.priorityRanks == ["one": 1, "two": 2, "three": 3], "no preview uses first three schedulable rows")
    if var repeated = pool {
        repeated = RoleRotationPool(role: repeated.role, state: repeated.state, candidates: repeated.candidates,
                                    previewModels: ["three", "three", "two"], omittedCount: 0)
        check(repeated.priorityRanks == ["three": 1, "two": 2, "one": 3], "duplicate picks rank distinct rows once")
    }
    if let fast = pool?.candidates.first(where: { $0.fast }) {
        check(RolePoolFormatter.weightText(fast.weight) == "1.5" && RolePoolFormatter.effortTag(for: fast) == "fast",
              "fractional weight and fast-only tag")
    } else {
        check(false, "fast-only candidate missing")
    }
}

private func testAOPacing() {
    let snapshot = AOSnapshotParser.parse(dict("""
    {"rotation": {
      "candidates": [
        {"model": "other/sol", "provider": "other", "score": 2.5, "eligible": true,
         "pacing": {"state": "surplus", "surplus_pct": 15, "score_delta": 0.5}},
        {"model": "codex/sol", "provider": "codex", "score": 3.5, "quota_pct": 83.5,
         "eligible": true, "pacing": {"state": "surplus_urgent", "surplus_pct": 10,
                                    "days_left": 1.25, "score_delta": 1.5, "boost_preview": "astra"}},
        {"model": "kimi/k3", "pacing": {"state": "deficit_severe", "surplus_pct": -59}},
        {"model": "bailian/qwen", "eligible": false, "skip_reason": "low_quota",
         "pacing": {"state": "surplus"}},
        {"model": "kimi/k2", "eligible": false, "skip_reason": "cooldown"},
        {"model": "codex/luna"},
        {"model": "other/auth", "skip_reason": "auth_blocked"},
        {"model": "other/unknown", "skip_reason": "blocked"}
      ],
      "preview": [{"model": "codex/sol", "quota_pct": 83.5}, {"model": "kimi/k3"},
                  {"model": "bailian/qwen"}, {"model": "codex/luna"}]
    }}
    """))

    check(snapshot.previewModels == ["sol", "k3", "qwen"], "AO keeps the first three preview short names")
    check(snapshot.pool(for: "worker")?.priorityRanks == ["codex/sol": 1, "kimi/k3": 2, "other/sol": 3],
          "match full preview names, allow legacy eligibility and fill skipped slots in pool order")
    check(snapshot.nextBoostPreview == "astra", "AO matches first preview by full candidate model name")
    checkClose(snapshot.nextModelRemaining, 83.5, 0.01, "AO pacing preserves the main card quota")
    check(snapshot.candidates.map(\.model) == [
        "other/sol", "codex/sol", "kimi/k3", "bailian/qwen", "kimi/k2", "codex/luna",
        "other/auth", "other/unknown"
    ], "AO candidates retain bridge order")

    guard snapshot.candidates.count == 8 else { return }
    check(snapshot.candidates[1] == AOCandidate(
        model: "codex/sol", shortName: "sol", provider: "codex", score: 3.5, quotaPct: 83.5,
        eligible: true, skipReason: nil,
        pacing: CandidatePacing(state: "surplus_urgent", surplusPct: 10, daysLeft: 1.25,
                                scoreDelta: 1.5, boostPreview: "astra")
    ), "AO candidate parses score, quota, eligibility and all pacing fields")
    let legacy = snapshot.candidates[5]
    check(legacy.pacing == nil && legacy.quotaPct == nil && legacy.score == 0 && !legacy.eligible,
          "AO legacy candidate defaults missing fields")

    let badges: [(String, PacingBadgeFormatter.Category)] = [
        ("+15% ↑升档", .boost), ("+10% ↑astra", .boost), ("-59% ↓保护", .protect),
        ("低余量", .skip), ("冷却中", .skip), ("均衡", .neutral),
        ("鉴权拦截", .skip), ("跳过", .skip)
    ]
    for (candidate, expected) in zip(snapshot.candidates, badges) {
        let badge = PacingBadgeFormatter.badge(for: candidate)
        check(badge.label == expected.0 && badge.category == expected.1, "AO badge: \(expected.0)")
    }
}

private func testProviderGuard() {
    let snapshot = AOSnapshotParser.parse(dict("""
    {"rotation_roles":{
      "worker":{"candidates":[
        {"model":"one","provider":"codebuddy","pacing":{"state":"neutral","surplus_pct":-43,"deficit_guard_disabled":true}},
        {"model":"two","provider":"kimi-code","pacing":{"state":"neutral","label":"月余10%(免保护)","deficit_guard_disabled":true}},
        {"model":"three","provider":"codex","pacing":{"state":"surplus","surplus_pct":15,"deficit_guard_disabled":true}},
        {"model":"four","provider":"codex","skip_reason":"low_quota","pacing":{"surplus_pct":-43,"deficit_guard_disabled":true}},
        {"model":"five","provider":"other","pacing":{"state":"deficit","surplus_pct":-43}}
      ]},
      "planner":{"candidates":[{"model":"six","provider":"agy-claude"},{"model":"seven","provider":"codex"}]},
      "reviewer":{"candidates":[{"model":"eight","provider":"agy-gemini"}]}
    }}
    """))
    let channels = PacingProvider.present(in: snapshot.rotationRoles)
    check(channels.map(\.rawValue) == ["codex", "agy-gemini", "agy-claude", "kimi-code", "codebuddy"],
          "guard channels use stable order and union all roles, excluding unknown and duplicate providers")
    check(PacingProvider.present(in: [:]).isEmpty, "no channels without candidates")
    check(PacingProvider.allCases.map(\.title) == ["Codex", "Gemini", "Claude", "Kimi", "百炼", "MiniMax", "WorkBuddy"],
          "guard channel names")
    let rows = snapshot.pool(for: "worker")?.candidates ?? []
    check(rows.count == 5 && rows.last?.pacing?.deficitGuardDisabled == false, "legacy pacing defaults guard on")
    let expected: [(String, PacingBadgeFormatter.Category)] = [
        ("-43% 免保护", .neutral), ("免保护", .neutral), ("+15% ↑升档", .boost),
        ("低余量", .skip), ("-43% ↓保护", .protect)
    ]
    for (row, badge) in zip(rows, expected) {
        check(PacingBadgeFormatter.badge(for: row) == badge, "guard badge " + badge.0)
    }
}

private func testRolePools() {
    let multiRoleAO = AOSnapshotParser.parse(dict("""
    {
      "rotation": {
        "role": "worker",
        "state": "ok",
        "candidates": [
          {"model": "gpt-6.2-sol", "provider": "codex", "channel": "ao-codex", "effort": "high", "fast": false, "weight": 3, "score": 3.0, "quota_pct": 70.0, "eligible": true}
        ],
        "preview": [{"model": "gpt-6.2-sol", "quota_pct": 70.0}]
      },
      "rotation_roles": {
        "worker": {
          "role": "worker",
          "state": "ok",
          "omitted_count": 0,
          "candidates": [
            {"model": "gpt-6.2-sol", "provider": "codex", "channel": "ao-codex", "effort": "high", "fast": false, "weight": 3, "score": 3.0, "quota_pct": 70.0, "eligible": true},
            {"model": "gemini-4-hydrogen-high", "provider": "agy-gemini", "channel": "ao-agy", "effort": null, "fast": false, "weight": 2, "score": 2.0, "quota_pct": 95.0, "eligible": true}
          ],
          "preview": [
            {"model": "gpt-6.2-sol", "quota_pct": 70.0},
            {"model": "gemini-4-hydrogen-high", "quota_pct": 95.0}
          ]
        },
        "planner": {
          "role": "planner",
          "state": "ok",
          "omitted_count": 0,
          "candidates": [
            {"model": "gpt-6.2-astra", "provider": "codex", "channel": "ao-codex", "effort": "ultra", "fast": true, "weight": 2, "score": 2.5, "quota_pct": 70.0, "eligible": true},
            {"model": "gemini-4-neon-xhigh", "provider": "agy-gemini", "channel": "ao-agy", "weight": 3, "score": 3.0, "quota_pct": 95.0, "eligible": true}
          ],
          "preview": [{"model": "gemini-4-neon-xhigh", "quota_pct": 95.0}]
        },
        "reviewer": {
          "role": "reviewer",
          "state": "ok",
          "omitted_count": 1,
          "candidates": [
            {"model": "kimi-code/k3.1-pro", "provider": "kimi-code", "channel": "ao-kimi", "effort": "max", "fast": false, "weight": 4, "score": 4.0, "quota_pct": 68.0, "eligible": true},
            {"model": "glm-5.4", "provider": "codebuddy", "channel": "codebuddy-cli", "effort": "max", "fast": false, "weight": 2, "score": 2.0, "eligible": true}
          ],
          "preview": [{"model": "kimi-code/k3.1-pro", "quota_pct": 68.0}]
        }
      }
    }
    """))

    check(RolePoolFormatter.orderedRoleKeys(in: multiRoleAO.rotationRoles) == ["worker", "planner", "reviewer"],
          "role keys keep Worker, Planner, Reviewer order")
    check(multiRoleAO.pool(for: "worker")?.candidates.count == 2, "worker pool parses 2 candidates")
    check(multiRoleAO.pool(for: "planner")?.candidates.count == 2, "planner pool parses 2 candidates")
    check(multiRoleAO.pool(for: "reviewer")?.candidates.count == 2, "reviewer pool parses 2 candidates")
    check(multiRoleAO.pool(for: "reviewer")?.omittedCount == 1, "reviewer pool preserves omitted_count")
    check(multiRoleAO.pool(for: "planner")?.previewModels == ["gemini-4-neon-xhigh"],
          "planner pool parses previewModels")

    if let workerFirst = multiRoleAO.pool(for: "worker")?.candidates.first,
       let plannerFirst = multiRoleAO.pool(for: "planner")?.candidates.first,
       let workerSecond = multiRoleAO.pool(for: "worker")?.candidates.last,
       let reviewerSecond = multiRoleAO.pool(for: "reviewer")?.candidates.last {
        check(workerFirst.effort == "high" && workerFirst.channel == "ao-codex" && !workerFirst.fast && workerFirst.weight == 3,
              "worker candidate parses weight/effort/channel/fast")
        check(RolePoolFormatter.weightText(workerFirst.weight) == "3" &&
              RolePoolFormatter.effortTag(for: workerFirst) == "high", "separate numeric weight and effort")
        check(RolePoolFormatter.weightText(plannerFirst.weight) == "2" &&
              RolePoolFormatter.effortTag(for: plannerFirst) == "ultra · fast", "fast follows effort")
        check(RolePoolFormatter.effortTag(for: workerSecond) == nil, "omit empty effort capsule")
        check(multiRoleAO.pool(for: "planner")?.priorityRanks == ["gemini-4-neon-xhigh": 1, "gpt-6.2-astra": 2],
              "planner preview takes priority over its candidate order")
        check(RolePoolFormatter.channelLabel(for: workerFirst) == "ao-codex",
              "channelLabel avoids redundant codex · ao-codex")
        check(RolePoolFormatter.channelLabel(for: reviewerSecond) == "codebuddy · codebuddy-cli",
              "channelLabel keeps distinct provider and channel")
    } else {
        check(false, "expected multi-role candidates present")
    }

    // Legacy snapshot without rotation_roles falls back to worker pool
    let legacyAO = AOSnapshotParser.parse(dict("""
    {
      "rotation": {
        "role": "worker",
        "state": "ok",
        "candidates": [
          {"model": "bailian/qwen4-max", "provider": "bailian", "weight": 3, "score": 3.0, "eligible": true}
        ],
        "preview": [{"model": "bailian/qwen4-max", "quota_pct": 50.0}]
      }
    }
    """))
    check(legacyAO.pool(for: "worker")?.candidates.count == 1,
          "legacy snapshot without rotation_roles falls back to worker pool")
    check(legacyAO.pool(for: "worker")?.previewModels == ["bailian/qwen4-max"],
          "legacy pool keeps full preview IDs to distinguish providers")
    check(legacyAO.pool(for: "planner") == nil && legacyAO.pool(for: "reviewer") == nil,
          "legacy fallback leaves planner and reviewer nil")
    if let legacyCand = legacyAO.pool(for: "worker")?.candidates.first {
        check(legacyCand.effort == nil && legacyCand.channel == nil && !legacyCand.fast,
              "legacy candidate defaults effort/channel/fast cleanly")
    }

    // Extra custom role is appended after primary 3 roles in sorted order
    let extraRoles = [
        "worker": RoleRotationPool(role: "worker", state: "ok", candidates: [], previewModels: [], omittedCount: 0),
        "zeta": RoleRotationPool(role: "zeta", state: "ok", candidates: [], previewModels: [], omittedCount: 0),
        "alpha": RoleRotationPool(role: "alpha", state: "ok", candidates: [], previewModels: [], omittedCount: 0),
    ]
    check(RolePoolFormatter.orderedRoleKeys(in: extraRoles) == ["worker", "planner", "reviewer", "alpha", "zeta"],
          "extra roles sort alphabetically after primary 3 roles")
    check(RolePoolFormatter.displayName(for: "worker") == "Worker"
          && RolePoolFormatter.displayName(for: "planner") == "Planner"
          && RolePoolFormatter.displayName(for: "reviewer") == "Reviewer",
          "role display names map cleanly")
}

private func testPacingConfig() {
    let fm = FileManager.default
    let dir = fm.temporaryDirectory.appendingPathComponent(UUID().uuidString, isDirectory: true)
    let url = dir.appendingPathComponent("quota-pacing.json")
    let defaults = AOPacingSettings(enabled: true, surplusBoostEnabled: true)
    defer { try? fm.removeItem(at: dir) }

    do {
        check(PacingConfigStore.read(from: url) == defaults, "missing pacing config defaults both switches on")
        try PacingConfigStore.updateToggle(at: url, enabled: nil, surplusBoostEnabled: nil)
        let initial = try JSONSerialization.jsonObject(with: Data(contentsOf: url)) as? [String: Int]
        check(initial == ["version": 1], "opening a missing pacing config creates a minimal versioned object")

        let original = """
        {"version":1,"enabled":true,"surplus_boost_enabled":true,"weekly":{"days":7},
         "monthly":{"days":30},"kimi_monthly_guard":{"enabled":false},"boost_rules":["astra"]}
        """
        try Data(original.utf8).write(to: url)
        try fm.setAttributes([.posixPermissions: 0o644], ofItemAtPath: url.path)
        try PacingConfigStore.updateToggle(at: url, enabled: false, surplusBoostEnabled: nil)
        check(PacingConfigStore.read(from: url) == AOPacingSettings(enabled: false, surplusBoostEnabled: true),
              "pacing config toggles enabled independently")
        try PacingConfigStore.updateToggle(at: url, enabled: nil, surplusBoostEnabled: false)
        check(PacingConfigStore.read(from: url) == AOPacingSettings(enabled: false, surplusBoostEnabled: false),
              "pacing config toggles surplus boost independently")
        try PacingConfigStore.updateToggle(at: url, enabled: true, surplusBoostEnabled: true)
        check(PacingConfigStore.read(from: url) == defaults, "pacing config switches round-trip back on")
        let saved = try JSONSerialization.jsonObject(with: Data(contentsOf: url)) as? NSDictionary
        check(saved == (dict(original) as NSDictionary), "pacing config preserves every unrelated key")
        let attributes = try fm.attributesOfItem(atPath: url.path)
        check(attributes[.posixPermissions] as? Int == 0o600, "pacing config replacement has mode 0600")

        let key = "deficit_guard_disabled_providers"
        var extended = dict(original)
        extended[key] = ["kimi-code", "bad", 1, "codex", "codex", NSNull()] as [Any]
        try JSONSerialization.data(withJSONObject: extended).write(to: url)
        check(PacingConfigStore.read(from: url).deficitGuardDisabledProviders == ["codex", "kimi-code"],
              "guard read drops non-string, unknown and duplicate providers")
        try PacingConfigStore.setProviderDeficitGuard(at: url, provider: "agy-gemini", enabled: false)
        try PacingConfigStore.setProviderDeficitGuard(at: url, provider: "kimi-code", enabled: true)
        try PacingConfigStore.setProviderDeficitGuard(at: url, provider: "unknown", enabled: false)
        try PacingConfigStore.updateToggle(at: url, enabled: false, surplusBoostEnabled: nil)
        extended[key] = ["agy-gemini", "codex"]
        extended["enabled"] = false
        let updated = try JSONSerialization.jsonObject(with: Data(contentsOf: url)) as? NSDictionary
        check(updated == (extended as NSDictionary), "guard writes sorted IDs, preserving other fields and global toggles")
        let mode = try fm.attributesOfItem(atPath: url.path)[.posixPermissions] as? Int
        check(mode == 0o600, "guard writes with private permissions")
        try Data(#"{"deficit_guard_disabled_providers":"codex"}"#.utf8).write(to: url)
        check(PacingConfigStore.read(from: url) == defaults, "guard rejects a scalar")

        let invalid = Data("{invalid".utf8)
        try invalid.write(to: url)
        check(PacingConfigStore.read(from: url) == defaults, "corrupt pacing config defaults both switches on")
        do {
            try PacingConfigStore.updateToggle(at: url, enabled: false, surplusBoostEnabled: nil)
            check(false, "pacing toggle rejects corrupt config")
        } catch {
            let afterFailure = try Data(contentsOf: url)
            check(afterFailure == invalid, "pacing toggle preserves corrupt config for repair")
        }

        do {
            try PacingConfigStore.setProviderDeficitGuard(at: url, provider: "codex", enabled: false)
            check(false, "guard rejects corrupt JSON")
        } catch {
            let retained = try Data(contentsOf: url)
            check(retained == invalid, "failed guard edit preserves corrupt bytes")
        }
        try Data(#"{"enabled":0,"surplus_boost_enabled":false}"#.utf8).write(to: url)
        check(PacingConfigStore.read(from: url) == AOPacingSettings(enabled: true, surplusBoostEnabled: false),
              "pacing reads JSON booleans and defaults a non-boolean setting")
    } catch {
        check(false, "pacing config test fixture failed: \(error)")
    }
}

private func testRunwayRatioPacing() {
    let snapshot = AOSnapshotParser.parse(dict("""
    {"rotation": {
      "candidates": [
        {"model": "codebuddy/worker", "provider": "codebuddy",
         "pacing": {"state": "neutral", "surplus_pct": -43, "deficit_guard_disabled": true,
                    "rho": 0.57, "mult": 1.0, "burst_mult": 0.8}},
        {"model": "codex/sol", "provider": "codex",
         "pacing": {"state": "surplus_urgent", "surplus_pct": 10, "days_left": 1.5,
                    "score_delta": 1.5, "boost_preview": "astra",
                    "rho": 1.65, "mult": 1.0, "burst_mult": 1.0}},
        {"model": "kimi-code/k3", "provider": "kimi-code",
         "pacing": {"state": "surplus", "surplus_pct": 12.9, "days_left": 2.9,
                    "boost_preview": null, "rho": 1.33, "mult": 1.0, "burst_mult": 1.0}},
        {"model": "bailian/qwen", "provider": "bailian",
         "pacing": {"state": "deficit_severe", "surplus_pct": -59,
                    "rho": 0.41, "mult": 0.41, "burst_mult": 0.5}},
        {"model": "codex/deficit", "provider": "codex",
         "pacing": {"state": "deficit", "surplus_pct": -43, "rho": 0.57, "mult": 0.57}},
        {"model": "codex/neutral", "provider": "codex",
         "pacing": {"state": "neutral", "surplus_pct": 1, "rho": 1.01, "mult": 1.0}},
        {"model": "codex/zero", "provider": "codex",
         "pacing": {"state": "deficit_severe", "surplus_pct": -100, "rho": 0.0, "mult": 0.25}},
        {"model": "codex/skipped", "provider": "codex", "skip_reason": "low_quota",
         "pacing": {"state": "surplus", "rho": 1.4, "mult": 1.0}}
      ]
    }}
    """))
    let rows = snapshot.candidates
    check(rows.count == 8, "runway ratio snapshot keeps every candidate")
    guard rows.count == 8 else { return }
    check(rows[0].pacing?.rho == 0.57 && rows[0].pacing?.mult == 1.0
          && rows[0].pacing?.burstMult == 0.8
          && rows[0].pacing?.deficitGuardDisabled == true,
          "runway pacing parses rho, mult, burst_mult and guard flag")
    check(rows[2].pacing?.burstMult == 1.0 && rows[2].pacing?.boostPreview == nil,
          "runway pacing parses a full burst mult and empty boost preview")
    check(rows[6].pacing?.rho == 0.0, "zero runway ratio stays a present value")

    let expected: [(String, PacingBadgeFormatter.Category)] = [
        ("ρ=0.57 免保护", .neutral),
        ("ρ=1.65 ↑astra", .boost),
        ("ρ=1.33 盈余", .neutral),
        ("ρ=0.41 ↓保护", .protect),
        ("ρ=0.57 ↓保护", .protect),
        ("ρ=1.01 均衡", .neutral),
        ("ρ=0.00 ↓保护", .protect),
        ("低余量", .skip)
    ]
    for (row, badge) in zip(rows, expected) {
        let actual = PacingBadgeFormatter.badge(for: row)
        check(actual.label == badge.0 && actual.category == badge.1, "runway badge: \(badge.0)")
    }
}

private func testPacingConfigVersionCompatibility() {
    let fm = FileManager.default
    let dir = fm.temporaryDirectory.appendingPathComponent(UUID().uuidString, isDirectory: true)
    let url = dir.appendingPathComponent("quota-pacing.json")
    defer { try? fm.removeItem(at: dir) }

    do {
        try fm.createDirectory(at: dir, withIntermediateDirectories: true)
        let v2 = """
        {"version":2,"enabled":true,"surplus_boost_enabled":true,"rho_max":1.5,
         "boost_rules":["astra"],"min_effective_pct_for_boost":50,"weekly":{"days":7}}
        """
        try Data(v2.utf8).write(to: url)
        check(PacingConfigStore.read(from: url) == AOPacingSettings(enabled: true, surplusBoostEnabled: true),
              "version 2 pacing config loads instead of being treated as corrupt")
        try PacingConfigStore.updateToggle(at: url, enabled: false, surplusBoostEnabled: nil)
        let expectedToggle = dict("""
        {"version":2,"enabled":false,"surplus_boost_enabled":true,"rho_max":1.5,
         "boost_rules":["astra"],"min_effective_pct_for_boost":50,"weekly":{"days":7}}
        """) as NSDictionary
        let saved = try JSONSerialization.jsonObject(with: Data(contentsOf: url)) as? NSDictionary
        check(saved == expectedToggle, "version 2 toggle preserves version and unrelated keys")
        try PacingConfigStore.setProviderDeficitGuard(at: url, provider: "codex", enabled: false)
        var expectedGuard = dict("""
        {"version":2,"enabled":false,"surplus_boost_enabled":true,"rho_max":1.5,
         "boost_rules":["astra"],"min_effective_pct_for_boost":50,"weekly":{"days":7}}
        """)
        expectedGuard["deficit_guard_disabled_providers"] = ["codex"]
        let guarded = try JSONSerialization.jsonObject(with: Data(contentsOf: url)) as? NSDictionary
        check(guarded == (expectedGuard as NSDictionary),
              "version 2 guard edit preserves version and unrelated keys")

        let unsupported = Data("{\"version\":3,\"enabled\":false,\"surplus_boost_enabled\":false}".utf8)
        try unsupported.write(to: url)
        check(PacingConfigStore.read(from: url) == AOPacingSettings(enabled: true, surplusBoostEnabled: true),
              "unsupported pacing config version falls back to defaults")
        do {
            try PacingConfigStore.updateToggle(at: url, enabled: false, surplusBoostEnabled: nil)
            check(false, "unsupported pacing config version rejects edits")
        } catch {
            check(try Data(contentsOf: url) == unsupported,
                  "unsupported pacing config version is preserved for repair")
        }
    } catch {
        check(false, "pacing version compatibility fixture failed: \(error)")
    }
}

private func testStandaloneQuota() {
    if let path = ProcessInfo.processInfo.environment["PLUGIN_SNAPSHOT"] {
        let raw = try! String(contentsOfFile: path, encoding: .utf8)
        let demo = QuotaSnapshotV2Parser.parse(dict(raw))
        check(demo.channels.map(\.name) == ["北星", "南星"] &&
              demo.channels.map(\.minRemaining) == [37, 17], "runner names and minima")
        check(demo.channels.map { $0.gauges.map(\.period) } == [["季", "日"], ["日", "季"]],
              "runner plugin-specific period order")
    }

    let root = dict("""
    {"schema_version":2,"generated_at":"2027-01-01T00:00:00Z","auto_refresh":{"enabled":false},
     "channels":[{"id":"hidden","detected":false},{"id":"invalid","detected":1},
     {"id":"workbuddy","name":"WorkBuddy","detected":true,"status":"auth_required",
      "credits":{"remaining":197,"total":52600},"gauges":[{"period":"月","remaining_pct":42,"resets_at":"2027-01-25T12:00:00Z"}]},
     {"id":"kimi","detected":true,"status":"stale","error_code":"timeout"},
     {"id":"codex","detected":true,"status":"error"}]}
    """)
    let damaged = QuotaSnapshotV2Parser.parse(dict("""
    {"provider_registry":[false,{"id":"orbit","channel_ids":["north","codex"],"default_retries":1e99,
      "aliases":["agy"],"channels":[{"id":"north","name":"Same","periods":[{"id":"month","label":"Xh"}]},
        {"id":"codex","name":"Other","periods":[{"id":"month","label":"Xh"}]}]}],
     "channels":[false,{"id":"codex","detected":true,"provider":"orbit"},
      {"id":"north","provider":"orbit","detected":true,"gauges":[null,{"period":"Xh","remaining_pct":true},
      {"period":"Xh","remaining_pct":101},{"period":"Xh","remaining_pct":31,"window_minutes":-1},
      {"period":"Xh","period_id":"day","remaining_pct":1},{"period":"Xh","remaining_pct":100}]},
      {"id":"north","name":"Wrong","detected":true},{"id":"twin","name":"Same","detected":true}]}
    """))
    check(damaged.providerRegistry.first?.channelIDs == ["north"] &&
          damaged.providerRegistry.first?.defaultRetries == 0 &&
          damaged.providerRegistry.first?.aliases == [], "registry ownership, alias and overflow")
    check(damaged.channels.map(\.name) == ["Same", "Same"] &&
          damaged.channels.first?.minRemaining == 100 && damaged.channels.first?.gauges.first?.resetText == "—",
          "duplicate IDs, duplicate names, invalid readings and no suffix guessing")
    let snap = QuotaSnapshotV2Parser.parse(root)
    check(snap.channels.map(\.id) == ["workbuddy", "kimi", "codex"], "v2 requires detected boolean true")
    check(snap.autoRefreshEnabled == false && snap.generatedAt != nil, "v2 refresh metadata")
    let wb = snap.channels.first
    check(wb?.gauges.first?.remaining == 42 && wb?.gauges.first?.resetStyle == .normal, "v2 remaining and reset")
    check(wb?.subText == "197/52.6k分" && wb?.detailTooltip == "剩余 197 / 52,600 积分", "v2 absolute credits")
    check(snap.channels.compactMap { $0.alert?.badge } == ["需重登", "刷新超时", "同步异常"], "v2 badges")
    check(QuotaSnapshotV2Parser.parse(["channels": []]).channels.isEmpty, "empty v2 snapshot hides all cards")
    let periods = QuotaSnapshotV2Parser.parse(dict("""
    {"channels":[{"id":"sample","detected":true,"gauges":[
      {"period":"5h","remaining_pct":28},{"period":"日","remaining_pct":0.2},
      {"period":"日","remaining_pct":-1},{"period":"24h","remaining_pct":50},
      {"period":"daily","remaining_pct":90},{"remaining_pct":0}]}]}
    """)).channels.first?.gauges ?? []
    check(periods.map(\.period) == ["5h", "日"] && periods.map(\.remaining) == [28, 0.2],
          "v2 accepts explicit daily quota, keeps 5h and rejects inferred or invalid periods")
    check(RefreshStreamParser.channelIDs(forProvider: "bailian") == ["alibabatokenplan"], "daemon provider alias")
    let start = RefreshStreamParser.parse(line: #"{"event":"start","providers":["kimi"]}"#)
    check(start?.total == 1 && start?.pending == ["kimi"], "daemon progress without explicit counters")
    var args: [String] = []
    _ = HUDRestartTarget.daemon.perform(uid: 502, run: { _, a, _ in args = a; return 0 }, wait: { _ in })
    check(args == ["kickstart", "-k", "gui/502/tech.luban.ai-quota-daemon"], "restart only quota daemon")
    func sample(_ name: String, _ host: String, expired: Bool = false) -> HTTPCookie {
        HTTPCookie(properties: [.name: name, .value: "demo", .domain: host, .path: "/",
                               .expires: expired ? Date.distantPast : Date.distantFuture])!
    }
    let cookies = [sample("a", ".workbuddy.cn"), sample("b", "www.workbuddy.cn"),
                   sample("c", "workbuddy.cn.invalid"), sample("d", "notworkbuddy.cn"),
                   sample("e", ".workbuddy.cn", expired: true), sample("f", "workbuddy.cn")]
    let header = WorkBuddySessionStore.header(cookies)
    check(header == "a=demo; b=demo; f=demo", "billing domain only, unexpired cookies")
    check(WorkBuddySessionStore.header([]).isEmpty, "empty cookie store")
    let fm = FileManager.default
    let dir = fm.temporaryDirectory.appendingPathComponent(UUID().uuidString)
    defer { try? fm.removeItem(at: dir) }
    let url = dir.appendingPathComponent("fixture.json")
    do {
        let store = WorkBuddySessionStore(url: url)
        try store.save(cookie: header, userAgent: "Sample")
        let first = try fm.attributesOfItem(atPath: url.path)
        check(first[.posixPermissions] as? Int == 0o600, "private session file")
        let session = try store.read()
        check(session == ["cookie": header, "user_agent": "Sample"], "session round trip")
        try store.save(cookie: "new=demo", userAgent: "Updated")
        let second = try fm.attributesOfItem(atPath: url.path)
        check(first[.systemFileNumber] as? Int != second[.systemFileNumber] as? Int, "atomic session replacement")
        check(second[.posixPermissions] as? Int == 0o600, "replacement remains private")
        do {
            try store.save(cookie: "", userAgent: "Sample")
            check(false, "empty cookie rejected")
        } catch {
            let retained = try store.read()
            check(retained["cookie"] == "new=demo", "empty cookie preserves session")
        }
        let files = try fm.contentsOfDirectory(atPath: dir.path)
        check(files == ["fixture.json"], "session write leaves no temporary files")
    } catch { check(false, "session store fixture") }
}
