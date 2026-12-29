## Summary

<!-- Briefly explain what this PR changes and why. Link related issues (e.g., Fixes #123). -->

## Type of Change

- [ ] Bug fix
- [ ] Feature
- [ ] Performance / reliability
- [ ] Security hardening
- [ ] Documentation / release

## Security & Quality Checklist

- [ ] Preserves fail-closed Docker `--network=none` sandbox and patch-path/symlink validation (no host execution, no `--unsafe-paths`).
- [ ] Preserves WebAuthn (`UV=1`) human approval enforcement (no scripted/CLI/MCP/header bypasses).
- [ ] If `frontend/` changed, rebuilt committed `veripr/web/` via `cd frontend && npm run typecheck && npm run build`.
- [ ] If GitHub workflows changed, all third-party actions remain pinned to 40-character commit SHAs.
- [ ] Updated relevant docs and tests (no fabricated benchmarks or tuned held-out PRs).

## Verification

<!-- Paste exact commands run and their results. -->

- [ ] `pytest tests -v -rs`
- [ ] Frontend / VS Code / Mobile checks (if touched)
