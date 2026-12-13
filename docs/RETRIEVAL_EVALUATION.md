# Stage 06 retrieval evaluation

The [README runbook](../README.md#reproduce-the-stage-06-retrieval-evaluation)
contains the build and disposable test commands and links to operator checks.
The evaluation uses the pinned BGE-small-en-v1.5 and MiniLM checkpoints and
requires their approved local files.

## Quality

The [versioned fixture](../apps/backend/tests/integration/retrieval_corpus_v1.py)
contains 14 synthetic policy chunks and 52 queries. The queries include 12
paraphrases, 12 exact terms or identifiers, 12 phrases, five multi-topic queries,
four distractor queries, three out-of-scope questions, and four caller-boundary
cases. The relevance judgments were assigned from the written policy facts
before running retrieval. Grade 2 directly supports the requested intent.
Grade 1 supports a secondary part of the intent. Unlabeled chunks have grade 0.

The reported metrics are macro averages over the 46 answerable queries. Recall
counts either positive grade and divides by all eligible judged chunks. MRR@20
uses the reciprocal rank of the first positive result, or zero for a miss.
nDCG discounts gain by log₂(rank + 1), uses gain 2^grade − 1, and normalizes
against the ideal eligible ranking. Branches and RRF use the production UUID
tie-breaker. MiniLM ties preserve RRF order. Every mode uses the same scoped
query and eligible fixture. Candidate lists retain at most 20 chunks.

| Mode | Recall@5 | Recall@10 | Recall@20 | MRR@20 | nDCG@5 | nDCG@10 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| BGE vector | .967 | 1.000 | 1.000 | .959 | .957 | .966 |
| PostgreSQL FTS | .543 | .543 | .543 | .543 | .543 | .543 |
| Hybrid RRF | .989 | 1.000 | 1.000 | .989 | .986 | .988 |
| Hybrid + MiniLM | 1.000 | 1.000 | 1.000 | .975 | .980 | .980 |

MiniLM recovered the secondary incident policy in the top five for the
maintenance/on-call query. It moved the travel policy ahead of the meal policy
for `TR-419`, and placed both travel and meals above billing for the corrected
bill distractor query. Keyword search handled exact phrases and identifiers
well on this fixture and returned no candidates for all 12 paraphrases.
Hybrid RRF had the best MRR and nDCG in this run. The result does not justify a
change to production ranking defaults.

For the six no-answer cases, lexical returned zero candidates each time.
The other three modes returned 12 or 13 **eligible** candidates each time.
Assembly returned five eligible chunks per no-answer case. Search ranks
available evidence and has no answer-level abstention policy. The five-anchor,
eight-chunk assembly check covered all judged evidence on answerable queries
and peaked at 2,001 serialized tokens out of 4,000. No foreign or inaccessible
private chunk appeared before ranking or after assembly.

The small, authored dataset saturates deeper recall and has one chunk per
policy. Treat these results as a reproducible local comparison. Representative
documents, more varied wording, and independent reviewers remain necessary for
a production quality decision.

## Warm API benchmark and SQL plans

The benchmark uses real BGE vectors for 12 policy templates of 127–138
body tokens. Each scale repeats those templates and vectors at distinct
chunk positions to isolate storage and ranking work. This gives an exact row
count with a small vocabulary and an unusually high number of ties. It is a
load fixture for query execution and inference, with limited document diversity.

The workload cycles through 44 paraphrase, identifier, phrase, multi-topic and
no-answer prompts. Each cell sends 100 timed ASGI HTTP requests, including
session checks, CSRF, production rate limiting, inference, evidence assembly and
serialization. Four disposable employee sessions share each cell at 25 requests
per caller. Percentiles use nearest rank on successful responses. The separate
deployment smoke exercises real TCP and HTTP through Uvicorn. Both workflows
isolate inference on an internal network.

The host was an AMD Ryzen 7 5800H with 8 cores, 16 logical processors and
15.9 GiB of RAM. Docker Desktop used Linux under WSL2 with 16 logical CPUs
and about 7.7 GiB available to the VM. The API/test container had a 2-CPU
quota and a 4 GiB memory limit. Startup is the wall time to complete the ASGI
lifespan setup. Memory comes from the container's cumulative cgroup
`memory.peak`, which includes the Python test process.

| Chunks | Concurrency | Calls | p50 | p95 | p99 | Reranked | HTTP errors |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 5,000 | 1 | 100 | 775 ms | 872 ms | 896 ms | 100 | 0 |
| 5,000 | 4 | 100 | 2,441 ms | 2,553 ms | 2,570 ms | 100 | 0 |
| 25,000 | 1 | 100 | 1,520 ms | 1,644 ms | 1,678 ms | 100 | 0 |
| 25,000 | 4 | 100 | 2,539 ms | 3,161 ms | 3,365 ms | 100 | 0 |

Startup took 13.28 seconds and benchmark peak memory was 804.0 MiB. All
400 calls returned HTTP 200 with reranking. The run recorded zero rate-limit
responses, timeouts, or degradation warnings.

Both `EXPLAIN (ANALYZE, BUFFERS)` statements ran with the application role and
the production document filters for the phrase “incident commander.” The
planner used the scoped tenant/document/version chunk index and top-N sorts
for both branches. Vector search computed exact cosine distances through
the scoped rows. FTS filtered the stored search vector on rows from that
index. The FTS GIN index was available and unused on this fixture.

| Chunks | FTS execution | FTS shared hits | Vector execution | Vector shared hits |
| ---: | ---: | ---: | ---: | ---: |
| 5,000 | 37.9 ms | 36,404 | 19.0 ms | 20,193 |
| 25,000 | 155.4 ms | 181,696 | 90.1 ms | 100,489 |

The plans show more scoped row and authorization work at 25,000 chunks.
Retain the current indexes and review representative term selectivity and
document counts before considering an index change. The 120-second HTTP
deadline leaves substantial headroom here. Internal limits already cap vector
at 30 seconds, keyword and reranking at 5 seconds each, retrieval overall at
35 seconds, and assembly at 5 seconds. Keep the HTTP contract while measuring
queue delay and tail latency with a more varied corpus and mixed workloads.

## Deployment and security

The `compose.retrieval.yaml` target built successfully with `--no-cache`.
The base Python and uv image references were already present locally. The
Python layer created a fresh virtual environment and prepared 103 locked
runtime packages in 4m 39s without the wheel cache. Model files were reused
from the approved cache and mounted read-only at runtime. The deployment
image ran on an internal network with PostgreSQL and Valkey, with no published
host ports. Authenticated searches passed with both models and with typed
reranker fallback. The actual image rejected corrupt BGE weights. The fallback
container logged successful application shutdown. The source and test tools
for regression were mounted into a separate Linux development image assembled
from the existing wheel cache.

Fresh Flyway through V019 and the V014-to-V019 upgrade both passed. The
upgrade preserved the sentinel row. The existing role security suite passed
for app, worker and maintenance identities. Search and evidence checks
exercise authorization before ranking and after assembly, private owner and
peer/admin isolation, cross-tenant scope, deletion, staged/superseded versions,
failed reindex, activation, revocation, filters, and neighbors. They also check
validated citation fields, budget, cancellation, both-branch failure, session,
CSRF, and rate-limit behavior. No searchable business data or schema was
modified.

## Automated checks

| Command or gate | Result |
| --- | --- |
| `verify_database_transactions.ps1 -SearchModels <root> -RetrievalEvaluation -RetrievalImage <image>` | 18 search and budget checks, 53 retrieval/model checks, two deployment HTTP cases, and both evaluation suites passed |
| Linux backend `pytest` | 248 passed, 28 opt-in cases skipped in the default run |
| `verify_database_transactions.ps1 -IngestionModels <ingestion-root>` | 15 delivery/activation tests and 12 Docling parser tests passed, including real offline ingestion and parsing. Worker and dispatcher lifecycle probes passed |
| `verify_database_transactions.ps1 -SecurityOnly -UpgradeFrom014` | Passed the V014 upgrade and restricted-role SQL harness |
| `npm.cmd run test`, `lint`, `typecheck`, and `build` in `apps/web` | All passed, with 59 frontend tests |
| Linux `ruff check .`, `ruff format --check .`, `mypy src`, `uv lock --check --offline` | Passed |
| Base and retrieval `docker compose config --quiet`, and `git diff --check` | Passed |

The focused runs exercised all 28 default-run skips, covering offline ingestion
and model cases, the deployment smoke, and both evaluation suites.

Swagger, browser, and persistent-stack operator checks are deferred. Follow
the [operator runbook](../README.md#run-the-local-knowledge-search-api) to
verify authenticated search, citation metadata, filter isolation, the active
version after failed reindex, reranker fallback, and invalid requests.
