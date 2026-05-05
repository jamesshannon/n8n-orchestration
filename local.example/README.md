# Local Repo Setup

This directory is a template for your local (private) repo. It contains
your packages, config, and site-specific subworkflows.

## Quick start

```bash
# Copy this template to create your local repo
cp -r local.example local
cd local
git init

# Edit config files
cp config/browsers.example.json config/browsers.json
cp config/n8n_env.example.json config/n8n_env.json
cp config/settings.example.json config/settings.json
# Edit each file with your actual values

# Create your first package
mkdir -p packages/my_package/scripts
# See the engine's SPECS.md for the package structure
```

## Structure

```
local/
  packages/           # Your automation packages
    _shared/          # Cross-package resources
      subworkflows/   # Subworkflows shared across packages
    my_package/       # A package
      SPEC.md
      workflow.json
      scripts/
        main.py
      tests/
      fixtures/
  config/
    browsers.json     # Browser profile registry
    n8n_env.json      # n8n environment variable schema
    settings.json     # Server settings
  compose.yml         # CloakBrowser container definitions
  CLAUDE.md           # Your project-specific conventions
```

## Docker

CloakBrowser containers are defined in `compose.yml` here, not in the
engine's compose files. Start them separately:

```bash
docker compose -f local/compose.yml up -d
```

They join the `n8n-automation` network created by the engine's compose.
