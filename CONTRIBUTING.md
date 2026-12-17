# Contributing to NEXUS AI

Thank you for your interest in NEXUS AI. The project is currently in **development freeze** and is an **experimental alpha**, not a production system. Please read this guide before opening an issue or pull request.

## Project status and contribution scope

- New feature development is **paused indefinitely** (effective 2026-12-17).
- Community reports, documentation fixes, test improvements, security reports, and focused maintenance proposals are welcome for review.
- Do not expect immediate review or acceptance. The project owner and maintainers decide whether a change fits the freeze policy.
- Do not change product behavior, UI, assets, or architecture without prior discussion and approval.

## How to contribute

1. Check existing issues and pull requests first.
2. For a bug, documentation issue, or proposal, open an issue using the templates in `.github/ISSUE_TEMPLATE/`.
3. For a code or documentation change, fork the repository and create a topic branch in your fork:
   - `docs/<short-description>`
   - `test/<short-description>`
   - `fix/<short-description>` (only when the owner has approved work during the freeze)
4. Make a small, focused change. Do not mix unrelated edits.
5. Run the smallest relevant checks. For Python changes, run the affected tests. For frontend changes, run the relevant Node tests.
6. Open a pull request using the template. Describe what changed, why, how you checked it, and what you could not check.
7. Do not request or expect direct write access to the upstream repository.

## Issue labels

Recommended labels for the repository:

`good first issue`, `help wanted`, `bug`, `documentation`, `security`, `infrastructure`, `discord`, `local-ai`, `pixel-hq`, `engine`, `testing`

Use the closest matching labels in templates. Maintainers may adjust labels during triage.

## Design lock (important)

UI, character art, Pixel HQ scenes, maps, furniture, sprites, colors, layout, animation, and related source/generator/rendering code are **design-controlled**. Do not submit design changes unless the project owner has approved that specific change in advance. Visual changes in a pull request may be closed without review if they bypass this rule.

Non-visual fixes that do not alter design may be proposed, but maintainers may defer them during the freeze.

## Security and private data

- Never include real tokens, API keys, Discord webhook URLs, guild/user IDs, private keys, database files, logs with personal data, or local machine paths.
- Use placeholder IDs and example values from `config/*.example.json`.
- If you find a security issue or exposed credential, follow [SECURITY.md](SECURITY.md). Do not open a public issue with exploit details or secret values.
- Remove local state (`.nexus/`, `.nexus-temp/`, `sandbox/`) from your change set.

## Copyright, assets, and license

- NEXUS AI is released under the **MIT License** (see [LICENSE](LICENSE)).
- Do not add third-party code, images, fonts, audio, video, or other assets unless their license clearly permits redistribution and you include the required attribution and license text.
- Confirm that you have the right to contribute anything you submit. By opening a pull request, you confirm that your contribution may be distributed under the MIT License.
- AI-generated or reference-derived artwork needs provenance notes and confirmed redistribution rights. Do not copy characters or assets from other games, videos, or creators. Character sprite images excluded from the public alpha must not be re-added without prior owner approval.
- See [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) for the list of excluded assets and retained third-party attributions.

## Checks

Run what applies to your change:

```bash
python -m pytest tests -q
node --test nexus/task_board_assets/*.test.mjs examples/office/*.test.mjs
python -X utf8 -m nexus env-report
```

Some tests require Docker, Chromium, Ollama, or private internal fixtures and may be excluded from the curated public branch. State clearly which checks you ran and which you could not run.

## Code and commit style

- Use clear, focused commits.
- Keep Python code compatible with Python 3.12 and the standard library unless a dependency is already part of the project and approved.
- Preserve existing safety gates (`T2 DISABLED`, `T3/T5 TEST_ONLY`), approval hash checks, and secret-redaction behavior unless the owner explicitly approves a change.
- Keep user-facing claims honest. Do not describe untested behavior as working or production-ready.

## Community conduct

Participation is covered by [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md).

## Questions

Use GitHub issues for non-sensitive questions. For security or private data, use the private reporting process in [SECURITY.md](SECURITY.md).
