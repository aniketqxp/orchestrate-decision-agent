import re
import subprocess

from models import contact_sheet, frame, media_file
from video_retry import reinspect


STILLS = {".jpg", ".jpeg", ".png", ".webp"}


def signed_rows(rows):
    return [row for row in rows if row["scope"]["eligible"] and not row.get("reference_only")
            and row["ad"]["ad_source"] == "campaign" and row["limit"]
            and "signed trafficking handoff" in row["limit"]["reason"].lower()]


def playback(row):
    intervals = [(s["segment_start_ms"] / 1000, s["segment_end_ms"] / 1000)
                 for s in row["segments"]]
    return (min(a for a, _ in intervals), max(b for _, b in intervals)) if intervals else None


def sampled_frames(dataset, row, retry):
    asset = row["ad"]["media_path"]
    if not asset:
        return []
    path = media_file(dataset, asset)
    if path.suffix.lower() in STILLS:
        image = frame(path, 0)
        return [(None, image)] if image else []
    if not row["segments"]:
        return []
    segments = sorted(row["segments"], key=lambda segment: segment["segment_start_ms"])
    start, end = playback(row)
    fractions = (.04, .20, .38, .67, .90) if retry else (.03, .27, .62, .88)
    probes = [start + fraction * (end - start) for fraction in fractions]
    if re.search(r"opening second|opening shot|led opening", row["limit"]["reason"], re.I):
        probes.insert(1, start + min(.5, (end - start) / 2))
    # Bound every probe by an actual segment. This matters if the served report has gaps.
    times = sorted({round(t, 3) for t in probes if any(
        segment["segment_start_ms"] <= round(t * 1000) < segment["segment_end_ms"]
        for segment in segments
    )})
    frames = []
    for t in times:
        try:
            image = frame(path, t)
        except (OSError, subprocess.SubprocessError):
            continue
        if image:
            frames.append((t, image))
    return frames


def contact_choice(model, options, frames, prequalified, condition):
    lengths = [len(row) for row in frames]
    images = [image for row in frames for _, image in row]
    if not all(lengths):
        return None, None
    rows = "\n".join(
        f"AD {i + 1}: {', '.join('still image' if t is None else f'{t:.3f}s' for t, _ in views)}. "
        f"Served body copy {option['ad']['ad_copy']!r}. CTA {option['ad']['cta']!r}."
        for i, (option, views) in enumerate(zip(options, frames))
    )
    allowed = ", ".join(f"AD {i + 1}" for i in prequalified)
    prompt = (
        "Compare every delivered creative in this contact sheet against the signed eligibility rule. "
        "Choose only a unique eligible AD whose exact frame shows the required cue. The list of seconds "
        "matches the numbered frames left to right and is measured from the master. For claims about text "
        "on screen, read the frame itself. The body caption and CTA are identified separately. For an opening "
        "cue, check the beginning of the served window. State what you actually see, including the exact "
        "words if legible. Reply AD <number> FRAME <number> | <visible cue>, or NEITHER.\n"
        f"Signed rule: {condition}\nAllowed by duration: {allowed}\n{rows}"
    )
    response, usage = model.generate(prompt, [contact_sheet(images, lengths)], limit=90)
    match = re.match(r"^\**\s*AD\s*(\d+)\s*[,/:\-]?\s*FRAME\s*(\d+)\s*\**\s*[|:\-]\s*(.+)",
                     response, re.I)
    if not match:
        return None, usage
    i, j = int(match[1]) - 1, int(match[2]) - 1
    if (i not in prequalified or not 0 <= j < len(frames[i])
            or len(match[3].strip()) < 8):
        return None, usage
    second = frames[i][j][0]
    served = playback(options[i])
    if (served and second is not None and "opening second" in condition.lower()
            and second - served[0] >= 1):
        return None, usage
    return (i, j), usage


