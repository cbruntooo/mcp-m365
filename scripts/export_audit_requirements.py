"""Export every locked registry package for audit, including other-platform entries.

Do not install this marker-free inventory. It is input to pip-audit's disabled-pip,
hash-required mode; deployment installation always uses uv sync --locked.
"""

from pathlib import Path
import re
import sys
import tomllib


def export(lock_path: Path, destination: Path) -> int:
    lock = tomllib.loads(lock_path.read_text())
    requirements = []
    for package in lock["package"]:
        source = package["source"]
        if source == {"editable": "."} and package["name"] == "shared-mailbox-mcp":
            continue
        if source != {"registry": "https://pypi.org/simple"}:
            raise ValueError("Audit inventory requires public PyPI packages only.")
        name, version = package["name"], package["version"]
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", name):
            raise ValueError("Unexpected locked package name.")
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.!+_-]*", version):
            raise ValueError("Unexpected locked package version.")
        artifacts = package.get("wheels", []) + ([package["sdist"]] if "sdist" in package else [])
        hashes = sorted({artifact["hash"] for artifact in artifacts})
        if not hashes or not all(re.fullmatch(r"sha256:[0-9a-f]{64}", value) for value in hashes):
            raise ValueError("A locked package lacks valid distribution hashes.")
        requirements.append(f"{name}=={version} " + " ".join(f"--hash={value}" for value in hashes))
    destination.write_text("\n".join(sorted(requirements)) + "\n")
    return len(requirements)


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("Usage: export_audit_requirements.py OUTPUT_PATH")
    count = export(Path("uv.lock"), Path(sys.argv[1]))
    print(f"Exported {count} exact locked third-party packages for advisory audit.")
