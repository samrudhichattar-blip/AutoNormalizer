# AutoNormalizer

**AutoNormalizer** is a local web-based DBMS learning and schema-design tool. It takes a CSV dataset, helps users inspect data quality and functional dependencies, calculates candidate keys, performs relational normalization, verifies decompositions, and exports normalized tables and SQL.

The core normalization engine is deterministic Python. The Copilot has an **offline, dataset-aware mode** and can optionally use a server-configured AI provider for natural-language explanations. AI is not required for profiling, normalization, or verification.

## Features

- **CSV profiling:** row and column counts, data types, empty cells, duplicate rows, and data preview.
- **Functional dependencies:** evidence-based FD suggestions, conflict examples, and manual FD entry/review.
- **Candidate keys:** attribute-closure-based key analysis.
- **Normalization:** guided 1NF, 2NF, 3NF, and BCNF workflows; 4NF is a separate workflow based on multivalued dependencies (MVDs).
- **Smart normal-form status:** identifies when a relation already satisfies the selected target so it is not decomposed unnecessarily.
- **Verification:** attribute coverage, lossless-join checking, dependency preservation, candidate-key and normal-form checks, plus empirical reconstruction against the uploaded rows.
- **Schema output:** ER information, SQL DDL, normalized CSV tables, and ZIP export.
- **What-if analysis:** compare schema results after adding/removing dependencies or attributes.
- **Dataset-aware Offline Copilot:** explains selected FDs, candidate keys, detected violations, decomposition steps, lossless-join results, and dependency-preservation results using the deterministic engine.
- **Optional AI explanations:** generated wording is available when a provider key is configured; the core DBMS workflow remains independent of AI.

## Tech stack

| Layer | Technology |
|---|---|
| Frontend | HTML, CSS, JavaScript |
| Backend | Python, FastAPI |
| Data input/output | CSV, XLSX import, SQL export |
| Local persistence | SQLite for optional accounts/workspaces |
| Testing | pytest |
| Optional language model | Server-side Anthropic API integration |

## Run on Windows

### Option 1: one-click launch

1. Download or clone this repository.
2. Open the `AutoNormalizer` folder.
3. Double-click `run_demo.bat`.
4. Open `http://127.0.0.1:8000` if it does not open automatically.

The first launch creates `.venv` and installs the Python requirements.

### Option 2: run manually

Use PowerShell from the repository root:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
python -m uvicorn backend.api.demo_app:app --reload
```

Then visit `http://127.0.0.1:8000`.

### Run tests

```powershell
python -m pytest backend/tests -q
```

## Quick workflow

1. Upload a CSV file or choose a sample dataset.
2. Review the profile: columns, rows, missing values, and duplicates.
3. Open **Rules** and review the suggested functional dependencies. Confirm only dependencies that are true business rules; add missing dependencies manually.
4. Review candidate keys and attribute closures.
5. Choose the target normal form (1NF, 2NF, 3NF, or BCNF) and run normalization.
6. If the relation already satisfies the selected target, the application should report that no decomposition is needed.
7. Open **Verify** to inspect schema-level checks and empirical reconstruction.
8. Use **Schema & SQL** to inspect ER information and generated SQL, then export normalized tables.
9. Use **4NF** separately when independent multivalued dependencies exist. Review or enter the MVDs before decomposition.
10. Ask the **AI Helper** questions about the current dataset and selected rules.

## Copilot: offline first, AI optional

The Copilot's offline mode is available without an API key. It uses the current CSV, selected functional dependencies, and deterministic engine results to explain:

- selected functional dependencies and candidate keys;
- 2NF partial-dependency violations;
- 3NF transitive-dependency violations;
- BCNF determinant violations;
- generated 2NF / 3NF decompositions where supported by the engine;
- lossless-join and dependency-preservation checks;
- why a normal-form conclusion cannot be made if business-rule FDs have not been supplied.

A dependency observed in a finite CSV is evidence, not proof of a permanent business rule. Confirm the rules in the **Rules** step. The Copilot does not execute DDL or data-changing SQL.

