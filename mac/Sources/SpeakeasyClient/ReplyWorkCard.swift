import SwiftUI
import SpeakeasyCore

/// The same in-place work disclosure on phone, tablet and Mac. Raw evidence is selectable,
/// not a code-answer block: no Copy action, navigation or progress-by-step-count.
/// One closed row per job (SPK-309 D2, SPK-698): the task's times, the thread's notes ("A helper
/// reported back") and the steps all live inside, so the page reads as your ask, that row, then the
/// answer. The row says something about THIS job, never a fixed label: running, what it's doing now
/// and for how long ("Comparing flights on 3 sites · 2 min"); done, what it did and how long it took
/// ("Flights compared · 4 min"); stopped, why.
public struct ReplyWorkCard: View {
    public let work: ReplyWork
    public let images: [ImageCard]
    public let imageIdentity: String
    public let loadImage: (Int) async -> Data?
    public let helpers: [JobSubagent]
    /// The task's own clock ("Task started 9:40 AM · Done 9:50 AM · Took 10 min"), shown inside.
    public var times: String? = nil
    /// Notes the thread folded in here ("A helper reported back", "Earlier messages were summarized").
    public var notes: [String] = []
    @State private var expanded = false
    @State private var open: Set<String> = []
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @Environment(\.dynamicTypeSize) private var typeSize
    public init(work: ReplyWork, images: [ImageCard] = [], imageIdentity: String = "", helpers: [JobSubagent] = [],
                times: String? = nil, notes: [String] = [],
                loadImage: @escaping (Int) async -> Data? = { _ in nil }) {
        self.work = work; self.images = images; self.imageIdentity = imageIdentity; self.loadImage = loadImage; self.helpers = helpers
        self.times = times; self.notes = notes
    }
    /// The row's words (`ReplyWork.headline`), shared by iPhone and Mac.
    private var heading: String { work.headline }
    /// Inside, over the steps: what the steps add up to when the row shows the task's own label, else "Steps".
    private var stepsHeading: String {
        let plain = ToolCallLog.plainSummary(work.calls)
        return !work.running && !work.failed && !plain.isEmpty && plain != heading ? plain : "Steps"
    }
    private var symbol: String {
        work.failed ? "exclamationmark.circle" : work.running ? "sparkles" : work.answered ? "checkmark.circle" : "pause.circle"
    }

