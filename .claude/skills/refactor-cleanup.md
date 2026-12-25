---
name: refactor-cleanup
description: Recipe to follow whenever deleting or renaming any file, symbol, or image tag. Catches doc / code drift before it ships. Load when you're about to remove or rename anything that other files might reference.
---

# Skill — refactor cleanup

You delete a file, rename a symbol, retire an image tag or move content between docs. Assume that the rest of the repo still uses the old name. Confirm; don't guess.

## Workflow

1. **Grep project-wide BEFORE deleting** — find every reference to the about-to-be-removed identifier:

   ```bash
   grep -rn "<removed-name>" \
       --include='*.md' --include='*.yaml' --include='*.yml' \
       --include='*.py' --include='*.toml' --include='*.sh' --include='*.json' \
       --exclude-dir=.venv --exclude-dir=.git --exclude-dir=__pycache__ \
       --exclude-dir=adr --exclude-dir=releases
   ```

2. **Update every match** in the same commit as the deletion or rename. Do not leave it for later.

3. **Register the removed name in `.github/drift-check.txt`** so CI catches future regressions. Format: one literal string per line; comments start with `#`. Group new entries under a dated comment block (e.g. `# 2026-05-19 — <reason>`).

4. **Maintenance**: entries that have been clean for ≥ 1 month can be removed from `.github/drift-check.txt`. The list is there to catch fresh drift.

5. **Historical references in ADRs and release reports are OK** — The CI grep excludes `docs/adr/` and `docs/releases/` by design, because they say what was removed and why. Never reword a quote in a record to satisfy the grep.

6. **Look for quoted text too.** GUI tests compare quotes and `path:line` citations word for word: `git grep -n "<file name>" -- gui scripts packages`. Then run `uv run python scripts/doc/check_docs.py`, which finds broken links and anchors.

## See also

- [ADR 0007 (DRY)](../../docs/adr/0007-dry-documentation-policy.md) — link-don't-duplicate.
- The drift-check step in `.github/workflows/ci.yml` is a hard gate on every push and PR.
