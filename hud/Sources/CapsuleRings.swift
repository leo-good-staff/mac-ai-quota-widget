import SwiftUI

enum CapsuleLayout {
    static let size = CGSize(width: stripWidth + 62 + 18 + 4, height: 52) // Refresh button + spacing
    static let radius = size.height / 2
    static let capacity = 7
    static let slot: CGFloat = 40
    static let overflowSlot = slot + 4
    static let stripWidth = CGFloat(capacity - 1) * slot + overflowSlot
    static let padding: CGFloat = 2
    static let hitHeight = size.height - 2 * padding
    static let timedHitHeight = hitHeight + 8
    static let diameter: CGFloat = 32
    static let line: CGFloat = 2
    static let pitch = line + 1
    static let icon: CGFloat = 16
}

struct CapsuleRing: Identifiable, Equatable {
    struct Period: Equatable {
        let title: String
        let id: String?
        let remaining: Double?
        let resetTime: String?
        let resetLabel: String?
        let hourly: Bool

        // Part of Equatable so both hover caches see a change even for a stationary pointer.
        let customColor: PeriodRGB?

        init(_ gauge: GaugeDatum, channelID: String? = nil, colors: PeriodColorStore? = nil) {
            let key = PeriodColorStore.periodKey(periodID: gauge.periodID, label: gauge.period)
            customColor = colors?.customColor(channelID: channelID, key: key)
            title = gauge.period
            id = gauge.periodID
            remaining = QuotaDisplay(gauge.remaining).remaining
            if let date = ParserUtil.validResetDate(gauge.resetAt), let day = ParserUtil.mmdd(date) {
                let time = ParserUtil.hhmm(date)
                resetTime = time
                resetLabel = "\(day) \(time) 重置"
            } else {
                resetTime = nil
                resetLabel = nil
            }
            hourly = gauge.resetStyle == .hourly
        }

        var value: String { QuotaDisplay(remaining).percent ?? "未知" }

        private var key: String { PeriodColorStore.periodKey(periodID: id, label: title) }

        var hours: Int? {
            switch key {
            case "month": return 30 * 24
            case "week": return 7 * 24
            case "day": return 24
            default: return key.hasSuffix("h") ? Int(key.dropLast()) : nil
            }
        }

        var color: Color { customColor?.color ?? PeriodColorStore.builtInColor(forKey: key) }

        var isMonthOrWeek: Bool { key == "month" || key == "week" }
    }

    struct Channel: Equatable, Identifiable {
        let id: String
        let name: String
        let periods: [Period]
        let icon: String?
        let credits: String?
        let isStale: Bool
        let alert: ChannelAlert?
        var limitingPeriod: Period? {
            // Keep the first record on ties, in the same order as the hover card.
            var lowest: Period?
            for period in periods {
                if let value = period.remaining, value < (lowest?.remaining ?? .infinity) {
                    lowest = period
                }
            }
            return lowest
        }
        var remaining: Double? { limitingPeriod?.remaining }
        var value: String { QuotaDisplay(remaining).percent ?? "未知" }

        func help(folded: Bool) -> String {
            var lines = ["\(name) · \(value)"]
            if folded {
                if let reset = limitingPeriod?.resetLabel { lines.append(reset) }
            } else {
                lines += periods.map { period in
                    "\(period.title) \(period.value)" + (period.resetLabel.map { " · \($0)" } ?? "")
                }
                if let credits { lines.append(credits) }
            }
            if isStale { lines.append("数据已过期") }
            if let alert { lines.append(folded ? alert.badge : "\(alert.badge) · \(alert.detail)") }
            return lines.joined(separator: folded ? " · " : "\n")
        }
    }

