# Campaign allocation agent

The scored runner calls the Python API, CampaignAPI.recommend, once per case. Each call retrieves the campaign brief, joins case-level scope, ad, delivery and dated report records, allocates the eligible budget, checks creative when relevant, and runs an evaluator. Its scored response is the only input to the CSV writer.

## Setup and reproduction

Use Python 3.10 or newer, FFmpeg and Tesseract on PATH, English Tesseract OCR data and a running Ollama server. From the challenge checkout root, with the kickoff files in dataset/:

    python -m pip install -r code/requirements.txt
    ollama pull qwen2.5:1.5b
    ollama pull qwen3-vl:2b-instruct
    ollama pull qwen3-vl:4b-instruct
    ollama pull qwen2.5:7b-instruct
    python code/main.py

When reproducing from the archive, extract its contents into the checkout's code/ directory so the same command and input paths apply. The CSV is written to the checkout root. Scored traces and the two reports are written under code/evaluation/. The first run will be slower on CPU, especially for paired creative inspection. The program stores local model responses in .orchestrate-cache/ and validates the generated CSV before replacing it. To run the worked sample cases independently:

    python code/main.py --sample --output sample_run.csv --reports sample_eval

OLLAMA_HOST defaults to http://127.0.0.1:11434. ORCHESTRATE_TEXT_MODEL, ORCHESTRATE_VISION_MODEL and ORCHESTRATE_PLACEMENT_MODEL override the model tags. The equivalent CLI switches are --text-model, --vision-model and --placement-model. Empty values disable the corresponding inference and are intended for debugging. The scored package uses the text model for copy, the smaller vision model for descriptive inspections and the larger vision model for signed placement decisions. No credentials or hosted inference are required.

Run `python code/test_robustness.py` for focused tests of malformed responses, missing footage,
ambiguous and conflicting observations, misleading instructions, dataset path containment,
cache integrity, and creative routing. The tests use stubs.

## Decision policy

A report is visible only when published by the case cutoff. For limits, the effective date must also have arrived. The latest visible snapshot supersedes earlier snapshots of the same event or metric. A missing or open cohort has no approved guardrail value. A zero in a completed cohort remains zero. The planner pools counts and spend across compatible delivery records for the same ad and scope, and divides secondary counts only after summing their denominators.

The planner ranks settled, passing placements by outcomes per dollar or incremental contribution per dollar. Continuous rollout consumes the shared scope and ad-specific caps in priority order. Capacity stated in qualifying outcomes is translated into a historical-rate spend ceiling. For indivisible reservations it ranks whole projected outcomes or net contribution at the quoted price. It keeps any unsupported dollars unallocated. Forecasts assume historical efficiency continues into the quoted reservation. Secondary rates are point estimates from reviewed cohorts.

When `ORCHESTRATE_PLACEMENT_RETRY_MODEL=qwen3-vl:8b-instruct` is enabled, unresolved signed videos
can use a second inspection of higher-resolution frames. Each eligible candidate is examined on its
own before a comparative check sees selected frames in the opposite candidate order. A unique match
must survive both checks. The scored challenger enables this setting. Pull that additional model
before reproducing the scored run.

Signed trafficking rules are checked against the assets actually served. A video contact sheet is sampled inside the actual delivery playback window. The model sees the signed approval and the candidate frames, captions and CTAs without access to the candidates' performance. Body-copy script and signed duration requirements can also be checked directly. Creative text uses the campaign brief, client request and shipped wording. Media observations and generated copy are subject to model error and should be reviewed before trafficking.

For a signed still-image location rule, the production check applies only the authorized crop, or uses the locked full image. It reads both views with Tesseract, checks the visible address and existing copy, and records the source image hash, rendition dimensions and unchanged CTA. A conflicting locked image withholds spend. It does not authorize substitute artwork.

A proposed test can have a complete design and still require client approval. When the request identifies that requirement, the proposal and rationale explicitly hold launch until approval. Rollout funding is evaluated separately.

## Comparisons and evaluation

Completed arms are reassembled from the assignment records, with counts and spend from the matching deliveries. The output identifies changes in served windows and CTAs when relevant. A proposed test holds the offer, placement, audience, measurement and arm budget fixed. The switch rule uses the client's qualifying outcome and secondary limit. Where signed test terms provide enough scheduling information, the test estimate includes media for both arms, one-time fees, assigned sample, delivery and reporting days. Test feasibility uses the rollout balance.

The evaluator checks evidence retrieval and cutoff, primary and secondary counts, completed arm membership and totals, permitted allocations, shared and ad-specific caps, whole-block constraints, budget arithmetic, and stated experiment feasibility. It reports model failures and unresolved placement cues for review. The evaluator shares the snapshot and metric definitions with the planner. Passing its mechanical checks does not establish semantic or causal correctness. The 37 provided worked plans were used to check expected allocation behavior during development.

Local model calls use temperature zero, a fixed seed, and content-keyed caching. Runtime versions and hardware may still change model wording or creative classifications. Paid API cost is zero. The full-run usage report separates live inference from cache hits and counts both toward logical usage.


## V2 review and evaluation

The request router records required evidence for decisions, creative, comparisons and experiments. Method guidance comes from the versioned research index in knowledge_base.json. The signed placement check verifies the selected cue against an isolated sampled frame. The private reviewer uses qwen2.5:7b-instruct by default. Set ORCHESTRATE_REVIEW_MODEL to configure it. Reviewer objections and bounded repairs are recorded in the scored traces.

The private Kaggle benchmark selects 36 distinct cases with seed 92741 and freezes model-drafted answer keys from source evidence before loading the prediction files for grading. Gemma 3 4B grades each anonymized candidate independently. The comparison records wrong bookings, unsupported claims and missed requirements. A complete result must also clear the 37 exact worked budget splits and full mechanical validation. This is a model-based quality check, and its results can differ from official judging.

Use the staged private GPU notebook to reproduce the benchmark. Review-code inputs are excluded from campaign evidence. Campaign allocations use the supplied source records.
