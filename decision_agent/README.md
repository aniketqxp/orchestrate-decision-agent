# Offline decision checker continuation

This isolated prototype starts from the planner and checker code in the private retrospective's preserved snapshot (archive SHA-256 prefix `f55384a343da`). The snapshot, historical results, retrospective, and original working tree are unchanged. The copied support modules are included so this checkout can run the checker without reading the archive. Image-processing imports are deferred; the checker tests use only Python's standard library and make no model or network calls.

Run from this checkout:

    python -S -B -m unittest discover -s tests -v

All fixtures are invented. The baseline synthetic plan passes; funding an option without an outcome is rejected as unsupported instead of raising `TypeError`. Malformed plan and trace envelope fields are rejected; an absent model-error record requires review. The tests also cover comparison envelopes, invalid money and numeric-string allocations. Evidence rows supplied by the evidence provider are still expected to follow the provider's internal schema; this is not a general validator for arbitrary input objects. The planner and checker still share candidate construction.
