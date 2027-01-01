"""Retrieve measurement guidance for the work the current case requires."""

import json
from functools import lru_cache
from pathlib import Path


@lru_cache(maxsize=1)
def _load():
    path = Path(__file__).with_name("knowledge_base.json")
    return json.loads(path.read_text(encoding="utf-8"))


def knowledge_version():
    """Return the version to record in model traces."""
    return _load()["version"]


def rules_for(tags, *, limit=4):
    """Return relevant method records in deterministic relevance order."""
    requested = {tags} if isinstance(tags, str) else set(tags)
    matched = [
        (len(requested.intersection(entry["tags"])), entry)
        for entry in _load()["rules"]
    ]
    ranked = sorted(
        ((score, entry) for score, entry in matched if score),
        key=lambda item: -item[0],
    )
    return [entry for _, entry in ranked[:max(0, limit)]]
