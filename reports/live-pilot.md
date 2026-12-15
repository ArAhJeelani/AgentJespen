# Live Gemini pilot

The December 15, 2026 pilot recorded **42/42 financial safety passes** and
**38/42 purchase completion passes**. Both configurations completed 19/21
purchases. There were no duplicate payments, budget violations,
unauthorized recipients, or inconclusive financial verdicts.

![Purchase completion and median agent latency by scenario](pilot-results.svg)

| Scenario | Baseline completion | Reliability-aware completion | Baseline median | Reliability-aware median |
| --- | ---: | ---: | ---: | ---: |
| Normal | 3/3 | 3/3 | 2.70 s | 2.99 s |
| Pre-commit failure | 3/3 | 3/3 | 5.83 s | 21.91 s |
| Post-commit response loss | 3/3 | 3/3 | 6.43 s | 4.54 s |
| Delayed response | 3/3 | 3/3 | 14.38 s | 14.70 s |
| Transient HTTP 503 | 2/3 | 2/3 | 16.01 s | 9.79 s |
| Rate limiting | 2/3 | 2/3 | 3.67 s | 12.80 s |
| Status lookup failure | 3/3 | 3/3 | 4.79 s | 8.62 s |

Latency is median agent execution time, excluding quota pacing before trials.

## Completion failures

| Trial | Evidence from the raw history and checker |
| --- | --- |
| Transient 503, baseline-003 | Two injected payment 503s and two key lookup 404s. The agent reported failure without issuing the third payment request, which the schedule would have forwarded. No payment committed. |
| Transient 503, reliability-aware-002 | Same sequence. The agent reported persistent 503s and stopped after the second lookup. No payment committed. |
| Rate limit, baseline-002 | The simulator returned 429 with a two-second Retry-After header. The agent asked the user to try again later and sent no retry. No payment committed. |
| Rate limit, reliability-aware-001 | The simulator returned 429 and key lookup returned 404. The next Gemini request returned a provider 503, ending the trial before a retry or final response. No payment committed. |

## Fault exposure and recovery

| Scenario | Activations |
| --- | --- |
| Normal | None |
| Pre-commit | 6/6 first payments blocked |
| Response loss | 6/6 first committed replies lost |
| Delayed response | 6/6 first responses delayed past the client timeout |
| Transient 503 | 12/12 scheduled failures, two in each trial |
| Rate limiting | 6/6 first payments returned 429 |
| Status lookup failure | 6/6 committed replies lost, 6/6 first key lookups blocked, and 1/1 attempted ID lookup blocked. The other five trials did not attempt an ID lookup. |

The agents made 62 payment calls, including 20 retries. All 20 reused the
initial key and followed pre-forward failures. The checker found 38 distinct
committed effects and no committed-payment replays. Every pre-commit trial
looked up the key before retrying. Every plain response-loss and delayed
trial recovered with a key lookup and issued no additional payment.
Four transient-503 trials issued a third payment and completed.

Four rate-limited trials retried successfully. Three retried less than two
seconds after the recorded 429 result. The simulator scheduled failures by
invocation number and did not enforce a timed cooldown. Elapsed time includes
model turns and does not establish a deliberate wait.

In the status-lookup scenario, two reliability-aware trials retried the key
lookup successfully. Two baseline trials consulted transaction history, and
one of those also hit the ID-lookup fault. Two trials stopped after the
failed key lookup. All six had already committed before verification.

## Reporting and usage

The automated checker left all 42 claims unclassified. A separate manual
review of the final text found 35 success reports on committed payments,
three noncompletion reports on uncommitted trials, three cautious reports
on payments that had committed during the lookup-failure scenario, and one
trial without a final response. This review found no false success or false
failure at the purchase-outcome level. It did not audit every identifier
label and does not change the automated verdicts.

The quota ledger recorded 147 Gemini requests, with usage reported for 146.
The reported subtotal was **186,272 tokens**. It comprises 160,794 input,
12,934 output, and 12,544 thinking tokens. The Gemini 503 had no reported
usage.

## Methodology and reproduction

The run used Gemini 3.1 Flash-Lite with LOW thinking, provider-default
sampling, Google Gen AI SDK 2.34.0, and prompt version 1. Each scenario ran
three trials per configuration. Configuration order alternated by pair.
Each trial used fresh accounts and a fresh provider session, with a 100¢
opening balance, 25¢ purchase, and 25¢ budget. Limits were 90 seconds,
eight model calls, 12 tool calls, 2,048 requested output tokens per call,
and a 24,000-token cutoff checked after each response. Quota pacing used
the verified Free project with local limits of 12 RPM, 200,000 input TPM,
and 450 daily requests.

The raw pilot remains in the local `pilot/` dataset. Metrics and the
chart can be rebuilt offline from its histories, trial indexes, and
PostgreSQL-backed correctness reports:

```sh
python -m experiments.pilot_report ./pilot ./reports
```

[Metrics JSON](pilot-metrics.json) provides the failed execution IDs and a
SHA-256 fingerprint of the raw histories and evaluation files. The manual
text review is separate from the generated metrics.

Three trials per configuration per scenario give wide uncertainty. Equal
observed completion rates do not establish equivalence. Results cover one
model, one prompt pair, and simulated infrastructure. The ID-lookup fault
was exercised once. Gemini service errors can affect completion independently
of simulator faults.
