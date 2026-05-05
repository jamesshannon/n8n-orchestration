"""Centralized path resolution for framework and local content.

The engine (public repo) contains framework code: shared/, server/, healer/,
tooling/, templates/. The local repo (private) contains user content: packages,
config, and site-specific subworkflows.

Set N8N_SCRIPTS_LOCAL to point to your local repo. Default: ./local relative
to the engine root.
"""

import os
from pathlib import Path

# Engine root (where shared/, server/, healer/ live)
ENGINE_ROOT = Path(__file__).resolve().parent.parent

# Local root (user's packages, config, subworkflows)
_local_env = os.environ.get("N8N_SCRIPTS_LOCAL")
LOCAL_ROOT = Path(_local_env) if _local_env else ENGINE_ROOT / "local"
if not LOCAL_ROOT.is_absolute():
    LOCAL_ROOT = (ENGINE_ROOT / LOCAL_ROOT).resolve()

# Local content paths
PACKAGES_DIR = LOCAL_ROOT / "packages"
LOCAL_CONFIG_DIR = LOCAL_ROOT / "config"
LOCAL_SUBWORKFLOWS_DIR = LOCAL_ROOT / "packages" / "_shared" / "subworkflows"

# Engine paths
TEMPLATES_DIR = ENGINE_ROOT / "templates"
ENGINE_SUBWORKFLOWS_DIR = TEMPLATES_DIR / "subworkflows"
