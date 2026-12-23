# Contributing

Thanks for contributing to JaaJSoft Workspace!

## Contribution Workflow

1. Fork the repository.
2. Create a feature branch (`git checkout -b feature/my-change`).
3. Make your changes and add tests if applicable.
4. Open a pull request.

## Running the Tests

```bash
uv sync --python 3.14
uv run python manage.py test workspace.files           # one module, here files
(cd scripts/frontend && npm ci)                        # once, for the frontend tests
node --test "workspace/*/tests/js/**/*.test.js"        # frontend helpers, Node 22 or later
```

## Contributor License Grant

By submitting a contribution (code, documentation, or other materials), you
agree that:

1. You have the right to submit the contribution.
2. You grant JaaJSoft a perpetual, worldwide, non-exclusive, royalty-free license
   to use, modify, distribute, and relicense your contribution as part of JaaJSoft
   Workspace under the Business Source License 1.1, the Change License (MIT),
   and any commercial licenses for hosted or managed offerings.

If you are contributing on behalf of your employer, ensure you have written
permission to do so.
