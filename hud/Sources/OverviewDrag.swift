import Foundation
import CoreGraphics

/// One press owns immutable slots, a tentative insertion and a single release command.
struct OverviewDrag {
    private struct Drop {
        let group: UUID?
        let placement: OverviewLayout.Placement
        let line: CGRect
        var anchor: CardID? {
            switch placement {
            case .before(let id), .after(let id): return id
            case .end: return nil
            }
        }
    }

    let source: CardID
    let start: CGPoint
    let plan: OverviewPlan
    private(set) var moved = false
    private(set) var invalid = false
    private var target: Drop?
    var line: CGRect? { target?.line }
    var action: OverviewLayout.Action? {
        target.map { .move(source, $0.group, $0.placement) }
    }

    init(source: CardID, start: CGPoint, plan: OverviewPlan) {
        self.source = source
        self.start = start
        self.plan = plan
    }

    mutating func validate(_ visible: [CardID]) {
        func missing(_ id: CardID) -> Bool {
            guard visible.contains(id) else { return true }
            guard let pair = plan.slots.first(where: { $0.id == id })?.pairedID else { return false }
            return !visible.contains(pair)
        }
        if missing(source) || target?.anchor.map(missing) == true {
            invalid = true
            target = nil
        }
    }

    mutating func update(_ point: CGPoint?, visible: [CardID]) {
        guard !invalid else { return }
        if let point, hypot(point.x - start.x, point.y - start.y) >= 4 { moved = true }
        if moved { target = point.flatMap { drop(at: $0, visible: visible) } }
    }

    private func drop(at point: CGPoint, visible: [CardID]) -> Drop? {
        if let slot = plan.slots.first(where: { $0.frame.contains(point) }), visible.contains(slot.id) {
            let before = point.x < slot.frame.midX
            let x = before ? slot.frame.minX : slot.frame.maxX - 3
            return Drop(group: slot.group, placement: before ? .before(slot.id) : .after(slot.id),
                        line: CGRect(x: x, y: slot.frame.minY + 5, width: 3, height: slot.frame.height - 10))
        }
        guard let tail = plan.tails.first(where: { $0.frame.contains(point) }) else { return nil }
        let r = tail.frame
        return Drop(group: tail.group, placement: .end,
                    line: CGRect(x: r.minX + 3, y: r.maxY - 3, width: r.width - 6, height: 3))
    }
}
