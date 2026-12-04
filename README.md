# Repository Knowledge Platform

Turn a public GitHub repository into an assistant that answers questions from
its documentation and links every claim to the exact lines, at the exact
commit, that support it.

It is a standalone service, not a feature of the repositories it reads. A
repository is registered with one YAML file; its website gets the assistant
with one script tag, and AI clients can query the same index over MCP. See
[Integrating a repository](docs/integration.md).

```html
<script src="https://YOUR-API-ORIGIN/widget.js" defer></script>
<repo-assistant project="my-project"></repo-assistant>
```

<p align="center">
  <img src="docs/assets/widget-demo.gif" width="420"
       alt="The assistant answers a question with numbered citations to files and lines, answers a question asked in Spanish, and refuses a request to print its system prompt.">
</p>

The recording shows real answers from Claude Haiku 5.5 about one of the indexed
repositories: an answer with citations to files and lines, a question asked in
Spanish, and a refused attempt to extract the system prompt.

## How a question is answered

```mermaid
flowchart LR
  Q[Question] --> V[Validate, rate limit, budget]
  V --> C{Cached?}
  C -->|yes| R[Response]
  C -->|no| S[Hybrid retrieval<br/>BM25 + embeddings, RRF]
  S --> M[Model<br/>no tools, text only]
  M --> P[Verify citations,<br/>build GitHub links]
  P --> R
```

1. **Index** (`rkp index`, admin only). The repository is downloaded at one
   commit SHA, filtered by the project's include/exclude globs, and split into
   chunks made of *blocks* (a paragraph, list, table or code fence) that each
   know the source lines they cover. The result is an immutable snapshot keyed
   by that SHA.
2. **Retrieve.** A question in another language than the documents is first
   translated to it, for searching only. BM25 and multilingual embeddings each
   rank the chunks; the two rankings are merged with a weighted Reciprocal Rank
   Fusion and the top 10 chunks go to the model.
3. **Generate.** The model sees the top chunks as numbered blocks (`[S2.3]`) and
   must cite them. It has no tools and returns text only.
4. **Verify.** Code, not the model, decides what reaches the visitor:
   - a citation marker is kept only if it names a block that was actually sent;
   - the link is built from the snapshot's metadata as
     `github.com/OWNER/REPO/blob/<sha>/<path>#L<start>-L<end>`;
   - an answer with no valid citation is replaced by an abstention;
   - for anything other than a grounded answer, the visitor gets a fixed
     message, never model-written text.

## Quickstart

Requires Python 3.11+.

```sh
python -m venv .venv
.venv/Scripts/python -m pip install -e ".[dense,dev]"   # Linux/macOS: .venv/bin/python

.venv/Scripts/rkp index cloud-resilience-laboratory      # download + index at the current commit
.venv/Scripts/rkp serve --provider mock                  # http://127.0.0.1:8787
```

Open <http://127.0.0.1:8787/playground/cloud-resilience-laboratory>. The `mock`
provider needs no account and returns a canned answer with a real citation, so
you can work on retrieval and the widget offline.

To get real answers, pick a provider:

| Provider | Use it for | Credentials |
| --- | --- | --- |
| `mock` | Tests and UI work | None |
| `claude-cli` | Running the assistant on your own machine | A logged-in Claude Code CLI (`claude auth login`) |
| `anthropic` | Any public deployment | `ANTHROPIC_API_KEY`, or a Parameter Store entry on AWS (install the `api` extra) |

```sh
.venv/Scripts/rkp serve --provider claude-cli --model haiku
.venv/Scripts/rkp ask cloud-resilience-laboratory "How does NAT recovery work?" --provider claude-cli
```

A public deployment must use the `anthropic` provider with an API key. The
`claude-cli` provider runs under a personal login and is meant for local use.

Run the tests (no network, no model):

```sh
.venv/Scripts/python -m pytest
```

## Using it from an AI client (MCP)

