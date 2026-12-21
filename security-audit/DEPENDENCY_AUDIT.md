# Dependency audit

The project uses uv.lock, BAND SDK, Pydantic AI and Groq. The sandbox base image is digest pinned and test packages are version pinned; pip installation in the Dockerfile does not enforce package hashes. No current CVE intelligence was retrieved. Affected versions, fixes and reachable vulnerabilities remain unknown. Gitleaks and Trivy executables were present but full scans were not run. Semgrep failed to start due to an OpenTelemetry import error. `uv pip check` is a compatibility check and does not establish CVE status. Run approved SCA and image scans with current vulnerability data and assess reachability.

