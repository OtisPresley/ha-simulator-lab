## Summary
<!-- Describe the new or updated protocol simulator pack. Replace this comment with real text. -->

## Pack Classification
- [ ] Open-standard pack (`category = "open_standard"`, enabled by default)
- [ ] Opt-in vendor pack (`category = "vendor_opt_in"`, `default_enabled = False`)

## Protocol & Dual-Networking Checklist
- [ ] Supports both `isolated_ipam` and `port_multiplex` via `NetworkAllocator`
- [ ] Zero external pip dependencies (or documented container requirement)
- [ ] Loopback protocol socket tests added in `tests/test_simulators.py`
- [ ] No personal hostnames, IPs, MACs, SSIDs, or credentials in defaults or fixtures

## Mandatory Checklist
- [ ] I confirmed this PR contains ZERO personal data, tokens, credentials, real IPs, or real MAC addresses
- [ ] I ran `ruff check .`, `pytest -v`, and `python3 tools/check_privacy_leaks.py`
