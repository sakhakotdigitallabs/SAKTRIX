from __future__ import annotations

import xml.etree.ElementTree as ET
from pathlib import Path

from scripts.generate_wix_payload import generate_wix_payload

ROOT = Path(__file__).resolve().parents[1]
WIX_NAMESPACE = {"wix": "http://wixtoolset.org/schemas/v4/wxs"}


def test_wix_package_is_per_user_and_keeps_app_data_outside_install_tree():
    package = ET.parse(ROOT / "installer" / "Package.wxs").getroot()
    package_element = package.find("wix:Package", WIX_NAMESPACE)
    assert package_element is not None
    assert package_element.attrib["Scope"] == "perUser"
    assert package_element.attrib["UpgradeCode"]

    local_app_data = package_element.find(
        "wix:StandardDirectory[@Id='LocalAppDataFolder']", WIX_NAMESPACE
    )
    assert local_app_data is not None
    programs = local_app_data.find(
        "wix:Directory[@Id='LocalProgramsFolder']", WIX_NAMESPACE
    )
    assert programs is not None
    company = programs.find(
        "wix:Directory[@Id='CompanyInstallFolder']", WIX_NAMESPACE
    )
    assert company is not None
    assert company.find("wix:Directory[@Id='INSTALLFOLDER']", WIX_NAMESPACE) is not None
    assert "RemoveFolder" in {
        element.tag.split("}")[-1]
        for element in package.iter()
    }
    assert package.find(
        ".//wix:Component[@Id='RemoveLocalProgramsFolder']/wix:RegistryValue"
        "[@Root='HKCU'][@KeyPath='yes']",
        WIX_NAMESPACE,
    ) is not None
    assert package.find(
        ".//wix:Component[@Id='RemoveCompanyInstallFolder']/wix:RegistryValue"
        "[@Root='HKCU'][@KeyPath='yes']",
        WIX_NAMESPACE,
    ) is not None

    program_menu = package_element.find(
        "wix:StandardDirectory[@Id='ProgramMenuFolder']", WIX_NAMESPACE
    )
    assert program_menu is not None
    shortcut_folder = program_menu.find(
        "wix:Directory[@Id='SAKTRIXStartMenuFolder']", WIX_NAMESPACE
    )
    assert shortcut_folder is not None
    assert shortcut_folder.attrib["Name"] == "SAKTRIX"
    shortcut_component = package.find(
        ".//wix:Component[@Id='StartMenuShortcut']", WIX_NAMESPACE
    )
    assert shortcut_component is not None
    assert shortcut_component.attrib["Directory"] == "SAKTRIXStartMenuFolder"


def test_generated_payload_uses_hkcu_keypaths_and_removes_install_directories(
    tmp_path,
):
    payload = tmp_path / "payload"
    (payload / "_internal" / "nested").mkdir(parents=True)
    (payload / "empty").mkdir()
    (payload / "SAKTRIX.exe").write_bytes(b"executable")
    (payload / "_internal" / "nested" / "library.dll").write_bytes(b"library")
    generated = tmp_path / "generated.wxs"

    generate_wix_payload(payload, generated)
    root = ET.parse(generated).getroot()
    components = root.findall(".//wix:Component", WIX_NAMESPACE)
    file_components = [
        component for component in components
        if component.find("wix:File", WIX_NAMESPACE) is not None
    ]
    directory_components = [
        component for component in components
        if component.find("wix:RemoveFolder", WIX_NAMESPACE) is not None
    ]

    assert len(file_components) == 2
    assert len(directory_components) == 4
    for component in components:
        key_path = component.find(
            "wix:RegistryValue[@Root='HKCU'][@KeyPath='yes']", WIX_NAMESPACE
        )
        assert key_path is not None
        if component in file_components:
            assert component.find("wix:File", WIX_NAMESPACE) is not None
        else:
            remove_folder = component.find("wix:RemoveFolder", WIX_NAMESPACE)
            assert remove_folder is not None
            assert remove_folder.attrib["On"] == "uninstall"

    refs = root.findall(".//wix:ComponentGroup[@Id='ApplicationFiles']/wix:ComponentRef", WIX_NAMESPACE)
    assert {ref.attrib["Id"] for ref in refs} == {
        component.attrib["Id"] for component in components
    }
    first_output = generated.read_bytes()
    generate_wix_payload(payload, generated)
    assert generated.read_bytes() == first_output


def test_generated_payload_must_not_write_inside_the_payload(tmp_path):
    payload = tmp_path / "payload"
    payload.mkdir()
    (payload / "SAKTRIX.exe").write_bytes(b"executable")

    try:
        generate_wix_payload(payload, payload / "generated.wxs")
    except ValueError as error:
        assert "outside the payload directory" in str(error)
    else:
        raise AssertionError("Expected payload output path validation to fail")


def test_release_script_emits_sbom_hashes_and_signed_manifest_steps():
    script = (ROOT / "scripts" / "build_windows_release.ps1").read_text(
        encoding="utf-8"
    )
    assert "cyclonedx-json" in script
    assert "Get-FileHash" in script
    assert "ConvertTo-Json" in script
    assert "signtool.exe" in script
    assert "SHA256" in script
    assert "generate_wix_payload.py" in script
    assert "msi validate" in script
    assert "--specpath $Work" in script
    assert "-pdb $WixPdb" in script
    assert "Unsigned MSI builds are disabled" in script
    assert "Cert:\\CurrentUser\\My" in script
    assert "1.3.6.1.5.5.7.3.3" in script
    assert 'Join-Path $Dist "SAKTRIX\\SAKTRIX.exe"' in script
    assert 'Join-Path ([Environment]::GetFolderPath("ProgramFilesX86"))' in script
    assert "Windows Kits\\10\\bin" in script
    assert script.count("& $SignToolPath sign /sha1 $CertificateThumbprint") == 2
    assert "application_executable = [ordered]@{" in script
    assert "ApplicationExecutableHash" in script


def test_release_script_unsigned_preparation_is_explicit_and_isolated():
    script = (ROOT / "scripts" / "build_windows_release.ps1").read_text(
        encoding="utf-8"
    )
    assert "[switch]$PrepareForSignPath" in script
    assert '$Sign -and $PrepareForSignPath' in script
    assert "$PrepareForSignPath -and [string]::IsNullOrWhiteSpace($OutputDirectory)" in script
    assert '$ArtifactPrefix = if ($PrepareForSignPath)' in script
    assert '"UNSIGNED-PRE-RELEASE-"' in script
    assert script.count("if ($Sign) {") == 3
    assert 'signed = [bool]$Sign' in script
    assert "not for production installation" in script


def test_packaged_entrypoint_imports_app_as_a_package():
    import runpy

    runpy.run_path(ROOT / "scripts" / "launch_saktrix.py")
