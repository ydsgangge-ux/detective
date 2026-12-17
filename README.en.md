# Detective · Case Analysis Board

**Evidence before story · Every hypothesis can be falsified**

[中文 README](README.md)

Detective is an open-source, multi-agent analysis and collaborative decision system. It is not a single prompt with a single answer: it turns raw material into verifiable evidence, assigns specialist roles to analyze independently, makes them challenge and refine each other's judgments, and lets a lead analyst maintain a living **lead thesis** that can be challenged by follow-up questions, revised, and versioned.

It works for **investigative case analysis and reasoning reviews**, and also for **marriage/fraud risk screening, education decisions, business trade-offs, contract disputes, and everyday trade-offs**.

![Roundtable chat](docs/screenshots/01-roundtable-chat.png)

## Screenshots

| 3D expert roundtable | Hypothesis matrix (ACH) |
| --- | --- |
| ![3D table view](docs/screenshots/02-table-view.png) | ![Hypothesis matrix](docs/screenshots/03-board-matrix.png) |

| Report versions & regenerate with follow-ups |
| --- |
| ![Report versions](docs/screenshots/04-report-versions.png) |

## Why Detective

- **Single LLMs hallucinate confidently.** Detective separates verified facts, inferences, and open items; important claims must cite an `evidence_id`.
- **Multi-agent chat often turns into role-play.** Every specialist has method steps, output constraints, and a checklist, and must pass quality gates and lead scrutiny.
- **"Summary" reports repeat everyone's speeches.** The lead analyst owns a **lead thesis** and explicitly adopts or rejects expert input with reasons. Later user follow-ups keep revising it.
- **Complex pipelines slow down simple questions.** The system classifies each request as **Light Consulting / Standard Analysis / Deep Investigation**. Everyday questions only involve two general specialists instead of being forced through forensic, prosecution, and defense roles.
- **Answers are not one-shot.** After a run finishes you can `@role` or `@everyone`, and regenerate a new report version that incorporates follow-ups while keeping older versions intact.

## Use Cases

| Scenario | Examples | Recommended squad |
| --- | --- | --- |
| Everyday decisions | Should my child take tutoring? Is opening a noodle shop in Chengdu a good idea? | General Risk Advisor + General QMS Assessor (Light Consulting) |
| Risk screening & stop-loss | What are the red flags before paying a bride price? Risks before an investment or partnership? | General Risk Advisor (lead) + domain specialists + Evidence Analyst |
| Disputes & process review | Should the bride price be returned? Contract disputes, service/process improvement | General QMS Assessor + Risk Advisor + legal/financial roles |
| Criminal investigation & reasoning review | Missing persons, serial crimes, hostage incidents, fraud, statement credibility | Lead Investigator + Behavioral Profiler / Forensic Pathologist / Timeline / Evidence / Geo / Telecom specialists |
| Research & writing support | Cross-checking documents, interview transcripts, timeline validation | Specialists triggered by the material types |

## How It Works

1. **Question & materials** — create a case, enter the question, and upload text, Markdown, PDF, or DOCX files. Originals, hashes, and reliability grades are preserved.
2. **Triage & squad recommendation** — the system classifies the problem type and recommends a lead role, a specialist squad, and the reasons behind the selection. You can accept the recommendation or override it.
3. **Web research librarian (optional)** — in Light/Standard mode with credentials configured, the system searches public sources (policies, local costs, industry data, risk cases), prioritizes authoritative results, fetches full text, and stores research notes as external references.
4. **Independent analysis + roundtable** — Round 1 runs experts concurrently. Round 2 asks them to supplement, correct, or challenge the lead thesis; roles with nothing to add may skip, while the lead must speak.
5. **Living lead thesis** — the lead analyst is not a clerk who summarizes everyone. It iteratively revises its thesis and records what it adopted or rejected and why.
6. **Adversarial scrutiny**:
   - Light Consulting: the General QMS Assessor performs a single quality review of the thesis.
   - Standard/Deep: Red Team, Prosecutor View, and Defense Counsel run concurrently; the lead revises the thesis last after hearing them.
7. **Competing hypotheses & ACH matrix** — Standard/Deep runs generate at least three competing hypotheses, scored by two evaluators across **all evidence** (support / refute / neutral), preserving disagreement, weighting by diagnosticity, and producing a gap checklist.
8. **Reports & follow-ups** — outputs include an executive briefing, lead thesis, expert opinions, hypothesis matrix, red-team attacks, legal issues, gaps, and citation appendices; export to Markdown / PDF / DOCX (PDF/DOCX require human confirmation). After the run finishes you can `@role` or `@everyone`, and regenerate a new report version that incorporates follow-ups while keeping older versions.

## Specialist Role Library

Detective ships with **31 playable roles** (plus 3 abstract bases):

- **General decision & quality**: General Risk Advisor, General QMS Assessor, Logic Auditor
- **Core investigation**: Lead Investigator, Behavioral Profiler, Evidence Analyst, Timeline Analyst, Link/Relationship Analyst
- **Forensics**: Forensic Pathologist, Forensic Evidence Analyst, Forensic Psychiatrist
- **People & statements**: Interview Analyst, Witness Assessor, Statement/Emotion Analyst, Child Witness Analyst, Adolescent Risk Analyst
- **Domain specialists**: Financial Forensics Analyst, Counterparty Incentive Analyst, Telecom Analyst, Geo Analyst, Relational Communication Analyst
- **Law & challenge**: Issue Spotter, Evidence Law Officer, Prosecutor View, Defense Counsel, Red Team, Quality Controller, Gap Analyst, Hypothesis Generator, ACH Evaluator
- **Research support**: Web Research Librarian (DeepSeek Search / Fetch)

Roles are defined by `role.yaml` (structure) and locale files (copy), making them easy to add or localize.

