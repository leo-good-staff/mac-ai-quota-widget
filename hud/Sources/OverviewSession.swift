import CoreGraphics
import Foundation
import Combine

/// All changes arrive on the main thread. Draft edits are persisted only by finish().
final class OverviewSession: ObservableObject {

    private struct Draft: Equatable {
        var layout: OverviewLayout
        var resetConfirmed = false
    }

    private let store: OverviewStore
    let objectWillChange = ObservableObjectPublisher()
    private(set) var safe = CGRect.infinite
    private var saved = OverviewLayout()
    private var protectedValue = false
    private var draft: Draft?
    private var history: [Draft] = []
    // Includes cards missing since edit began. A columns-only edit must not persist it.
    private var initialOrder: [CardID] = []
    private(set) var visible: [CardID] = []
    private(set) var loaded = false
    private(set) var editID: UUID?
    private(set) var warning: String?
    var onLayout: () -> Void = {}
    var onEditing: (Bool) -> Void = { _ in }

    var editing: Bool { editID != nil }
    var canUndo: Bool { !history.isEmpty }
    var savedLayout: OverviewLayout { saved }
    var layout: OverviewLayout { draft?.layout ?? saved }
    var sections: [OverviewLayout.Section] {
        var model = layout
        if editing && model.order.isEmpty { model.order = initialOrder }
        return model.project(visible, editing: editing)
    }

    init(defaults: UserDefaults) {
        store = OverviewStore(defaults: defaults)
        if let restored = store.read() {
            saved = restored
        } else {
            protectedValue = true
            warning = "布局无法读取，右键恢复默认布局后可保存"
        }
    }

    func receive(_ ids: [CardID], loaded: Bool) {
        let input = OverviewLayout.unique(ids)
        guard visible != input || self.loaded != loaded else { return }
        objectWillChange.send()
        pressState?.validate(input)
        visible = input
        self.loaded = loaded
        if !saved.order.isEmpty { saved.order = OverviewLayout.unique(saved.order + input) }
        if editing {
            initialOrder = OverviewLayout.unique(initialOrder + input)
            if var value = draft, !value.layout.order.isEmpty {
                value.layout.order = OverviewLayout.unique(value.layout.order + input)
                draft = value
            }
        }
        onLayout()
    }

    func begin() {
        guard !editing else { return }
        objectWillChange.send()
        editID = UUID()
        initialOrder = visible
        draft = Draft(layout: saved)
        onEditing(true)
        onLayout()
    }

    func change(_ action: OverviewLayout.Action) {
        guard !pressed, var next = draft else { return }
        if case .move = action, next.layout.order.isEmpty { next.layout.order = initialOrder }
        let result = next.layout.apply(action, visible: visible)
        guard result != next.layout else { return }
        next.layout = result
        if case .move = action, saved.order.isEmpty, result.order == initialOrder,
           result.membership == saved.membership {
            next.layout.order = []
        }
        replace(with: next)
    }

    func toggleMergeProviderCards() {
        guard !editing, !protectedValue else { return }
        let next = saved.apply(.mergeProviderCards(!saved.mergeProviderCards), visible: visible)
        objectWillChange.send()
        if store.write(next) {
            saved = next
            warning = nil
        } else {
            warning = "布局未保存，请重试"
        }
        onLayout()
    }

    func reset() {
        guard !pressed, editing else { return }
        replace(with: Draft(layout: OverviewLayout(), resetConfirmed: protectedValue))
    }

    private func replace(with next: Draft) {
        guard let previous = draft, next != previous else { return }
        objectWillChange.send()
        history.append(previous)
        draft = next
        warning = nil
        onLayout()
    }

    func undo() {
        guard !pressed, var previous = history.popLast() else { return }
        objectWillChange.send()
        if !previous.layout.order.isEmpty {
            previous.layout.order = OverviewLayout.unique(previous.layout.order + initialOrder)
        }
        draft = previous
        warning = nil
        onLayout()
    }

