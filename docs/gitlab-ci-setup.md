# GitLab CI for governance scans

`.gitlab-ci.yml` runs the same two scans as the GitHub workflows, using the same `scan.sh` scripts. It runs on merge request pipelines and on pushes to the default branch. The GitHub workflows are unchanged.

This guide is written so you can set the pipeline up in a new GitLab project, on any runner host that has Docker. For the StackGen workspace prerequisites and the scan scripts, see [README.md](../README.md).

## What the pipeline does

1. Starts the `governance` job for merge request pipelines and for pushes to the default branch.
2. Runs the job on a runner tagged `stackgen-docker`, in an `ubuntu:24.04` container. The job installs Python, `jq`, the Docker CLI, `coreutils`, and Helm 3.17.3. Helm is downloaded for the runner's CPU architecture (amd64 or arm64) and checked against its SHA-256.
3. Runs the unit tests in `.github/actions/governance-common/tests`, `.github/actions/helm-governance/tests`, and `ci/tests`.
4. Runs `ci/run_scans.py --check-only`. This validates `.stackgen/governance-policy-scan.yaml` and the CI variables. A missing variable fails here and the message names it. Token values are never printed.
5. Runs `ci/run_scans.py`, which runs each entry in the config. A `tf` entry runs the Terraform scan. A `k8s` entry renders each Helm chart and scans the manifests.
6. Each scan downloads the workspace OPA bundle and runs the `stackgenhq/stackgen360guard` image.
7. Prints one line per violation and one summary line per scan. The full scanner output for each scan goes to `scan.log`.

Job exit codes: `0` means every scan passed. `1` means a scan found a high-severity violation. `3` means a config error or a scan did not run. Exit codes `1` and `3` both fail the job. Exit `3` points to setup. Exit `1` points to the code or the policies.

## Files

| Path | Purpose |
|---|---|
| `.gitlab-ci.yml` | Pipeline: one job, workflow rules, artifacts |
| `.stackgen/governance-policy-scan.yaml` | Scan config: one entry per scan |
| `ci/run_scans.py` | Validates the config and runs each scan |
| `ci/tests/test_run_scans.py` | Unit tests for config validation, command building, and summaries |
| `.github/actions/` | Scan scripts and their unit tests. The GitLab job uses them. Copy the whole folder. |

## Set up in a new GitLab project

