"""Verify the exact still-image production surface authorized by the client."""
import hashlib
import io
import os
import re
import subprocess
from pathlib import Path

from PIL import Image, ImageOps

from models import media_file


LOCATION_REQUIREMENT = re.compile(r"shows the correct location or displays no other store address", re.I)
ADDRESS = re.compile(r"\b(?:plot|street|road|avenue|postal code|pin code|block|district)\b|\b\d{5,6}\b", re.I)


def production_rule(question):
    if not LOCATION_REQUIREMENT.search(question):
        return None
    named = re.search(r"confirmed ([^.,;]+?) copy\b", question, re.I)
    crop = re.search(r"\bsigned placement crop\b[^.]*\btop (\d+(?:\.\d+)?)%", question, re.I)
    locked = re.search(r"must run in full|no alternate artwork|no crop", question, re.I)
    percent = float(crop[1]) if crop and not locked else 100.0
    return {"locality": named[1].strip() if named else "", "percent": percent,
            "authorized": bool(locked or crop) and 0 < percent <= 100}


def render_views(path, percent):
    raw = Path(path).read_bytes()
    with Image.open(io.BytesIO(raw)) as opened:
        im = ImageOps.exif_transpose(opened).convert("RGB")
        height = int(im.height * percent / 100)
        crop = im.crop((0, 0, im.width, height))
        return im, crop, hashlib.sha256(raw).hexdigest()


def read_text(im):
    scale = max(1, 1500 / im.width)
    scan = im.resize((round(im.width * scale), round(im.height * scale)), Image.Resampling.LANCZOS)
    if scan.height < 1500:
        scan = ImageOps.expand(scan, border=12, fill="white")
    payload = io.BytesIO()
    scan.save(payload, format="PNG")
    completed = subprocess.run(["tesseract", "stdin", "stdout", "-l", "eng", "--psm", "11"],
                               input=payload.getvalue(), capture_output=True, check=True, timeout=35,
                               env={**os.environ, "OMP_THREAD_LIMIT": "1"})
    return " ".join(completed.stdout.decode("utf8", errors="replace").split())


def mentions(text, value):
    return bool(value and re.search(r"(?<!\w)" + re.escape(value) + r"(?!\w)", text, re.I))


def approved_address(text, locality, market):
    if len(text.split()) < 3:
        return None
    if not ADDRESS.search(text):
        return True
    return bool(mentions(text, locality) and mentions(text, market))


def localized_copy(copy, locality, market, model):
    if mentions(copy, locality) and mentions(copy, market):
        return True, copy, None
    if not any(ord(c) > 127 and c.isalpha() for c in copy):
        return False, "", None
    answer, usage = model.generate(
        f"Does this caption explicitly name both {locality} and {market}, possibly in its own language? "
        "Only answer YES | followed by an exact contiguous quote copied from the caption that names "
        f"both places. Answer NO otherwise. Caption: {copy}", limit=55)
    match = re.match(r"^\s*YES\s*\|(.+)", answer, re.I)
    quote = match[1].strip(" \"'“”") if match else ""
    if quote and quote not in copy:
        return None, "", usage
    return (True if quote else False if answer.strip().upper().startswith("NO") else None), quote, usage


def inspect_production(dataset, case, rows, model):
    rule = production_rule(case["question"])
    if rule is None:
        return None, [], []
    observations, usage, pictures = [], [], {}
    for row in rows:
        scope, ad = row["scope"], row["ad"]
        if not scope["eligible"] or ad["ad_source"] != "campaign" or row.get("reference_only"):
            continue
        key = (scope["scope_id"], ad["ad_id"])
        if any((r["scope_id"], r["ad_id"]) == key for r in observations):
            continue
        obs = dict(scope_id=key[0], ad_id=key[1], asset=ad["media_path"], crop_percent=rule["percent"],
                   cleared=False, status="unverified")
        observations.append(obs)
        if not rule["authorized"] or not rule["locality"] or not ad["media_path"]:
            continue
        try:
            asset = ad["media_path"]
            if asset not in pictures:
                full, served, digest = render_views(media_file(dataset, asset), rule["percent"])
                full_text = read_text(full)
                final_text = full_text if rule["percent"] == 100 else read_text(served)
                pictures[asset] = (full_text, final_text, digest, full.size, served.size)
            full_text, final_text, digest, full_size, served_size = pictures[asset]
        except subprocess.CalledProcessError as error:
            obs["diagnostic"] = error.stderr.decode("utf8", errors="replace")[-400:] if error.stderr else str(error)
            continue
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            obs["diagnostic"] = str(error)[-400:]
            continue
        allowed = approved_address(final_text, rule["locality"], scope["region"])
        obs.update(full_text=full_text, served_text=final_text, source_sha256=digest,
                   source_size=full_size, served_size=served_size, cta=ad["cta"])
        if allowed is False:
            obs.update(status="address_conflict")
            continue
        if allowed is None:
            continue
        try:
            matches, quote, billing = localized_copy(ad["ad_copy"] or "", rule["locality"], scope["region"], model)
        except (OSError, ValueError):
            continue
        if billing:
            usage.append(billing)
        obs.update(copy_quote=quote, cleared=matches is True,
                   status="cleared" if matches is True else "copy_location_mismatch" if matches is False else "unverified")
    allowed_keys = {(r["scope_id"], r["ad_id"]) for r in observations if r["cleared"]}
    return allowed_keys, observations, usage
