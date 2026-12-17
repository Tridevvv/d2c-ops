"""Check reviewed source asset inventory before Godot imports or CI builds."""

import hashlib
import json
from pathlib import Path
import struct
import sys

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "docs/agent-city/asset-manifest.json"
ASSET_DIRS = (
    "apps/agent-city/assets",
    "apps/dashboard/public/brand",
    "apps/dashboard/public/city",
)
ALLOWED = {".glb", ".png", ".jpg", ".jpeg", ".webp", ".ogg", ".wav"}
LEGACY = {
    "apps/dashboard/public/brand/d2c-mark.png",
    "apps/dashboard/public/city/district.webp",
    "apps/dashboard/public/city/stations.webp",
}


def check_embedded_glb(path):
    """Reject GLBs that refer to external resources."""
    with path.open("rb") as binary:
        magic, version, length = struct.unpack("<4sII", binary.read(12))
        if magic != b"glTF" or version != 2 or length != path.stat().st_size:
            raise ValueError("Invalid GLB header")
        chunk_length, chunk_type = struct.unpack("<I4s", binary.read(8))
        if chunk_type != b"JSON" or chunk_length > length - 20:
            raise ValueError("Invalid GLB JSON chunk")
        document = json.loads(binary.read(chunk_length))

    def visit(value):
        if isinstance(value, dict):
            if "uri" in value:
                raise ValueError("GLB must embed resources without URI references")
            for child in value.values():
                visit(child)
        elif isinstance(value, list):
            for child in value:
                visit(child)

    visit(document)


def main():
    assets = json.loads(MANIFEST.read_text(encoding="utf-8"))["assets"]
    entries = {entry["path"]: entry for entry in assets}
    if len(entries) != len(assets):
        raise ValueError("Duplicate manifest paths")

    errors = []
    seen = set()
    for directory in ASSET_DIRS:
        root = ROOT / directory
        if root.is_symlink():
            errors.append(f"Symlinked asset directory: {directory}")
            continue
        for path in root.rglob("*"):
            name = path.relative_to(ROOT).as_posix()
            if path.is_symlink():
                errors.append(f"Symlinked asset: {name}")
                continue
            if path.is_dir():
                continue
            # Godot generates non-executable import metadata beside source files.
            if path.suffix == ".import" and path.with_suffix("").is_file():
                continue
            seen.add(name)
            entry = entries.get(name)
            if path.suffix.lower() not in ALLOWED or entry is None:
                errors.append(f"Unreviewed or unsupported asset: {name}")
                continue
            if not entry["source"].strip() or not entry["license"].strip():
                errors.append(f"Missing provenance: {name}")
            if entry["review"] != "approved":
                if name in LEGACY and entry["review"] == "legacy":
                    print(f"Legacy provenance pending: {name}")
                else:
                    errors.append(f"Asset review required: {name}")
            if hashlib.sha256(path.read_bytes()).hexdigest() != entry["sha256"]:
                errors.append(f"Asset hash mismatch: {name}")
            if path.suffix.lower() == ".glb":
                try:
                    check_embedded_glb(path)
                except (ValueError, struct.error, RecursionError) as error:
                    errors.append(f"{name}: {error}")
    errors.extend(f"Missing asset: {name}" for name in sorted(entries.keys() - seen))
    if errors:
        for error in errors:
            print(error, file=sys.stderr)
        return 1
    print(f"Asset inventory verified ({len(seen)} files)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
