---
name: verification
description: Instructions for verifying any change to this project
---

# Skill: Verifying Changes

This skill provides instructions on how to thoroughly verify any changes made to the `pyledger` project before submitting them.

## Context

Use this skill whenever you complete code changes, add features, or fix bugs, to ensure there are no regressions.

## Verification Workflow

The project uses `uv` to manage Python 3.14 and dependencies, so `uv run` will automatically set up `.venv` if needed.

### 1. Fast Checks (Iterative Development)

While developing, use these fast **in order** checks frequently to catch issues early:

1. **Test Specific Files**: Run tests against only the files you modified to verify your changes immediately:

   ```sh
   uv run main.py test pyledger/path/to/file/changed
   ```

2. **Typecheck the Code**: Run static type checking:

   ```sh
   uv run main.py typecheck
   ```

3. **Lint the Code**: Check for style issues and basic code errors:

   ```sh
   uv run main.py lint
   ```

### 2. Final Verification (Required)

Before submitting or considering the changes fully done, you **MUST** run the comprehensive validation command (which runs `audit`, `lint`, `typecheck`, and `test`):

```sh
uv run main.py validate
```
