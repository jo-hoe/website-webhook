---
name: release
description: Release a new version of website-webhook. Two publish channels - the container image (bump appVersion, push a `v<appVersion>` tag, image-release.yml builds+pushes to GHCR and creates a GitHub Release) and the Helm chart (bump chart `version`, merge to main, chart-release.yml publishes via chart-releaser). CRITICAL: the chart templates default the image tag to .Chart.AppVersion, so any appVersion bump MUST also bump the chart `version` or the published chart strands users on the old image. Release types - app release (image + chart, the default when app code changes), chart-only (chart version only), and a discouraged opt-in image-only. Uses a PR-based flow so CI (ruff + pytest on ubuntu & windows) runs green before anything is tagged or published, and verifies a post-release invariant that the published chart points at the released image. Run in foreground (run_in_background: false) so step progress is visible in real time.
allowedTools:
  - Read
  - Edit
  - Bash(git *)
  - Bash(gh *)
  - Bash(helm *)
  - Bash(grep *)
  - Bash(python *)
  - Bash(pytest *)
  - Bash(ruff *)
  - Bash(timeout *)
  - Bash(sleep *)
  - Bash(for *)
  - Bash(seq *)
---

## Release process for website-webhook

Follow these steps in order. Do not skip steps. After each step, report completion with a one-line status so the user can track progress.

> **Core principle - commit, push, and go green FIRST.** Any uncommitted or
> unpushed code/chart changes must land on `main` via a **pull request whose CI is
> green and which has been merged** BEFORE any tag is pushed. Never tag or publish
> from a dirty or unmerged working tree. The version bump is part of that PR so CI
> validates the bumped state. If the tree is already clean and on `main`, skip the
> PR flow (Step 4) and go straight to publishing.

> **This repo has two SEPARATE release channels - know which you are using.**
> | Channel | What triggers it | Bump | Result |
> |---|---|---|---|
> | **Image** | push tag `v<appVersion>` (e.g. `v3.0.5`) → `image-release.yml` | `appVersion` in Chart.yaml | `ghcr.io/jo-hoe/website-webhook:<appVersion>` |
> | **Chart** | a commit on `main` that changes `charts/website-webhook/Chart.yaml` → `chart-release.yml` | chart `version` in Chart.yaml | chart-releaser tags `website-webhook-<version>`, creates a GitHub Release + gh-pages Helm index |
>
> **Critical ordering (image before chart):** nothing automatically enforces it.
> A `full` release must push the `v<appVersion>` image tag and let the image build
> finish BEFORE the chart publishes, so the chart never references a missing image.
> Because the chart publishes on MERGE to main (path filter on Chart.yaml), you
> MUST push and verify the image tag in Step 4b **before** merging the chart bump
> to main in Step 4 - i.e. for a full release, tag+build the image first, then
> merge the PR that bumps the chart `version`. The step order below handles this.

### Polling rules (apply to EVERY `gh` wait - never let a step hang)

- **Never use the jq `//` default operator in `-q`** (e.g. `.conclusion // "pending"`).
  Under Git-Bash the `//` is rewritten by MSYS path conversion and the expression
  breaks. Query `status` and `conclusion` as **separate** `--json` fields and
  default in the shell with `${var:-pending}`.
- **Wrap every `gh` call in `timeout 25 gh ...`** so one hung network call can't
  stall the loop.
- **Hard iteration cap** - at most 12 iterations, 30s apart (~6 min ceiling).
  Always `break`/`exit` at the cap; never loop unbounded.
- Treat an empty/`null` conclusion as `pending`, never as an error.

Reusable status snippet (status + conclusion as separate fields, no `//`):
```bash
S=$(timeout 25 gh run view "$RUN_ID" --repo jo-hoe/website-webhook --json status -q .status 2>/dev/null)
C=$(timeout 25 gh run view "$RUN_ID" --repo jo-hoe/website-webhook --json conclusion -q .conclusion 2>/dev/null)
echo "run: ${S:-?}/${C:-pending}"
```

