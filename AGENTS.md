# PortWatch development

Work on a focused branch from current main. Check related open issues and PRs before starting. Prioritize bugs by impact (P1, then P2, then P3). Use Fixes #N for fully delivered issues and Refs #N when acceptance criteria remain. Record tests, compatibility impacts and proposed release notes in the PR.

## Integration and versioning

One integration coordinator owns merges, VERSION, CHANGELOG.md and README.md. Workers hand off an exact commit SHA and leave release metadata to the coordinator. Integrate one change set at a time against the latest main. Recheck the version, diff and CI if either head changes.

VERSION is the canonical plain X.Y.Z value. The service and dashboard read it at runtime. Start at 1.0.0 and keep major 1 until the maintainer explicitly approves a major change. Increment PATCH once for an incremental fix, UI, installation or documentation integration. Increment MINOR once and reset PATCH to zero for a substantial compatible feature. Never reuse a merged version.

Prepend a numbered changelog entry with the canonical PR link and preserve existing entries verbatim. Put [vX.Y.Z] in the integration commit, final PR title and merge subject. Keep the README focused on operation. Tags and image publication are separate maintainer decisions.

## Verification

Run python -m unittest -v, python tools/check_version.py and a Docker Compose build. For a PR run python tools/check_version.py --base <latest-main-sha> --pr <number>. Merge after checks pass for the final head and verify the resulting version and linked issue closure.

Keep dry-run enabled in examples. Use simulated controllers in tests. Preserve TLS verification, explicit site/switch/port mapping, and the durable reservation before sending a power-cycle request. Keep monitoring and PoE controls read-only in the dashboard. Authenticate TLS configuration changes. Preserve the dashboard design, with a graphite background, neutral controls, restrained blue hardware accents and visible text for status. Keep credentials and local state out of commits.
