# CodeFoundry

CodeFoundry turns a local Pallets Click clone into independently graded feature-development tasks for the Innodata **Track 1 · Coding Task Factory**. A model proposes features, writes behavioral tests and edits the real source. The CLI exports a package only after a clean baseline, an oracle trial and an exercised mutation meet the acceptance rules.

**Submission status on this machine — 0 of 5 accepted.** The repository and Harbor schema were inspected. The recorded run stopped at the Linux Docker and Compose prerequisite check. Live generation also needs an endpoint, model, credential and positive usage limits. The normal test suite uses fixtures and needs no model account. See the [run report](evidence/click-8.5.1/report.html), [machine-readable evidence](evidence/click-8.5.1/report.json) and [failure analysis](docs/submission.md).

## Workflow

Each task starts from the same pinned Click release. The planner also checks upstream `main` for existing implementations of the proposed behavior.

```mermaid
flowchart TD
    refs["Pin the release and upstream revisions"] --> baseline["Build Click and run its regression suite"]
    baseline --> plan["Propose features and assess novelty"]
    plan --> build["Write feature tests, a reference patch and a mutant"]
    build --> review["Review and package the candidate"]
    review --> trials{"Do all three Harbor trials pass?"}
    trials -->|Yes| exportTask["Export the verified task"]
    trials -->|Repair available| build
    trials -->|Repairs exhausted| reject["Reject the candidate"]
```

| Harbor trial | What the feature tests must show |
| --- | --- |
| Nop | On unmodified Click, every feature test fails with its expected missing-behavior assertion. |
| Oracle | With the reference patch applied, every feature test passes. |
| Mutation | The designated test executes a deliberately changed line and fails a behavioral assertion. |

All three trials must also pass the required Click regression tests.

## Architecture

```mermaid
flowchart LR
    cli["CodeFoundry CLI"] --> run["Run controller"]
    run --> repo["Repository analyzer"]
    repo -->|reads| git[("Local Click clone")]
    run --> session["Provider session"]
    session -->|requests| api["Model API"]
    run --> pack["Task packager"]
    pack -->|task files| validate["Validator and scorer"]
    run --> validate
    validate -->|runs trials| harbor["Harbor on Docker"]
    run -->|saves evidence and exports| files[("Run directory")]
    files -->|feeds| reports["HTML and JSON reports"]
```

The run directory holds the model responses, reviewed patches and trial results that `resume` checks before reusing completed work. [Run directory layout](docs/design.md#run-layout)

## Set up

Use Python 3.12 or later, Git and uv. Live validation requires a Linux Docker daemon with BuildKit, Compose v2 and Harbor's no-network policy support. The CLI checks the running environment. A project-local virtual environment contains the factory and Harbor.

```sh
uv sync --locked --group harbor
uv run --locked --group harbor codefoundry doctor
uv run --locked --group harbor python -m pytest -q
```

The lockfile includes exact dependency versions and artifact hashes. `doctor` exits with code 3 when Docker or Compose is unavailable. The offline tests still run in that environment. Installing the Harbor group lets them check packages with Harbor's real loader. For development without Harbor, run `uv sync --locked` and `uv run --locked python -m pytest -q -m "not docker"`. The Docker integration test runs automatically when its prerequisites pass and exercises nop, oracle and mutation evaluations on a tiny fixture.

## Run the factory on Click

Run the following commands from the CodeFoundry directory. Acquire the public upstream refs before starting. The source clone can have local edits because the analyzer reads Git objects directly.

```sh
git clone https://github.com/pallets/click.git .local/click
git -C .local/click fetch origin main --tags
uv run --locked --group harbor codefoundry analyze --repo .local/click --commit 8.5.1 --out runs/analysis
```

For this submission, **8.5.1** was the highest stable release tag in the inspected clone. The tagged project metadata declares version 8.5.1 and BSD-3-Clause. Its exact commit is `cf19179e8e2fd54c601378cec9e0d21bb12b6fb1`. The inspected development revision was `08b803cf32ceb2ae6a772c62d5da42757a897d44`. Each new live run pins its own snapshots and compares the fetched development revision with public GitHub main before requesting proposals. [Click release](https://github.com/pallets/click/releases/tag/8.5.1) · [Inspected development tree](https://github.com/pallets/click/tree/08b803cf32ceb2ae6a772c62d5da42757a897d44)

Copy `config.example.toml` to `config.local.toml`. Fill in the API base URL and exact model ID, set the named credential **in the shell environment**, and set positive `limits.calls` and `limits.tokens` to amounts you authorize. The sample starts with zero allowance. Use your shell's secret manager or a private prompt. The adapter reads the environment directly. The optional USD cap also requires reliable input and output rates per million tokens. Read the [provider and budget details](docs/design.md) before choosing limits.

On this Windows workspace the Click clone and project environment already exist. Once Docker, Compose and the provider settings above are ready, continue the saved run from PowerShell.

```powershell
.\.venv\Scripts\codefoundry.exe resume --run evidence\click-8.5.1 --config config.local.toml
```

Use a fresh output directory when generating a new set of tasks.

```sh
uv run --locked --group harbor codefoundry generate --repo .local/click --commit 8.5.1 --count 5 --config config.local.toml --out runs/click-five
uv run --locked --group harbor codefoundry report --run runs/click-five
```

Verified packages appear under `runs/click-five/export/task-001/` through `task-005/` as they qualify. Read `report.html` alongside `report.json` for the accepted count and outstanding work. Each accepted solution independently applies to the same Git hash. Individual candidates, rejected attempts and raw Harbor jobs remain in the run directory.

## Inspect, validate and resume

```sh
uv run --group harbor codefoundry analyze --repo .local/click --commit 8.5.1 --out runs/baseline-only --verify-baseline
uv run --group harbor codefoundry validate --task runs/click-five/export/task-001 --out runs/standalone-check
uv run --group harbor codefoundry validate --run runs/click-five
uv run --group harbor codefoundry resume --run runs/click-five
uv run --group harbor codefoundry resume --run runs/click-five --config config.local.toml
uv run --group harbor codefoundry doctor --json runs/doctor.json
```

Use a fresh output directory for each generation. Resume checks the response ledger, the reviewed package, its assessment and the raw trial evidence. It reruns a damaged trial phase and can reuse intact phases. If a completed model response is lost, resume asks for the saved response before issuing any replacement request. The report refresh checks the baseline and each trial's package checksum and reward, and archives exports whose evidence has changed. The optional configuration argument records an operator intervention. A provider change after the first request requires a fresh run.

| Exit | Meaning |
| --- | --- |
| 0 | Command succeeded. For generation and validation, the requested proof is complete. A report can successfully describe an incomplete run. |
| 2 | Input, configuration or invocation error. |
| 3 | Missing prerequisite, provider access or run allowance. |
| 4 | Validation or candidate selection did not produce the requested accepted set. |

## Evidence and submission materials

- [Architecture, workflow and validation design](docs/design.md)
- [Execution record, limitations and failure analysis](docs/submission.md)
- [Demo walkthrough and recording checklist](docs/demo.md)
- [Factory tests and fixture repository](tests/) · [JUnit results](evidence/factory-tests.xml)
- [Python package](src/codefoundry/) · [Sample configuration](config.example.toml) · [Pinned environment](uv.lock)