### Step 1 - Determine version(s) and release type

Report: `[Step 1/7] Determining version and release type...`

Inspect current versions and what changed since the last release:
```bash
grep -E '^version:|^appVersion:' charts/website-webhook/Chart.yaml
# latest chart release tag (chart-releaser style) and latest image tag (v-style)
git tag --sort=-v:refname | grep -E '^website-webhook-' | head -3
git tag --sort=-v:refname | grep -E '^v[0-9]' | head -3
LAST_IMG=$(git tag --sort=-v:refname | grep -E '^v[0-9]' | head -1)
git log ${LAST_IMG}..HEAD --oneline
git diff ${LAST_IMG}..HEAD -- app/ main.py requirements.txt Dockerfile charts/website-webhook/
git status --short   # also inspect the uncommitted working tree
```

> **CRITICAL INVARIANT - an appVersion bump REQUIRES a chart version bump.**
> The chart's workload templates (`templates/job.yaml`, `templates/cronjob.yaml`)
> set the image tag to `{{ .Values.image.tag | default .Chart.AppVersion }}`. So the
> DEFAULT image a `helm install` pulls is whatever `appVersion` the **published**
> chart declares. chart-releaser only republishes when the chart `version` changes.
> Therefore, if you bump `appVersion` and publish a new image WITHOUT also bumping
> the chart `version`, the published chart keeps its OLD `appVersion` and every fresh
> `helm install` silently pulls the OLD image. This exact mistake happened once
> (image went to 3.0.5 while the published chart stayed on appVersion 3.0.4).
> **Rule: whenever `appVersion` changes, you MUST also bump the chart `version` in
> the same release.** There is no safe "image-only" release in this repo unless the
> user explicitly accepts that the published chart will not point at the new image.

**Pre-flight drift check - run this before choosing a type, and report any drift:**
```bash
PUB_CHART_TAG=$(git tag --sort=-v:refname | grep -E '^website-webhook-' | head -1)
PUB_APPVER=$(git show "${PUB_CHART_TAG}:charts/website-webhook/Chart.yaml" 2>/dev/null | grep -E '^appVersion:' | awk '{print $2}' | tr -d '"')
LATEST_IMG_TAG=$(git tag --sort=-v:refname | grep -E '^v[0-9]' | head -1 | sed 's/^v//')
echo "published chart ${PUB_CHART_TAG} declares appVersion=${PUB_APPVER}; latest image tag=v${LATEST_IMG_TAG}"
[ "$PUB_APPVER" != "$LATEST_IMG_TAG" ] && echo "DRIFT: the published chart points at a DIFFERENT image than the latest image tag. A release that touches the app MUST bump the chart version to realign." || echo "OK: published chart appVersion matches latest image tag."
```

**Determine release type from the diff AND the working tree:**
- **No release needed** - only non-app, non-chart files changed (`.claude/`, docs,
  CI config, tests-only). Still land any uncommitted changes via the Step 4 PR flow
  with NO version bump, then stop (no tag, no chart bump).
  Report: `[Step 1/7] No version bump needed - opening PR for non-release changes.`
- **App release (image + chart) - THE DEFAULT when app code changes** - app code
  changed (`app/`, `main.py`, `requirements.txt`, `Dockerfile`). Bump **BOTH**
  `appVersion` (new image) AND chart `version` (so the published chart points at the
  new image). This is the full-release flow: push+build the `v<appVersion>` image
  tag FIRST (Step 4b), then merge the chart bump to main (Step 4c) so the chart
  references an image that already exists. Do NOT bump appVersion alone.
- **Chart-only release** - only chart files changed (`charts/website-webhook/`),
  no app code, and `appVersion` is NOT changing. Bump **chart `version`** only,
  leave `appVersion` unchanged. Publishes via merge-to-main (Chart.yaml path filter).
