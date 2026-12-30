"""Unit tests for PR validator and safe auto-merge eligibility rules."""

from __future__ import annotations

import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

_VALID_BODY = """\
## Summary
Add a sanitized studio apartment community profile example.

## Mandatory Checklist
- [x] I confirmed this PR contains ZERO personal data, tokens, credentials, real IPs, or real MAC addresses
- [x] I ran `ruff check .`, `pytest -v`, and `python3 tools/check_privacy_leaks.py`
"""


def test_low_risk_docs_and_profile_pr_eligible() -> None:
    from tools.verify_pr import verify_pr

    res = verify_pr(
        title="docs: add smart apartment profile",
        body=_VALID_BODY,
        labels=set(),
        changed_files=["docs/cloud-oci-tailscale.md", "profiles/smart_apartment_example.json"],
        repo_root=REPO_ROOT,
    )
    assert res["valid"] is True
    assert res["eligible"] is True
    assert res["errors"] == []


def test_code_pr_requires_label_for_auto_merge() -> None:
    from tools.verify_pr import verify_pr

    res_no_label = verify_pr(
        title="fix: camera night scene contrast",
        body=_VALID_BODY,
        labels=set(),
        changed_files=["custom_components/ha_simulator_lab/camera.py"],
        repo_root=REPO_ROOT,
    )
    assert res_no_label["valid"] is True
    assert res_no_label["eligible"] is False

    res_labeled = verify_pr(
        title="fix: camera night scene contrast",
        body=_VALID_BODY,
        labels={"auto-merge"},
        changed_files=["custom_components/ha_simulator_lab/camera.py"],
        repo_root=REPO_ROOT,
    )
    assert res_labeled["valid"] is True
    assert res_labeled["eligible"] is True


def test_missing_summary_unchecked_privacy_and_leaks_rejected() -> None:
    from tools.verify_pr import verify_pr

    bad_body = (
        "## Summary\n<!-- untouched -->\n"
        "## Mandatory Checklist\n"
        "- [ ] I confirmed this PR contains ZERO personal data\n"
    )
    res = verify_pr(
        title="short",
        body=bad_body + "token: ghp_" + "A" * 24,
        labels=set(),
        changed_files=["README.md"],
        repo_root=REPO_ROOT,
    )
    assert res["valid"] is False
    assert res["eligible"] is False
    joined = " ".join(res["errors"])
    assert "title" in joined.lower()
    assert "summary" in joined.lower()
    assert "privacy checkbox" in joined.lower()
    assert "leak" in joined.lower()


def test_invalid_profile_json_rejected(tmp_path: Path) -> None:
    from tools.verify_pr import validate_profile_file

    prof = tmp_path / "bad.json"
    prof.write_text(
        json.dumps(
            {
                "schema_version": 2,
                "name": "",
                "devices": [{"template_id": "nonexistent_gadget", "name": "Bad"}],
                "api_token": "oops",
            }
        ),
        encoding="utf-8",
    )
    errors = validate_profile_file(prof, {"light", "switch"}, "profiles/bad.json")
    assert any("schema_version" in e for e in errors)
    assert any("name" in e for e in errors)
    assert any("template_id" in e for e in errors)
    assert any("secret" in e for e in errors)
