# Handoff: Connect vulnerability report artifact

Branch `feat/vulnerability-artifact` (worktree `.worktrees/feat/vulnerability-artifact`), based on `origin/main` at `2495291a`. Not pushed. No PR, no linked issue yet.

Related:

- https://github.com/posit-dev/platform-team/issues/518
- https://github.com/posit-dev/connect/issues/49014
- https://github.com/posit-dev/images-shared/pull/887 (earlier exporter draft; inline Python in the workflow, superseded by this branch)
- https://github.com/posit-dev/images-connect/pull/208 (consumer draft, not yet checked against this contract)
- Research and fixture source: branch `research/connect-release-vulnerability-feedback`, `.agents/plans/connect-vulnerability-artifact-handoff.md`

## What this branch does

Each native build job writes one sanitized JSON vulnerability report per `{image, version, platform}` and uploads it as a GitHub Artifact. The report is built from the Trivy SARIF and Wiz JSON that the existing scan steps already write. Raw reports are never uploaded.

| Commit | Change |
| --- | --- |
| `0bb5d21d` | Synthetic fixtures in `posit-bakery/test/testdata/vulnerability_report/` |
| `b35c3a23` | Contract tests, `posit-bakery/test/test_vulnerability_report.py` |
| `50980eed` | CLI tests and workflow-structure tests |
| `e80d3679` | `posit_bakery/vulnerability_report.py`, `bakery ci vulnerability-report`, workflow steps, `CI.md` line |
| `3cc084e7` | Review fixes: package names with `/`, shared Trivy severity helper, non-blocking report step |
| `adf3dd97` | Trivy findings only from rules tagged `vulnerability`; unexpected shapes are `invalid` |

## Contract (schema v1)

`build_vulnerability_report(metadata_file, results_dir, scan_outcomes) -> dict`; CLI:

```sh
bakery ci vulnerability-report METADATA_FILE --context PATH --output PATH \
  [--scan-outcome trivy=OUTCOME] [--scan-outcome wizcli=OUTCOME]
```

```text
{"schema_version": 1,
 "targets": [{"uid", "digest", "platform",
   "scans": {
     "trivy":  {"outcome", "errors", "findings"},
     "wizcli": {"outcome", "state", "verdict", "errors", "findings", "package_summaries"}}}]}
```

- `outcome`: `complete` | `failed` | `skipped` | `missing` | `invalid`. Only `complete` with no findings and no summaries is clean.
- `findings`: one row per occurrence (`id`, `severity`, `package`, `installed_version`, `fixed_version`). Not deduplicated; scanners are never joined on CVE ID.
- Wiz `package_summaries` are kept separate from findings and never counted as findings.
- Digest and platform come only from build metadata. Report files are matched by target uid at `results/<tool>/*/<uid>.<ext>`.
- Values are projected from validated fields. Errors carry JSON paths only, never values. No message text, locations, file paths, report URLs, identities, secrets, or SBOMs are copied.
- The command reports; it does not gate. Exit 1 only when metadata is missing/invalid or a target has no valid digest.

## Decisions

- **One JSON artifact, no SARIF output.** SARIF stays an input. Revisit only if a named consumer needs SARIF.
- **Trivy allowlist.** Only `vulnerability`-tagged rules produce findings; `secret`, `misconfiguration`, `license` are excluded. A result whose rule is missing or untagged makes the Trivy outcome `invalid` instead of guessing a severity. Bakery's own Trivy table (`trivy/report.py`) counts every result, including secrets; that difference is intentional and out of scope here.
- **Trivy package fields are always null.** SARIF has package name and version only in free text, which is discarded. Switch to Trivy JSON input if Connect issues need package names from Trivy.
- **Wiz SARIF is ignored.** Bakery writes Wiz JSON; `.sarif` files in `results/wizcli/` are skipped to avoid double counting.
- **Report step is non-blocking.** `continue-on-error: true`; the upload runs only when the report step's `outcome` is `success`. An exporter failure is visible on its step but does not block publishing.
- **Non-latest versions show Wiz as `missing`.** Production scans only `--latest` by design. A `skipped` label for those versions is deferred until a consumer reads non-latest artifacts; the workflow cannot tell which version is latest without a new Bakery query.
- **Malformed rows.** A bad Wiz severity count drops that summary; a bad `osPackages[].version` drops that package's findings. Either sets the Wiz outcome to `invalid`.
- **Digest format is strict:** `^sha256:[0-9a-f]{64}$`.

## Verification (at `adf3dd97`)

- `uv run pytest test/ -n auto -m "not slow and not image_build and not container"`: 2608 passed, 2 skipped.
- ruff check/format clean. actionlint and zizmor pass through pre-commit.
- Against the Bakery plugin fixtures: Wiz `scan_result.json` gives `complete` with 63 summaries. Trivy `scan_result.sarif` (hand-written edge cases, not real Trivy output) gives `invalid` with 1 CRITICAL finding kept and 3 path-only errors.
- Not run: a real CI build, a real Trivy SARIF from a current Trivy release, slow or image-build tests.

## Open items

1. Check images-connect #208 against this contract: which fields its issue summary uses, and what makes a Connect issue `blocking`.
2. Confirm which identifiers (package names, versions, CVE IDs) are acceptable for the artifact's audience.
3. Check whether CI runs Wiz with flags that fill `result.libraries`. Detailed Wiz findings are read only from `result.osPackages`, so library CVEs (Go, npm) may appear only in `package_summaries`.
4. Run the exporter on a real Trivy SARIF from CI and confirm every vulnerability rule carries the `vulnerability` tag.
5. Find or create the tracking issue (likely platform-team #518), then open a PR. Decide whether to close #887.
6. pi-lens reported three Pyright errors in `posit_bakery/cli/ci.py` (lines 293, 556, 641), outside the new command. Not investigated.
7. Temporary worktrees from the test-writing subagents are still on disk; clean up with `git worktree list` / `git worktree remove`.