### Optional Anthropic integration

To enable generated AI wording, configure the key in the server environment. Do not put secrets in frontend code or commit them.

PowerShell (current terminal only):

```powershell
$env:ANTHROPIC_API_KEY = "your-key"
python -m uvicorn backend.api.demo_app:app --reload
```

An optional model override can be supplied with `LLM_MODEL`. If no key is configured or the provider is unavailable, the Copilot falls back to offline guidance. Normalization and verification continue to work without AI.

## Sample datasets

The `sample_data/` folder includes:

| File | Purpose |
|---|---|
| `college_enrollments.csv` | Enrollment-style dataset for FD and schema analysis |
| `course_teacher_book.csv` | Example for independent multivalued facts / 4NF exploration |
| `first_nf_repeating_values.csv` | Demonstrates repeating values that can be expanded for 1NF |
| `online_orders_with_typo.csv` | Demonstrates an FD conflict caused by inconsistent data |

For 2NF / 3NF / BCNF testing, enter and confirm the corresponding business-rule FDs in **Rules**. For 4NF, enter or confirm MVDs in the dedicated 4NF step.

## API overview

The FastAPI application exposes the main workflow under `/plus` and supporting features under `/api`.

| Endpoint | Purpose |
|---|---|
| `POST /plus/profile` | Profile CSV and suggest functional dependencies |
| `POST /plus/analyze` | Analyze dependencies, keys, normal forms, and decompositions |
| `POST /plus/4nf` | Analyze and decompose using supplied MVDs |
| `POST /plus/verify` | Verify schema coverage, losslessness, preservation, and normal forms |
| `POST /plus/anomalies` | Return data-backed anomaly indicators |
| `POST /plus/whatif` | Compare results after hypothetical schema changes |
| `POST /plus/er` | Generate ER information and SQL DDL |
| `POST /plus/export` | Export normalized CSV tables and SQL in a ZIP |
| `POST /api/copilot` | Dataset-aware offline Copilot with optional AI wording |

Interactive API documentation is available at `http://127.0.0.1:8000/docs` while the server is running.

## Project structure

```text
AutoNormalizer/
├── backend/
│   ├── ai/          # Optional AI provider and explanation helpers
│   ├── api/         # FastAPI routes and demo application
│   ├── engine/      # FD, MVD, normalization, verification, ER and export logic
│   └── tests/       # Automated backend tests
├── frontend_demo/   # HTML, CSS and JavaScript interface
├── sample_data/     # Example CSV datasets
├── requirements.txt
├── run_demo.bat
├── .gitignore
└── README.md
```

## Design principles and limitations

- **The deterministic engine is the source of truth.** AI may explain findings but does not decide mathematical correctness.
- **FDs and MVDs are business rules.** Data-based discovery can suggest dependencies, but users must confirm them.
- **A finite sample cannot prove a universal dependency.** It can show counterexamples to a proposed FD, or provide evidence that it holds in the uploaded rows.
- **1NF and CSV:** CSV cells are treated as atomic values unless the user explicitly identifies delimiter-separated repeating-value columns.
- **4NF:** correct MVDs must be discovered or supplied; this workflow is separate from the FD-based 1NF–BCNF workflow.
- **Lossless join and empirical reconstruction are different checks.** The former uses dependencies; the latter compares joins against the uploaded sample.
- **Review generated SQL before executing it.** The application does not automatically run schema-changing SQL.
- This is an educational/local prototype, not a production-hosted multi-tenant database service. Do not upload confidential data to an untrusted deployment.

## Contributing

1. Create a branch for your change.
2. Keep normalization logic in `backend/engine/`; keep HTTP wiring in `backend/api/`.
3. Add or update pytest tests for algorithmic changes.
4. Run `python -m pytest backend/tests -q` before submitting a pull request.
5. Never commit `.env` files, API keys, local databases, virtual environments, or uploaded private datasets.

## License

No license has been specified yet. Until a license is added, the repository should be treated as “all rights reserved” by default.
