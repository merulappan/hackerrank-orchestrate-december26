# Campaign allocation planner

## Run

From the repository root, install `requirements.txt`, copy `.env.example` to `.env` if you want model-assisted plans, and run:

```powershell
python code/main.py
python -m code.evaluation.evaluator
```

`CONCURRENCY` controls the worker count (default 5). With `OPENAI_API_KEY` set, each case runs through an OpenAI chat-completions tool loop using the local evidence tools; malformed final JSON is retried once. Without a key, the evidence-based deterministic planner is used. The planner applies the `as_of` cutoff, filters ineligible scopes and peer ads from client allocations, checks explicit creative placement requirements, inspects relevant media and video segments, and analyzes completed comparisons before proposing a controlled test. Peer outcomes are not accepted as benchmarks unless the goal, qualifying outcome, and exact eligible audience scope can be matched. The evaluator checks output shape, evidence existence/cutoffs, primary metric arithmetic, creative sources, budgets, eligibility, scope/ad caps, secondary-limit flags, and proposed test feasibility.

The usage report aggregates prompt/completion tokens from planner calls and image-vision calls. Set `OPENAI_INPUT_USD_PER_1M` and `OPENAI_OUTPUT_USD_PER_1M` to the rates for the chosen model; otherwise token counts are still reported and estimated cost is shown as zero with an unconfigured-rate note. Model-generated decisions can vary. The full run in this checkout used the deterministic fallback because no API key was configured.