    func finish() {
        guard !pressed, let draft else { return }
        if draft.layout == saved && !draft.resetConfirmed { cancel(); return }
        if protectedValue && !draft.resetConfirmed {
            objectWillChange.send()
            warning = "原布局受保护，请右键恢复默认布局"
            onLayout()
            return
        }
        guard store.write(draft.layout) else {
            objectWillChange.send()
            warning = "布局未保存，请重试"
            onLayout()
            return
        }
        saved = draft.layout
        protectedValue = false
        cancel()
    }

    struct NameDraft: Identifiable {
        let id = UUID()
        let group: UUID?
        var text: String
        var error: String?
    }

    enum Confirmation: Equatable {
        case reset, delete(UUID)
    }

    private var pressState: OverviewDrag?
    private(set) var naming: NameDraft?
    private(set) var confirmation: Confirmation?
    var onEndPress: () -> Void = {}
    var notice: String? { naming?.error ?? warning }
    var pressed: Bool { pressState != nil }
    var dragging: Bool { pressState?.moved == true && pressState?.invalid == false }
    var preview: CGRect? { pressState?.line }
    var canDrag: Bool { editing && naming == nil && confirmation == nil }

    var plan: OverviewPlan {
        if let pressState { return pressState.plan }
        let empty = loaded && !visible.contains(where: \.isChannel)
        return layout.measure(sections: sections, empty: empty, editing: editing, safe: safe, notice: notice != nil)
    }

    func setSafe(_ rect: CGRect) {
        guard safe != rect else { return }
        interrupt()
        objectWillChange.send()
        safe = rect
    }

    func perform(_ id: UUID, action: () -> Void) {
        guard id == editID, !pressed else { return }
        action()
    }

    func startNaming(_ id: UUID?) {
        guard canDrag, !pressed else { return }
        let group = layout.groups.first(where: { $0.id == id })
        guard id == nil || group != nil else { return }
        objectWillChange.send()
        naming = NameDraft(group: id, text: group?.name ?? "")
    }

    func updateName(_ text: String, token: UUID) {
        guard token == naming?.id else { return }
        objectWillChange.send()
        naming?.text = text
        if naming?.error != nil {
            naming?.error = nil
            onLayout()
        }
    }

    func submitName(_ token: UUID) {
        guard let name = naming, token == name.id else { return }
        objectWillChange.send()
        if let problem = layout.nameError(name.text, except: name.group) {
            naming?.error = problem
            onLayout()
            return
        }
        naming = nil
        if let id = name.group { change(.rename(id, name.text)) }
        else { change(.add(.init(id: UUID(), name: name.text))) }
    }

    func ask(_ prompt: Confirmation) {
        guard canDrag, !pressed else { return }
        objectWillChange.send()
        confirmation = prompt
    }

    func confirm(_ prompt: Confirmation) {
        guard confirmation == prompt else { return }
        objectWillChange.send()
        confirmation = nil
        switch prompt {
        case .reset: reset()
        case .delete(let id): change(.delete(id))
        }
    }

    func escape() {
        if pressed { interrupt() }
        else if naming != nil || confirmation != nil {
            objectWillChange.send()
            naming = nil
            confirmation = nil
            onLayout()
        } else { cancel() }
    }

    func press(_ point: CGPoint) -> Bool {
        guard canDrag, !pressed else { return false }
        let snapshot = plan
        guard let slot = snapshot.slots.first(where: { $0.frame.contains(point) }),
              visible.contains(slot.id) else { return false }
        pressState = OverviewDrag(source: slot.id, start: point, plan: snapshot)
        return true
    }

    func drag(_ point: CGPoint?) {
        guard var press = pressState else { return }
        press.update(point, visible: visible)
        if preview != press.line || press.moved != pressState?.moved { objectWillChange.send() }
        pressState = press
    }

    func release(_ point: CGPoint?) {
        drag(point)
        let action = pressState?.action
        interrupt()
        if let action { change(action) }
    }

    func interrupt() {
        guard pressed else { return }
        objectWillChange.send()
        pressState = nil
        onEndPress()
        onLayout()
    }

    func cancel() {
        guard editing else { return }
        objectWillChange.send()
        interrupt()
        naming = nil
        confirmation = nil
        editID = nil
        draft = nil
        initialOrder = []
        history = []
        warning = protectedValue ? "布局无法读取，右键恢复默认布局后可保存" : nil
        onEditing(false)
        onLayout()
    }
}
