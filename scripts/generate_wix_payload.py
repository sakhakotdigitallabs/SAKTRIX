from __future__ import annotations

import argparse
import hashlib
import uuid
import xml.etree.ElementTree as ET
from pathlib import Path, PurePosixPath

WIX_NAMESPACE = "http://wixtoolset.org/schemas/v4/wxs"
REGISTRY_ROOT = r"Software\Sakhakot Digital Labs\SAKTRIX\InstallerComponents"


def _tag(name: str) -> str:
    return f"{{{WIX_NAMESPACE}}}{name}"


def _stable_guid(kind: str, relative_path: PurePosixPath) -> str:
    key = f"saktrix.msi.{kind}:{relative_path.as_posix().casefold()}"
    return "{" + str(uuid.uuid5(uuid.NAMESPACE_URL, key)).upper() + "}"


def _stable_id(prefix: str, kind: str, relative_path: PurePosixPath) -> str:
    key = f"saktrix.msi.{kind}:{relative_path.as_posix().casefold()}"
    suffix = hashlib.sha256(key.encode("utf-8")).hexdigest()[:32]
    return f"{prefix}_{suffix}"


def _add_registry_key_path(
    component: ET.Element, *, name: str, key: str = REGISTRY_ROOT
) -> None:
    ET.SubElement(
        component,
        _tag("RegistryValue"),
        {
            "Root": "HKCU",
            "Key": key,
            "Name": name,
            "Type": "integer",
            "Value": "1",
            "KeyPath": "yes",
        },
    )


def generate_wix_payload(source_dir: Path, output_path: Path) -> None:
    source = source_dir.resolve(strict=True)
    if not source.is_dir():
        raise ValueError(f"Payload source is not a directory: {source}")
    output = output_path.resolve()
    if output == source or source in output.parents:
        raise ValueError("Generated WiX source must be outside the payload directory.")

    entries = sorted(
        source.rglob("*"),
        key=lambda path: (path.relative_to(source).as_posix().casefold(), path.as_posix()),
    )
    symlinks = [path for path in entries if path.is_symlink()]
    if symlinks:
        raise ValueError(f"Payload must not contain symbolic links: {symlinks[0]}")

    files = [path for path in entries if path.is_file()]
    if not files:
        raise ValueError(f"Payload source contains no files: {source}")

    directories: dict[PurePosixPath, list[Path]] = {}
    for path in entries:
        if path.is_dir():
            relative = PurePosixPath(path.relative_to(source).as_posix())
            directories[relative] = []
    directories[PurePosixPath(".")] = []
    for path in files:
        relative_parent = PurePosixPath(path.relative_to(source).parent.as_posix())
        directories.setdefault(relative_parent, []).append(path)

    ET.register_namespace("", WIX_NAMESPACE)
    root = ET.Element(_tag("Wix"))
    fragment = ET.SubElement(root, _tag("Fragment"))
    directory_ref = ET.SubElement(
        fragment, _tag("DirectoryRef"), {"Id": "INSTALLFOLDER"}
    )
    component_ids: list[str] = []

    def add_directory_content(
        parent: ET.Element, relative_dir: PurePosixPath, directory_id: str
    ) -> None:
        for path in sorted(
            directories.get(relative_dir, []),
            key=lambda item: (item.name.casefold(), item.name),
        ):
            relative_file = PurePosixPath(path.relative_to(source).as_posix())
            component_id = _stable_id("PayloadFile", "file", relative_file)
            file_id = _stable_id("PayloadResource", "file", relative_file)
            component = ET.SubElement(
                parent,
                _tag("Component"),
                {
                    "Id": component_id,
                    "Directory": directory_id,
                    "Guid": _stable_guid("file", relative_file),
                },
            )
            ET.SubElement(
                component,
                _tag("File"),
                {"Id": file_id, "Source": str(path), "KeyPath": "no"},
            )
            _add_registry_key_path(
                component,
                name="File_" + hashlib.sha256(
                    relative_file.as_posix().casefold().encode("utf-8")
                ).hexdigest()[:32],
            )
            component_ids.append(component_id)

        child_dirs = sorted(
            (
                directory
                for directory in directories
                if directory != PurePosixPath(".")
                and directory.parent == relative_dir
            ),
            key=lambda item: (item.name.casefold(), item.name),
        )
        for child_dir in child_dirs:
            child_id = _stable_id("PayloadDir", "directory", child_dir)
            directory = ET.SubElement(
                parent,
                _tag("Directory"),
                {"Id": child_id, "Name": child_dir.name},
            )
            add_directory_content(directory, child_dir, child_id)

        component_id = _stable_id("PayloadDirCleanup", "directory", relative_dir)
        component = ET.SubElement(
            parent,
            _tag("Component"),
            {
                "Id": component_id,
                "Directory": directory_id,
                "Guid": _stable_guid("directory", relative_dir),
            },
        )
        ET.SubElement(
            component,
            _tag("RemoveFolder"),
            {
                "Id": _stable_id("RemovePayloadDir", "directory", relative_dir),
                "On": "uninstall",
            },
        )
        _add_registry_key_path(
            component,
            key=REGISTRY_ROOT + r"\Directories",
            name="Directory_"
            + hashlib.sha256(
                relative_dir.as_posix().casefold().encode("utf-8")
            ).hexdigest()[:32],
        )
        component_ids.append(component_id)

    add_directory_content(directory_ref, PurePosixPath("."), "INSTALLFOLDER")

    group_fragment = ET.SubElement(root, _tag("Fragment"))
    component_group = ET.SubElement(
        group_fragment, _tag("ComponentGroup"), {"Id": "ApplicationFiles"}
    )
    for component_id in component_ids:
        ET.SubElement(
            component_group, _tag("ComponentRef"), {"Id": component_id}
        )

    output.parent.mkdir(parents=True, exist_ok=True)
    ET.ElementTree(root).write(output, encoding="utf-8", xml_declaration=True)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Generate WiX per-user payload components with HKCU key paths."
    )
    parser.add_argument("--source", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    arguments = parser.parse_args()
    generate_wix_payload(arguments.source, arguments.output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
