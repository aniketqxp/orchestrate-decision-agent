"""Translate explicit creative intent into testable variations."""

import re


def visual_edit(question):
    earlier = re.search(
        r"(?:\bput|move|bring) (?:the )?([^?.!]{3,72}?) earlier in (?:the )?([^?.!]{3,45}?)(?=\s+and\b|[?.!])",
        question, re.I)
    if earlier:
        cue, cut = earlier.groups()
        return "timing of the on-screen cue", (
            f"Move the existing {cue} earlier in the {cut}. Keep its wording and duration fixed.")
    if re.search(r"\blarger product crop\b", question, re.I):
        return "product framing only", (
            "Test the current framing against a tighter crop of the same product image. "
            "Keep the product, copy, offer, and CTA fixed.")
    if re.search(r"\bgives? buyers (?:an? )?siz(?:e|ing) cue earlier\b", question, re.I):
        return "opening copy only", "Check your size before you order."
    order = re.search(
        r"\bshould (?:the )?([^?‘’]{3,65}?) (?:appear|be shown|be displayed) before "
        r"(?:the )?([^?‘’]{3,65})\?", question, re.I)
    if order:
        first, second = order.groups()
        return "order of existing creative elements", (
            f"Show the {first} before the {second}. Keep both elements and their wording fixed.")
    precedence = re.search(
        r"\b(?:does moving|would showing) (?:the )?([^?‘’]{3,60}?) (earlier|first)"
        r" (?:reduce|increase|improve|help|avoid|clarify)\b", question, re.I)
    if precedence:
        cue, timing = precedence.groups()
        return "order of existing creative elements", (
            f"Show the existing {cue} {timing}. Keep its wording and the other elements fixed.")
    return None



def applies_existing_edit(question):
    return (
        bool(re.search(r"\bapply (?:the )?(?:proposed |tested )?(?:creative )?edit\b", question, re.I))
        and not re.search(r"\b(?:design|propose) (?:an? )?(?:new |follow-up )?(?:test|comparison)\b",
                          question, re.I)
    )