- **Image-only (DISCOURAGED, explicit opt-in only)** - bump `appVersion` and push a
  `v<appVersion>` tag but do NOT bump the chart `version`. This publishes a new image
  the published chart will NOT use by default (see the CRITICAL INVARIANT above). Only
  take this path if the user, after being warned, explicitly confirms they will pin
  `image.tag` in their values and do not want the chart realigned. Otherwise treat an
  appVersion change as an "App release (image + chart)".

Confirm the target version(s) with the user if not obvious from the changes.

Report: `[Step 1/7] ✓ Release type: <app(image+chart)|chart-only|image-only(opt-in)>, chart version: <v>, appVersion: <v>`

### Step 2 - Bump Chart.yaml

Report: `[Step 2/7] Bumping Chart.yaml...`

Edit `charts/website-webhook/Chart.yaml` for the chosen type:
- **App release (image + chart):** bump BOTH `appVersion: "<new-app-version>"` and
  chart `version: <new-chart-version>`.
- **Chart-only:** bump chart `version: <new-chart-version>` only.
- **Image-only (opt-in, discouraged):** bump `appVersion: "<new-app-version>"` only -
  but only after the user has explicitly accepted the stale-chart consequence.

Also update `charts/website-webhook/README.md` badges to match whatever you bumped
(Version badge for a chart `version` change, AppVersion badge for an `appVersion`
change); leave a badge untouched if its field did not change.

This bump is committed as part of the PR in Step 4 so CI validates it - do NOT bump
on a detached/main working tree.

Report: `[Step 2/7] ✓ Chart.yaml updated`

### Step 3 - Run tests and lint locally

Report: `[Step 3/7] Running tests and lint...`

CI runs `ruff` then `pytest` on ubuntu and windows (`.github/workflows/test.yml`,
with `build` gated on `lint`). Reproduce both locally so the PR starts green. Use
the project venv if present (`.venv/Scripts/`), else the ambient interpreter.

```bash
# lint must pass first - it is a required check that gates the build jobs
ruff check app main.py || { echo "[Step 3/7] ✗ ruff failed - fix lint before releasing"; exit 1; }
# then the test suite (note: integration tests hit live sites and can be flaky)
python -m pytest ./test -q || { echo "[Step 3/7] ✗ pytest failed"; exit 1; }
```

> The integration tests (`test/scraper/`) scrape live sites (PyPI, BBC). A failure
> there may be the live page changing, not your code - inspect the assertion before
> assuming a regression. But since tests are a REQUIRED check, CI will block the PR
> until they pass, so a genuinely flaky failure must still be resolved (update the
> assertion) before the release can merge.

Report: `[Step 3/7] ✓ ruff clean, all tests passed`

### Step 4 - Open a PR, wait for green CI

Report: `[Step 4/7] Opening release PR...`

> This is the gate: code lands on `main` only through a green, merged PR.
> **For a full release, do NOT merge yet** - merging the chart bump publishes the
> chart, which must happen AFTER the image is built. So: open the PR and get CI
> green now, push+build the image tag in Step 4b, and only THEN merge in Step 4c.
> For image-only or chart-only releases there is no image/chart ordering conflict,
> so you may enable `--auto` and let it merge as soon as CI is green.

**4.1 - Branch.** If on `main`, cut a release branch:
```bash
git fetch origin
git switch -c release/<new-version> origin/main   # or reuse an existing feature branch
```

**4.2 - Commit** all release changes (app/test edits AND the Step 2 bump):
```bash
git add <changed files> charts/website-webhook/Chart.yaml
git commit -m "chore: release <summary> (chart <v> / appVersion <v>)"
```

**4.3 - Push and open the PR:**
```bash
git push -u origin release/<new-version>
gh pr create --repo jo-hoe/website-webhook --base main --fill \
  --title "release: <new-version>" \
  --body "Release. <one-line summary.> chart=<chart-v> appVersion=<app-v>"
PR=$(gh pr view --repo jo-hoe/website-webhook --json number -q .number)
echo "PR=#$PR"
```

