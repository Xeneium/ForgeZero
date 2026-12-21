# Audit coverage

**Partial audit.** Examined repository inventory, Git status, pyproject.toml, .gitignore, Dockerfile, selected agent runtime, BAND events and credentials, inference budgets, rehearsal coordinator, Git tools, service verifier, release roles, and relevant tests. A limited local pattern scan covered src, scripts, docs, tests, docker, selected .forgezero reports and staging; binaries, files over 2 MB, the virtual environment and other ignored state were excluded. `.env` existence was checked without disclosing values. No Git HEAD exists, so commit history was unavailable.

Commands included `git status`, `git rev-parse --verify HEAD`, `rg` searches, targeted file reads, a local redacted Python pattern scan, tool-version checks, and `python -m pytest tests/test_sandbox.py tests/test_band_events_and_bridge.py tests/test_agents_mandates_permissions.py tests/test_groq_budget.py -q --basetemp=.pytest_tmp/security_audit`. Tests: 47 passed, 2 skipped due to link-creation restrictions. Semgrep failed to start due to OpenTelemetry import failure. Gitleaks and Trivy were detected but full scans were not run.

Unverified: full recursive manual inspection and independent second pass; all ignored state, `.env` content, ACLs, binaries and images; deployed infrastructure; external service authorization; current CVEs; complete endpoint methods; CI and GitHub protections; all requested categories; live build egress; credential validity; and full SAST/SCA scans. No production testing or source upload occurred. No application code was modified.

