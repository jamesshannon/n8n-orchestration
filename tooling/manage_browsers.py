"""Manage the browser profile registry.

CLI for listing, adding, removing, and validating browser profiles
in config/browsers.json.

Usage:
    python tooling/manage_browsers.py list
    python tooling/manage_browsers.py add <name> --service <service> --seed <seed>
    python tooling/manage_browsers.py remove <name>
    python tooling/manage_browsers.py validate
"""

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from shared.paths import ENGINE_ROOT, PACKAGES_DIR, LOCAL_CONFIG_DIR

REGISTRY_PATH = LOCAL_CONFIG_DIR / "browsers.json"


def load_registry() -> dict:
    if not REGISTRY_PATH.exists():
        print(f"Registry not found: {REGISTRY_PATH}", file=sys.stderr)
        sys.exit(1)
    return json.loads(REGISTRY_PATH.read_text())


def save_registry(registry: dict) -> None:
    REGISTRY_PATH.write_text(json.dumps(registry, indent=2) + "\n")


# ---------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------

def cmd_list(args):
    """List all browser profiles."""
    registry = load_registry()
    profiles = registry.get("profiles", {})

    if not profiles:
        print("No profiles configured.")
        return

    for name, entry in profiles.items():
        print(f"  {name}")
        print(f"    service:       {entry['service']}")
        print(f"    host CDP port: {entry['host_cdp_port']}")
        print(f"    host VNC port: {entry['host_vnc_port']}")
        print(f"    fingerprint:   {entry['fingerprint_seed']}")
        print(f"    timezone:      {entry['timezone']}")
        print(f"    locale:        {entry['locale']}")
        print()


def cmd_add(args):
    """Add a new browser profile."""
    registry = load_registry()
    profiles = registry.get("profiles", {})

    if args.name in profiles:
        print(f"Profile '{args.name}' already exists.", file=sys.stderr)
        sys.exit(1)

    # Auto-assign ports if not specified
    existing_cdp = [p["host_cdp_port"] for p in profiles.values()]
    existing_vnc = [p["host_vnc_port"] for p in profiles.values()]
    cdp_port = args.cdp_port or (max(existing_cdp) + 1 if existing_cdp else 9222)
    vnc_port = args.vnc_port or (max(existing_vnc) + 1 if existing_vnc else 5900)

    profiles[args.name] = {
        "service": args.service,
        "host_cdp_port": cdp_port,
        "host_vnc_port": vnc_port,
        "fingerprint_seed": args.seed,
        "timezone": args.timezone,
        "locale": args.locale,
    }

    registry["profiles"] = profiles
    save_registry(registry)
    print(f"Added profile '{args.name}'.")
    print(f"\nAdd this service to docker-compose.yml:\n")
    print(f"  {args.service}:")
    print(f"    build:")
    print(f"      context: ./docker/cloakbrowser")
    print(f"    ports:")
    print(f"      - \"{cdp_port}:9222\"")
    print(f"      - \"{vnc_port}:5900\"")
    print(f"    environment:")
    print(f"      - CLOAKBROWSER_FINGERPRINT_SEED={args.seed}")
    print(f"      - CLOAKBROWSER_TIMEZONE={args.timezone}")
    print(f"      - CLOAKBROWSER_LOCALE={args.locale}")
    print(f"    volumes:")
    print(f"      - {args.service.replace('-', '_')}_data:/data")
    print(f"    restart: unless-stopped")


def cmd_remove(args):
    """Remove a browser profile."""
    registry = load_registry()
    profiles = registry.get("profiles", {})

    if args.name not in profiles:
        print(f"Profile '{args.name}' not found.", file=sys.stderr)
        sys.exit(1)

    del profiles[args.name]
    registry["profiles"] = profiles
    save_registry(registry)
    print(f"Removed profile '{args.name}'.")
    print("Remember to also remove the corresponding docker-compose service.")


def cmd_validate(args):
    """Validate registry against docker-compose and package scripts."""
    registry = load_registry()
    profiles = registry.get("profiles", {})
    errors = []

    # Check for duplicate ports
    cdp_ports = {}
    vnc_ports = {}
    for name, entry in profiles.items():
        cdp = entry["host_cdp_port"]
        vnc = entry["host_vnc_port"]
        if cdp in cdp_ports:
            errors.append(f"Duplicate CDP port {cdp}: {name} and {cdp_ports[cdp]}")
        cdp_ports[cdp] = name
        if vnc in vnc_ports:
            errors.append(f"Duplicate VNC port {vnc}: {name} and {vnc_ports[vnc]}")
        vnc_ports[vnc] = name

    # Check docker-compose services
    for compose_file in ["docker-compose.yml", "docker-compose.dev.yml"]:
        compose_path = ENGINE_ROOT / compose_file
        if compose_path.exists():
            content = compose_path.read_text()
            for name, entry in profiles.items():
                if entry["service"] not in content:
                    errors.append(
                        f"Service '{entry['service']}' (profile '{name}') "
                        f"not found in {compose_file}"
                    )

    # Check package PROFILE constants reference valid profiles
    for pkg_dir in sorted(PACKAGES_DIR.iterdir()):
        main_py = pkg_dir / "scripts" / "main.py"
        if not main_py.exists():
            continue
        content = main_py.read_text()
        for line in content.splitlines():
            if line.strip().startswith("PROFILE"):
                # Extract quoted string value
                for quote in ['"', "'"]:
                    if quote in line:
                        parts = line.split(quote)
                        if len(parts) >= 3:
                            profile_name = parts[1]
                            if profile_name not in profiles:
                                errors.append(
                                    f"Package '{pkg_dir.name}' references profile "
                                    f"'{profile_name}' which is not in the registry"
                                )
                            break

    if errors:
        print("Validation errors:")
        for e in errors:
            print(f"  - {e}")
        sys.exit(1)
    else:
        print(f"OK — {len(profiles)} profiles validated.")


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(description="Manage browser profile registry")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("list", help="List all profiles")

    add_p = sub.add_parser("add", help="Add a new profile")
    add_p.add_argument("name", help="Profile name (e.g., example_com)")
    add_p.add_argument("--service", required=True, help="Docker service name")
    add_p.add_argument("--seed", type=int, required=True, help="Fingerprint seed")
    add_p.add_argument("--cdp-port", type=int, help="Host CDP port (auto-assigned if omitted)")
    add_p.add_argument("--vnc-port", type=int, help="Host VNC port (auto-assigned if omitted)")
    add_p.add_argument("--timezone", default="America/Los_Angeles")
    add_p.add_argument("--locale", default="en-US")

    rm_p = sub.add_parser("remove", help="Remove a profile")
    rm_p.add_argument("name", help="Profile name to remove")

    sub.add_parser("validate", help="Validate registry against compose and packages")

    args = parser.parse_args()
    cmd = {"list": cmd_list, "add": cmd_add, "remove": cmd_remove, "validate": cmd_validate}
    cmd[args.command](args)


if __name__ == "__main__":
    main()
