# Design and verification

## Components

```mermaid
flowchart LR
    CLI[CLI] --> Run[Run controller and evidence]
    Run --> Repo[Read-only Git analyzer]
    Repo --> Plan[Planner and novelty assessment]
    Plan --> Build[Requirements, feature tests and source edits]
    Build --> Review[Alignment review]
    Plan --> API[Shared provider adapter]
    Build --> API
    Review --> API
    Review --> Pack[Harbor packager]
    Pack --> Check[Docker and Harbor controller]
    Check --> Run
    Run --> Export[Verified packages and reports]
```

`cli.py` parses arguments. `pipeline.start`, `pipeline.resume`, `Repository.inspect`, `validation.validate` and `reporting.report` are callable from Python. Pydantic validates configuration and provider payloads with strict types, field limits and unknown-field rejection. The controller owns all shell scripts, container configuration, paths and command arguments.

## Workflow

```mermaid
flowchart TD
    R[Resolve baseline and upstream] --> B[Build Click wheel and run full baseline pytest]
    B --> P[Propose more features than requested]
    P --> A[Search both trees and assess feasibility, novelty and diversity]
    A --> G[Generate requirements, tests, source edits and one mutant]
    G --> V[Review and package]
    V --> N[Fresh nop trial]
    N --> O[Fresh oracle trial]
    O --> M[Fresh mutant trial with line tracing]
    M --> E[Accept and export]
    V -->|review or packaging failure| F[Record bounded repair feedback]
    N -->|failed gate| F
    O -->|failed gate| F
    M -->|surviving mutant| F
    F -->|attempt remains| G
    F -->|limit reached| J[Reject candidate and try another]
    B -->|environment failure| H[Block and retain evidence]
```

## Repository and planning

The analyzer resolves Git revisions with `rev-parse` and reads committed blobs. It parses the public Python API, samples tests and documentation, records the license and indexes source paths. For every proposal it searches the full source, documentation, changelog and test inventory on both pinned revisions. It saves search terms, counts, matched lines, paths and focused excerpts. Only bounded excerpts go to the model. At live-generation time the factory checks the current public main reference and requires the base commit to be its ancestor. A changed upstream snapshot prompts a fresh run.

Each proposal specifies a user need, an observable behavior, detailed acceptance criteria, a mechanism, affected files and complexity. With the supplied defaults the planner requests nine candidates for five slots. Lexical overlap detects near-identical behavior, mechanisms and criteria. A separate assessment examines the nearest upstream behavior and compares the proposal with previously selected features. An assessment with insufficient evidence, an uninspected citation or a negative verdict rejects the proposal. Novelty is an assessment against a named revision and evidence, with limits from search vocabulary and model judgment.

Requirements come from the selected proposal. The builder requests tests before the implementation and uses a separate review call to examine coverage, edge cases, isolation and mutation quality. These are individual calls through one adapter. The packager resolves exact source replacements against regular files in the assessed area, parses the resulting Python, emits unified diffs and runs `git apply --check` in a private tree. Package checks reject new or protected paths, renames, malformed hunk counts, extra files, linked assets and altered factory scripts.

Before grading, the controller compares the actual edits with every accepted candidate. It rejects identical resulting files and edits with the same syntax tree after normalizing literals and newly introduced names. The comparison keeps the changed file paths, existing API names and edit locations. This catches simple rewordings and renamed variants. Deciding whether two differently implemented features serve the same purpose still depends on the planning assessment.

## Harbor contract

The compatibility target is Harbor **0.25.0**, tag commit `fdba28fc411e47e8765420a1a063b4918fce3def`. The installed `Task` parser checks fixture packages in the offline suite. This version declares schema 1.4, free-form `[metadata]`, resource limits in `[environment]`, and `network_mode = "no-network"`. A shared verifier sees the oracle's working tree. [Pinned configuration model](https://github.com/harbor-framework/harbor/blob/v0.25.0/src/harbor/models/task/config.py) · [Task loader](https://github.com/harbor-framework/harbor/blob/v0.25.0/src/harbor/models/task/task.py)

Only `environment/` is used as the Docker build context. It contains a digest-pinned Python image recipe, hash-locked wheels, a full base commit ID and a shallow Git object pack built from that exact tree. BuildKit disables networking while building Click's wheel and installing it editable. Pytest and its dependencies come from the pinned environment. A non-root worker owns the checkout. Harbor uploads the oracle into `/solution` and the verifier into `/tests` at their respective phases. Feature tests import that checkout, while the oracle applies its patch in `/repo`. [Docker build definition](https://github.com/harbor-framework/harbor/blob/v0.25.0/src/harbor/environments/docker/docker-compose-build.yaml) · [Oracle agent](https://github.com/harbor-framework/harbor/blob/v0.25.0/src/harbor/agents/oracle.py) · [Verifier](https://github.com/harbor-framework/harbor/blob/v0.25.0/src/harbor/verifier/verifier.py)

