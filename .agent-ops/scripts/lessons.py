"""Bounded Factory-only retrospective index and cold archive."""

import os

from ops import GOAL_ID, LABEL, TEMPLATES, atomic_write, compact_text, digest, locked, read_text, require

HEADER = "# RETROSPECTIVE"
MAX_ACTIVE_BYTES = 4096
MAX_ACTIVE = 12


def entry(run, label, trigger, action):
    require(GOAL_ID.fullmatch(run) and LABEL.fullmatch(label)
            and compact_text(trigger, 120) and compact_text(action, 160),
            "Invalid retrospective entry")
    return f"- {run} | {label} | {trigger}\n  - {action}"


def parse_entry(head, action):
    require(head.startswith("- ") and action.startswith("  - "), "Invalid retrospective line")
    run, label, trigger = head[2:].split(" | ", 2)
    return run, label, trigger, entry(run, label, trigger, action[4:])


def records(directory):
    path = directory / "RETROSPECTIVE.md"
    source = path if path.exists() else TEMPLATES / path.name
    lines = read_text(source, MAX_ACTIVE_BYTES).splitlines()
    if lines == [HEADER]:
        return []
    require(lines[:2] == [HEADER, ""] and (len(lines) - 2) % 2 == 0,
            "Expected a retrospective heading followed by two-line entries")
    entries = [parse_entry(*lines[index:index + 2]) for index in range(2, len(lines), 2)]
    require(len(entries) <= MAX_ACTIVE, "Active retrospective exceeds entry limit")
    return entries


def relevant(directory, labels):
    selected = [record for _, label, _, record in records(directory) if label in labels][:4]
    return "\n".join(selected) or "- No matching active lessons."


def finish_publication(directory, pending):
    run, label, trigger, record = parse_entry(*read_text(pending, MAX_ACTIVE_BYTES).splitlines())
    active = records(directory)
    if not any(item[0] == run for item in active):
        output = HEADER + "\n\n"
        kept, seen = 0, set()
        for _, item_label, item_trigger, item_record in [(run, label, trigger, record), *active]:
            key = (item_label, item_trigger.strip().casefold())
            candidate = output + item_record + "\n"
            if key not in seen and kept < MAX_ACTIVE and len(candidate.encode()) <= MAX_ACTIVE_BYTES:
                output = candidate
                kept += 1
                seen.add(key)
            else:
                archived = directory / "archive" / f"{digest(item_record)}.md"
                if not archived.exists():
                    atomic_write(archived, item_record + "\n")
        atomic_write(directory / "RETROSPECTIVE.md", output)
    os.replace(pending, pending.with_name(f"{run}.md"))


def add(directory, run, label, trigger, action):
    record = entry(run, label, trigger, action)
    with locked(directory / "lessons.lock"):
        publications = directory / "lesson-publications"
        publications.mkdir(exist_ok=True)
        pending = publications / "pending.md"
        # Finish older writes before accepting another run into publication order.
        if pending.exists():
            finish_publication(directory, pending)
        receipt = publications / f"{run}.md"
        if receipt.exists():
            require(read_text(receipt, MAX_ACTIVE_BYTES) == record + "\n",
                    "This run already published a different lesson")
            return
        # Older versions left evidence in the active index or the content-addressed archive.
        for active_run, _, _, active_record in records(directory):
            if active_run == run:
                require(active_record == record, "This run already published a different lesson")
                atomic_write(receipt, record + "\n")
                return
        if (directory / "archive" / f"{digest(record)}.md").exists():
            atomic_write(receipt, record + "\n")
            return
        atomic_write(pending, record + "\n")
        finish_publication(directory, pending)