**4.4 - Wait for PR CI to go green** (bounded poll; required checks are `lint`,
`build (ubuntu-latest)`, `build (windows-latest)`):
```bash
for i in $(seq 1 12); do
  CHECKS=$(timeout 25 gh pr view "$PR" --repo jo-hoe/website-webhook --json statusCheckRollup -q '[.statusCheckRollup[].conclusion] | join(",")' 2>/dev/null)
  echo "[Step 4/7] Poll $i/12 - checks: ${CHECKS:-pending}"
  if echo "$CHECKS" | grep -qiE 'failure|cancelled|timed_out'; then
    echo "[Step 4/7] ✗ PR checks failed: $CHECKS"
    gh pr checks "$PR" --repo jo-hoe/website-webhook 2>&1 | tail -20; exit 1
  fi
  # green = all rollup entries success and none pending
  if echo "$CHECKS" | grep -qiE 'success' && ! echo "$CHECKS" | grep -qiE 'pending|,,|^$'; then
    echo "[Step 4/7] ✓ CI green"; break
  fi
  [ "$i" -eq 12 ] && { echo "[Step 4/7] ✗ ceiling reached without green CI"; exit 1; }
  sleep 30
done
```

- **image-only / chart-only:** enable auto-merge and skip to Step 4c once merged:
  ```bash
  gh pr merge "$PR" --repo jo-hoe/website-webhook --merge --auto
  ```
- **full / no-release:** leave the PR open and green; continue to Step 4b
  (full) or merge now and stop (no-release).

Report: `[Step 4/7] ✓ PR #<n> CI green`

### Step 4b - (FULL / IMAGE-ONLY) Publish the image via a v-tag

Report: `[Step 4b/7] Publishing image...`

> Skip this step for chart-only and no-release.
> For a **full** release the PR is green but NOT yet merged - tagging the current
> merged `main` would not include the new appVersion. So for a full release, tag the
> PR's head commit is wrong; instead merge the PR FIRST is also wrong (that would
> publish the chart early). Resolve this cleanly: the `v<appVersion>` image tag only
> needs the application code + Dockerfile, which are already on the PR branch and are
> what CI validated. Tag the **PR branch tip** for the image build, then proceed to
> merge in Step 4c.

For **image-only** (PR already merging via --auto): wait for the merge, sync main,
then tag merged main:
```bash
# wait for merge
for i in $(seq 1 12); do
  STATE=$(timeout 25 gh pr view "$PR" --repo jo-hoe/website-webhook --json state -q .state 2>/dev/null)
  echo "[Step 4b/7] Poll $i/12 - PR state: ${STATE:-?}"
  [ "$STATE" = "MERGED" ] && break
  [ "$i" -eq 12 ] && { echo "✗ ceiling"; exit 1; }
  sleep 30
done
git switch main && git pull --ff-only origin main
TAGREF=$(git rev-parse HEAD)
```

For **full**: tag the PR branch tip (the commit CI validated), do not merge yet:
```bash
TAGREF=$(git rev-parse HEAD)   # on the release/<new-version> branch
```

Push the image tag and wait for `image-release.yml`:
```bash
git tag v<new-app-version> "$TAGREF"
git push origin v<new-app-version>
RUN_ID=$(timeout 25 gh run list --repo jo-hoe/website-webhook --branch v<new-app-version> \
  --workflow "Release Image" --limit 1 --json databaseId -q '.[0].databaseId')
for i in $(seq 1 12); do
  S=$(timeout 25 gh run view "$RUN_ID" --repo jo-hoe/website-webhook --json status -q .status 2>/dev/null)
  C=$(timeout 25 gh run view "$RUN_ID" --repo jo-hoe/website-webhook --json conclusion -q .conclusion 2>/dev/null)
  echo "[Step 4b/7] Poll $i/12 - image build: ${S:-?}/${C:-pending}"
  [ "$S" = "completed" ] && [ "$C" = "success" ] && { echo "IMAGE_OK"; break; }
  if [ "$S" = "completed" ] && [ "$C" != "success" ]; then
    echo "image build failed: $C"; gh run view "$RUN_ID" --repo jo-hoe/website-webhook --log-failed 2>&1 | tail -40; exit 1
  fi
  [ "$i" -eq 12 ] && { echo "✗ ceiling"; exit 1; }
  sleep 30
done
```

