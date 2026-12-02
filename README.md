# opa-bundle-ci-demo

Checks Terraform and Helm changes against the governance policies of a StackGen workspace. The same scan runs in two places:

- **GitHub Actions** on pull requests and pushes to `main`.
- **GitLab CI** on merge requests and the default branch. See [GitLab CI](#gitlab-ci).
- **Locally from Kiro**, through two skills that run the same scan scripts as CI.

Both download the workspace `resource-config` OPA policy bundle from StackGen and evaluate it with the `stackgen360guard` scanner image. A high-severity finding fails the scan.

## Repository layout

| Path | Purpose |
|---|---|
| `terraform/` | Terraform sample scanned by `tf-governance` |
| `helm/` | Helm charts (`web`, `worker`) scanned by `helm-governance` |
| `.github/workflows/tf-governance.yml` | CI workflow for Terraform |
| `.github/workflows/helm-governance.yml` | CI workflow for Helm |
| `.github/actions/tf-governance/` | Terraform scan action (`scan.sh`, PR comment, SARIF) |
| `.github/actions/helm-governance/` | Helm scan action (render, bundle check, scan, report) |
| `.kiro/skills/terraform-policy-scanner/` | Kiro skill: local Terraform scan |
| `.kiro/skills/helm-policy-scanner/` | Kiro skill: local Helm scan |
| `.kiro/scripts/governance-scan.sh` | Local wrapper both skills run |
| `.gitlab-ci.yml` | GitLab pipeline: one `governance` job |
| `.stackgen/governance-policy-scan.yaml` | Scan config read by the GitLab job |
| `ci/run_scans.py` | Validates the config and runs each scan (GitLab) |
| `ci/tests/` | Unit tests for `ci/run_scans.py` |

## StackGen workspace prerequisites

The workspace must have a governance configuration assigned to it. Without one, the bundle download fails with HTTP 503.

- The governance must pin OPA policies with target `resource`. Module policies are not exported.
- For Helm, the governance must pin at least one policy for each type in `required-resource-types` (default `k8s/apps/v1/Deployment`). There are no built-in Kubernetes resource policies, so import custom ones.
- The bundle target is always `resource-config`. There is no `kubernetes` target; Kubernetes policies ship inside the `resource-config` bundle.
- The token needs access to the workspace (at least `createAppStacks`). Otherwise the API returns HTTP 403.

## GitHub Actions

| Workflow | Runs on | Token secret |
|---|---|---|
| Terraform governance | PRs and pushes to `main` that change `terraform/**`, or manual run | `STACKGEN_TOKEN` |
| Helm governance | PRs and pushes to `main` that change `helm/**`, or manual run | `STACKGEN_KUBERNETES_TOKEN` |

Repository variables: `STACKGEN_API_URL`, `STACKGEN_WORKSPACE_ID`.

Each run comments on the PR, uploads SARIF to code scanning (needs GitHub Advanced Security on private repos), and uploads the JSON report as an artifact. Workflow permissions: `contents: read`, `pull-requests: write`, `security-events: write`.

To check a branch that does not touch `terraform/` or `helm/`, run the workflow by hand from the Actions tab.

## Local scans with Kiro

### 1. Install requirements (macOS)

| Need | Install |
|---|---|
| Docker runtime | `brew install colima docker`, then `colima start` (or Docker Desktop) |
| Helm 3 (Helm scans) | `brew install helm@3`. CI pins the version in `.github/actions/helm-governance/action.yml`. |
| GNU coreutils (Terraform scans) | `brew install coreutils` |
| python3, git | Xcode command line tools, or `brew install python git` |
| jq, curl, timeout | Included in recent macOS; else `brew install jq curl coreutils` |
| gh (optional) | `brew install gh`, then `gh auth login` |

`brew install colima` does not install the Docker CLI; install `docker` as well.

### 2. Configure settings

The wrapper holds no environment values. It reads each setting from the first source that has it:

1. Variables exported in your shell.
2. The env file named by `STACKGEN_ENV_FILE`, else `.env.stackgen` at the repo root.
3. GitHub repository variables (`gh variable get`), for the URL and workspace only.

Create `.env.stackgen` in your own terminal. It is gitignored by `.env.*`; never commit it.

```bash
umask 077
cat > .env.stackgen <<'EOF'
STACKGEN_API_URL=https://<your-stackgen-host>
STACKGEN_WORKSPACE_ID=<workspace-uuid>
STACKGEN_TOKEN=<token>
EOF
```

To keep the token in a separate file, replace the `STACKGEN_TOKEN` line with one that sources that file, for example `. "$HOME/.config/stackgen/<name>.env"`.

Never paste a token into Kiro chat. If you do, revoke it.

### 3. Ask Kiro

Start a new Kiro chat after pulling skill changes, so Kiro loads the current version.

| Goal | Ask Kiro |
|---|---|
| Scan Terraform | `Run the terraform-policy-scanner skill to scan the terraform folder against the governance bundle.` |
| Scan Helm | `Run the helm-policy-scanner skill to scan the helm folder against the governance bundle.` |
| Scan another folder | `Run the terraform-policy-scanner skill on infra/tf.` or `Run the helm-policy-scanner skill on charts.` |
| Explain a finding | `Why did STACKGEN_AWS_SECURITY_GROUP_046 fire? Read the policy Rego and explain what it checks.` |
| Check setup | `What does the helm-policy-scanner skill need to run?` |

Plain requests such as "scan the helm folder" also work; each skill description says which files it covers.

Kiro runs one command for you. You can run it yourself from the repo root:

```bash
bash .kiro/scripts/governance-scan.sh terraform
bash .kiro/scripts/governance-scan.sh helm
bash .kiro/scripts/governance-scan.sh helm charts   # another folder, relative to the repo root
```

### 4. Read the result

| Exit | Meaning |
|---|---|
| 0 | Scan ran; no high finding (medium and low findings may still be listed) |
| 1 | Scan ran; at least one high finding. CI fails the same way. |
| 3 | Scan did not run. Read the `Governance scan setup failed:` or `Governance scan failed:` line. |

Reports:

| Scan | JSON | SARIF |
|---|---|---|
| Terraform | `reports/scan-results.json` | `reports/scan-results.sarif` |
| Helm | `helm/reports/scan-results.json` | `helm/reports/scan-results.sarif` |

The first output line, `Scanning <path> (<kind>) against <url> workspace <id>`, shows which workspace was used.

## GitLab CI

`.gitlab-ci.yml` runs the same scans as the GitHub workflows. It uses the same `scan.sh` scripts, so the results match. The GitHub workflows are unchanged.

### How the pipeline works

1. GitLab starts the `governance` job on merge requests and on the default branch. A push to a branch without a merge request doesn't start it.
2. The job runs on a runner tagged `stackgen-docker`, in an `ubuntu:24.04` container. It installs Python, `jq`, Docker, `coreutils`, and Helm 3.17.3. The Helm download is checked against its SHA-256 and matches the runner's CPU architecture.
3. It runs the unit tests for `governance-common`, `helm-governance`, and `ci/tests`.
4. `ci/run_scans.py --check-only` validates `.stackgen/governance-policy-scan.yaml` and the CI variables. A missing variable fails the job here and names the variable. Token values are never printed.
5. `ci/run_scans.py` runs one scan per config entry. A `tf` entry runs the Terraform scan. A `k8s` entry runs the Helm scan.
6. Each scan downloads the workspace bundle and runs the `stackgenhq/stackgen360guard` image. Output goes to `reports/governance/<id>/`.
7. The job log shows each violation on one line, then a summary for each scan. The full scanner output stays in `scan.log`.

Exit codes for the job: `0` means every scan passed. `1` means a scan found a high-severity violation. `3` means a config error or a scan did not run. Exit `1` and `3` both fail the job.

### Files

| Path | Purpose |
|---|---|
| `.gitlab-ci.yml` | Pipeline: one job, workflow rules, artifacts |
| `.stackgen/governance-policy-scan.yaml` | Scan config: one entry per scan |
| `ci/run_scans.py` | Validates the config and runs each scan |
| `ci/tests/test_run_scans.py` | Unit tests for config validation, command building, and summaries |

### Config file

```yaml
version: 1
scans:
  - id: terraform
    type: tf
    path: ./terraform
    base-api: https://<stackgen-host>        # optional, defaults to STACKGEN_API_URL
    workspace-id: "<workspace-uuid>"         # optional, defaults to STACKGEN_WORKSPACE_ID
    token-env: STACKGEN_TOKEN                # optional, this is the default
  - id: helm
    type: k8s
    path: ./helm
```

Rules for the file:

- Each `id` must be unique. It names the report folder.
- `type` is `tf` or `k8s`.
- `base-api` must start with `https://`.
- Values with `<` or `>` are placeholders. The check rejects them.
- Tokens never go in this file. `token-env` names a CI variable. It does not hold a token.

### CI/CD variables

Set these under **Settings > CI/CD > Variables**, and mask each one.

| Variable | Used by | Notes |
|---|---|---|
| `STACKGEN_API_URL` | Entries without `base-api` | `https://<stackgen-host>` |
| `STACKGEN_WORKSPACE_ID` | Entries without `workspace-id` | The workspace UUID |
| `STACKGEN_TOKEN` | Every entry that uses the default `token-env` | API token with access to the workspace |
| The name in `token-env` | That entry's token | Only for an entry that sets its own `token-env` |

Protected variables don't reach merge request pipelines from unprotected branches. Turn off Protected unless the branches are protected too.

### Runner setup

The job needs a runner that:

- Has a Docker daemon the job can reach. The job mounts `/var/run/docker.sock`.
- Has the build folder at the same path on the host and inside the job. The scanner runs as a sibling container with bind mounts, so the host must resolve the same path.
- Is tagged `stackgen-docker`. Change the tag in `.gitlab-ci.yml` if yours differs.

Tested on a Mac with Colima:

1. Start Colima, then find the socket path: `docker context inspect colima --format '{{.Endpoints.docker.Host}}'`.
2. Install the runner and create a build folder: `brew install gitlab-runner` and `mkdir -p "$HOME/gitlab-builds"`.
3. In GitLab, open **Settings > CI/CD > Runners > New project runner**. Add the tag `stackgen-docker`, leave **Run untagged jobs** off, and create the runner. Copy the `glrt-` token from the page.
4. Register the runner:

   ```bash
   gitlab-runner register \
     --non-interactive \
     --url https://gitlab.com \
     --token "<glrt-token>" \
     --executor docker \
     --docker-image ubuntu:24.04 \
     --description "mac-colima-stackgen-docker" \
     --docker-volumes "/var/run/docker.sock:/var/run/docker.sock" \
     --docker-volumes "$HOME/gitlab-builds:$HOME/gitlab-builds"
   ```

5. Edit `~/.gitlab-runner/config.toml`:
   - In the `[[runners]]` section, add `builds_dir = "/Users/<you>/gitlab-builds"`.
   - In the `[runners.docker]` section, add `host = "unix:///Users/<you>/.colima/default/docker.sock"`. Use the path from step 1.
6. Run `gitlab-runner run` and leave it open. Colima must stay running too. The runner should show as online in **Settings > CI/CD > Runners**.

Keep the `glrt-` token out of chat and out of git. The runner config file holds it.

### Before a merge request can run the pipeline

- GitLab.com requires a verified account before pipelines run, even with your own runner. Verify it under **Pipelines**.
- A branch that shares no history with `main` can't merge. GitLab then reports `yaml invalid` on the merge request pipeline. Merge `main` into the branch and resolve conflicts first.
- **Delete source branch** removes the branch after the merge. Turn it off if you want to keep the branch.

### Run the checks locally

Set `STACKGEN_API_URL`, `STACKGEN_WORKSPACE_ID`, and `STACKGEN_TOKEN` in your shell first. Then:

```bash
python3 -m unittest discover -s .github/actions/governance-common/tests
python3 -m unittest discover -s .github/actions/helm-governance/tests
python3 -m unittest discover -s ci/tests
python3 ci/run_scans.py --check-only
python3 ci/run_scans.py
```

The last command runs every scan. It needs Docker running, plus `helm` and `jq` installed.

### Reports and artifacts

| Path | Contents |
|---|---|
| `reports/governance/<id>/scan-results.json` | Summary and violations |
| `reports/governance/<id>/scan-results.sarif` | SARIF |
| `reports/governance/<id>/scan.log` | Full scanner output |
| `reports/governance/helm/rendered/` | Rendered Helm manifests (Helm scan only) |

The job keeps these as artifacts for 7 days.

### Not ported yet

- PR and MR comments, and inline review comments. The GitHub workflows still post these.
- Code Quality and SARIF views in GitLab. The SARIF files are artifacts only.
- Path filtering. Every merge request runs both scans.

The scanner image uses the `latest` tag, so a new image can change results.

## Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| `bundle download returned HTTP 503` | No governance assigned to the workspace | Assign a governance configuration that pins OPA resource policies |
| `scan 'helm' needs the CI variable ...` | Variable not set, or set as Protected on an unprotected branch | Add the variable as masked, and turn off Protected |
| `is still a placeholder` | A `<...>` value is left in the config | Replace it with the real value |
| `yaml invalid` on a merge request pipeline | The branch can't merge into `main` (unrelated history or conflicts) | Merge `main` into the branch and resolve conflicts |
| The job stays pending | No online runner has the tag `stackgen-docker` | Start `gitlab-runner run`, and check the tag in **Settings > CI/CD > Runners** |
| "Before you can run pipelines, we need to verify your account" | GitLab.com account isn't verified | Verify the account under **Pipelines** |
| A bind-mount or "no such file" error in the scan step | The build folder isn't at the same path on the host | Check `builds_dir` and the Docker `volumes` in `config.toml` |
| HTTP 403 on the bundle | Token has no access to the workspace | Use a token for that workspace, or change `STACKGEN_WORKSPACE_ID` |
| HTTP 400 `invalid value 'kubernetes'` | Something requested `target=kubernetes` | Use `target=resource-config` |
| `No exported policies for: k8s/apps/v1/Deployment` | Governance pins no policy for that type | Pin Kubernetes resource policies in the governance |
| `missing tools: ...` | Tool not installed or not on `PATH` | Install the listed tools (see requirements) |
| `Docker is installed but not reachable` | Runtime stopped | `colima start`, or start Docker Desktop |
| `bind source path does not exist` | Temp files outside `$HOME` under Colima | Run through the wrapper; it keeps temp files in `~/.cache/stackgen-governance` |
| `WARNING: local Helm ... differs from CI Helm` | Local Helm major version differs from CI | Install the Helm version CI pins |
| `[WARN] missing feature flag key` | Scanner log noise | Ignore |
