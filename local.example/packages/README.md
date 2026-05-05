# Packages

Each subdirectory is a self-contained automation package.

See the engine's `SPECS.md` for the full package specification.

## Minimal package structure

```
my_package/
  SPEC.md           # What it does, data sources, error handling
  workflow.json     # n8n workflow definition
```

## Package with scripts

```
my_package/
  SPEC.md
  workflow.json
  scripts/
    main.py         # Entry point — receives JSON stdin, returns JSON stdout
  tests/
    test_main.py    # Unit tests against saved fixtures
  fixtures/
    page.html       # Saved page HTML for testing
```

## Special directories

- `_shared/subworkflows/` — Subworkflows shared across multiple packages
  (e.g., calendar parsing). Synced to n8n alongside engine subworkflows.
