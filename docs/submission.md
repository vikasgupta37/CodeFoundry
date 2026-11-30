# Submission record

**30 November 2026 · Incomplete · 0 of 5 accepted**

The CLI is implemented and the factory's offline checks ran on Windows with Python 3.12.14. The public Click clone was analyzed at release 8.5.1. The run prepared a portable Git snapshot and stopped before the clean Docker build. No proposals were requested, no paid calls were made and no feature package qualified for export. [HTML report](../evidence/click-8.5.1/report.html) · [JSON report](../evidence/click-8.5.1/report.json)

| Gate | Recorded outcome |
| --- | --- |
| Stable release selection | Highest stable tag in the clone, 8.5.1 at `cf19179e8e2fd54c601378cec9e0d21bb12b6fb1`. The package declares BSD-3-Clause. |
| Development snapshot | `origin/main` resolved to `08b803cf32ceb2ae6a772c62d5da42757a897d44`. Candidate-specific novelty assessment awaits generation. |
| Repository inventory | 17 Python implementation modules, 38 documentation files and 59 test-tree Python files inspected or indexed. These file counts do not represent collected pytest cases. |
| Git snapshot | Five fresh checkouts restored the same commit and tree with clean indexes and worktrees. All five contained exactly the 202 objects required by that snapshot. |
| Harbor compatibility and isolation | Installed Harbor 0.25.0 matched 11 release source files. Its task loader accepted the fixture package. The checked release uses the environment directory as build context, stages the reference solution for the oracle, and uploads hidden tests after solving. Runtime isolation awaits Docker. |
| Factory checks | 70 tests passed. The Docker and Harbor integration test was skipped. The locked environment synced and all factory sources and container scripts in the built wheel matched the workspace. |
| Development setup | A fresh environment using the README instructions without Harbor installed passed 66 tests. Four Harbor-dependent tests skipped, and the Docker test was deselected by the documented command. |
| Reward calculation | Real pytest runs on hand-authored unit fixtures produced 0.0 and 1.0 with the fixture regression passing in both runs. Actual Click rewards and regression counts await containers. |
| Clean Click wheel build and upstream regression inventory | Pending Linux Docker and Compose. |
| Live candidate generation, nop, oracle and mutation trials | Pending infrastructure and user-configured model access and limits. |
| Video | Walkthrough script and recording checklist prepared. No recording exists. |

## Evidence index

- [Repository analysis and Git commands](../evidence/click-8.5.1/analysis.json)
- [Snapshot checksum and Git verification commands](../evidence/click-8.5.1/baseline/pack.json)
- [Prerequisite checks](../evidence/doctor.json)
- [Installed Harbor and tagged-source comparison](../evidence/harbor-contract.json)
- [Individual factory test results](../evidence/factory-tests.xml)
- [Executed commands, exit codes and wheel checksum](../evidence/local-checks.json)
- [Resumable run state](../evidence/click-8.5.1/run.json)
- [Demo walkthrough](demo.md)

## Failure analysis

The Docker executable and Compose plugin were unavailable to the command environment. Harbor itself installed successfully in the project virtual environment. This prevented the baseline build, full regression inventory and independent container trials. The sample configuration also has an empty endpoint and model and zero authorized calls and tokens. These are independent prerequisites. The evidence manager blocks live generation until the clean baseline passes.

The review found that differently described proposals could reuse the same implementation. Acceptance now compares the edited Python syntax and file hashes against all accepted features. A local HTTP responder exercised the production transport with two fixture Git revisions. Changes to the public API reached planning, and the repeated request reused its saved response. The recorded Click run has no generated proposals to assess for diversity.

Trial results now have to match the actual staged package, agent and trial. Baseline verification checks the clean tree, Click import and absence of private assets. The verifier rejects malformed pytest phase data and checks that baseline assertions fail for the reviewed reason. Resume revalidates individual trial phases, preserves completed paid responses, and freezes new requests on a reported token overrun. The report rechecks the review and validation evidence before counting an export.

## Models, tools and interventions

- Codex implemented and checked the factory. The factory used no live generation model in the recorded run. Test inputs and scripted adapter responses were hand-authored fixtures. No autonomous subagents were used.
- Git, Click's public repository, its test suite and its BSD-3-Clause license supply the source baseline. Pydantic validates model payloads. Flit builds the Python packages, pytest runs tests, uv locks dependencies, and Harbor supplies the Docker job lifecycle, nop and oracle agents, verifier transfer and scoring protocol.
- The implementation selected Click 8.5.1, Harbor 0.25.0, a digest-pinned Linux Python 3.12 image, a shared verifier and one traced mutation per generated feature. Generation is currently limited to edits in existing Click Python source files and self-contained tasks with observable offline behavior.
- Setup downloaded the public repositories, Python dependencies and artifact metadata. The local checkout and virtual environment are excluded from version control. No Docker installation, WSL change, live API charge, publication or push occurred.

## Completing acceptance

With a Linux Docker daemon and Compose v2 available, run the README setup and `doctor` commands. Configure the chosen endpoint, model, credential environment variable and usage limits. The existing run can resume on this machine with `codefoundry resume --run evidence/click-8.5.1 --config config.local.toml`. A fresh checkout can use the complete `generate` command in the README. An upstream main that has moved requires fetching current refs and starting a new novelty assessment. The final report must show five verified exports with the per-task Harbor and mutation evidence before submission. [Setup and usage](../README.md)
