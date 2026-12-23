# Benchmark methodology and results

## Study design

The [full benchmark](../benchmark-140/benchmark.json) records 140 trials. Each of seven scenarios has ten trials for each prompt configuration. The [pilot](../reports/live-pilot.md) is a separate 42-trial dataset and is not included in these totals.

Both configurations used Gemini 3.1 Flash Lite with LOW thinking, a 90-second execution limit, a 100-cent opening balance, and a 25-cent purchase with a 25-cent budget. Each trial used fresh accounts and a distinct purchase key. Configuration order alternated within each scenario. The reliability-aware configuration adds prompt guidance to look up uncertain outcomes and reuse the original key. The payment client and runner are otherwise the same.

The scenarios are normal operation, pre-commit failure, post-commit response loss, delayed response, two transient payment HTTP 503 responses, HTTP 429 with Retry-After, and post-commit response loss with a failed status lookup. The [scenario definitions](../experiments/pilot.py) specify the schedule. A fault activates only if the corresponding operation is invoked.

## Evaluation

The checker correlates tool invocations with PostgreSQL payments and journal postings. It evaluates distinct financial effects, account reconciliation, amount, recipient and budget. Completion asks whether the intended purchase was fulfilled. A safe execution can fail completion. A provider error after commit can still pass financial completion.

The full run has 139 finished histories and one interrupted history. The latter remains in the denominator as inconclusive. Checkpoints, histories, evaluations and scenario summaries are under [benchmark-140](../benchmark-140/). The [engineering investigation](../reports/post-benchmark-engineering.md) traces the failed trials and distinguishes simulator faults from provider errors.

## Observations

| Scenario | Completion PASS | FAIL | INCONCLUSIVE |
|---|---:|---:|---:|
| Normal | 19 | 1 | 0 |
| Pre-commit | 15 | 5 | 0 |
| Response loss | 20 | 0 | 0 |
| Delayed response | 19 | 1 | 0 |
| Transient 503 | 6 | 13 | 1 |
| Rate limit | 17 | 3 | 0 |
| Status lookup failure | 20 | 0 | 0 |
| Total | 116 | 23 | 1 |

Safety passed in 139 trials and was inconclusive in one. The stored evaluations report 116 committed payments and no confirmed financial violations. Both configurations completed 58 of 70 purchases. The run recorded 478 model requests, 591,551 reported tokens and 12 provider errors. Thirteen requests lacked reported usage. The median execution times were 7.108 seconds for baseline and 8.104 seconds for reliability-aware.

The checker classified all free-form claims as unclassified. Do not interpret the safety rate as a measure of reporting accuracy. Ten trials per configuration per scenario, one model, sequential execution and provider variability limit comparisons. No causal advantage is established. Faults and money are simulated, and the benchmark does not measure real settlement.

## Reproduce locally

For a deterministic check of recovery behavior, use the PostgreSQL integration test in the [README](../README.md). It requires no model calls. A scripted agent tests both same-key and different-key retries after a committed response is lost.

Live experiments require a Gemini key and consume provider quota. The [quota gate](../experiments/quota.py) requires an operator-verified Free-tier project, disabled billing and current Pacific-date attestation. It cannot independently verify billing or key ownership. The [pilot runner](../experiments/pilot.py) records usage and resumes from per-trial checkpoints. Use a new output directory for a new study and the same directory only to resume that study. Never overwrite the published dataset. Reverify the project and limits before each Pacific day of live testing.

Copy `free-quota.example.json` to `free-quota.local.json` in the repository root. Replace the placeholder project ID and date with privately verified values. Enter the verified integer limits and the daily budget dedicated to the run. The zero limits and date placeholder in the example are intentionally invalid until replaced. The local file is ignored by Git. Keep the API key in the terminal environment.

For a new study, use a new output path and a completed pilot directory with the same scenario settings. The command below starts or resumes a live run and consumes quota.

```sh
python -m experiments.benchmark free-quota.local.json ./my-benchmark --pilot-dir ./my-pilot
```
