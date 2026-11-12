"""Replace only a selected interval; keep the source audio and outside annotations."""
import contextlib
import fcntl
import hashlib
import json
import math
import os
import tempfile
from pathlib import Path

import numpy as np
import parselmouth

# Low-level silence added around the selected audio before alignment. The aligner
# forces "sil" at both ends of its input and starts its grid a frame late; the
# padding takes both, so the selected range is filled by the transcript itself.
PAD = 0.1
# Forced sil/empty pieces shorter than this at the edges of the selection are
# folded into the neighbouring speech interval instead of being kept.
EDGE_SILENCE = 0.05
# A selection edge this close to an existing boundary is moved onto it, so a
# drag or a rounded time never leaves a sliver of the old interval behind.
SNAP = 0.005


class EditConflict(ValueError):
    pass


def revision(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def edit_directory(path, index):
    return path.parent / ".edits" / str(index)


@contextlib.contextmanager
def edit_lock(path, index):
    with (path.parent / f".edit-{index}.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise EditConflict("This file is being realigned. Try again when it finishes.") from exc
        try:
            yield
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)


def atomic_write(path, contents):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".save-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(contents)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def edit_state(path, index):
    directory = edit_directory(path, index)
    current = revision(path)
    try:
        record = json.loads((directory / "undo.json").read_text())
    except (OSError, ValueError):
        record = {}
    return {"revision": current,
            "can_undo": record.get("after_revision") == current and (directory / "before.TextGrid").exists(),
            "has_original": (directory / "original.TextGrid").exists()}


def tier_role(name):
    name = name.strip().casefold()
    for role, aliases in {
        "phone": {"phone", "phones", "phoneme", "phonemes", "음소"},
        "word": {"word", "words", "단어"},
        "utterance": {"utterance", "utterances", "발화"},
    }.items():
        if name in aliases:
            return role
    return None


def same_intervals(left, right, tolerance=1e-6):
    """Equal labels and times within `tolerance`: aligner output may leave 1e-7 s gaps
    between neighbours that Praat closes when boundaries are rebuilt."""
    return len(left) == len(right) and all(
        a["text"] == b["text"] and abs(a["start"] - b["start"]) <= tolerance and abs(a["end"] - b["end"]) <= tolerance
        for a, b in zip(left, right))


def outside(intervals, start, end):
    pieces = []
    for item in intervals:
        if item["start"] < start:
            pieces.append({**item, "end": min(item["end"], start)})
        if item["end"] > end:
            pieces.append({**item, "start": max(item["start"], end)})
    return pieces


def padded_segment(sound, start, end):
    """Cut [start, end], make it 16 kHz mono and surround it with PAD seconds of faint noise."""
    segment = sound.extract_part(start, end, preserve_times=False).convert_to_mono().resample(16000)
    rate = segment.sampling_frequency
    noise = np.random.default_rng(0).normal(0.0, 1e-4, int(round(PAD * rate)))
    return parselmouth.Sound(np.concatenate([noise, segment.values[0], noise]), sampling_frequency=rate)


def snap_to_boundaries(grid, start, end):
    boundaries = sorted({t for tier in grid["tiers"] if tier["kind"] == "interval"
                         for item in tier["intervals"] for t in (item["start"], item["end"])})
    def snap(value):
        nearest = min(boundaries, key=lambda b: abs(b - value), default=value)
        return nearest if abs(nearest - value) <= SNAP else value
    return snap(start), snap(end)


def silent(item):
    return item["text"].strip().casefold() in {"", "sil", "sp"}


def absorb_edges(inside, start, end):
    """Drop short forced silences at the edges of the selection and snap the ends to it."""
    while len(inside) > 1 and silent(inside[0]) and inside[0]["end"] - inside[0]["start"] < EDGE_SILENCE:
        inside.pop(0)
    while len(inside) > 1 and silent(inside[-1]) and inside[-1]["end"] - inside[-1]["start"] < EDGE_SILENCE:
        inside.pop()
    inside[0] = {**inside[0], "start": start}
    inside[-1] = {**inside[-1], "end": end}
    return inside


def merge_region(original_path, aligned_path, output_path, start, end, read_grid, pad=0.0, transcript=None):
    """Replace [start, end] of the phone/word/syllable tiers with the aligned patch.

    `pad` is how much audio was added before the selection when the patch was aligned;
    patch times are shifted back by it. Utterance tiers keep their original boundaries;
    only a label whose interval is exactly the selection takes `transcript`.
    """
    original, patch = read_grid(original_path), read_grid(aligned_path)
    if patch["xmin"] < -1e-8 or patch["xmax"] > end - start + 2 * pad + .05:
        raise ValueError("The alignment exceeded the selected audio range. Nothing was saved.")
    replacements = {tier_role(tier["name"]): tier for tier in patch["tiers"] if tier["kind"] == "interval"}
    if not any(item["text"].strip().casefold() not in {"", "sil", "sp"}
               for tier in patch["tiers"] for item in tier["intervals"]):
        raise ValueError("No aligned speech was found. Check the selected range and transcript.")
    merged = parselmouth.read(str(original_path)).copy()
    call = parselmouth.praat.call
    changed = set()
    for number, tier in enumerate(original["tiers"], 1):
        role = tier_role(tier["name"])
        if role is None or tier["kind"] != "interval":
            continue
        if role == "utterance":
            # Utterance boundaries are kept. When the selection is exactly one utterance
            # interval, its label is replaced by the corrected transcript.
            whole = [i for i, item in enumerate(tier["intervals"], 1)
                     if abs(item["start"] - start) <= 1e-6 and abs(item["end"] - end) <= 1e-6]
            if transcript is not None and whole and tier["intervals"][whole[0] - 1]["text"] != transcript:
                call(merged, "Set interval text", number, whole[0], transcript)
                changed.add(number - 1)
            continue
        if role not in replacements:
            raise ValueError("A required tier is missing from the alignment. The original is unchanged.")
        # Original times outside the selected range are copied without rounding.
        before = [{**i, "end": min(i["end"], start)} for i in tier["intervals"] if i["start"] < start]
        after = [{**i, "start": max(i["start"], end)} for i in tier["intervals"] if i["end"] > end]
        inside, cursor = [], start
        for item in replacements[role]["intervals"]:
            a, b = max(start, start + item["start"] - pad), min(end, start + item["end"] - pad)
            if b <= a:
                continue
            if a < cursor - 1e-8:
                raise ValueError("Aligned intervals overlap. The original is unchanged.")
            if abs(a - cursor) <= 1e-8:
                a = cursor
            if a > cursor:
                inside.append({"start": cursor, "end": a, "text": ""})
            inside.append({"start": a, "end": b, "text": item["text"]})
            cursor = b
        if cursor < end:
            inside.append({"start": cursor, "end": end, "text": ""})
        combined = before + absorb_edges(inside, start, end) + after
        for boundary in range(call(merged, "Get number of intervals", number), 1, -1):
            call(merged, "Remove left boundary", number, boundary)
        for item in combined[1:]:
            call(merged, "Insert boundary", number, item["start"])
        for index, item in enumerate(combined, 1):
            call(merged, "Set interval text", number, index, item["text"])
        changed.add(number - 1)
    if not changed:
        raise ValueError("No phone/word tier is available for realignment.")
    # Praat would switch to UTF-16 for non-ASCII labels; keep the aligner's UTF-8 short format.
    call("Text writing preferences...", "UTF-8")
    merged.save_as_short_text_file(str(output_path))
    result = read_grid(output_path)
    if len(original["tiers"]) != len(result["tiers"]):
        raise ValueError("Tier count changed unexpectedly. Nothing was saved.")
    if (original["xmin"], original["xmax"]) != (result["xmin"], result["xmax"]):
        raise ValueError("The overall time range changed unexpectedly. Nothing was saved.")
    for index, (old, new) in enumerate(zip(original["tiers"], result["tiers"])):
        if old["name"] != new["name"] or old["kind"] != new["kind"]:
            raise ValueError("Tier structure changed unexpectedly. Nothing was saved.")
        preserved = (old == new if index not in changed
                     else same_intervals(outside(old["intervals"], start, end), outside(new["intervals"], start, end)))
        if not preserved:
            raise ValueError("Annotations outside the selection changed unexpectedly. Nothing was saved.")
    return result


def realign_region(path, wav_path, index, expected_revision, start, end, transcript, align, read_grid):
    with edit_lock(path, index):
        if revision(path) != expected_revision:
            raise EditConflict("This file changed in another window. Reload and select the range again.")
        original = read_grid(path)
        if not all(math.isfinite(value) for value in (start, end)) or end - start < .1:
            raise ValueError("Select a valid range of at least 0.1 seconds.")
        if not transcript.strip() or len(transcript) > 5000:
            raise ValueError("Enter a corrected transcript of 1 to 5,000 characters.")
        sound = parselmouth.Sound(str(wav_path))
        if start < max(0, original["xmin"]) or end > min(sound.xmax, original["xmax"]) + 1e-9:
            raise ValueError("Select a range within both the WAV and TextGrid.")
        start, end = snap_to_boundaries(original, start, end)
        with tempfile.TemporaryDirectory(prefix=".realign-", dir=path.parent) as temporary:
            temporary = Path(temporary)
            crop, text, aligned, output = [temporary / name for name in ("segment.wav", "segment.txt", "segment.TextGrid", "merged.TextGrid")]
            padded_segment(sound, start, end).save(str(crop), "WAV")
            text.write_text(transcript.strip(), encoding="utf-8")
            ok, log = align(crop, text, aligned)
            if not ok:
                raise ValueError("Could not realign the selection. Try a wider range or check the transcript. The original is unchanged.")
            merge_region(path, aligned, output, start, end, read_grid, pad=PAD, transcript=transcript.strip())
            directory = edit_directory(path, index)
            previous, updated = path.read_bytes(), output.read_bytes()
            before_hash, after_hash = hashlib.sha256(previous).hexdigest(), hashlib.sha256(updated).hexdigest()
            if before_hash != expected_revision:
                raise EditConflict("The file changed during alignment. Reload and try again.")
            if before_hash == after_hash:
                return
            if not (directory / "original.TextGrid").exists():
                atomic_write(directory / "original.TextGrid", previous)
            atomic_write(directory / "before.TextGrid", previous)
            atomic_write(directory / "undo.json", json.dumps({"before_revision": before_hash, "after_revision": after_hash,
                         "start": start, "end": end, "transcript": transcript.strip()}, ensure_ascii=False).encode())
            atomic_write(path, updated)


def undo_region(path, index, expected_revision):
    with edit_lock(path, index):
        state = edit_state(path, index)
        if state["revision"] != expected_revision:
            raise EditConflict("This file changed in another window. Reload and try again.")
        if not state["can_undo"]:
            raise ValueError("There is no previous edit to undo.")
        directory = edit_directory(path, index)
        record = json.loads((directory / "undo.json").read_text())
        previous = (directory / "before.TextGrid").read_bytes()
        if hashlib.sha256(previous).hexdigest() != record["before_revision"]:
            raise ValueError("The backup could not be verified. The current result is unchanged.")
        atomic_write(path, previous)
        (directory / "undo.json").unlink()
