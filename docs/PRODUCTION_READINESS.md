# ForgeZero production-readiness roadmap

Assessment: 21 December 2026. This is a prioritized engineering backlog, not a claim
that every component has been audited or that the system is production ready. Validate
each item against the deployment environment and intended users before release.

## Current baseline

ForgeZero has planning, BAND SDK transport, Groq inference, role-scoped tools, Docker
verification, repair, and packaging components. Unit and mocked integration coverage is
substantial: the most recent run passed 222 tests, with 3 skipped, using workspace-local
temporary files; Ruff lint and formatting checks passed. These checks do not establish
production reliability or isolation.

The latest live rehearsal (`reh-8d771daa`) failed before handover when an implementation
step exceeded its 2,048 output-token limit. An earlier rehearsal failed on invalid generated
Python test syntax; one bounded syntax retry has since been added, but it has not been
validated in a subsequent live run. The Docker daemon and sandbox image were available
on the host at the time of assessment. Earlier phase reports reflect historical runs and
must not be treated as current health checks.

**Release decision: not production ready.** Define a deployment environment and an owner
for each item below; obtain measurable evidence before changing that decision.

## P0 — prove the core workflow

### 1. Make a complete live run reliable

- Investigate the output-token failure in the implementation step. Distinguish per-model
  response limits from cumulative tool-loop limits; measure actual usage and configure
  bounded limits suitable for the work without removing run-wide cost and token controls.
- Exercise planning, implementation, independent verification, repair, final audit and
  handover together using real BAND, Groq, Git and Docker. Preserve failure artifacts and
  demonstrate both successful first-pass work and a real defect detected and repaired.
- Verify the new generated-test syntax retry in a live run; ensure unsafe or repeatedly
  invalid output still fails closed and all retries count toward budgets.
- **Acceptance:** repeated fresh-room runs on representative, distinct specifications
  complete without human steering; final artifacts match the verified commit, usage is
  accounted for, and failures have actionable reasons. Set and document the required
  success rate and number of runs before release.

### 2. Unify stage execution and submission output

- The official runner currently writes a successful stage snapshot into the requested
  result directory, but does not use that directory as the shared working repository;
  it cannot extend the prior stage. It rejects multiple stages and does not execute the
  `--harness-cmd` option. The separate `MultiStageRunner` exists, but integration with
  the real rehearsal workflow and official harness remains unproven.
- Implement one shared, versioned result repository, carry completed stages forward in
  order, preserve prior stage snapshots, and stop honestly on failure. Integrate harness
  execution with explicit arguments, captured reports, timeouts and exit-status handling.
- Ensure a claimed success requires an existing, independently verified artifact and a
  successful clean-environment check; never equate package checksums with completeness.
- **Acceptance:** an end-to-end integration test proves stage 2 extends stage 1 without
  mutating its snapshot; failing harness checks stop progression, and reports point to
  the actual result repository. A real isolated run confirms the same behavior.

### 3. Harden the untrusted-code boundary

- Review container construction, mounts, archive extraction, Git operations, process
  cleanup and Docker daemon access against a documented threat model. Python path checks
  and AST checks are not isolation. Treat Docker daemon access as privileged.
- Test escape and abuse cases: symlinks, traversal, secret-bearing files, network access,
  resource exhaustion, malicious dependencies, oversized output, timeout and orphaned
  processes. Choose stronger isolation such as dedicated ephemeral workers or VMs if the
  deployment's threat model requires it.
- **Acceptance:** independent security review and adversarial tests demonstrate that
  untrusted jobs cannot access host secrets or other tenants, exceed enforced limits, or
  leave persistent resources; document residual risks and supported platforms.

## P1 — operational reliability and security

### 4. Recovery, concurrency and data integrity

- Define durable run and task state transitions, ownership, idempotency keys and atomic
  checkpoints. Test process crash, restart, duplicate and out-of-order BAND messages,
  lost replies, rate limiting, partial writes and concurrent runs.
- Make cancellation and cleanup deterministic, including interrupted Docker builds and
  containers. Document whether interrupted runs resume or stop for operator review.
- **Acceptance:** fault-injection tests show no duplicate unsafe actions, corrupted state,
  leaked containers or false successful handovers; recovery behavior is documented.

