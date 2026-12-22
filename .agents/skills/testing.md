---
name: testing
description: Instructions for writing tests in the pyledger project
---

# Skill: Writing Tests in Pyledger Project

## Instructions

- Always write tests to validate behavior.
- Tests are in a file that starts with `test_`.
- This project uses a custom runner that's a subset of `pytest`, with parallel execution support.
- Test methods are any function in a `test_` file that starts with `test_`.
- Do not use test classes.
- Run specific tests with `uv run main.py test path/to/test_file.py` or `-k EXPRESSION`.
- Validate Beancount conformance against upstream `beancount` in conformance tests.
