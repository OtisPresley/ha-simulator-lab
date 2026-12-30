#!/usr/bin/env python3
"""PR metadata, checklist, privacy, and community profile validator.

Reads PR metadata from environment variables (safe against shell injection):
  - ``PR_TITLE``
  - ``PR_BODY``
  - ``PR_LABELS`` (comma-separated or JSON list)
  - ``CHANGED_FILES_JSON`` (JSON list of repo-relative file paths)

Also determines whether a passing PR is eligible for safe auto-merge:
  - Every changed file is under the low-risk allowlist (docs, README, profiles,
    issue/PR templates), OR the maintainer-applied ``auto-merge`` label is set.
  - All validation checks above still pass.
"""

from __future__ import annotations

import argparse
import ast
import json
import os
import re
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tools.check_privacy_leaks import scan_text  # noqa: E402

_SECRET_KEY_RE = re.compile(
    r"(?:password|passwd|secret|token|api[_-]?key|auth(?:orization)?|cookie|"
    r"passphrase|psk|community|pin|lock[_-]?code|private[_-]?key)",
    re.IGNORECASE,
)

_PRIVACY_CHECKBOX_RE = re.compile(r"-\s*\[[xX]\]\s*.*zero\s+personal\s+data", re.IGNORECASE)
_HTML_COMMENT_RE = re.compile(r"<!--.*?-->", re.DOTALL)

LOW_RISK_EXACT = frozenset(
    {
        "README.md",
        ".github/pull_request_template.md",
    }
)
LOW_RISK_PREFIXES: tuple[str, ...] = (
    "docs/",
    "profiles/",
    ".github/ISSUE_TEMPLATE/",
    ".github/PULL_REQUEST_TEMPLATE/",
)


def _load_valid_template_ids(repo_root: Path = REPO_ROOT) -> set[str]:
    """Read VIRTUAL_DEVICE_TEMPLATES keys from const.py via AST (stdlib-only)."""
    const_path = repo_root / "custom_components" / "ha_simulator_lab" / "const.py"
    if not const_path.is_file():
        return set()
    tree = ast.parse(const_path.read_text(encoding="utf-8"), filename=str(const_path))
    for node in tree.body:
        target_name = None
        value_node = None
        if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            target_name = node.target.id
            value_node = node.value
        elif isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            target_name = node.targets[0].id
            value_node = node.value
        if target_name == "VIRTUAL_DEVICE_TEMPLATES" and isinstance(value_node, ast.Dict):
            keys: set[str] = set()
            for key in value_node.keys:
                if isinstance(key, ast.Constant) and isinstance(key.value, str):
                    keys.add(key.value)
            return keys
    return set()


def _scrub_secrets(obj: Any) -> Any:
    if isinstance(obj, dict):
        return {
            str(k): ("<redacted>" if _SECRET_KEY_RE.search(str(k)) else _scrub_secrets(v))
            for k, v in obj.items()
        }
    if isinstance(obj, list):
        return [_scrub_secrets(item) for item in obj]
    return obj


def _extract_summary_section(body: str) -> str:
    """Return text under `## Summary` with HTML comments stripped."""
    if not body:
        return ""
    match = re.search(r"^##\s+Summary\s*$(.*?)(?=^##\s+|\Z)", body, flags=re.MULTILINE | re.DOTALL | re.IGNORECASE)
    if not match:
        return ""
    cleaned = _HTML_COMMENT_RE.sub("", match.group(1)).strip()
    return cleaned


def _parse_labels(raw: str) -> set[str]:
    text = (raw or "").strip()
    if not text:
        return set()
    if text.startswith("["):
        try:
            items = json.loads(text)
            if isinstance(items, list):
                return {str(i).strip().lower() for i in items if str(i).strip()}
        except json.JSONDecodeError:
            pass
    return {part.strip().lower() for part in text.split(",") if part.strip()}


def _is_low_risk_path(path_str: str) -> bool:
    norm = path_str.strip().lstrip("./").replace("\\", "/")
    if not norm or ".." in norm.split("/"):
        return False
    if norm in LOW_RISK_EXACT:
        return True
    return any(norm.startswith(prefix) for prefix in LOW_RISK_PREFIXES)