Report: `[Step 4b/7] ✓ Image ghcr.io/jo-hoe/website-webhook:<new-app-version> published`

For **image-only** with no chart bump, skip to Step 6 (no chart to verify).

### Step 4c - (FULL) Merge the PR to publish the chart

Report: `[Step 4c/7] Merging PR to publish chart...`

Now that the image exists, merge the PR. The merge commit touches
`charts/website-webhook/Chart.yaml`, which triggers `chart-release.yml`:
```bash
gh pr merge "$PR" --repo jo-hoe/website-webhook --merge
# wait for merge to complete
for i in $(seq 1 12); do
  STATE=$(timeout 25 gh pr view "$PR" --repo jo-hoe/website-webhook --json state -q .state 2>/dev/null)
  echo "[Step 4c/7] Poll $i/12 - PR state: ${STATE:-?}"
  [ "$STATE" = "MERGED" ] && break
  [ "$i" -eq 12 ] && { echo "✗ ceiling"; exit 1; }
  sleep 30
done
git switch main && git pull --ff-only origin main
```

Report: `[Step 4c/7] ✓ PR #<n> merged to main`

### Step 5 - (FULL / CHART-ONLY) Wait for the chart-release workflow

Report: `[Step 5/7] Waiting for chart-release workflow...`

> Skip for image-only / no-release. The chart publishes on the merge commit that
> changed Chart.yaml. Wait for `chart-release.yml` ("Release Charts") on `main`.

```bash
RUN_ID=$(timeout 25 gh run list --repo jo-hoe/website-webhook --branch main \
  --workflow "Release Charts" --limit 1 --json databaseId -q '.[0].databaseId')
for i in $(seq 1 12); do
  S=$(timeout 25 gh run view "$RUN_ID" --repo jo-hoe/website-webhook --json status -q .status 2>/dev/null)
  C=$(timeout 25 gh run view "$RUN_ID" --repo jo-hoe/website-webhook --json conclusion -q .conclusion 2>/dev/null)
  echo "[Step 5/7] Poll $i/12 - chart release: ${S:-?}/${C:-pending}"
  [ "$S" = "completed" ] && [ "$C" = "success" ] && { echo "CHART_OK"; break; }
  if [ "$S" = "completed" ] && [ "$C" != "success" ]; then
    echo "chart release failed: $C"; gh run view "$RUN_ID" --repo jo-hoe/website-webhook --log-failed 2>&1 | tail -40; exit 1
  fi
  [ "$i" -eq 12 ] && { echo "✗ ceiling"; exit 1; }
  sleep 30
done
```

Report: `[Step 5/7] ✓ Chart-release workflow green`

### Step 6 - Verify published artifacts

Report: `[Step 6/7] Verifying published artifacts...`

**Chart** (full / chart-only). chart-releaser creates a GitHub Release named
`website-webhook-<chart-version>` and serves the chart from the gh-pages Helm index
(classic chart-releaser flow - NOT an OCI registry, so do not use
`helm show chart oci://...`):
```bash
gh release view website-webhook-<chart-version> --repo jo-hoe/website-webhook
helm repo add website-webhook https://jo-hoe.github.io/website-webhook 2>/dev/null; helm repo update website-webhook
helm search repo website-webhook/website-webhook --version <chart-version>   # may lag until Pages deploys - retry a few times
```