def trafficking_handoff(dataset, rows, model, retry_model=None):
    options = signed_rows(rows)
    if not options:
        return None, [], []
    signed = {row["limit"]["reason"] for row in options}
    condition = options[0]["limit"]["reason"].split(". ", 1)[-1].split("The approved package")[0].strip()
    windows = [playback(row) for row in options]
    observations = [dict(ad_id=row["ad"]["ad_id"], scope_id=row["scope"]["scope_id"],
                         delivery_id=row["delivery"]["delivery_id"], limit_id=row["limit"]["limit_id"],
                         window=window, sampled_seconds=[], verified_second=None, verified=False,
                         verification_method=None, detail="")
                    for row, window in zip(options, windows)]

    if len(signed) != 1:
        return "", [], observations
    copy_rule = re.search(r"only the English body copy|requires .* Telugu body copy", condition, re.I)
    if copy_rule:
        telugu = "telugu body copy" in copy_rule[0].lower()
        for i, row in enumerate(options):
            copy = row["ad"]["ad_copy"] or ""
            has_telugu = bool(re.search(r"[\u0c00-\u0c7f]", copy))
            observations[i].update(
                detail=f"Delivered body copy: {copy}. Signed rule: {condition}",
                verification_method="caption",
                verified=has_telugu if telugu else bool(re.search(r"[A-Za-z]", copy)) and not has_telugu,
            )
        matches = [obs for obs in observations if obs["verified"]]
        if len(matches) == 1:
            return matches[0]["ad_id"], [], observations
        return "", [], observations

    qualified = list(range(len(options)))
    duration = re.search(r"maximum (\d+(?:\.\d+)?)-second", condition, re.I)
    if duration:
        qualified = [i for i, w in enumerate(windows) if w and w[1] - w[0] <= float(duration[1]) + 1e-9]
    if "full-length presentation is approved" in condition.lower() and all(windows):
        longest = max(w[1] - w[0] for w in windows)
        qualified = [i for i in qualified if abs(windows[i][1] - windows[i][0] - longest) < 1e-9]
    if not qualified:
        return "", [], observations

    usage = []
    for retry in (False, True):
        frames = [sampled_frames(dataset, row, retry) for row in options]
        for obs, row_frames in zip(observations, frames):
            obs["sampled_seconds"] = sorted(set(obs["sampled_seconds"]) | {t for t, _ in row_frames if t is not None})
        selection, use = contact_choice(model, options, frames, qualified, condition)
        if use:
            usage.append(use)
        if selection is None:
            continue
        i, j = selection
        second, image = frames[i][j]
        # Re-read the frame independently at full inspection resolution. No draft claim is supplied.
        confirmation, use = model.generate(
            "Inspect this single delivered frame. Does it visibly establish the signed creative cue "
            "below? Read visible pixels closely. Use the served caption only when the rule calls for "
            "caption wording. Reply YES | <specific visible evidence>, or NO if the cue is absent, "
            "unreadable or cannot be grounded. For a cue needing motion or sequence, name the visible "
            "state here that establishes the required moment.\n"
            f"Signed cue: {condition}\n"
            f"Frame location within playback: {'still' if second is None else f'{second - windows[i][0]:.3f}s'}.\n"
            f"Served body copy: {options[i]['ad']['ad_copy']!r}.",
            [image], limit=85
        )
        if use:
            usage.append(use)
        match = re.match(r"^\**\s*YES\s*\**\s*[|:.,\-]\s*(.{8,})", confirmation, re.I)
        if not match:
            observations[i]["detail"] = "The single-frame recheck could not corroborate the comparison."
            # A different sampling pass may locate a clearer sighting.
            continue
        location = "Delivered still image" if second is None else f"Master timestamp {second:.3f}s"
        observations[i].update(detail=f"{location}: {match[1].strip(' *')}",
                               verified_second=second, verified=True, verification_method="visual")
        return observations[i]["ad_id"], usage, observations
    if retry_model is not None:
        try:
            selected, cost = reinspect(dataset, options, qualified, windows, condition, retry_model, observations)
            usage.extend(cost)
            if selected:
                return selected, usage, observations
        except (OSError, ValueError) as error:
            for obs in observations:
                obs["high_resolution_error"] = type(error).__name__
    for obs in observations:
        obs["detail"] = (f"Signed cue unverified after independent inspection. "
                         f"A delivered frame or corrected served asset must show: {condition}")
    return "", usage, observations

