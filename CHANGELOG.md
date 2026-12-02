# Changelog

## 2026-12-02 — Dataset-aware Copilot and workflow update

- Added an offline Copilot flow that consumes the current CSV and user-selected functional dependencies.
- Copilot explanations now include deterministic candidate-key, normal-form, violation, decomposition, lossless-join, and dependency-preservation findings where supported.
- Added regression tests for 2NF partial dependencies, 3NF transitive dependencies, and missing-FD handling.
- Kept optional AI wording separate from the deterministic normalization engine.
- Updated documentation for the current workflow, limitations, setup, and API endpoints.