**Image** (app release / image-only). `image-release.yml` builds and pushes the
container to GHCR and (since it was given `contents: write`) also creates a GitHub
Release for the `v<new-app-version>` tag. Verify the workflow run succeeded - that
run conclusion is the authoritative signal:
```bash
IMG_RUN=$(timeout 25 gh run list --repo jo-hoe/website-webhook --branch v<new-app-version> \
  --workflow "Release Image" --limit 1 --json databaseId -q '.[0].databaseId')
S=$(timeout 25 gh run view "$IMG_RUN" --repo jo-hoe/website-webhook --json status -q .status 2>/dev/null)
C=$(timeout 25 gh run view "$IMG_RUN" --repo jo-hoe/website-webhook --json conclusion -q .conclusion 2>/dev/null)
echo "image build: ${S:-?}/${C:-pending}"
[ "$S" = "completed" ] && [ "$C" = "success" ] \
  && echo "image published: ghcr.io/jo-hoe/website-webhook:<new-app-version>" \
  || { echo "image build not successful - investigate"; exit 1; }
# optional: confirm the GitHub Release the workflow creates
gh release view v<new-app-version> --repo jo-hoe/website-webhook >/dev/null 2>&1 \
  && echo "GitHub Release v<new-app-version> present" || echo "note: GitHub Release v<new-app-version> not found yet (may still be creating)"
```
(The GHCR package API needs `read:packages`, which may be unavailable, so the
build-run conclusion is the authoritative signal for the image itself.)

**POST-RELEASE INVARIANT (run for every app release / image-only) - the published
chart must point at the released image.** This is the guard against the stale-chart
mistake. The published chart's `appVersion` must equal the image version just
released (unless the user explicitly chose the discouraged image-only path):
```bash
helm repo add website-webhook https://jo-hoe.github.io/website-webhook 2>/dev/null; helm repo update website-webhook >/dev/null 2>&1
PUB_APPVER=$(helm search repo website-webhook/website-webhook --version <chart-version> -o json 2>/dev/null | grep -oE '"app_version":"[^"]*"' | head -1 | cut -d'"' -f4)
echo "published chart <chart-version> appVersion=${PUB_APPVER:-?}; released image=<new-app-version>"
if [ "$PUB_APPVER" != "<new-app-version>" ]; then
  echo "✗ INVARIANT VIOLATED: the published chart does not point at the released image."
  echo "  A fresh 'helm install' will pull the WRONG image. You must bump the chart version"
  echo "  and republish the chart carrying appVersion=<new-app-version> (chart-only release)."
  exit 1
fi
echo "✓ invariant holds: published chart appVersion matches released image"
```
(Skip the invariant ONLY for a pure chart-only release that did not change the image,
or the explicit opt-in image-only path the user accepted.)

If a verification fails, report the error and stop.

Report: `[Step 6/7] ✓ Artifacts verified`

### Step 7 - Clean up the release branch

Report: `[Step 7/7] Cleaning up release branch...`

```bash
git branch -D release/<new-version> 2>/dev/null || true
git push origin --delete release/<new-version> 2>/dev/null || true
```

Report: `[Step 7/7] ✓ Branch release/<new-version> deleted`

### Final confirmation

Report what was released:
- PR: `#<n>` merged to main with green CI (ruff + pytest on ubuntu & windows)
- Chart: GitHub Release `website-webhook-<chart-version>` + gh-pages index lists it (appVersion `<app-version>`), or `unchanged` (image-only opt-in)
- Image: `ghcr.io/jo-hoe/website-webhook:<new-app-version>` + GitHub Release `v<new-app-version>`, or `unchanged` (chart-only)
- Invariant: published chart `<chart-version>` appVersion == released image `<new-app-version>` (or N/A for chart-only with no image change)

> **Two facts about this repo's Releases page, so nobody is confused:**
> - Image tags (`v<app-version>`) AND chart releases (`website-webhook-<chart-version>`)
>   BOTH create GitHub Releases now (the image one since `image-release.yml` got
>   `contents: write`). So an app release adds a `v<app-version>` entry.
> - A chart-only release adds only a `website-webhook-<chart-version>` entry and no
>   new image. A chart-only release that exists solely to realign a stale chart (bump
>   chart `version`, keep `appVersion`) is normal and expected.
