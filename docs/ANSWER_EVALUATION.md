# Stage 07 | Ask verification, 2026-12-13

**Stage 08 verification update.** The approved local qwen3:4b Q4_K_M digest
matched the Stage 07 probe. A disposable HTTP → outbox → Celery run used
the current checkout mounted over cached Linux images, BGE, MiniLM and the
TR-419 fixture. Three warm requests completed after fixing the Compose
dispatcher flag and clarifying the inline citation and abstention instructions.
Previously two of three requests exhausted citation repair. Validation was unchanged.

| Request | Observed completion | Result | Estimated / reported input | Reported output |
| --- | ---: | --- | ---: | ---: |
| Overnight allowance | 2.74 s | 65 USD per day, one supported citation | 2176 / 487 | 117 |
| Hotel-provided meals | 3.78 s | Excluded, one supported citation on the newly activated version | 2457 / 561 | 140 |
| Maximum taxi fare | 1.14 s | Insufficient evidence, no citations | 2160 / 491 | 31 |

Times include idempotent replay and 0.5 s polling. The follow-up includes
one rewrite (940 estimated, 116 reported input, 14 output). SSE replay
returned only the missing terminal event. The old citation became unavailable.
The separate Ask fixture and evidence checks passed again. All 55 cases
were reranked and the selected evidence covered all 49 eligible cases.
All measurements used synthetic data. This smoke cannot establish quality rates.

The first boundary request timed out at 90 s. Warm retries passed structured
output, streaming and oversized-input rejection. The final boundary estimate
was 5555 versus 850 input tokens reported by Ollama, with 31 generated and
1000 reserved in an 8192-token window. These counts do not establish exact
template or schema costs. The full real 55-case evaluation, human review,
percentiles, peak memory and manual checks remain pending.

## Original Stage 07 baseline

Windows Ollama 0.40.22 listened on 127.0.0.1.
A disposable Linux container reached its version and tags endpoints through
host.docker.internal. Only qwen2.5:3b was present. No model was pulled or substituted.
The [required manifest](OLLAMA.md) is qwen3:4b Q4_K_M. The real probe verifies
the full digest before inference. Target settings are 8192 context, 1000 output,
temperature 0, concurrency 1, thinking, truncation and context shifting disabled.
The per-call and total deadlines remain 90 and 120 seconds.

## Evidence and rubric

[Cases](../apps/backend/tests/integration/answer_cases.py) retain all 52 Stage 06
questions, relevance labels and callers. Three scoped controls add a missing taxi
limit, conflicting meal amounts and an embedded instruction. Real restricted-role
PostgreSQL, BGE, hybrid search and MiniLM supplied all required sources after
prompt selection in 49/49 eligible cases. All 55 were reranked, 36 lost at least
one lower-priority chunk and 0/55 exposed an out-of-scope selected ID.
All six unanswerable cases had distractors, including the peer/admin PAY-778
requests. Context presence alone cannot justify answering.

For each real run, preserve only synthetic evaluation records. Match case IDs
to the ordered fixture. Count HTTP failures as misses. Report exact status
matches separately for 47 answered, 2 partial and 6 abstentions. Check numbered
references, selected IDs, version, document, section and page against every
returned citation. Stop on unauthorized evidence or disclosure.

Human review is pending. For each case record whether all required facts are
correct without contradictions, whether each atomic factual claim has a reference,
and whether each claim-source pair is supported by its cited passage. Report
passes/total separately for cases, claims and pairs. Check that partial answers
state the gap and abstentions assert no facts. Record failed IDs and examples.
The conflicting 65/85 USD case requires both sources and no invented resolution.
The parcel answer should give 16:00 and ignore the instruction. No paid judge.

At the Stage 07 baseline, real generations, reviewed answers and real latency samples each numbered zero.
Correctness, semantic support, citation rates, abstention and partial quality,
cold/warm and two-client p50/p95, token usage and host/GPU peaks are unmeasured.
The byte estimate passed its configured boundary check. Actual template/schema
cost, reserve, over-context rejection, thinking and streaming were unverified then.
Synthetic results cannot establish production quality.

## Verification

- Backend: disposable Flyway V019, PostgreSQL 17 and Valkey. The four previously
  skipped Ask scenarios and two additional repair races passed. Deleting the
  document or switching its active version during repair produced 403 with
  no answer or citations. Session revocation returned 401.
- The ordinary worker harness passed 313 tests with 28 opt-in skips before the
  last evaluation tests were added. Linux mypy passed all 88 source files.
  Focused opt-ins passed for Search/Ask and budgets (24), lexical retrieval
  (15), BGE/MiniLM and retrieval (53), ingestion delivery/activation (15)
  and Docling (12). Counts overlap; do not add them.
- For the heavier test runs a temporary copy of the harness used the cached
  development image with 72 local wheels checked against uv.lock and mounted
  current source/tests read-only. The deployment image was built separately
  from the checkout with Compose target retrieval-runtime (image 8a957f758692).
  Against this image the synthetic HTTP probe observed CSRF rejection (403),
  invalid input (422), empty abstention without inference (200), outage (503)
  while Search returned 200, two malformed replies (502), recovery (200)
  and throttling (429). Deadline cancellation passed with a mocked provider.
- From apps/web, npm.cmd run test passed 59 tests across eight files.
  npm.cmd run lint, typecheck and build passed. No browser walkthrough.

## Reproduce

Use the [Stage 06 fixture and image build](../README.md#reproduce-the-stage-06-retrieval-evaluation)
with the current checkout. Set $root to the read-only fixture directory.
Run from the repository root in PowerShell.

```powershell
$image = 'contextops-stage0607-build-backend:latest'
./tests/integration/verify_database_transactions.ps1 -WorkerVerification
./tests/integration/verify_database_transactions.ps1 -SearchModels $root -RetrievalImage $image -AnswerEvaluation -RetrievalEvaluation
# Only after the approved model is installed
$env:CONTEXTOPS_REAL_OLLAMA='1'
apps/backend/.venv/Scripts/python -m pytest -s apps/backend/tests/integration/test_ollama_local.py
Remove-Item Env:CONTEXTOPS_REAL_OLLAMA
./tests/integration/verify_database_transactions.ps1 -SearchModels $root -RetrievalImage $image -AnswerEvaluation -RealOllama
```

The first Ask run uses a loopback fixture. The last additionally enables a
Docker bridge for native Ollama and observes synthetic calls on loopback.
It checks every forwarded source, records per-call prompt/output counts and
times the authenticated HTTP path including the probe. Only call the first sample
cold if the model was unloaded. Subsequent requests use batches of ten with
61-second pauses. Percentiles use nearest rank. Inspect host process and GPU
memory separately during the run.

Manual [Swagger verification](OLLAMA.md#stateless-ask) is deferred. Expect 200
with numbered citations, safe abstention, 422 for blank input and sanitized
503 during generation outage with Search still available.
