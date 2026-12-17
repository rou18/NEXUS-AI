# NEXUS AI

> **PROJECT STATUS: DEVELOPMENT FROZEN**  
> **RELEASE STATUS: PUBLIC ALPHA**  
> **MAINTENANCE STATUS: COMMUNITY DRIVEN**  
> **OWNER DEVELOPMENT: SUSPENDED**  
> **EXTRA COST: 0 KRW**  
> **Experimental alpha. Not approved for production use.**

NEXUS AI is a local-first, experimental multi-agent workbench. It combines a web task board, a 2D pixel-art virtual office, a fixed 37-profile logical organization, local LLM execution through Ollama, isolated QA/validation helpers, a Discord integration layer, and backup/recovery tooling.

Development of new features stopped indefinitely on **2026-12-17 (KST)**. The audited public alpha is published at <https://github.com/rou18/NEXUS-AI> under the MIT License. Do not treat this repository as a finished or production-ready product.

## Current status

- **Overall RC-01:** FAILED
- **Limited RC-01:** PARTIAL
- **User acceptance test candidate:** READY (pre-UAT snapshot)
- **Production approval:** NOT GRANTED
- **Active teams:** 0
- **Public-alpha regression (2026-12-17, extracted public tree):** Python 1285 passed, 0 failed, 11 skipped, 176 subtests; Node 73 passed, 0 failed. The internal development snapshot before asset exclusions passed 1458 Python tests. These results are local snapshot evidence, not a guarantee for every environment.
- **Not run:** 24-hour unattended operation, real Ubuntu deployment, real external posting/upload, real trading, real model-failure injection, and a paid-cloud run.

The full development status and team limitations are in [DEVELOPMENT_STATUS.md](DEVELOPMENT_STATUS.md) and [KNOWN_ISSUES.md](KNOWN_ISSUES.md).

## Main capabilities

- **Task board:** local SQLite web board with task status, priority, team views, execution history, result downloads, rework/cancel APIs, and tamper checks.
- **Pixel HQ:** a seven-floor virtual office with 37 logical profiles (1 head, 6 team leads, 30 members) across six specialty teams. Character sprite images are not included in this public alpha because their redistribution rights were not confirmed; the private archive keeps them.
- **Local AI execution:** Ollama-based planning, content, code, and review paths. No paid cloud fallback is enabled by default.
- **Specialty workflows:** video (T1), application development (T2), blog writing (T3), QA (T4), research and development (T5), and paper-only investment analysis (T6).
- **Safety and recovery:** approval gates, idempotency keys, SQLite persistence, lease/fencing recovery, backup/verify/restore helpers, result hashes, and isolated execution checks.
- **Integrations:** Discord configuration/setup, bot, webhook cards, and dry-run network guards. External posting is disabled unless explicitly allowed and configured.
- **Windows and Ubuntu tooling:** Windows `.cmd` launchers plus Python service, deployment, environment, and failure-reporting helpers.

## Team status

| Team | Area | Status | What this means |
|---|---|---|---|
| T1 | Video | Conditionally usable | Technical MP4/subtitle checks can pass, but content quality needs human review and improvement. Upload is not automated. |
| T2 | Application development | Disabled | Repeated verification failure (52/64), unresolved structural repair, and audit findings. Production execution is blocked by a runtime gate. |
| T3 | Blog | Test only | Long-title article generation is blocked by length and duplicate-heading defects. Isolated testing only. |
| T4 | QA | Limited operation candidate | Independent review, defect rejection, rework, and cancellation flows were verified locally. Human approval is still required. |
| T5 | Research and development | Test only | Classification and review limits were verified, but applying improvement proposals to production source requires owner approval. |
| T6 | Investment | Limited operation candidate | Paper-only analysis with independent recalculation exists. Real-use defects remain and real orders are not supported. |

**No team has formal production approval.**

## Requirements

- Python 3.12+
- Git
- Optional: Node.js 20+ for frontend tests and isolated browser checks
- Optional: Ollama with local models such as `qwen3:8b` and `qwen2.5-coder:14b`
- Optional: Docker Desktop (Linux containers) for generated-code/container QA
- Optional: FFmpeg/FFprobe for video checks
- Optional: Chromium/Playwright for browser QA

The Python runtime uses the standard library only. `pytest` is optional for running the test suite.

## Quick start

From the repository root:

```bash
python -X utf8 -m nexus env-report
python -X utf8 -m nexus.task_board --port 8770
```

