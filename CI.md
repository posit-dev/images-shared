# Bakery CI

This repository provides reusable GitHub Actions workflows and composite actions that build, test, push, lint, release, and clean up Posit container images. The following repositories consume them:

- [images-connect](https://github.com/posit-dev/images-connect)
- [images-package-manager](https://github.com/posit-dev/images-package-manager)
- [images-workbench](https://github.com/posit-dev/images-workbench)
- [images-examples](https://github.com/posit-dev/images-examples)
- [images-specialized](https://github.com/posit-dev/images-specialized)

For the cross-repo dispatch chain (product repo → image repo → helm chart), see [Cross-repository workflows](./CI_CROSS_REPO_WORKFLOWS.md).

## Reference policy

| Consumer | Ref | Notes |
|---|---|---|
| Product repos and community consumers | `@v0` | Moving major alias, currently tracking `main` HEAD. Will track releases once release cadence is formalized. |
| Builds on self-hosted Posit runners | Full 40-character commit SHA | A moving tag changes what runs immediately and without a version bump to opt into, which is not an acceptable contract for Posit-hosted runners. |

The `v0` tag is advanced automatically by [`tag.yml`](.github/workflows/tag.yml) on every push to `main`.

## Reusable workflows

| Workflow | Purpose | Pushes? |
|---|---|---|
| [`bakery-build-native.yml`](#bakery-build-nativeyml) | Multi-platform build on native runners (amd64/arm64), merged with `bakery ci merge`. Primary release path. | Optional (`push: true`) |
| [`bakery-build.yml`](#bakery-buildyml) | Single-runner build using Quick Emulator (QEMU). Simpler but slower than the native variant. Use when native runners are not available. | Optional (`push: true`) |
| [`bakery-build-pr.yml`](#bakery-build-pryml) | Fork-safe pull request (PR) build. Never pushes, and skips arm64 on fork PRs. | Never |
| [`product-release.yml`](#product-releaseyml) | Run on product release dispatch. Creates or patches a bakery version and opens a release PR. | n/a |
| [`clean.yml`](#cleanyml) | Remove old cache images and dangling temporary images from GitHub Container Registry (GHCR). | n/a |
| [`hadolint.yml`](#hadolintyml) | Run hadolint against every rendered Containerfile in the repo. | n/a |

All reusable workflows pin third-party actions to a SHA with a trailing patch-version comment and follow a no-`${{ }}`-in-`run:` policy enforced by [zizmor](https://github.com/zizmorcore/zizmor).

## How consumer repos compose these workflows

### Image product repos (`images-connect`, `images-package-manager`, `images-workbench`)

Each has the same set of caller workflows:

| Caller | Trigger | Calls |
|---|---|---|
| `production.yml` | weekly cron + push to main + dispatch | `bakery-build-native.yml` (`dev-versions=exclude`, `matrix-versions=exclude`) + `clean.yml` |
| `development.yml` | daily cron + push to main + dispatch | `bakery-build-native.yml` (`dev-versions=only`) + `clean.yml` |
| `content.yml` (Posit Connect) and `session.yml` (Posit Workbench) | weekly cron + push to main + dispatch | `bakery-build-native.yml` (`matrix-versions=only`) + `clean.yml` |
| `pr.yml` | `pull_request` | `bakery-build-pr.yml` for each of production, development, and (where applicable) matrix images |
| `release.yml` | `workflow_dispatch` from the product repo via GitHub App | `product-release.yml` |

`pr.yml` also runs repo-local lint and [zizmor](https://github.com/zizmorcore/zizmor) jobs alongside the shared workflow calls.

### `images-examples`

[`images-examples`](https://github.com/posit-dev/images-examples) does not call any of the reusable workflows. It hand-rolls its CI around the [`setup-bakery`](setup-bakery) and [`setup-goss`](setup-goss) composite actions:

| Caller | Trigger | Calls |
|---|---|---|
| `bakery.yaml` | `pull_request` | Collects numbered example directories under `bakery/`, then builds and tests each example via `just --justfile bakery/Justfile`. Uses the `setup-bakery` and `setup-goss` composite actions to install the same toolchain the reusable workflows install. |
| `extending.yaml` | `pull_request` | Discovers `Containerfile*` or `Dockerfile*` under `extending/` and builds each with `docker/build-push-action`. Does not use bakery, because these examples demonstrate extending images without it. |
| `lint.yaml` | `pull_request` + push to main | Pre-commit lint job, no shared workflow or action calls. |

### `images-specialized`

[`images-specialized`](https://github.com/posit-dev/images-specialized) builds Workbench-derived images for cloud workstation services (Google Cloud Workstations and Azure ML). Each image has its own caller workflow rather than rolling up into a shared `production.yml`, and only `pr.yml` calls a shared reusable workflow:

| Caller | Trigger | Calls |
|---|---|---|
| `pr.yml` | `pull_request` | `bakery-build-pr.yml` with `cache: false`, because the images exceed the per-layer cache size limit in GHCR and registry caching silently fails. |
| `waml.yml` (Azure ML), `wgcw.yml` (Google Cloud Workstations) | weekly cron + push to main + dispatch | Hand-rolled matrix → build → test → push pipeline using the [`setup-bakery`](setup-bakery) and [`setup-goss`](setup-goss) composite actions plus direct `bakery build` and `bakery dgoss run` calls. `wgcw.yml` additionally authenticates to Google Cloud Platform (GCP) via OpenID Connect (OIDC) and uses a GCP Artifact Registry (`us-central1-docker.pkg.dev/cloud-workstations-cache`) as its build cache. Each workflow's gating `ci` job calls the [`slack-build-notify`](.github/actions/slack-build-notify) composite action to post build outcomes to Slack. |
| `release.yml` | `workflow_dispatch` | Hand-rolled version-bump workflow using the [`setup-bakery`](setup-bakery) composite action and direct `bakery update version` / `bakery create version` / `bakery remove version` calls. Does not call `product-release.yml`. |

## Cron schedule across consumer repos

The weekly and daily cron triggers in the caller workflows above are staggered so no two consumer repos start a build at the same time. The schedule itself lives in each caller workflow's `on: schedule:` block (all in UTC). This section documents the staggering scheme so future changes stay consistent.

Order (applied identically to the weekly Sunday window and the daily window): `images-package-manager` → `images-connect` → `images-workbench` → `images-specialized`.

**Hour spacing.** Each repo occupies its own hour within a window, so two repos never start a workflow in the same hour. `images-package-manager` has only one weekly workflow (`production`), which occupies its hour alone. Connect, Workbench, and Specialized each fit two workflows into their hour with minute-level spacing.

**Minute spacing within a repo's shared hour.**

- For Connect (`production` + `content`) and Workbench (`production` + `session`), `production` runs first and the matrix workflow runs half an hour later so the matrix images build against a freshly-rebuilt base.
- For `images-specialized`, `wgcw` runs first and `waml` runs half an hour later because `waml` takes significantly longer.

**Daily window.** The daily `development` workflows in Posit Package Manager (PPM), Connect, and Workbench occupy one hour each in the same repo order. The daily window starts a few hours after the weekly window ends, and the gap hours stay empty as headroom for future consumer workflows.

## `bakery-build-native.yml`

Builds, tests, and pushes images on native hardware. Each `{image, version, platform}` combination builds on its own runner and pushes to a temporary GHCR registry. A `merge` job then combines them into multi-platform manifests using `bakery ci publish` (the `bakery ci merge` alias still works), and a `readme` job pushes Docker Hub READMEs after a successful push. A `summary` job always runs last -- even if a build or the merge failed -- and merges every job's `--summary` artifact into one report on the run's Summary page. When the `upload-vulnerability-report` input is `true`, each build job also runs `bakery ci vulnerability-report` after the scans and uploads a sanitized `<uid>.sarif` file (one run each for Trivy and Wiz, vulnerability results only) as a `*-vulnerabilities` artifact with 14-day retention. A failed upload does not block publishing. The command also writes CycloneDX files (`<uid>.wiz.cdx.json`, `<uid>.trivy.cdx.json`), but the workflows do not upload them. Artifacts in a public repository are visible to anyone signed in to GitHub.

### Inputs

| Input | Required | Default | Description |
|---|---|---|---|
| `version` | No | `v0` | Bakery version to install (release tag or branch). |
| `context` | No | `.` | Path to the bakery context (project root). |
| `dev-versions` | No | `exclude` | Dev version filter. One of `include`, `exclude`, `only`. |
| `matrix-versions` | No | `exclude` | Matrix version filter (e.g., R × Python content or session images). One of `include`, `exclude`, `only`. |
| `recent` | No | `0` | Build only the N most recent release versions of each image. `0` means all. To build all versions from a dispatch input, set `recent: ${{ fromJSON(inputs.all-versions && '0' \|\| '3') }}` (a bare `inputs.all-versions && 0 \|\| 3` evaluates to 3 because `0` is falsy). |
| `image-version` | No | `""` | Filter to a specific image version. Bakery strips a leading `v` automatically. |
| `dev-channel` | No | `""` | Filter dev versions to a specific release channel (e.g., `daily`, `preview`). |
| `dev-stream` | No | `""` | Deprecated: use `dev-channel` instead. |
| `push` | No | `false` | Push merged manifests to Docker Hub, GHCR, and Amazon Elastic Container Registry (ECR). |
| `upload-vulnerability-report` | No | `false` | Upload a sanitized SARIF file of the Trivy and Wiz scan results for each build. Does not change scan behavior. |
| `retry` | No | `1` | Retry count for a failed build. |
| `cache` | No | `true` | Use the GHCR registry-backed buildx cache. |
| `refresh-cache` | No | `false` | Build every layer with `--no-cache` but still write fresh layers to the cache registry. See [Cache refresh](#cache-refresh). |
| `monthly-cache-refresh` | No | `false` | Treat the first scheduled run of each month as a `refresh-cache` run. Meant for weekly schedules. See [Cache refresh](#cache-refresh). |
| `max-parallel` | No | `0` | Cap on simultaneous build/test and merge matrix jobs. `0` means unlimited. |
| `merge-builder` | No | `ubuntu-latest-amd64-8-core` | Runner label for the merge job. Publish runs one worker per core. |
| `amd64-builder` | No | `ubuntu-latest-amd64-4-core` | Runner label for amd64 build jobs. |
| `arm64-builder` | No | `ubuntu-24-arm64-4-core` | Runner label for arm64 build jobs. |
| `aws-region` | No | `us-east-2` | AWS region for ECR login. |

### Secrets

| Secret | Required for |
|---|---|
| `DOCKER_HUB_ACCESS_TOKEN` | Pushing to Docker Hub. |
| `DOCKER_HUB_README_USERNAME` | Pushing READMEs to Docker Hub. The token must be a Personal Access Token (PAT), not an Organization Access Token (OAT). |
| `DOCKER_HUB_README_PASSWORD` | Pushing READMEs to Docker Hub. |
| `AWS_ROLE` | Pushing to ECR (OIDC); also requires `id-token: write` on the caller. |

### Example usage

Weekly production rebuild from `images-connect/.github/workflows/production.yml`:

```yaml
name: Production
on:
  workflow_dispatch:
  schedule:
    - cron: "15 3 * * 0"  # 03:15 Sunday
  push:
    branches: [main]

jobs:
  build:
    permissions:
      contents: read
      packages: write
    uses: posit-dev/images-shared/.github/workflows/bakery-build-native.yml@v0
    secrets:
      DOCKER_HUB_ACCESS_TOKEN: ${{ secrets.DOCKER_HUB_ACCESS_TOKEN }}
      DOCKER_HUB_README_USERNAME: ${{ secrets.DOCKER_HUB_README_USERNAME }}
      DOCKER_HUB_README_PASSWORD: ${{ secrets.DOCKER_HUB_README_PASSWORD }}
    with:
      dev-versions: "exclude"
      matrix-versions: "exclude"
      push: ${{ github.event_name == 'push' && github.ref == 'refs/heads/main' || github.event_name == 'schedule' || github.event_name == 'workflow_dispatch' && github.ref == 'refs/heads/main' }}
      refresh-cache: ${{ inputs.refresh-cache || false }}
      monthly-cache-refresh: true
```

### Cache refresh

Every template's first `RUN` does `apt-get update && apt-get upgrade`. BuildKit reuses that layer from the registry cache while the base image digest is unchanged, so cached builds can ship OS packages that are weeks old (#852).

- **`refresh-cache: true`** passes `--no-cache` to `bakery build` but keeps `--cache-registry`. Nothing is read from the cache, and the fresh layers are written back, so later cached builds reuse them.
- **`monthly-cache-refresh: true`** turns on `refresh-cache` for a run when the triggering event is `schedule` and the UTC day of the month is 1-7. A weekly cron fires exactly once in that window, so the first weekly run of each month refreshes the cache and the rest of the month reuses it. Callers keep a single weekly cron; there is no second cron to duplicate or race with.

The `matrix` job decides once and passes the result to every build job as a job output, so all legs agree even if the run crosses midnight. When a run refreshes, the `matrix` job logs a `Cache refresh` notice with the reason and adds it to the run summary.

Limits:

- The rule assumes at most one scheduled run per week. On a daily schedule it would refresh on 7 days each month, so don't turn it on for daily `development.yml` workflows.
- "First 7 days" uses the UTC date when the `matrix` job starts. If a cron set close to midnight UTC starts late and crosses into the next day, that month can get no refresh or two. The product crons run between 01:15 and 03:45 UTC on Sundays, so this is unlikely.
- The cache is written only when the build pushes with `--cache-registry`. A workflow that never writes its cache gets nothing from this. That is why `bakery-build.yml` (its Push step has no `--cache-registry`) has no `monthly-cache-refresh` input.

### Workflow steps

```mermaid
flowchart TD
    subgraph matrix
        m_checkout[Checkout] --> m_bakery[Setup bakery]
        m_bakery --> m_matrix["bakery ci matrix<br/>(image × version × platform)"]
    end
    subgraph build_amd64[Build/Test amd64]
        a_setup[Checkout + bakery + goss + docker + buildx + oras] --> a_login[Login GHCR/DH/ECR]
        a_login --> a_build["bakery build --strategy bake<br/>--push to temp registry --summary"]
        a_build --> a_sum[Upload build summary artifact]
        a_sum --> a_test["bakery dgoss run"]
        a_test --> a_meta[Upload metadata artifact]
    end
    subgraph build_arm64[Build/Test arm64]
        r_setup[Checkout + bakery + goss + docker + buildx + oras] --> r_login[Login GHCR/DH/ECR]
        r_login --> r_build["bakery build --strategy bake<br/>--push to temp registry --summary"]
        r_build --> r_sum[Upload build summary artifact]
        r_sum --> r_test["bakery dgoss run"]
        r_test --> r_meta[Upload metadata artifact]
    end
    subgraph merge[Merge / Push]
        m_dl[Download metadata] --> m_merge["bakery ci publish --summary<br/>(--dry-run unless push=true)"]
        m_merge --> m_pubsum[Upload publish summary artifact]
    end
    subgraph readme[Push READMEs]
        r_run["bakery ci readme<br/>(only when push=true)"]
    end
    subgraph summary[Build Summary]
        s_dl[Download every summary artifact] --> s_render["bakery ci summary<br/>(disclaimer if a job failed)"]
        s_render --> s_post[Append to GITHUB_STEP_SUMMARY]
    end
    m_matrix -.->|"per platform"| build_amd64
    m_matrix -.->|"per platform"| build_arm64
    a_meta --> m_dl
    r_meta --> m_dl
    m_merge --> r_run
    a_sum -.-> s_dl
    r_sum -.-> s_dl
    m_pubsum -.-> s_dl
```

## `bakery-build.yml`

Builds, tests, and optionally pushes images on a single runner using QEMU for cross-platform builds. Slower than `bakery-build-native.yml` but does not require native arm64 runners. Each `{image, version}` runs on its own job, and buildx produces multi-platform manifests in a single push step.

### Inputs

| Input | Required | Default | Description |
|---|---|---|---|
| `version` | No | `v0` | Bakery version to install. |
| `context` | No | `.` | Path to the bakery context. |
| `dev-versions` | No | `exclude` | Dev version filter (`include`, `exclude`, `only`). |
| `matrix-versions` | No | `exclude` | Matrix version filter (`include`, `exclude`, `only`). |
| `recent` | No | `0` | Build only the N most recent release versions of each image. `0` means all. To build all versions from a dispatch input, set `recent: ${{ fromJSON(inputs.all-versions && '0' \|\| '3') }}` (a bare `inputs.all-versions && 0 \|\| 3` evaluates to 3 because `0` is falsy). |
| `image-version` | No | `""` | Filter to a specific image version. Leading `v` is stripped. |
| `dev-channel` | No | `""` | Filter dev versions to a specific release channel (e.g., `daily`, `preview`). |
| `dev-stream` | No | `""` | Deprecated: use `dev-channel` instead. |
| `push` | No | `false` | Push images to registries. |
| `retry` | No | `1` | Retry count for a failed build. |
| `cache` | No | `true` | Use the GHCR registry-backed buildx cache. |
| `refresh-cache` | No | `false` | Build every layer with `--no-cache`. This workflow's Push step does not pass `--cache-registry`, so it never writes the registry cache and the fresh layers are not kept for later runs. |
| `runs-on` | No | `ubuntu-latest` | Runner label for build jobs. |
| `aws-region` | No | `us-east-2` | AWS region for ECR login. |

### Secrets

Same as [`bakery-build-native.yml`](#bakery-build-nativeyml): `DOCKER_HUB_ACCESS_TOKEN`, `DOCKER_HUB_README_USERNAME`, `DOCKER_HUB_README_PASSWORD`, `AWS_ROLE`.

### Workflow steps

```mermaid
flowchart TD
    subgraph matrix
        m_checkout[Checkout] --> m_bakery[Setup bakery]
        m_bakery --> m_matrix["bakery ci matrix<br/>(image × version)"]
    end
    subgraph build[Build / Test / Push]
        b_setup[Checkout + bakery + goss + QEMU + buildx] --> b_login[Login GHCR/DH/ECR]
        b_login --> b_build["bakery build --load --pull --summary"]
        b_build --> b_test["bakery dgoss run"]
        b_test --> b_push{"push=true?"}
        b_push -- yes --> b_pushrun["bakery build --push --summary"]
        b_push -- no --> b_skip[skip]
        b_pushrun --> b_sum[Upload build summary artifact]
        b_skip --> b_sum
    end
    subgraph readme[Push READMEs]
        r_run["bakery ci readme<br/>(only when push=true)"]
    end
    subgraph summary[Build Summary]
        s_dl[Download every summary artifact] --> s_render["bakery ci summary<br/>(disclaimer if a job failed)"]
        s_render --> s_post[Append to GITHUB_STEP_SUMMARY]
    end
    m_matrix -.->|"per image version"| build
    b_pushrun --> r_run
    b_sum -.-> s_dl
```

## `bakery-build-pr.yml`

Fork-safe variant for pull requests. Inherits only `GITHUB_TOKEN`, never pushes, and skips arm64 jobs on fork PRs (paid arm64 runners might not be available). Runs the same build + dgoss test on each `{image, version, platform}` combination. This workflow never pushes to a final registry, so its `summary` job never has a registry size to report -- only build counts, layers, local size, and cache size.

### Inputs

| Input | Required | Default | Description |
|---|---|---|---|
| `version` | No | `v0` | Bakery version to install. |
| `context` | No | `.` | Path to the bakery context. |
| `dev-versions` | No | `exclude` | Dev version filter (`include`, `exclude`, `only`). |
| `matrix-versions` | No | `exclude` | Matrix version filter (`include`, `exclude`, `only`). |
| `trivy-scan` | No | `false` | Scan built images with Trivy and upload a sanitized `<uid>.sarif` file as a `*-vulnerabilities` artifact (3-day retention). Bakery scans CRITICAL and HIGH by default and ignores kernel CVEs reported against `linux-libc-dev`. |
| `trivy-fail-on-severity` | No | `""` | Comma-separated severities (e.g. `CRITICAL,HIGH`) that fail the build. Empty means audit-only. |
| `retry` | No | `1` | Retry count for a failed build. |
| `cache` | No | `true` | Use registry caching (disabled automatically on fork PRs). |
| `amd64-builder` | No | `ubuntu-latest-amd64-4-core` | Runner label for amd64 builds. |
| `arm64-builder` | No | `ubuntu-24-arm64-4-core` | Runner label for arm64 builds. |

No secrets. This workflow intentionally has no `secrets:` block.

### Example usage

From a product repo's `pr.yml`:

```yaml
name: Pull Request
on:
  pull_request:

jobs:
  production:
    permissions:
      contents: read
      packages: write
    uses: posit-dev/images-shared/.github/workflows/bakery-build-pr.yml@v0
    with:
      dev-versions: "exclude"
      matrix-versions: "exclude"

  development:
    permissions:
      contents: read
      packages: write
    uses: posit-dev/images-shared/.github/workflows/bakery-build-pr.yml@v0
    with:
      dev-versions: "only"
      matrix-versions: "exclude"

  content:
    permissions:
      contents: read
      packages: write
    uses: posit-dev/images-shared/.github/workflows/bakery-build-pr.yml@v0
    with:
      matrix-versions: "only"
```

## `product-release.yml`

Called by an image repo's `release.yml` when a product release is dispatched (typically from the product source repo via a GitHub App). Creates or patches a version in `bakery.yaml`, optionally promotes it to `latest`, rewrites version strings in `README.md` files, and opens a release PR.

### Inputs

| Input | Required | Default | Description |
|---|---|---|---|
| `version` | Yes | — | Full product version (e.g., `2026.03.0`, `2026.02.1+500.pro12`, `2025.12.0-14`). |
| `images` | Yes | — | Space-separated list of versioned (non-matrix) image names to update. |

### Secrets

| Secret | Required for |
|---|---|
| `APP_ID` | GitHub App used to push the release branch and open the PR. |
| `APP_PRIVATE_KEY` | Private key for the GitHub App. |

### Example usage

From `images-connect/.github/workflows/release.yml`:

```yaml
name: Release
on:
  workflow_dispatch:
    inputs:
      version:
        description: "Product version (e.g. 2026.03.0)"
        required: true
        type: string

jobs:
  release:
    permissions:
      contents: write
      pull-requests: write
    uses: posit-dev/images-shared/.github/workflows/product-release.yml@v0
    with:
      version: ${{ inputs.version }}
      images: "connect connect-content-init"
    secrets:
      APP_ID: ${{ secrets.POSIT_CONNECT_PROJECTS_APP_ID }}
      APP_PRIVATE_KEY: ${{ secrets.POSIT_CONNECT_PROJECTS_PEM }}
```

### Behavior

For each image listed in `images`:

- Bakery parses the version into a display version (e.g., `2026.03.0`) and an edition or subpath (e.g., `2026.03`).
- If a version already exists for that edition, `bakery update version` patches it in place.
- Otherwise, `bakery create version` creates a new version. Bakery marks it `--mark-latest` if its edition is newer than the current latest, and `--no-mark-latest` otherwise.

When the latest display version changes, the workflow rewrites the old version (and old edition, when it differs) in every `README.md` in the repo, force-pushes a release branch (`release/<display-version>`), and opens a PR against `main`.

## `clean.yml`

Cleans the GHCR cache registry and the temporary registry that `bakery-build-native.yml` uses for cross-platform manifests. Typically called after a build workflow to keep storage bounded.

### Inputs

| Input | Required | Default | Description |
|---|---|---|---|
| `version` | No | `v0` | Bakery version to install. |
| `context` | No | `.` | Path to the bakery context. |
| `clean-caches` | No | `true` | Run the `clean-caches` job. |
| `remove-dangling-caches` | No | `true` | Delete untagged cache entries. |
| `remove-caches-older-than` | No | `14` | Delete caches older than this many days. |
| `clean-temporary-images` | No | `true` | Run the `clean-temp` job. |
| `remove-dangling-temporary-images` | No | `false` | Delete untagged temporary images. |
| `remove-temporary-images-older-than` | No | `3` | Delete temporary images older than this many days. |
| `dev-versions` | No | `exclude` | Dev version filter for which images' caches/temps to scan. |
| `matrix-versions` | No | `exclude` | Matrix version filter for which images' caches/temps to scan. |
| `dry-run` | No | `false` | Print what would be deleted without deleting. |

### Secrets

| Secret | Required for |
|---|---|
| `DOCKER_HUB_ACCESS_TOKEN` | Reserved for future Docker Hub cleanup (unused). |

### Example usage

From `images-connect/.github/workflows/production.yml`:

```yaml
clean:
  if: always() && github.ref == 'refs/heads/main'
  permissions:
    contents: read
    packages: write
  needs: [build]
  uses: posit-dev/images-shared/.github/workflows/clean.yml@v0
  with:
    remove-dangling-caches: true
    remove-caches-older-than: 14
    remove-dangling-temporary-images: false
    remove-temporary-images-older-than: 3
```

## `hadolint.yml`

Runs [hadolint](https://github.com/hadolint/hadolint) against every rendered Containerfile that `bakery` knows about, including matrix and dev versions.

### Inputs

| Input | Required | Default | Description |
|---|---|---|---|
| `version` | No | `v0` | Bakery version to install. |
| `hadolint-version` | No | `latest` | Hadolint release version (e.g., `v2.12.0`). |
| `context` | No | `.` | Path to the bakery context. |

No secrets.
