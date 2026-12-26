import Foundation
import CoreGraphics

enum CardID: Hashable, Codable {
    case channel(String), plugin(String)
    var isChannel: Bool {
        if case .channel = self { return true }
        return false
    }
}

struct OverviewLayout: Codable, Equatable {
    struct Group: Codable, Equatable, Identifiable {
        let id: UUID
        var name: String
    }

    struct Section: Equatable {
        let group: UUID?
        let title: String?
        let cards: [CardID]
    }

    enum Placement: Equatable {
        case before(CardID), after(CardID), end
    }

    enum Action {
        case columns(Int), add(Group), rename(UUID, String), delete(UUID)
        case mergeProviderCards(Bool)
        case move(CardID, UUID?, Placement)
    }

    var version = 1
    var preferredColumns = 3
    var order: [CardID] = []
    var groups: [Group] = []
    var membership: [CardID: UUID] = [:]
    var mergeProviderCards = true

    private func partner(of id: CardID, among visible: [CardID]) -> CardID? {
        guard mergeProviderCards else { return nil }
        let other: CardID
        switch id {
        case .channel("agy-gemini"): other = .channel("agy-claude")
        case .channel("agy-claude"): other = .channel("agy-gemini")
        default: return nil
        }
        return membership[id] == membership[other] && visible.contains(other) ? other : nil
    }

    static func unique(_ cards: [CardID]) -> [CardID] {
        var seen = Set<CardID>()
        return cards.filter { id in
            if case .channel(let raw) = id, raw.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
                return false
            }
            return seen.insert(id).inserted
        }
    }

    func project(_ visible: [CardID], editing: Bool = false) -> [Section] {
        let active = Set(visible)
        let cards = Self.unique(order + visible).filter { active.contains($0) }
        var sections = groups.compactMap { group -> Section? in
            let members = cards.filter { membership[$0] == group.id }
            guard editing || !members.isEmpty else { return nil }
            return Section(group: group.id, title: group.name, cards: members)
        }
        let rest = cards.filter { membership[$0] == nil }
        if !rest.isEmpty || (editing && !groups.isEmpty) {
            sections.append(Section(group: nil, title: sections.isEmpty ? nil : "未分组", cards: rest))
        }
        return sections
    }

    func nameError(_ raw: String, except id: UUID? = nil) -> String? {
        let name = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        if name.isEmpty || name.count > 20 || name.contains(where: \.isNewline) {
            return "请输入 1–20 个字符的单行组名"
        }
        if name == "未分组" { return "「未分组」是保留名称" }
        if groups.contains(where: { $0.id != id && $0.name == name }) { return "组名已存在" }
        return nil
    }

    // Heal recoverable fields only. Ambiguous groups must never be overwritten implicitly.
    func normalized() -> Self? {
        let ids = Set(groups.map(\.id))
        guard version == 1, ids.count == groups.count else { return nil }
        var next = self
        if preferredColumns != 2 { next.preferredColumns = 3 }
        next.order = Self.unique(order)
        next.groups = groups.map { Group(id: $0.id, name: $0.name.trimmingCharacters(in: .whitespacesAndNewlines)) }
        guard next.groups.allSatisfy({ next.nameError($0.name, except: $0.id) == nil }) else { return nil }
        next.membership = membership.filter { ids.contains($0.value) }
        return next
    }

    func apply(_ action: Action, visible: [CardID]) -> Self {
        var next = self
        switch action {
        case .mergeProviderCards(let enabled):
            next.mergeProviderCards = enabled
        case .columns(let count):
            guard [2,3].contains(count) else { return self }
            next.preferredColumns = count
        case .add(let group):
            guard !groups.contains(where: { $0.id == group.id }), nameError(group.name) == nil else { return self }
            next.groups.append(Group(id: group.id, name: group.name.trimmingCharacters(in: .whitespacesAndNewlines)))
        case .rename(let id, let name):
            guard let index = groups.firstIndex(where: { $0.id == id }),
                  nameError(name, except: id) == nil else { return self }
            next.groups[index].name = name.trimmingCharacters(in: .whitespacesAndNewlines)
        case .delete(let id):
            next.groups.removeAll { $0.id == id }
            next.membership = membership.filter { $0.value != id }
        case .move(let source, let target, let placement):
            guard visible.contains(source), target == nil || groups.contains(where: { $0.id == target }) else { return self }
            var sequence = Self.unique(order + visible)
            let paired = partner(of: source, among: visible)
            let moving = sequence.filter { $0 == source || $0 == paired }
            sequence.removeAll { moving.contains($0) }
            let index: Int
            switch placement {
            case .before(let anchor), .after(let anchor):
                guard visible.contains(anchor), membership[anchor] == target,
                      let i = sequence.firstIndex(of: anchor) else { return self }
                if placement == .before(anchor) {
                    index = i
                } else {
                    let partner = partner(of: anchor, among: visible)
                    index = i + 1 < sequence.count && sequence[i + 1] == partner ? i + 2 : i + 1
                }
            case .end:
                index = sequence.lastIndex(where: { membership[$0] == target }).map { $0 + 1 } ?? sequence.endIndex
            }
            sequence.insert(contentsOf: moving, at: index)
            next.order = sequence
            for id in moving { next.membership[id] = target }
            if next.project(visible) == project(visible) { return self }
        }
        return next
    }
}

extension OverviewLayout {
    private enum CodingKeys: String, CodingKey {
        case version, preferredColumns, order, groups, membership, mergeProviderCards
    }