Open <http://127.0.0.1:8770/> in a browser. The board is bound to localhost. Stop it with `Ctrl+C` in the terminal, or check status with:

```bash
python -X utf8 -m nexus.task_board --status
```

Other entry points:

```bash
python -X utf8 -m nexus --help
python -X utf8 -m nexus doctor
python -X utf8 -m nexus.api --config config/desktop.example.json --port 8765
```

On Windows, launchers such as `Run-Pixel-Office.cmd`, `Run-Team-Office.cmd`, `Run-NEXUS.cmd`, `Start-NEXUS-API.cmd`, `Stop-NEXUS.cmd`, `Setup-Coder.cmd`, and `Setup-Development.cmd` are included. Read [INSTALLATION.md](INSTALLATION.md) before starting services or downloading models.

## Configuration and secrets

Safe example files are provided:

- `config/desktop.example.json`
- `config/nvidia.example.json`
- `config/blog-editor.example.json`
- `config/discord.example.json`
- `config/discord-profiles.example.json`
- `config/browser.example.json`
- `config/environments/desktop.example.json`
- `config/environments/master.example.json`
- `.env.example`

Copy an example to a local, ignored file such as `config/local.json` or `config/discord.json` and fill in your own values. Never commit real tokens, webhook URLs, user IDs, private keys, database files, or personal paths.

- Discord bot token: set `NEXUS_DISCORD_TOKEN` in your local environment or credential store.
- Discord guild/managers: use `config/discord.json` (ignored) and/or `NEXUS_DISCORD_GUILD`, `NEXUS_DISCORD_MANAGER_IDS`.
- NVIDIA key: use Windows Credential Manager through `Save-NVIDIA-Key.cmd` or `python -m nexus credential-set`; the optional NVIDIA path is not required.
- State, databases, workspaces, logs, and local configs are excluded by `.gitignore`.

## Tests

```bash
python -m pytest tests -q
node --test nexus/task_board_assets/*.test.mjs examples/office/*.test.mjs
```

Some tests need Docker, Chromium, a local Ollama server, or fixtures that were retained with the internal development history rather than the curated public branch. See [DEVELOPMENT_STATUS.md](DEVELOPMENT_STATUS.md).

## Known issues and limitations

This is an experimental alpha. Known defects include Discord interaction latency, incomplete Discord execution procedures, SSH tunnel recovery gaps, task classification errors, duplicate-task risk, missing assignment/step records, AAPL recognition failures, wrong team assignment for stock analysis, insufficient video/blog output quality, T2 development verification failures, and missing long-duration unattended validation, among others. See [KNOWN_ISSUES.md](KNOWN_ISSUES.md).

The public alpha also omits generated pixel-character sprites, high-resolution character source images, and two guidance cards derived from unclear-license upstream skills. See [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

## Contributing

External contributors should fork the repository and open a pull request; do not expect direct write access to the upstream repository. See [CONTRIBUTING.md](CONTRIBUTING.md), [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md), and the templates under `.github/`.

Checklist before opening a PR:

- Do not include credentials, personal data, private logs, or local database files.
- Do not add assets or third-party content without clear redistribution rights.
- Respect the design lock described in [CONTRIBUTING.md](CONTRIBUTING.md).
- Report security issues privately as described in [SECURITY.md](SECURITY.md).

## Security

Please report vulnerabilities through GitHub private vulnerability reporting/security advisories. Do not open a public issue containing secrets or exploit details. See [SECURITY.md](SECURITY.md).

## Project documents

- [README.ko.md](README.ko.md) — Korean README
- [ARCHITECTURE.md](ARCHITECTURE.md) — system design
- [INSTALLATION.md](INSTALLATION.md) — setup and run guide
- [DEVELOPMENT_STATUS.md](DEVELOPMENT_STATUS.md) — verified status through Sprint 57
- [KNOWN_ISSUES.md](KNOWN_ISSUES.md) — confirmed defects and estimated causes
- [CHANGELOG.md](CHANGELOG.md) — development summary
- [ROADMAP.md](ROADMAP.md) — freeze policy and community direction
- [PROJECT_FREEZE.md](PROJECT_FREEZE.md) — freeze terms and preserved scope
- [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) — license, attribution, and excluded-asset notices

## License

NEXUS AI is released under the **MIT License**. Copyright (c) 2026 rou18. See [LICENSE](LICENSE) for the full license text and [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) for third-party attributions and excluded assets.

Public repository: <https://github.com/rou18/NEXUS-AI>