## What the Report Contains

- **Executive briefing** — most likely account, why, what to do next, and what would overturn it;
- **Lead thesis** — versioned, with adopted/rejected expert input and reasons;
- **Web research notes** — external sources with dates, authority scores, and links;
- **Expert opinions** — full methods and conclusions;
- **Hypothesis ranking & evidence** — scores, rationales, and original quotes;
- **Red-team attacks, legal issues, gaps**;
- **Appendices** — complete scoring matrix and citation index;
- **Multiple versions** — older reports are retained for comparison, separate confirmation, and download.

## Quick Start

### Windows one-click install and start

- First run `install.bat`: it checks Python / Node.js, installs backend Python dependencies and frontend npm dependencies, and builds the frontend production bundle. All messages are plain ASCII so it works in any Windows code page.
- Then run `start.bat`: if dependencies are missing it automatically invokes `install.bat`, then starts the backend and frontend and opens the browser. `stop.bat` stops the services.

### Manual start

Requirements: Python 3.10+, Node.js 18+.

```bash
cd detective
python -m pip install -r requirements.txt
python scripts/generate_packs.py
python -m uvicorn apps.api.main:app --host 127.0.0.1 --port 8001
```

In another terminal, start the frontend dev server:

```bash
cd detective/apps/web
npm install
npm run dev
```

Open <http://127.0.0.1:5173>.

For production, build the frontend and let FastAPI serve it:

```bash
cd detective/apps/web
npm run build
```

Then open <http://127.0.0.1:8001>.

## Model & Web Search Configuration

By default every model seat runs in local `heuristic` mode, so the full workflow can be demonstrated **without any API key**. For genuine expert-grade analysis, open **Model & Role Settings** in the top-right corner and configure seats such as `seat_strong_a` and `seat_expert_mid` with an OpenAI-compatible provider, or set environment variables:

```bash
DETECTIVE_MODEL_PROVIDER=openai_compatible
DETECTIVE_MODEL_API_KEY=...
DETECTIVE_MODEL_BASE_URL=https://api.example.com/v1
DETECTIVE_MODEL_NAME=...
```

### Enable the web research librarian

The Web Research Librarian uses the DeepSeek Search / Fetch APIs. Enter a DeepSeek API key for `seat_web_search` in Settings (model: `deepseek-flash`), or set:

```bash
DEEPSEEK_API_KEY=...
# or specifically:
# DEEPSEEK_SEARCH_API_KEY=...
```

Once configured, new cases or reruns automatically determine whether web research is needed and include a "Web Research (External References)" section in the report. Without credentials this step is skipped gracefully.

### Other common environment variables

```bash
# Require X-API-Key or Authorization: Bearer for all /api requests
DETECTIVE_API_KEY=

# Allowed CORS origins (comma-separated, default *; tighten for public deployments)
DETECTIVE_CORS_ORIGINS=

# Max upload size in MB (default 20)
DETECTIVE_MAX_UPLOAD_MB=

# Optional PostgreSQL/pgvector (defaults to local SQLite)
DETECTIVE_DATABASE_URL=
```

## Verification

```bash
cd detective
python -m pytest
python scripts/check_locales.py
python -m eval.runners.run_eval
cd apps/web && npm run build
```

## Architecture

```text
detective/
├─ apps/api/            FastAPI app (cases, runs, event stream, report versions, seat settings)
├─ apps/web/            React + TypeScript + Vite UI (roundtable, 3D table, board, reports)
├─ engine/
│  ├─ ingest/           text / PDF / DOCX parsing and evidence extraction
│  ├─ deterministic/    deterministic calculations, citation checks, time conflicts
│  ├─ orchestrator/     P0–P11 state machine, squad recommendation, roundtable, lead thesis, red team/legal views
│  ├─ qc/               ACH matrix, gates, and quality checks
│  ├─ runtime/          role config, prompt building, model gateway, robust structured-output parsing
│  ├─ tools/            web research librarian (DeepSeek Search / Fetch)
│  ├─ report/           Markdown / PDF / DOCX rendering
│  ├─ legal/ i18n/ security/
├─ packs/               roles / methods / playbooks / jurisdictions / schemas
├─ config/              app.yaml, seats.yaml
├─ docs/screenshots/    README screenshots
├─ eval/                evaluation cases and runner
├─ tests/               unit and API tests
└─ storage/             SQLite database and original materials (created at runtime)
```

Tech stack: FastAPI + SQLite (optional PostgreSQL/pgvector) + React/TypeScript/Vite + Three.js. Runs stream events over SSE and support `auto` / `collab` modes with user intervention while a run is active.

## Security & Privacy

- Data stays in local `storage/` by default;
- Optional API key authentication, CORS allowlist, and model-provider allowlist;
- Per-case token budgets, run rate limits, and audit logs;
- Redaction before external model/translation calls;
- Human confirmation required before PDF/DOCX export;
- Citation verification always uses the original language text; translations are never used for citation validation.

## Current Limitations

- Outputs are investigative and decision-support aids, **not legal advice, factual findings, or institutional conclusions**; important judgments require qualified human review.
- The built-in jurisdiction rule library is structural scaffolding; legal provisions must be integrated and reviewed for your jurisdiction.
- Analysis quality depends on the configured model seats; without models the system falls back to local deterministic demo mode.
- The Web Research Librarian depends on DeepSeek Search / Fetch and requires your own API key; external information should be checked against original links and dates.
- PostgreSQL support and Docker Compose are included, but SQLite is the default and primary verified path.

## License

This project is licensed under the **Apache License 2.0**. See [LICENSE](LICENSE) for details.

---

If you find Detective useful, try it, open an issue, or share your use case. New role packs and domain methodologies are welcome.

[中文 README](README.md)
