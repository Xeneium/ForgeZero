# Remediation plan

## P0
- Revoke and replace the previously exposed BAND user key and review other credentials and room exports.

## P1
- Isolate untrusted Docker builds and restrict build-time egress (FZ-01).
- Bind handoffs to the expected task, sender, correlation and exact commit (FZ-03).

## P2
- Bound queues, inference reservations and Git archive size (FZ-02, FZ-04, FZ-06).
- Protect credential storage and minimize provider-bound data (FZ-05, FZ-07).
- Require complete dependency evidence before release (FZ-08).

## P3
- Complete current SCA, CI review, incident-response procedures and independent penetration testing. Add regression tests for each remediated boundary.