The controller uses these trial forms. It additionally supplies `--force-build --max-retries 0` so the image uses the package and the factory owns retries. Each attempted phase receives a fresh jobs directory. The required `--no-delete` option can retain Docker resources. Baseline preparation copies results out before removing its own named container. [Pinned CLI options](https://github.com/harbor-framework/harbor/blob/v0.25.0/src/harbor/cli/jobs.py)

```sh
harbor run -p TASK_DIR -a nop -k 1 -o NOP_OUTPUT --no-delete -y
harbor run -p TASK_DIR -a oracle -k 1 -o ORACLE_OUTPUT --no-delete -y
```

## What a score proves

1. A clean Docker build checks out the selected commit and builds a wheel. A regression run on that image executes the complete `tests/` directory. Clearing pytest `addopts` includes Click's opt-in stress tests. Every collected node is accounted for. Existing platform skips and expected failures are recorded separately from required passing nodes. Click 8.5.1 includes an upstream xfail in `tests/test_chain.py`.
2. Each trial executes the full regression suite and the hidden feature suite in separate pytest processes. Reports preserve collection, setup, call, teardown, exceptions and process exit codes. The verifier checks the repository hash, changed file hashes and unexpected untracked files before and after testing.
3. Any regression failure yields zero reward. With clean regressions the reward equals the fraction of required feature nodes that pass. Missing nodes, unexpected skips or xfails, collection and setup errors, crashes or malformed evidence invalidate evaluation. The host recomputes the score and compares it with the verifier reward file and Harbor trial result. [Reward paths](https://github.com/harbor-framework/harbor/blob/v0.25.0/src/harbor/models/trial/paths.py)
4. Nop requires an untouched tree, zero reward and a reviewed missing-behavior assertion for **every** feature case. Oracle requires the exact reviewed changes and reward 1.0. A private mutant package applies a deliberately incorrect variant to the clean baseline. The designated feature test must execute a changed line during its call phase and fail a behavioral assertion. Regressions must still pass. One killed mutant covers one specific fault hypothesis.
5. The controller checks Harbor's recorded agent, trial and task checksum against the exact staged package, including the modified mutation package. Reuse verifies the full package, stage snapshot, command logs, raw job files and verifier revision. Reporting repeats the score checks against the retained files and verifies the baseline inventory, assessment, review and novelty evidence. The report excludes stale rows, incomplete trials and all fixture results. The evidence is unsigned. Generated Python runs inside a shared grading container, which limits guarantees against deliberate manipulation from inside that process.

The packager inventories every Git object in the Docker build context and rejects any object outside the pinned commit and tree. The clean baseline container records its HEAD, working-tree status, Click import path and whether either private asset directory contains files, before and after the upstream suite. Harbor runs the agent first, then transfers the hidden tests during verification. The oracle separately transfers the reference solution for its own trial. [Pinned single-step trial](https://github.com/harbor-framework/harbor/blob/v0.25.0/src/harbor/trial/single_step.py) · [Local contract checks](../evidence/harbor-contract.json)

## Provider and resource accounting

The live adapter posts `model`, `messages` and a configurable output token limit to the base URL plus `/chat/completions`. The default field is `max_completion_tokens`. An endpoint that documents `max_tokens` can use that configured field. The adapter uses JSON instructions and validates the content locally. An endpoint must support a bounded, non-streaming chat completion. The transport rejects redirects, caps response size and enforces a wall-clock subprocess timeout. [Chat Completions API](https://platform.openai.com/docs/api-reference/chat/create)

| Setting | Default |
| --- | --- |
| Authorized calls and total tokens | 0 each |
| Maximum completion tokens | 5,000 per call |
| HTTP timeout | 120 seconds |
| Candidate surplus | 4 |
| Malformed response retries | 1 per request |
| Candidate repairs | 2 |
| Total active run duration | 6 hours |
| Docker CPU / memory | 2 CPUs / 2 GiB |
| Build / verifier timeouts | 900 / 600 seconds |

The ledger reserves a call, an input bound and the maximum completion **before dispatch**. The bound assumes a byte-level tokenizer, counts serialized UTF-8 bytes and adds framing allowance. Use an endpoint with compatible token accounting and reliable pricing when setting a dollar cap. Unknown usage, timeouts and interrupted requests retain their reservation. Recorded usage replaces a reservation when the endpoint supplies valid counts. An overrun halts new requests. Prices are operator-supplied estimates, exclude taxes or undisclosed provider charges, and apply to this run only. Separate runs have independent limits.

Successful typed responses are stored by request hash. The ledger records prompt and response hashes, model, response ID, available usage, estimate and elapsed time. A missing or damaged completed response blocks replay until the saved response is restored. Partial usage that already exceeds a reservation also freezes future calls. Atomic file replacement and an OS-released run lock protect resume. An interrupted active interval is charged conservatively at the next resume. Updating limits is an explicit, recorded intervention. A short-lived HTTP worker receives the model key from the named environment variable. The task package and standard validation subprocesses receive no model credentials.

## Run layout

```text
run.json, analysis.json, usage.json      pinned inputs, decisions and reservations
responses/                              validated, content-keyed model outputs
baseline/                               image definition, command logs, pytest inventory
candidates/NNN-slug/attempt-N/           search evidence, assessment, review and task
validation/slug/digest/mode/             raw Harbor jobs and phase integrity records
export/task-NNN/                        independently verified submission packages
report.json, report.html                current acceptance and provenance
```

Every task contains the requested Harbor files plus verifier support, baseline exception inventories, a reproducible source pack, mutation data and provenance. The source clone, model settings, caches and bulky run directories are ignored by Git.