    let channels: [Channel]
    var id: String? { channels.count == 1 ? channels.first?.id : nil }
    var overflow: Int { channels.count > 1 ? channels.count : 0 }
    var width: CGFloat { overflow > 0 ? CapsuleLayout.overflowSlot : CapsuleLayout.slot }
    var remaining: Double? { channels.compactMap(\.remaining).min() }
    // Keep custom periods in their declared slots. Sort only the known windows,
    // leaving the full channel (and its original tie order) intact for hover.
    var layers: [Period] {
        guard overflow == 0, let channel = channels.first else { return [] }
        let periods = channel.periods
        var known = periods.filter { $0.hours != nil }.sorted { ($0.hours ?? 0) > ($1.hours ?? 0) }.makeIterator()
        let ordered = periods.map { $0.hours == nil ? $0 : known.next() ?? $0 }
        guard ordered.count > 3 else { return ordered }
        let limit = channel.limitingPeriod
        let priority = ordered.indices.filter { ordered[$0].isMonthOrWeek || ordered[$0] == limit }
        let selected = (priority + ordered.indices.filter { !priority.contains($0) }).prefix(3)
        return selected.sorted().map { ordered[$0] }
    }

    var resetTime: String? { overflow == 0 ? channels.first?.limitingPeriod?.resetTime : nil }
    var title: String? {
        guard overflow == 0, let period = channels.first?.limitingPeriod else { return nil }
        let title = period.title
        if period.id != nil { return title }
        // Legacy cards may use a non-period caption, e.g. "剩".
        switch title {
        case "月", "周", "日": return title
        default: return title.hasSuffix("h") && Int(title.dropLast()) != nil ? title : "—"
        }
    }
    var isStale: Bool { channels.allSatisfy(\.isStale) }
    var alert: ChannelAlert? {
        let alerts = channels.compactMap(\.alert)
        return alerts.first(where: \.isError) ?? alerts.first
    }
    var help: String { channels.map { $0.help(folded: overflow > 0) }.joined(separator: "\n") }

    static func project(widget: WidgetSnapshot?, layout: OverviewLayout, ao: AOSnapshot?, aoOnline: Bool,
                        periodColors: PeriodColorStore? = nil) -> [Self] {
        let cards = OverviewCards(widget, ao: false)
        let ordered = layout.project(cards.ids).flatMap(\.cards)
        let channels = ordered.compactMap { id -> Channel? in
            guard case .channel(let key) = id, let channel = cards.channels[key] else { return nil }
            let reading = OverviewCards.resolve(channel: channel, widget: widget, ao: ao, aoOnline: aoOnline)
            let card = reading.channel
            let credits = reading.credits?.compactText ?? card.subText
            let periods = card.gauges.map { Period($0, channelID: key, colors: periodColors) }
            return Channel(id: key, name: card.displayName, periods: periods, icon: card.defaultIcon,
                           credits: credits == "" ? nil : credits, isStale: card.isStale, alert: reading.alert)
        }
        let visible = channels.count > CapsuleLayout.capacity ? CapsuleLayout.capacity - 1 : channels.count
        var slots = channels.prefix(visible).map { Self(channels: [$0]) }
        if visible < channels.count { slots.append(Self(channels: Array(channels.dropFirst(visible)))) }
        return slots
    }
}

struct CapsuleCaption: View {
    let title: String?
    let percent: String?
    var periodColor: Color = .secondary
    var valueColor: Color = .primary

    var body: some View {
        // Compare intrinsic widths, never a truncated string. Two-digit legacy hours
        // can need the last variant when combined with a value like "<100%".
        ViewThatFits(in: .horizontal) {
            label.font(.system(size: 10, weight: .semibold).width(.condensed)).fixedSize()
            label.font(.system(size: 10, weight: .semibold).width(.compressed)).fixedSize()
            label.font(.system(size: 9, weight: .semibold).width(.compressed)).fixedSize()
        }
        .monospacedDigit()
        .foregroundStyle(.primary)
        .lineLimit(1)
    }

    private var label: Text {
        guard let title, let percent else { return Text("—") }
        return Text("\(Text(verbatim: title).foregroundColor(periodColor)) \(Text(verbatim: percent).foregroundColor(valueColor))")
    }
}

struct CapsuleRings: View {
    @ObservedObject var loader: DataLoader
    @ObservedObject var overview: OverviewSession
    let icons: ChannelIconStore
    @ObservedObject var periodColors = PeriodColorStore()
    var state: HUDState? = nil