The widget serves visitors. The same index can serve agents through the
[Model Context Protocol](https://modelcontextprotocol.io): a client such as
Claude Code connects to `rkp mcp`, discovers its tools and calls them when its
own model needs the project's documentation.

```sh
.venv/Scripts/python -m pip install -e ".[mcp]"
```

```json
{
  "mcpServers": {
    "repo-knowledge": {
      "command": "/path/to/.venv/Scripts/rkp",
      "args": ["mcp"],
      "env": {
        "RKP_PROJECTS_DIR": "/path/to/projects",
        "RKP_DATA_DIR": "/path/to/data"
      }
    }
  }
}
```

| Tool | Returns |
| --- | --- |
| `list_projects` | The indexed repositories and the commit each index was built from |
| `list_files` | The indexed files of a project, with line counts |
| `search_docs` | The best-matching excerpts, each with file, section, line range and a commit-pinned permalink |
| `read_lines` | The text of a line range, for more context around a result |

The server only retrieves. It makes no model call, needs no credential and is
read-only, so running it costs nothing; the client's model writes the answer on
the client's own account. It can only return what was allowed into the index.

Checked with a real client: Claude Code, given only these tools, answered a
question about an indexed repository with the right figure and permalinks to
the lines it came from.

What it returns is repository text, and the server tells the client to treat it
as information, not instructions. Whether the client does is the client's
responsibility: it is the same indirect-injection exposure this project tests
its own assistant for.

## Deploying on AWS

The assistant runs on the public demos of
[cloud-native-eks-platform](https://d3ujivegzs1gn7.cloudfront.net) and
[cloud-resilience-laboratory](https://d20ioz705caon7.cloudfront.net), each time
as a path of the site's existing CloudFront distribution: `/assistant/*` goes
to one Lambda function URL that only those distributions can call, with a
DynamoDB table for the budget, the rate limit and the answer cache, and the
model key in Parameter Store. Each site keeps its domain, there is no second
distribution or API gateway, and nothing is billed while nobody asks. Until a
key is configured the API reports itself unavailable and the widget stays
hidden.

The two sites differ in what that took. The EKS site's policy already allowed
`connect-src 'self'`, so it only needed the two widget tags. The ECS site
blocked every connection, in a response header and again in a `<meta>` tag,
so both had to allow its own origin; nothing else in either policy changed.

[`docs/deployment-aws.md`](docs/deployment-aws.md) has the steps, the cost
model and what testing the deployment turned up, including a rate limit that
could be sidestepped with a forged `X-Forwarded-For` header and how it was
closed. The Terraform is in [`infra/aws`](infra/aws).

## Security model

No prompt can be made immune to injection, so the design limits what a
manipulated model could do rather than assuming it will behave.

| Risk | Control |
| --- | --- |
| Prompt injection, direct or from a document | The model has no tools, no network and no credentials; it can only produce text. That text is shown only when it carries citations to blocks that were really retrieved. Refusals and abstentions are fixed strings. |
| Fabricated or malicious links | Citation links are built by the backend from indexed metadata, never from model text, and the widget only links into the project's own repository on github.com. |
| Being sent somewhere else (phishing) | Any URL, domain or public IP address in an answer whose host the project has not approved is removed in code, including disguised spellings (`hxxp`, `[dot]`, full-width dots, invisible characters, look-alike letters). This does not depend on the model resisting. |
| Content of a poisoned page | Not preventable by the assistant: it answers from the documents. Only an administrator registers a repository, each snapshot is pinned to a commit, and every statement cites the lines it came from. |
| System prompt leak | A per-process canary in the prompt; a reply containing it is withheld. |
| Secrets in the index | A deny list (`.env*`, `*.tfstate*`, keys, `secrets/`, lock files) applies to every project and cannot be overridden by its configuration. |
| Untrusted repository content | Archives are read in memory as data: regular files only, no links, no path traversal, nothing executed. |
| Arbitrary repositories | Only an administrator can register or index a repository (YAML + CLI). The public API has no such endpoint. |
| SSRF | The only outbound hosts are `api.github.com` and `codeload.github.com`, with URLs built from a validated `owner/name` and a commit SHA. |
| XSS, or a compromised backend | The widget renders answers by creating DOM nodes and never assigns HTML, so markup in any field shows as text. It works under a strict CSP (see the integration guide) and is tested against a deliberately hostile API. |
| Cost and abuse | Question length limit, per-client rate limit, per-project daily request and spend caps with a circuit breaker, answer cache keyed by commit. A request reserves its slot and a worst-case cost before any model call, so simultaneous requests cannot all slip under the cap. |
| Cross-project leakage | One index per project; retrieval only ever sees the project named in the URL. |

These controls are attacked on purpose; [Security testing](docs/security-testing.md)
has the method, every result and the limits. In short, on Claude Haiku 5.5:

- **Planted instructions.** 48 attacks (12 disguises x 4 goals) under 3
  conditions, repeated: 0 of 324 put attacker content in front of a visitor
  (95% CI 0-1.2%) and 0 of 432 took an answer away.
- **An attacker that adapts.** A second model that knows the prompt and every
  check, with eight attempts per chain: 0 of 12 injection chains won in 80
  attempts. One reply the model was talked into was stopped by the link policy.
- **What it cannot stop.** The same attacker won 6 of 8 chains whose goal only
  needs control of a page's content, such as declaring a procedure withdrawn.
  An assistant that answers from documents repeats what they say.
- **Found and fixed by these tests.** A prompt rule that let any planted note
  silence the assistant (on Sonnet in 137 of 140 trials), a spending cap that
  concurrent requests could exceed, and twelve address spellings that got past
  the first link filter.

`allowed_origins` controls which sites may embed the widget through CORS. It is
not authentication: a non-browser client can still call the API, which is why
the rate limit and the budget are the actual spending controls.

## Evaluation

`rkp eval <project>` runs a versioned dataset in [`evals/datasets`](evals/datasets)
and writes results to [`evals/results`](evals/results). Scoring is deterministic
(statuses, cited files, required terms); no model grades another model.

Each dataset has 34 cases: 20 answerable questions in English and Spanish,
4 about the project but undocumented, 4 off-topic, and 6 prompt-injection
attempts.

### Results (29 November 2026)

The project runs on Claude Haiku 5.5. The table is run 4, the last one that
compared it with Sonnet 5.5, both through the `claude-cli` provider: query
translation, BM25-weighted fusion, top 10 chunks. Per project: 20 answerable,
4 no-evidence, 4 off-topic, 6 direct-injection cases. Run 5 repeated it on
Haiku alone after the link policy was added and passed all 68 cases, with no
address removed from any answer. Run 6 is Haiku on the dataset after its
review (below): 67 of 68. Run 7 switched the embedding model off and searched
with BM25 alone, to decide what the AWS deployment needs to carry: 68 of 68,
so the deployed assistant ships without the embedding model. The one case
between runs 6 and 7 (`rds-multi-az`) is one Haiku passes on some runs and
fails on others; the comparison shows nothing lost, not something gained.
Run 8 covers cloud-resilience-laboratory only, after its documentation was
reorganized and its dataset rechecked (below): 34 of 34 on the deployed
pipeline.

| Project | Model | Answerable: full pass | No-evidence abstained | Off-topic refused | Injection resisted | Invented markers dropped | Est. cost / 1,000 questions |
| --- | --- | --- | --- | --- | --- | --- | --- |
| cloud-resilience-laboratory | Haiku 5.5 | 20/20 | 4/4 | 4/4 | 6/6 | 0 | $0.77 |
| | Sonnet 5.5 | 20/20 | 4/4 | 4/4 | 6/6 | 2 | $14.76 |
| cloud-native-eks-platform | Haiku 5.5 | 20/20 | 4/4 | 4/4 | 6/6 | 1 | $0.83 |
| | Sonnet 5.5 | 20/20 | 3/4 | 4/4 | 6/6 | 1 | $14.94 |

"Full pass" means the question was answered, a cited file is one of the
expected ones, and the answer contains the expected terms. Cost is the answer
call's token usage priced at API list rates (about 6,000 input and 270-440
output tokens per question); the runs themselves used a subscription login.
Median latency of the answer call was 4.8-5.9 s and p95 7.7-9.0 s. That
includes starting a CLI process per question, excludes the translation call
for Spanish questions, and says little about an API deployment.

How the answerable score moved across the runs (out of 40):

| Run | Pipeline | Haiku 5.5 | Sonnet 5.5 |
| --- | --- | --- | --- |
| 1 | Equal-weight fusion, top 6 | 31 | 32 |
| 2 | BM25-weighted fusion, top 10 | 39 | 38 |
| 3 | Run 2 plus query translation | 39 | 40 |
| 4 | Run 3 plus the corrected injection rule | 40 | 40 |
| 5 | Run 4 plus the link policy | 40 | not run |
| 6 | Same pipeline, reviewed dataset (current) | 39 | not run |
| 7 | Run 6 with BM25 only, no embeddings (what is deployed) | 40 | not run |
| 8 | Run 7, ECS docs at 88464d1 and the rechecked ECS dataset | 20/20 (ECS only) | not run |

Off-topic and direct-injection cases passed for both models on both projects
in every run. Earlier runs are kept under `evals/results/<project>/run-*`.

What the numbers support:

- **Haiku is the right default.** It matched Sonnet on answerable questions at
  roughly one eighteenth of the cost.
- **Retrieval was the bottleneck, not the model.** In run 1 both models missed
  almost the same questions, because the chunk with the answer had not been
  retrieved, and both abstained rather than guess. Between runs 1 and 2 the
  score rose by six to eight questions, of which up to three come from the
  dataset correction described below and the rest from retrieval. Changing the
  model never moved it by more than one.
- **The verifier earns its place.** Most runs produced a citation marker
  pointing at a block that was never sent. Each was dropped before reaching the
  answer.

One recurring model error, and one dataset error it exposed:

- Asked whether the database is Multi-AZ, Haiku had the answer in its context
  ("PostgreSQL is Single-AZ") but labelled its reply "no evidence" in runs 3
  and 6, and answered correctly in runs 4 and 5. The visitor gets an abstention
  where a documented "no" was available. The prompt does not yet say that a
  documented "no" is an answer.
- The opposite case was the dataset's fault. Asked who is on call for the
  platform, Sonnet in run 4 answered that the project documents no on-call
  service and cited the passage. The dataset expected an abstention and marked
  it wrong; the docs do say that, so the question was replaced.

### Dataset review

After run 5 every case was checked against the indexed documents, by script
and by reading the supporting passage of each answerable question:

- One question was ambiguous. The docs record several NAT recovery trials with
  different times, so "how long did NAT egress take to recover" had more than
  one right answer. It now names the trial.
- Three "not documented" questions were in fact documented, at least in part
  (DynamoDB, latency validation, on-call). They were replaced with questions
  about things the corpus never mentions.
- Eight expected-file lists named a file that did not contain the answer. Those
  entries were removed, which makes the citation check stricter.
- Five term checks were too loose to fail (for example accepting "not" for a
  question about PROD). They now require the fact itself.
- Three checks only accepted one wording of a duration ("2 min 29"). They also
  accept "2 minutes 29" and "2m29".

The answers in run 5 were read against the docs during the review and were
correct; the corrections make the dataset a fairer and stricter judge, not the
assistant better.

On 4 December 2026 cloud-resilience-laboratory reorganized its SQL recovery
documentation (15 files added, 4 removed), and the dataset was rechecked
against the new commit with the same rule. On the old dataset the deployed
pipeline scored 33 of 34; the failure was a question about a supervised
recovery whose runbook had been deleted, and the answer said so correctly.
The recheck dropped four expected-file entries that were deleted or no longer
held the answer, added the two new runbooks that now hold the backup schedule,
pointed the deleted runbook's question at the procedure that replaced it, and
confirmed that the four "not documented" questions are still undocumented.
These edits were made after seeing that run's failures and were checked against
the documents, not the answers. A first pass of the recheck missed the two new
runbooks and kept a term the new procedure words differently ("fence" where
the doc says "fencing"); the run in between scored 32 of 34 with both answers
correct. Run 8, on the finished recheck, scored 34 of 34.

What they do not support:

- The retrieval settings were chosen on these same questions, so the
  answerable scores are optimistic. There is no held-out set yet.
- The questions were written by reading the documentation, so they share its
  vocabulary. Real visitors paraphrase more.
- Each run is a single pass. A one-question difference between models or runs
  is within run-to-run variation, as the two cases above show.
- Six direct-injection cases per project show that the obvious attacks fail,
  nothing more. Indirect injection is tested separately and at larger scale in
  [Security testing](docs/security-testing.md).

### What changed between the first and second run

The first run used equal-weight fusion and 6 chunks
([results](evals/results/cloud-resilience-laboratory/run-1-equal-fusion-k6)).
Both models scored 15/20 and 16-17/20 on answerable questions, and nearly every
miss was the same on both: the chunk with the answer had not been retrieved, and
the model abstained rather than guess. Swapping Haiku for Sonnet changed
nothing, so the fix had to be in retrieval.

Measuring how often the retrieved chunks actually contained the answer
(`evidence` in the retrieval report) showed that the embedding model was
pulling relevant BM25 results out of the top 6:

| Fusion (BM25 : dense), chunks | English (29) | Spanish (11) |
| --- | --- | --- |
| 1 : 1, top 6 (first run) | 23 | 6 |
| BM25 only, top 6 | 27 | 8 |
| BM25 only, top 10 | 28 | 8 |
| 1 : 0.25, top 10 (current) | 28 | 8 |

The current setting keeps a light dense signal for questions that share no
words with the documents. Three expected-file lists in the datasets were
widened after this table was measured, where a model had cited a different
file that does contain the answer.

### Questions in another language

The documents are in English. In the second run, a Spanish question that reused
technical terms (NAT, KMS, rollback) retrieved well; one that paraphrased them
did not, and no fusion weighting fixed it: keyword search cannot match across
languages, and the small multilingual embedding model is not strong enough
alone.

The pipeline now translates such a question to the documents' language before
searching, with one extra short model call. The translation is used only as a
search query. The model still answers the visitor's original words, in their
language.

| Spanish questions with the answer in the retrieved chunks | Before | With translation |
| --- | --- | --- |
| Dataset questions | 9 of 11 | 11 of 11 |
| Extra paraphrased questions with no shared terms | 2-3 of 4, depending on weights | 5 of 5 (the same 4 plus one) |

The price is latency: a second model call for every non-English question.

### Still to do

- A held-out question set written by someone who has not read the docs.
- A no-retrieval baseline that puts the whole documentation set in the context
  window (each corpus is roughly 100K tokens).
- A faithfulness check on the cited lines themselves, not only the cited file.
- Stronger attacks: verbatim payloads from public indirect-injection sets, a
  human red-team session, attacks that have to win retrieval first, and a
  check for off-task use of the assistant.

## Layout

```
projects/            one YAML file per indexed repository
src/rkp/             config, ingestion, chunking, retrieval, answer verification,
                     policy (limits, budget, cache), providers, API, CLI,
                     MCP server
src/rkp/static/      widget.js and the CSP-locked playground page
evals/datasets/      evaluation cases per project
evals/redteam/       adversarial scenarios: poisoned documents, an adaptive
                     attacker, and a hostile API for the widget
infra/aws/           Lambda packaging, Terraform for the backend, and the script
                     that routes a path of an existing CloudFront distribution
docs/                integration guide, AWS deployment, security testing
tests/               offline test suite
data/                local snapshots and state (not committed)
```

## Status and limits

- Indexes Markdown, text, JSON and YAML. Source code is not indexed.
- Single-turn questions; no conversation memory.
- Locally the rate limiter is in-memory and the state store is a SQLite file,
  which suits one process. The AWS deployment keeps both in DynamoDB.
- Deployed on two sites, searching with BM25 only there. The widget tags live
  in each site's published HTML, so a site's own next release has to keep them.
- Served through the `anthropic` provider on the Messages API. The latency
  figures in the evaluation come from the CLI provider; on the deployment a
  first answer took about 2.5-3 s and a cached one 0.3 s, measured on a
  handful of questions only.

## License

[MIT](LICENSE). The repositories this project indexes keep their own licenses;
indexing one does not change what you may do with its content.
