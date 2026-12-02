#!/usr/bin/env python3
"""Run every scan listed in .stackgen/governance-policy-scan.yaml.

Each entry calls the same scan.sh that the GitHub workflows use:
  type tf   -> .github/actions/tf-governance/scan.sh
  type k8s  -> .github/actions/helm-governance/scan.sh

base-api and workspace-id fall back to STACKGEN_API_URL and
STACKGEN_WORKSPACE_ID. The token comes from the CI variable named by
token-env (default STACKGEN_TOKEN). Token values are never printed.

Exit codes: 0 all scans passed, 1 a scan found a high-severity violation,
3 the config is invalid or a scan did not run.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlsplit

import yaml

REPO = Path(__file__).resolve().parents[1]
TAIL_LINES = 30  # shown in the job log only when a scan did not run
DEFAULT_CONFIG = REPO / ".stackgen" / "governance-policy-scan.yaml"
SCRIPTS = {
    "tf": ".github/actions/tf-governance/scan.sh",
    "k8s": ".github/actions/helm-governance/scan.sh",
}
PATH_VARIABLE = {"tf": "TERRAFORM_PATH", "k8s": "HELM_PATH"}
REPORT_ROOT = Path("reports") / "governance"
TOP_LEVEL_KEYS = {"version", "scans"}
SCAN_KEYS = {"id", "type", "path", "base-api", "workspace-id", "token-env"}
ID_PATTERN = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,62}[a-z0-9])?$")
ENV_PATTERN = re.compile(r"^[A-Z_][A-Z0-9_]*$")
UUID_PATTERN = re.compile(
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
)
SECRET_KEY_PATTERN = re.compile(r"token|secret|password", re.IGNORECASE)


class ConfigError(Exception):
    """The config file or the environment cannot run a scan."""


def check_not_placeholder(value, label):
    if "<" in value or ">" in value:
        raise ConfigError(f"{label} is still a placeholder: {value}")


def check_https_url(value, label):
    check_not_placeholder(value, label)
    parts = urlsplit(value)
    if parts.scheme != "https" or not parts.netloc or "@" in parts.netloc:
        raise ConfigError(f"{label} must be an https URL without credentials: {value}")
    if parts.query or parts.fragment:
        raise ConfigError(f"{label} must not contain a query or fragment: {value}")


def check_workspace_id(value, label):
    check_not_placeholder(value, label)
    if not UUID_PATTERN.match(value):
        raise ConfigError(f"{label} must be a UUID")


def validate_scan(entry, index, seen_ids):
    where = f"scans[{index}]"
    if not isinstance(entry, dict):
        raise ConfigError(f"{where} must be a mapping")
    for key in entry:
        if key not in SCAN_KEYS and SECRET_KEY_PATTERN.search(str(key)):
            raise ConfigError(
                f"{where} sets '{key}'. Put secrets in CI variables, not in this file."
            )
    unknown = set(entry) - SCAN_KEYS
    if unknown:
        raise ConfigError(f"{where} has unknown keys: {sorted(unknown)}")

    scan_id = entry.get("id")
    if not isinstance(scan_id, str) or not ID_PATTERN.match(scan_id):
        raise ConfigError(f"{where}.id must use lowercase letters, digits, and hyphens")
    if scan_id in seen_ids:
        raise ConfigError(f"duplicate scan id '{scan_id}'")
    seen_ids.add(scan_id)

    scan_type = entry.get("type")
    if scan_type not in SCRIPTS:
        raise ConfigError(f"{where}.type must be 'tf' or 'k8s'")

    path = entry.get("path")
    if not isinstance(path, str) or not path.strip():
        raise ConfigError(f"{where}.path is required")
    check_not_placeholder(path, f"{where}.path")
    relative = Path(path)
    if relative.is_absolute() or ".." in relative.parts:
        raise ConfigError(f"{where}.path must be relative and stay inside the repo: {path}")
    target = (REPO / relative).resolve()
    if target != REPO.resolve() and REPO.resolve() not in target.parents:
        raise ConfigError(f"{where}.path must stay inside the repo: {path}")
    if not target.is_dir():
        raise ConfigError(f"{where}.path does not exist: {path}")

    base_api = entry.get("base-api")
    if base_api is not None:
        if not isinstance(base_api, str):
            raise ConfigError(f"{where}.base-api must be a string")
        check_https_url(base_api, f"{where}.base-api")

    workspace_id = entry.get("workspace-id")
    if workspace_id is not None:
        workspace_id = str(workspace_id)
        check_workspace_id(workspace_id, f"{where}.workspace-id")

    token_env = entry.get("token-env", "STACKGEN_TOKEN")
    if not isinstance(token_env, str) or not ENV_PATTERN.match(token_env):
        raise ConfigError(
            f"{where}.token-env must be an environment variable name such as STACKGEN_TOKEN"
        )

    return {
        "id": scan_id,
        "type": scan_type,
        "path": relative.as_posix(),
        "base_api": base_api,
        "workspace_id": workspace_id,
        "token_env": token_env,
    }


def load_config(config_path):
    try:
        data = yaml.safe_load(Path(config_path).read_text())
    except OSError as error:
        raise ConfigError(f"cannot read {config_path}: {error}") from None
    except yaml.YAMLError as error:
        raise ConfigError(f"invalid YAML in {config_path}: {error}") from None
    if not isinstance(data, dict):
        raise ConfigError("the config must be a mapping")
    unknown = set(data) - TOP_LEVEL_KEYS
    if unknown:
        raise ConfigError(f"unknown top-level keys: {sorted(unknown)}")
    if data.get("version") != 1:
        raise ConfigError("version must be 1")
    scans = data.get("scans")
    if not isinstance(scans, list) or not scans:
        raise ConfigError("scans must be a non-empty list")
    seen_ids = set()
    return [validate_scan(entry, index, seen_ids) for index, entry in enumerate(scans)]


def resolve(scan, env):
    """Fill in URL, workspace, and token for one scan. Errors never include a token value."""
    label = f"scan '{scan['id']}'"
    base_api = scan["base_api"] or env.get("STACKGEN_API_URL", "")
    if not base_api:
        raise ConfigError(f"{label} has no base-api, and STACKGEN_API_URL is not set")
    check_https_url(base_api, f"{label} base-api")

    workspace_id = scan["workspace_id"] or env.get("STACKGEN_WORKSPACE_ID", "")
    if not workspace_id:
        raise ConfigError(f"{label} has no workspace-id, and STACKGEN_WORKSPACE_ID is not set")
    check_workspace_id(workspace_id, f"{label} workspace-id")

    token = env.get(scan["token_env"], "")
    if not token:
        raise ConfigError(f"{label} needs the CI variable {scan['token_env']}, which is not set")
    return {"api": base_api, "workspace": workspace_id, "token": token}


def build_command(scan, settings, root, base_env, all_token_envs):
    report = root / REPORT_ROOT / scan["id"] / "scan-results.json"
    env = {key: value for key, value in base_env.items() if key not in all_token_envs}
    env.update(
        {
            "GITHUB_WORKSPACE": str(root),
            "STACKGEN_API_URL": settings["api"],
            "STACKGEN_WORKSPACE_ID": settings["workspace"],
            "STACKGEN_TOKEN": settings["token"],
            PATH_VARIABLE[scan["type"]]: scan["path"],
            "OUTPUT_FILE": report.relative_to(root).as_posix(),
        }
    )
    command = ["bash", str(root / SCRIPTS[scan["type"]])]
    return command, env, report.parent


def violation_lines(report):
    """One line per violation in a scan-results.json file. Empty if the file is missing."""
    if not report.exists():
        return []
    data = json.loads(report.read_text())
    lines = []
    for violation in data.get("violations") or []:
        lines.append(
            f"  [{violation.get('severity', '?')}] {violation.get('rule_id', '?')} "
            f"{violation.get('address', '?')}: {violation.get('message', '')}"
        )
    return lines


def log_tail(log_path):
    lines = log_path.read_text(errors="replace").splitlines()
    return lines[-TAIL_LINES:]


def main(argv=None):
    parser = argparse.ArgumentParser(description="Run the governance scans in the config file.")
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    parser.add_argument(
        "--check-only", action="store_true", help="validate the config and CI variables, then stop"
    )
    args = parser.parse_args(argv)

    base_env = dict(os.environ)
    try:
        scans = load_config(args.config)
        all_token_envs = {scan["token_env"] for scan in scans}
        plans = []
        for scan in scans:
            settings = resolve(scan, base_env)
            plans.append((scan, build_command(scan, settings, REPO, base_env, all_token_envs - {scan["token_env"]})))
    except ConfigError as error:
        print(f"Governance config error: {error}", file=sys.stderr)
        return 3

    if args.check_only:
        print(f"Config OK: {len(scans)} scan(s) in {args.config}")
        return 0

    results = []
    for scan, (command, env, report_dir) in plans:
        print(f"== scan {scan['id']} ({scan['type']}) path {scan['path']}", flush=True)
        if report_dir.exists():
            shutil.rmtree(report_dir)
        report_dir.mkdir(parents=True)
        # Full scanner output goes to a file, which the artifacts keep.
        # The job log only gets the summary below.
        log_path = report_dir / "scan.log"
        with log_path.open("w") as log:
            completed = subprocess.run(
                command, cwd=REPO, env=env, stdout=log, stderr=subprocess.STDOUT, check=False
            )
        code = completed.returncode
        results.append((scan["id"], code))

        rel_log = log_path.relative_to(REPO).as_posix()
        if code in (0, 1):
            violations = violation_lines(report_dir / "scan-results.json")
            if violations:
                print(f"  {len(violations)} violation(s):")
                print("\n".join(violations))
            else:
                print("  no violations")
        else:
            print(f"  scan did not run (exit {code}). Last {TAIL_LINES} lines:")
            print("\n".join(f"    {line}" for line in log_tail(log_path)))
        print(f"  full log: {rel_log}", flush=True)

    print("\nGovernance summary")
    for scan_id, code in results:
        status = {0: "passed", 1: "high-severity finding"}.get(code, "did not run")
        print(f"  {scan_id}: {status} (exit {code})")
    codes = [code for _, code in results]
    if any(code not in (0, 1) for code in codes):
        return 3
    return 1 if 1 in codes else 0


if __name__ == "__main__":
    sys.exit(main())