    var body: some View {
        let rings = CapsuleRing.project(widget: loader.widget, layout: overview.savedLayout,
                                        ao: loader.ao, aoOnline: loader.aoOnline, periodColors: periodColors)
        let timed = rings.contains { $0.resetTime != nil }
        let height = timed ? CapsuleLayout.timedHitHeight : CapsuleLayout.hitHeight
        HStack(spacing: 0) {
            if rings.isEmpty {
                Text(loader.widget == nil ? "加载中…" : "暂无渠道")
                    .font(.system(size: 11, weight: .medium))
            }
            ForEach(rings) { ring in
                let reading = QuotaDisplay(ring.remaining)
                VStack(spacing: timed ? 1 : 2) {
                    symbol(ring, reading)
                        .overlay(alignment: .topTrailing) {
                            if let alert = ring.alert {
                                Circle().fill(QuotaColors.alertColor(alert))
                                    .frame(width: 6, height: 6)
                                    .overlay(Circle().stroke(Color(nsColor: .windowBackgroundColor), lineWidth: 1.5))
                                    .offset(x: 1, y: -1)
                            }
                        }
                    if ring.overflow == 0 {
                        CapsuleCaption(title: ring.title, percent: reading.percent,
                                       periodColor: ring.channels.first?.limitingPeriod?.color ?? .secondary,
                                       valueColor: reading.capsuleTextColor)
                            .frame(width: ring.width - 2, height: timed ? 11 : 14)
                        if timed {
                            Text(verbatim: ring.resetTime ?? "")
                                .font(.system(size: 10, weight: .medium).monospacedDigit())
                                .foregroundStyle(.secondary)
                                .lineLimit(1)
                                .frame(height: 11)
                        }
                    }
                }
                .frame(width: ring.width, height: height)
                .contentShape(Rectangle())
                .accessibilityElement(children: .ignore)
                .accessibilityLabel(Text(verbatim: ring.help))
                .accessibilityHint(Text(verbatim: ring.help))
                .accountMenu(ring.channels.compactMap { entry in
                    loader.widget?.channels.first { $0.id == entry.id }
                }, loader: loader, state: state)
            }
        }
        .background(alignment: .leading) {
            // Keep the tracking area stable across 7 ↔ 8. Only occupied slots respond.
            CapsuleHover(rings: rings, icons: icons)
                .frame(width: CapsuleLayout.stripWidth, height: height)
                .accessibilityHidden(true)
        }
    }

    @ViewBuilder private func symbol(_ ring: CapsuleRing, _ reading: QuotaDisplay) -> some View {
        if ring.overflow > 0 {
            Text("+\(ring.overflow)")
                .font(.system(size: 13, weight: .semibold).monospacedDigit())
                .foregroundStyle(reading.color)
                .opacity(ring.isStale ? 0.6 : 1)
                .lineLimit(1).minimumScaleFactor(0.6)
                .frame(width: CapsuleLayout.overflowSlot - 8, height: CapsuleLayout.diameter)
        } else {
            let layers = ring.layers
            let line = CapsuleLayout.line
            let count = max(1, layers.count) // No gauges: one dashed unknown track.
            let opening = CapsuleLayout.diameter - 2 * (CGFloat(count - 1) * CapsuleLayout.pitch + line)
            // Fit the entire square by its diagonal, leaving about 1pt at each corner.
            let icon = min(CapsuleLayout.icon, ((opening - 2) / sqrt(2)).rounded())
            ZStack {
                ForEach(0..<count, id: \.self) { index in
                    let period = layers.isEmpty ? nil : layers[index]
                    QuotaArc(reading: QuotaDisplay(period?.remaining), sweep: 1, line: line,
                             tint: period?.color)
                        .padding(line / 2 + CGFloat(index) * CapsuleLayout.pitch)
                        .rotationEffect(.degrees(-90))
                        .opacity(ring.isStale ? 0.48 : 1)
                }
                ChannelIcon(channelID: ring.id, icons: icons, isStale: ring.isStale,
                            defaultIcon: ring.channels.first?.icon)
                    .frame(width: icon, height: icon)
            }
            .frame(width: CapsuleLayout.diameter, height: CapsuleLayout.diameter)
        }
    }
}
