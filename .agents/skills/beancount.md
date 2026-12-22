---
name: beancount
description: Beancount syntax, booking, and validation conformance guidance for pyledger
---

# Skill: Beancount Conformance

`pyledger` implements the Beancount v3 ledger format, booking, interpolation, padding, balance assertions, validation checks, error messages, printing, and formatting in pure Python.

## Key Invariants

- Directive sorting on the same date: `Open (-2) < Balance (-1) < other directives (0) < Document (1) < Close (2)`, tie-broken by `meta['lineno']`.
- Supported booking methods: `STRICT`, `STRICT_WITH_SIZE`, `FIFO`, `LIFO`, `HIFO`, `NONE`, `AVERAGE` (returns unsupported error matching upstream).
- Tolerances: inferred from fractional precision of postings multiplied by `tolerance_multiplier` (default `0.5`), overridden by `inferred_tolerance_default` (including `*` wildcard) and expanded by `infer_tolerance_from_cost` when enabled. Balance assertions use `tolerance_multiplier * 2` unless an explicit `~ tol` override is given.
- Built-in plugins: `plugin "beancount.plugins.<name>"` resolves to `pyledger.plugins.<name>`.
- Error messages match `beancount/beancount` wording and structure (`source`, `message`, `entry`).