    public var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            Button {
                withAnimation(reduceMotion ? nil : .easeInOut(duration: 0.2)) { expanded.toggle() }
            } label: {
                Group {
                if typeSize.isAccessibilitySize {
                    // SPK-768: at the accessibility sizes the time and chevron sit under the heading.
                    // Beside it they left the heading a narrow column, and "Compared 6 flights" broke
                    // mid-word, a few letters per line ("Co / mp / are / d 6") on an iPhone SE.
                    HStack(alignment: .firstTextBaseline, spacing: 10) {
                        icon
                        VStack(alignment: .leading, spacing: 6) {
                            headingText
                            HStack(spacing: 8) { duration; chevron }
                        }
                        Spacer(minLength: 0)
                    }
                } else {
                    HStack(spacing: 10) {
                        icon
                        if work.running && !expanded {
                            // Its live line changes as it works: one fixed-height line crossfading in place,
                            // never a wrap onto the next row or a re-layout of the row (SPK-231 R4, B73-05).
                            LiveStatusLine(heading, font: .subheadline.weight(.medium), color: .primary)
                                .accessibilityIdentifier("reply-work-line")
                        } else {
                            headingText
                        }
                        Spacer(minLength: 4)
                        duration
                        chevron
                    }
                }
                }
                .padding(14)
                .frame(maxWidth: .infinity, minHeight: 44, alignment: .leading)
                .contentShape(Rectangle())
            }.buttonStyle(.plain).accessibilityIdentifier("reply-work-toggle")
                .accessibilityValue(expanded ? "Expanded" : "Collapsed")
                .accessibilityHint(expanded ? "Hides the work" : "Shows the work in this conversation")
            if expanded {
                Divider().padding(.horizontal, 14)
                VStack(alignment: .leading, spacing: 12) {
                    // What the steps add up to (when the row shows the task's own label), then its clock.
                    Text(AgentMarkdown.attributed(stepsHeading))
                        .font(.footnote.weight(.semibold)).foregroundStyle(.secondary)
                        .fixedSize(horizontal: false, vertical: true)
                        .accessibilityIdentifier("reply-work-steps")
                    if let times, !times.isEmpty {
                        // One element, read as the line: the clock glyph is decoration (it was its own
                        // "Clock" stop under the same id, so VoiceOver heard a stray word).
                        Label(times, systemImage: "clock").font(.caption.monospacedDigit()).foregroundStyle(.secondary)
                            .accessibilityElement(children: .combine)
                            .accessibilityIdentifier("session-task-times")
                    }
                    ForEach(Array(notes.enumerated()), id: \.offset) { _, note in
                        Text(AgentMarkdown.attributed(note)).font(.caption).foregroundStyle(.secondary)
                            .fixedSize(horizontal: false, vertical: true)
                            .accessibilityIdentifier("reply-work-note")
                    }
                    if work.calls.isEmpty {
                        Text(work.running ? "No recorded steps yet." : "No recorded steps.")
                            .font(.footnote).foregroundStyle(.secondary)
                    }
                    ForEach(helpers) { helper in
                        VStack(alignment: .leading, spacing: 3) {
                            Text(AgentMarkdown.attributed(helper.title)).font(.footnote.weight(.medium))
                            if let line = helper.isRunning ? helper.now : (helper.summary ?? helper.note), !line.isEmpty {
                                Text(AgentMarkdown.attributed(line)).font(.caption).foregroundStyle(.secondary)
                            }
                        }.accessibilityIdentifier("helper-\(helper.id)")
                    }
                    if !images.isEmpty {
                        PictureGallery(images: images, identity: imageIdentity, load: loadImage)
                    }
                    ForEach(work.sections.reversed()) { section in
                        if !section.heading.isEmpty {
                            Text(AgentMarkdown.attributed(section.heading)).font(.footnote.weight(.semibold))
                                .foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
                        }
                        if let detail = section.detail, !detail.isEmpty {
                            Text(AgentMarkdown.attributed(detail)).font(.footnote).foregroundStyle(.secondary)
                        }
                        ForEach(section.calls.reversed()) { call in
                            VStack(alignment: .leading, spacing: 8) {
                                Button {
                                    withAnimation(reduceMotion ? nil : .easeInOut(duration: 0.2)) {
                                        if open.contains(call.id) { open.remove(call.id) } else { open.insert(call.id) }
                                    }
                                } label: {
                                    HStack(alignment: .top, spacing: 8) {
                                        Image(systemName: call.status == .failed ? "xmark.circle" : call.symbol)
                                            .foregroundStyle(call.status == .failed ? Color.orange : Color.secondary)
                                        Text(AgentMarkdown.attributed(call.text)).font(.subheadline)
                                            .multilineTextAlignment(.leading).fixedSize(horizontal: false, vertical: true)
                                        Spacer(minLength: 4)
                                        Image(systemName: open.contains(call.id) ? "chevron.up" : "chevron.down")
                                            .font(.caption2).foregroundStyle(.secondary)
                                    }
                                    .frame(maxWidth: .infinity, minHeight: 44, alignment: .leading)
                                    .contentShape(Rectangle())
                                }.buttonStyle(.plain).accessibilityIdentifier("reply-work-step")
                                if open.contains(call.id) {
                                    evidence(call).accessibilityIdentifier("reply-work-evidence")
                                }
                            }
                        }
                    }
                }.padding(14)
            }
        }
        // SPK-492: the same work-panel surface as Home's live panel (one token, one look).
        .background(WorkPanelSurface())
    }

    /// "2 min": how long it has been going (ticking while it runs) or took. Whole seconds/minutes only,
    /// in its own fixed slot so the line beside it never re-lays out as the clock moves.
    private var icon: some View {
        Image(systemName: symbol)
            .font(.system(size: 18))
            .foregroundStyle(work.failed ? Color.orange : work.running || work.answered ? Color.accentColor : Color.secondary)
    }

    private var headingText: some View {
        Text(AgentMarkdown.attributed(heading)).font(.subheadline.weight(.medium))
            .multilineTextAlignment(.leading)
            .lineLimit(expanded || typeSize.isAccessibilitySize ? nil : 2)
            .fixedSize(horizontal: false, vertical: true)
            .accessibilityIdentifier("reply-work-line")
    }

    private var chevron: some View {
        Image(systemName: "chevron.down").font(.system(size: 12, weight: .semibold))
            .rotationEffect(.degrees(expanded ? 180 : 0)).foregroundStyle(.secondary)
    }

    @ViewBuilder private var duration: some View {
        if work.running {
            TimelineView(.periodic(from: .now, by: 1)) { context in
                if let text = work.duration(now: context.date) { durationText(text) }
            }
        } else if let text = work.duration() {
            durationText(text)
        }
    }
    private func durationText(_ text: String) -> some View {
        Text(text).font(.footnote.monospacedDigit()).foregroundStyle(.secondary).lineLimit(1)
            .fixedSize().accessibilityIdentifier("reply-work-duration")
            .accessibilityLabel(work.running ? "Going for \(text)" : "Took \(text)")
    }

    private func evidence(_ call: JobActivityItem) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            if let args = call.args, !args.isEmpty { raw("Command or input", args) }
            if let result = call.result, !result.isEmpty { raw("Output", result) }
            if call.args?.isEmpty != false && call.result?.isEmpty != false {
                Text("No recorded detail.").font(.footnote).foregroundStyle(.secondary)
            }
        }.padding(.leading, 24)
    }
    private func raw(_ label: String, _ text: String) -> some View {
        VStack(alignment: .leading, spacing: 4) {
            Text(label).font(.caption2.weight(.semibold)).foregroundStyle(.secondary)
            ScrollView(.horizontal) {
                Text(text).font(.system(.caption, design: .monospaced)).textSelection(.enabled)
                    .fixedSize(horizontal: true, vertical: false).padding(8)
            }.background(RoundedRectangle(cornerRadius: 8).fill(Color.primary.opacity(0.04)))
        }
    }
}