def validate_profile_file(path: Path, valid_templates: set[str], rel_path: str) -> list[str]:
    """Validate a community profile JSON file."""
    errors: list[str] = []
    if not path.is_file():
        return errors
    try:
        raw_text = path.read_text(encoding="utf-8")
    except OSError as err:
        return [f"{rel_path}: unreadable ({err})"]

    for leak in scan_text(raw_text, rel_path):
        errors.append(f"{rel_path}:{leak['line']}: privacy/secret leak ({leak['kind']})")

    try:
        data = json.loads(raw_text)
    except json.JSONDecodeError as err:
        return [*errors, f"{rel_path}: invalid JSON ({err})"]

    if not isinstance(data, dict):
        return [*errors, f"{rel_path}: root must be a JSON object"]
    if data.get("schema_version") != 1:
        errors.append(f"{rel_path}: schema_version must be 1")
    if not str(data.get("name") or "").strip():
        errors.append(f"{rel_path}: 'name' must be a non-empty string")

    devices = data.get("devices")
    if not isinstance(devices, list):
        errors.append(f"{rel_path}: 'devices' must be a list")
    else:
        for idx, dev in enumerate(devices):
            if not isinstance(dev, dict):
                errors.append(f"{rel_path}: devices[{idx}] must be an object")
                continue
            tid = str(dev.get("template_id") or "").strip()
            if not tid or (valid_templates and tid not in valid_templates):
                errors.append(f"{rel_path}: devices[{idx}] has invalid template_id '{tid}'")

    if _scrub_secrets(data) != data:
        errors.append(f"{rel_path}: contains unredacted secret-bearing key(s)")

    return errors


def verify_pr(
    *,
    title: str,
    body: str,
    labels: set[str],
    changed_files: list[str],
    repo_root: Path = REPO_ROOT,
) -> dict[str, Any]:
    """Validate PR metadata, privacy compliance, and profiles; compute auto-merge eligibility."""
    errors: list[str] = []
    clean_title = (title or "").strip()
    clean_body = body or ""

    if len(clean_title) < 8:
        errors.append("PR title must be at least 8 characters describing the change.")

    summary = _extract_summary_section(clean_body)
    if not summary:
        errors.append("PR body must include a non-empty '## Summary' section (replace placeholder comment).")

    if not _PRIVACY_CHECKBOX_RE.search(clean_body):
        errors.append(
            "Mandatory privacy checkbox must be checked "
            "(e.g. '- [x] I confirmed this PR contains ZERO personal data...')."
        )

    for leak in scan_text(clean_title, "PR_TITLE"):
        errors.append(f"PR title contains potential leak ({leak['kind']}).")
    for leak in scan_text(clean_body, "PR_BODY"):
        errors.append(f"PR body line {leak['line']} contains potential leak ({leak['kind']}).")

    valid_templates = _load_valid_template_ids(repo_root)
    for rel in changed_files:
        norm = rel.strip().lstrip("./").replace("\\", "/")
        if norm.startswith("profiles/") and norm.endswith(".json"):
            errors.extend(validate_profile_file(repo_root / norm, valid_templates, norm))

    all_low_risk = bool(changed_files) and all(_is_low_risk_path(f) for f in changed_files)
    has_label = "auto-merge" in labels
    eligible = (not errors) and (all_low_risk or has_label)

    if errors:
        reason = "Validation failed"
    elif all_low_risk:
        reason = "All changed files are in the low-risk docs/profile/template allowlist"
    elif has_label:
        reason = "Maintainer 'auto-merge' label applied and all checks passed"
    else:
        reason = "Touches code/workflows/config; requires manual maintainer review (or 'auto-merge' label)"

    return {
        "valid": not errors,
        "eligible": eligible,
        "reason": reason,
        "errors": errors,
        "changed_files_count": len(changed_files),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Validate PR metadata, privacy checks, and community profiles")
    parser.add_argument("--repo-root", default=str(REPO_ROOT), help="Repository root path")
    args = parser.parse_args(argv)

    title = os.environ.get("PR_TITLE", "")
    body = os.environ.get("PR_BODY", "")
    labels = _parse_labels(os.environ.get("PR_LABELS", ""))
    raw_files = os.environ.get("CHANGED_FILES_JSON", "[]")
    try:
        parsed_files = json.loads(raw_files)
        changed_files = [str(f) for f in parsed_files] if isinstance(parsed_files, list) else []
    except json.JSONDecodeError:
        changed_files = []

    result = verify_pr(
        title=title,
        body=body,
        labels=labels,
        changed_files=changed_files,
        repo_root=Path(args.repo_root),
    )

    gh_out = os.environ.get("GITHUB_OUTPUT")
    if gh_out:
        with open(gh_out, "a", encoding="utf-8") as fh:
            fh.write(f"eligible={'true' if result['eligible'] else 'false'}\n")
            fh.write(f"valid={'true' if result['valid'] else 'false'}\n")

    if result["errors"]:
        print("PR validation FAILED:")
        for err in result["errors"]:
            print(f"  - {err}")
        return 1

    print(f"PR validation PASS ({result['changed_files_count']} changed file(s))")
    print(f"Auto-merge eligible: {result['eligible']} — {result['reason']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
