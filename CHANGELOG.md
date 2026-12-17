# Changelog

All notable changes to NEXUS AI are recorded here. NEXUS AI is an experimental alpha; version `0.1.0` is the package identifier in `nexus/__init__.py`. No production release has been approved.

## Public Alpha Release — 2026-12-17 (KST)

- Published the audited curated source to the new public repository `https://github.com/rou18/NEXUS-AI` (`main`, single commit without private development history) under the **MIT License**.
- Added `LICENSE` and finalized `THIRD_PARTY_NOTICES.md`; the existing `rou18/AI-Ag` repository remains private and unchanged.
- Excluded assets with unconfirmed redistribution rights from the public alpha: generated pixel-character sprite PNGs, high-resolution character art source, two guidance cards derived from unclear-license upstream skills, and tests that require the excluded character images. Preserved them in the private repository and local backup.
- Enabled GitHub Issues, Discussions, forking, and pull requests; added labels and verified templates and documentation.
- Verified the public repository branches and Git objects for secrets, personal data, and excluded files, then made the new repository public and checked unauthenticated access and clone.

## Unreleased — Development Freeze (2026-12-17)

- Declared indefinite freeze of new feature development, existing feature improvements, bug fixes, and design changes.
- Recorded project status: `DEVELOPMENT FROZEN`, operation status: `SUSPENDED`, community status: `OPEN SOURCE TRANSITION`.
- Stopped the NEXUS test board server and NEXUS automated monitor/tunnel processes while preserving shared Ollama and unrelated services.
- Backed up databases, results, local configs, uncommitted work, and all Git refs locally (ignored backup directory).
- Completed worktree and full local Git object security audit; no real API token, private key, or Discord bot token was found in reachable history. Local Discord webhook tokens were present only in an untracked ignored local config and were not found in history.
- Added safe example configs, community templates, license/asset review notes, and public-facing documentation.
- Preserved T2 `DISABLED`, T3/T5 `TEST_ONLY`, and T1/T4/T6 limitations without changing product behavior.
- Prepared a curated orphan public branch for owner review; later released as the public alpha in the new repository (see the Public Alpha Release section above).

## Sprint 57 — Final Pre-UAT / Release Freeze (2026-12-17)

- Re-verified reused Sprint 56 evidence: existing evidence files unchanged, core source files unchanged since Sprint 56.
- Python regression: 1458 passed, 0 failed, 11 skipped, 176 subtests (about 189 seconds); Node: 73 passed, 0 failed.
- Runtime safety: 25 items passed. T2 is disabled; T3 and T5 are test-only; API/head-of-office bypass attempts are blocked.
- T4 QA: normal review, defect rejection, rework revision, cancellation, and browser verification with four-file hash checks passed locally.
- T6 investment: AAPL 502-point paper backtest, metrics, independent recalculation 15/15, no real orders.
- T1 video: conditional technical pass on 49.664-second MP4 with subtitles and QA 7/7; human review required; no upload.
- T2/T3 remain failed/restricted: T2 52/64 disabled; T3 long-title and duplicate-heading defects test-only.
- Collaboration B and C passed; collaboration A remained partial.
- Browser E2E: 18 checks passed; user flow marked partial because UI buttons and detailed block reasons were missing (design-locked).
- Recovery checks: 9/9 passed in an isolated copy.
- UAT environment prepared on an isolated empty board; no production approval granted (`NOT_GRANTED`, active teams 0).

## Earlier development milestones (2026-11 to 2026-12)

### December 2026 — NEXUS 2.0 alpha work

- Added a working pixel office task board and 7-floor virtual tower with 37 fixed profiles and six team rooms.
- Connected board tasks to the existing execution engine with idempotency, result hashes, human approval, cancellation, and rework/reinspection flows.
- Added local Ollama-first model routing, node concurrency, GPU wait accounting, and optional failover policy.
- Expanded T1–T6 specialty workflows: video draft generation and checks, application generation and container QA, blog drafts, independent QA, research classification, and paper-only investment analysis.
- Added Discord setup, bot, gateway, REST, webhook card, and employee-profile helpers with access policy and dry-run guards.
- Added backup/restore/verify, deploy staging/rollback helpers, failure recovery, lease/fencing, and runtime safety gates.
- Added fixed asset build scripts for pixel characters, pets, props, maps, and UI icons; documented asset provenance.
- Expanded regression and browser checks; evidence and sprint handoffs were stored locally.

### November 2026 — Phase 1 core

- Built the local-first execution core: goal intake, planning, worker, deterministic validation, critic review, approval gates, checkpoint/rollback, and SQLite state.
- Added bounded workspace writes, mock mode for offline tests, optional NVIDIA free-tier path, and Windows credential storage.
- Added Chinese/Korean/English path handling, environment reports, Docker isolation helpers, and initial team office.
- Added reviewed guidance cards derived from upstream skill concepts; upstream scripts are not executed at runtime.

Earlier experiments and handoff documents remain in the private development history and local backup. They are not all included in the curated public branch because they contain internal paths, identifiers, or evidence.