### 5. Credentials, access and supply chain

- Use a managed secret store and least-privilege service identities in deployment; define
  rotation, revocation, access auditing and incident response. Confirm whether the BAND
  key mentioned as previously exposed in historical project notes was rotated; rotate it
  if exposure cannot be ruled out. Never include credentials in reports or artifacts.
- Review dependency and container image updates, lockfile reproducibility, vulnerability
  scanning, provenance, and build-time versus runtime network access. Verify ignore and
  secret-scanning rules before publication; pattern scans alone are not proof of safety.
- **Acceptance:** a clean build and artifact review contain no secrets; access and rotation
  are tested, dependencies are reviewed, and incident procedures have an owner.

### 6. Observability and cost control

- Connect structured logs to a production sink with redaction, access control and retention.
  Add run/task correlation, metrics for success, latency, repair attempts, provider errors,
  token consumption, unknown usage and cleanup failures; add actionable alerts.
- Reconcile provider usage across tool loops, retries and failures; distinguish estimates
  from invoices. Add enforceable per-run and tenant budgets and predictable behavior when
  usage is unavailable, a limit is reached, or the provider is down.
- **Acceptance:** an operator can trace a failed run without exposing prompts or secrets;
  alerts fire in rehearsed failures and billing totals reconcile within a stated tolerance.

### 7. Test and release automation

- Add CI for a clean Python 3.13 installation, lint, formatting, full unit suite, package
  build, dependency checks and controlled Docker integration tests. Explain skipped tests
  and run supported Windows/WSL2 and Linux environments as appropriate.
- Add provider contract tests and controlled end-to-end tests with dedicated accounts and
  strict budgets. Test the installed wheel and CLI, not only the source checkout.
- **Acceptance:** a clean checkout can build, install and run documented commands; required
  checks are reproducible and block release on failure. Publish a support matrix.

## P2 — production product and operations

### 8. Deployment, tenancy and service objectives

- Decide whether the product is a local CLI, hosted service, or both; define supported
  workloads, users, trust boundaries and data sensitivity before designing deployment.
- For a hosted service, implement authentication, authorization, tenant isolation, job
  quotas, encrypted storage and transport, backups, restore testing, capacity controls,
  deployment rollback and incident ownership. These are requirements to evaluate, not
  assertions that the current prototype already provides them.
- Define availability, success-rate and latency objectives, retention and deletion rules,
  operational runbooks, on-call responsibilities and a release/rollback procedure.
- **Acceptance:** a staging deployment passes load, isolation, backup/restore and disaster
  recovery exercises against the agreed objectives and has an explicit go-live sign-off.

### 9. Documentation and usability

- Replace stale phase-specific status claims and provisional organizer questions with
  dated evidence and a single authoritative status page. Clearly distinguish historical
  results, current checks, mocked tests and unsupported features.
- Document configuration, setup, supported platforms, architecture, model limitations,
  costs, troubleshooting, operator actions, artifact formats, upgrades and recovery.
- **Acceptance:** a new operator can install, run, diagnose a failed job and recover it
  from the documentation alone in a clean environment.

## Separate hackathon eligibility work

Production readiness is not the same as competition eligibility. The
[official participant guide](https://github.com/band-ai/starfield-buildathon-2026/blob/main/docs/participant-guide.md)
requires at least three distinct BAND Desktop seats, a qualifying room log and an
agent-built, independently runnable Exposure stage 1. The current SDK-agent architecture
has not been established as satisfying the Desktop-seat requirement. Set up and verify
the required seats; run the actual challenge in a fresh room and repository, export the
genuine room, run the official isolated harness and submission check, and prepare the
required public repository, presentation and video. Follow the guide's restrictions on
autonomy and stage ordering. Do not substitute a rehearsal transcript, fabricated usage,
or hand-written stage output for the required evidence.

## Suggested delivery order

1. Fix the live token-limit failure and demonstrate a complete rehearsal.
2. Integrate a single result repository and real stage/harness workflow.
3. Review and test isolation, credentials, recovery and budgets.
4. Automate release verification and deploy to staging with monitoring.
5. Run the agreed resilience and security exercises, then make a documented release decision.
