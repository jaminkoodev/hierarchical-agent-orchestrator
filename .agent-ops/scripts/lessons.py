"""Bounded Factory-only retrospective index and cold archive."""

from ops import GOAL_ID, LABEL, TEMPLATES, atomic_write, compact_text, digest, locked, read_text, require

HEADER = "# RETROSPECTIVE"
MAX_ACTIVE_BYTES = 4096
MAX_ACTIVE = 12


def entry(run, label, trigger, action):
    require(GOAL_ID.fullmatch(run) and LABEL.fullmatch(label)
            and compact_text(trigger, 120) and compact_text(action, 160),
            "Invalid retrospective entry")
    return f"- {run} | {label} | {trigger}\n  - {action}"


def records(directory):
    path = directory / "RETROSPECTIVE.md"
    source = path if path.exists() else TEMPLATES / path.name
    lines = read_text(source, MAX_ACTIVE_BYTES).splitlines()
    if lines == [HEADER]:
        return []
    require(lines[:2] == [HEADER, ""] and (len(lines) - 2) % 2 == 0,
            "Expected a retrospective heading followed by two-line entries")
    entries = []
    for index in range(2, len(lines), 2):
        head, action = lines[index:index + 2]
        require(head.startswith("- ") and action.startswith("  - "), "Invalid retrospective line")
        run, label, trigger = head[2:].split(" | ", 2)
        entries.append((label, trigger, entry(run, label, trigger, action[4:])))
    require(len(entries) <= MAX_ACTIVE, "Active retrospective exceeds entry limit")
    return entries


def relevant(directory, labels):
    selected = [record for label, _, record in records(directory) if label in labels][:4]
    return "\n".join(selected) or "- No matching active lessons."


def add(directory, run, label, trigger, action):
    with locked(directory / "lessons.lock"):
        active = [(label, trigger, entry(run, label, trigger, action)), *records(directory)]
        kept, seen = [], set()
        output = HEADER + "\n\n"
        for item_label, item_trigger, record in active:
            key = (item_label, item_trigger.strip().casefold())
            candidate = output + record + "\n"
            if key not in seen and len(kept) < MAX_ACTIVE and len(candidate.encode()) <= MAX_ACTIVE_BYTES:
                output = candidate
                kept.append(record)
                seen.add(key)
            elif record not in kept:
                atomic_write(directory / "archive" / f"{digest(record)}.md", record + "\n")
        atomic_write(directory / "RETROSPECTIVE.md", output)