1. Copy these into the repository root: `.gitlab-ci.yml`, `.stackgen/`, `ci/`, and `.github/actions/`. Also copy the Terraform and Helm folders you want to scan, or point the config at your own folders.
2. Edit `.stackgen/governance-policy-scan.yaml`. Set `path` to your Terraform folder and your Helm chart folder. Set `base-api` and `workspace-id` or rely on the CI variables below. Never put a token in this file.
3. Add the CI/CD variables in the next section.
4. Set up a runner (see [Runner setup](#runner-setup)). Check that it shows as online.
5. Open a merge request. The pipeline starts on the merge request. Check the results in [What a first run should show](#what-a-first-run-should-show).

## Config file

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
- A value with `<` or `>` is a placeholder. The check rejects it.
- Tokens never go in this file. `token-env` names a CI variable. It does not hold a token.

## CI/CD variables

Set these under **Settings > CI/CD > Variables**. Mask each one.

| Variable | Used by | Notes |
|---|---|---|
| `STACKGEN_API_URL` | Entries without `base-api` | `https://<stackgen-host>` |
| `STACKGEN_WORKSPACE_ID` | Entries without `workspace-id` | The workspace UUID |
| `STACKGEN_TOKEN` | Every entry that uses the default `token-env` | API token with access to the workspace |
| The name in `token-env` | That entry's token | Only for an entry that sets its own `token-env` |

Protected variables don't reach merge request pipelines from unprotected branches. Turn off Protected unless the branches are protected too.

## Runner setup

The runner host needs:

- A Docker daemon that the runner can reach. The job mounts `/var/run/docker.sock`. If the socket is somewhere else on your host, set `host` in `[runners.docker]` to that socket.
- A build directory at the same path on the host and inside the job. The scanner runs as a sibling container and bind-mounts files from the job, so the Docker daemon must see the same path. Use the same path for `builds_dir` and for the Docker volume.
- The runner tag `stackgen-docker`. If your runner uses another tag, change `tags` in `.gitlab-ci.yml`.

Steps:

1. In GitLab, open **Settings > CI/CD > Runners > New project runner**. Add the tag `stackgen-docker`, leave **Run untagged jobs** off, and create the runner. Copy the `glrt-` token from the page.
2. Install GitLab Runner on the host. Follow the GitLab install guide for your operating system.
3. Register the runner. Use your GitLab URL if you're on a self-managed instance. Replace `<BUILDS_DIR>` with an absolute path on the host, such as `/home/<user>/gitlab-builds`.

   ```bash
   gitlab-runner register \
     --non-interactive \
     --url https://gitlab.com \
     --token "<glrt-token>" \
     --executor docker \
     --docker-image ubuntu:24.04 \
     --description "<runner-name>" \
     --docker-volumes "/var/run/docker.sock:/var/run/docker.sock" \
     --docker-volumes "<BUILDS_DIR>:<BUILDS_DIR>"
   ```

4. Open the runner's `config.toml`. As a root service it is usually `/etc/gitlab-runner/config.toml`. For a user-mode runner it is `~/.gitlab-runner/config.toml`. Then:
   - In the `[[runners]]` section, set `builds_dir = "<BUILDS_DIR>"`.
   - In the `[runners.docker]` section, set `host` only if the Docker socket is not at the default path.
5. Start the runner. Run `gitlab-runner run` in a terminal, or install it as a service with `gitlab-runner install` and `gitlab-runner start`. Keep the Docker daemon running too.
6. Check that the runner shows as online under **Settings > CI/CD > Runners**.

The `glrt-` token and `config.toml` are secrets. Don't paste them into chat, and don't commit them.

## What a first run should show

Expected results with the sample code in this repository and the workspace governance used when this guide was written:

| Scan | Expected result | Job effect |
|---|---|---|
| `terraform` | Two findings in `terraform/main.tf`: `STACKGEN_AWS_SECURITY_GROUP_046` (high) and `STACKGEN_AWS_SECURITY_GROUP_047` (low) | Exit `1`. The job fails. |
| `helm` | No violations | Exit `0`. |

A red Terraform scan on this sample is the expected result, not a setup problem. A setup problem shows as exit `3` with a message such as `needs the CI variable`, `is still a placeholder`, `HTTP 403`, or `HTTP 503`. See [Troubleshooting](#troubleshooting).

Where to look:

- The job log prints one line per violation and a summary for each scan.
- The job artifacts contain `reports/governance/<id>/scan.log` for the full scanner output, plus the JSON and SARIF reports.

## Merge request requirements

- GitLab.com requires a verified account before pipelines run, even with your own runner. Verify the account under **Pipelines**.
- A branch that shares no history with the default branch can't merge. GitLab then reports `yaml invalid` on the merge request pipeline. Merge the default branch into the branch and resolve conflicts first.
- **Delete source branch** removes the branch after the merge. Turn it off if you want to keep the branch.

## Adapting it to another project

- Change the runner tag in `.gitlab-ci.yml` if your runner uses a different tag.
- Change the `path` entries in `.stackgen/governance-policy-scan.yaml` to your folders. Add an entry for each folder you want scanned.
- The Helm version (3.17.3) is set in the `before_script` of `.gitlab-ci.yml`. Change it there.
- The scanner image tag is `latest`, so a new image can change results. Pin the image if you need repeatable results.

## Reports and artifacts

| Path | Contents |
|---|---|
| `reports/governance/<id>/scan-results.json` | Summary and violations |
| `reports/governance/<id>/scan-results.sarif` | SARIF |
| `reports/governance/<id>/scan.log` | Full scanner output |
| `reports/governance/helm/rendered/` | Rendered Helm manifests (Helm scan only) |

The job keeps these as artifacts for 7 days.

## Not ported yet

- PR and MR comments, and inline review comments. The GitHub workflows still post these.
- Code Quality and SARIF views in GitLab. The SARIF files are artifacts only.
- Path filtering. Every merge request runs both scans.

## Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| `scan 'helm' needs the CI variable ...` | Variable not set, or set as Protected on an unprotected branch | Add the variable as masked, and turn off Protected |
| `is still a placeholder` | A `<...>` value is left in the config | Replace it with the real value |
| `yaml invalid` on a merge request pipeline | The branch can't merge into the default branch (unrelated history or conflicts) | Merge the default branch into the branch and resolve conflicts |
| The job stays pending | No online runner has the tag `stackgen-docker` | Start `gitlab-runner run`, and check the tag in **Settings > CI/CD > Runners** |
| "Before you can run pipelines, we need to verify your account" | GitLab.com account isn't verified | Verify the account under **Pipelines** |
| A bind-mount or "no such file" error in the scan step | The build folder isn't at the same path on the host | Check `builds_dir` and the Docker `volumes` in `config.toml` |
| HTTP 403 on the bundle | Token has no access to the workspace | Use a token for that workspace, or change `STACKGEN_WORKSPACE_ID` |
| HTTP 503 on the bundle | No governance assigned to the workspace | Assign a governance configuration that pins OPA resource policies |