    init(from decoder: Decoder) throws {
        let fields = try decoder.container(keyedBy: CodingKeys.self)
        version = try fields.decode(Int.self, forKey: .version)
        preferredColumns = try fields.decode(Int.self, forKey: .preferredColumns)
        order = try fields.decode([CardID].self, forKey: .order)
        groups = try fields.decode([Group].self, forKey: .groups)
        membership = try fields.decode([CardID: UUID].self, forKey: .membership)
        mergeProviderCards = try fields.decodeIfPresent(Bool.self, forKey: .mergeProviderCards) ?? true
    }

    func encode(to encoder: Encoder) throws {
        var fields = encoder.container(keyedBy: CodingKeys.self)
        try fields.encode(version, forKey: .version)
        try fields.encode(preferredColumns, forKey: .preferredColumns)
        try fields.encode(order, forKey: .order)
        try fields.encode(groups, forKey: .groups)
        try fields.encode(membership, forKey: .membership)
        try fields.encode(mergeProviderCards, forKey: .mergeProviderCards)
    }
}

// All rectangles are in the same flipped document space. SwiftUI and AppKit
// both use this plan, so scrolling changes only the coordinate conversion.
struct OverviewPlan: Equatable {
    static let paddingX: CGFloat = 12
    static let paddingY: CGFloat = 10
    static let gap: CGFloat = 8
    static let card = CGSize(width: 162, height: 94)
    static let headingHeight: CGFloat = 22
    static let emptyHeight: CGFloat = 36
    static let messageHeight: CGFloat = 60
    static let groupMenuWidth: CGFloat = 36

    var bodyOrigin: CGPoint {
        CGPoint(x: Self.paddingX, y: Self.paddingY + headerHeight + Self.gap)
    }
    var fullSize: CGSize {
        CGSize(width: contentWidth + 2 * Self.paddingX, height: bodyOrigin.y + contentHeight + Self.paddingY)
    }

    struct Slot: Equatable, Identifiable {
        let id: CardID
        let group: UUID?
        let frame: CGRect
        var pairedID: CardID? = nil
    }

    struct Heading: Equatable, Identifiable {
        let id: UUID?
        let name: String
        let frame: CGRect
    }

    struct Tail: Equatable {
        let group: UUID?
        let frame: CGRect
        let empty: Bool
    }

    let columns: Int
    let headerHeight: CGFloat
    let contentWidth: CGFloat
    var slots: [Slot] = []
    var headings: [Heading] = []
    var tails: [Tail] = []
    var emptyMessage = false
    var contentHeight: CGFloat = 0
    var size = CGSize.zero

    var bodyHeight: CGFloat { max(1, size.height - bodyOrigin.y - Self.paddingY) }
    var viewportWidth: CGFloat { max(1, size.width - 2 * Self.paddingX) }
    var scrollWhole: Bool { size.height < 120 || size.width < 120 }
}

extension OverviewLayout {
    func measure(sections: [Section], empty: Bool, editing: Bool, safe: CGRect, notice: Bool = false) -> OverviewPlan {
        typealias Metrics = OverviewPlan
        let gap = Metrics.gap
        let card = Metrics.card
        let stride = card.width + gap
        let available = max(1, safe.width - 16)
        let threeWide = 3 * stride - gap + 2 * Metrics.paddingX
        let columns = preferredColumns == 3 && available >= threeWide ? 3 : 2
        let width = CGFloat(columns) * stride - gap
        var plan = OverviewPlan(columns: columns, headerHeight: (editing ? 24 : 18) + (notice ? 22 : 0),
                                contentWidth: width, emptyMessage: empty)
        var y: CGFloat = empty ? Metrics.messageHeight + gap : 0
        for section in sections {
            if let title = section.title {
                let frame = CGRect(x: 0, y: y, width: width, height: Metrics.headingHeight)
                plan.headings.append(.init(id: section.group, name: title, frame: frame))
                if editing {
                    var target = frame
                    if section.group != nil { target.size.width -= Metrics.groupMenuWidth }
                    plan.tails.append(.init(group: section.group, frame: target, empty: false))
                }
                y += Metrics.headingHeight + gap
            }
            if section.cards.isEmpty {
                plan.tails.append(.init(group: section.group,
                                        frame: CGRect(x: 0, y: y, width: width, height: Metrics.emptyHeight), empty: true))
                y += Metrics.emptyHeight + gap
            }
            var col = 0
            var pairedID: CardID?
            for id in section.cards where id != pairedID {
                let paired = partner(of: id, among: section.cards)
                if let paired { pairedID = paired }
                let span = paired == nil ? 1 : 2
                if col + span > columns {
                    y += card.height + gap
                    col = 0
                }
                let x = CGFloat(col) * stride
                let frame = CGRect(x: x, y: y, width: CGFloat(span) * stride - gap, height: card.height)
                plan.slots.append(.init(id: id, group: section.group, frame: frame, pairedID: paired))
                col += span
            }
            if col > 0 {
                if editing && col < columns {
                    let x = CGFloat(col) * stride
                    plan.tails.append(.init(group: section.group,
                                            frame: CGRect(x: x, y: y, width: width - x, height: card.height), empty: false))
                }
                y += card.height + gap
            }
        }
        plan.contentHeight = max(0, y - gap)
        let height = max(120, plan.fullSize.height)
        plan.size = CGSize(width: min(plan.fullSize.width, available), height: min(height, max(1, safe.height - 14)))
        return plan
    }
}
