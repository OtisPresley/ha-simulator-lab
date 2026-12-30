## Summary
<!-- Describe the documentation or community profile addition/update. Replace this comment with real text. -->

## Auto-Merge Eligibility
PRs that only change `docs/`, `README.md`, `profiles/`, or `.github/*TEMPLATE*` files and pass all CI checks + this checklist are eligible for automatic squash merge.

## Mandatory Checklist
- [ ] I confirmed this PR contains ZERO personal data, tokens, credentials, real IPs, or real MAC addresses
- [ ] If adding/editing `profiles/*.json`, I verified `schema_version: 1` and ran `python3 tools/check_privacy_leaks.py`
