"""Build native desktop packages on macOS or Linux from the repository root."""

import hashlib
import importlib.metadata
import platform
import plistlib
import shutil
import ssl
import subprocess
import sys
import sysconfig
import tarfile
import tempfile
import tkinter
import urllib.request
from pathlib import Path

from PIL import Image

VERSION = "1.1.0"
IDENTIFIER = "io.github.brocoder007.lanprep"
SOURCE = "https://files.pythonhosted.org/packages/66/84/bfbf32f777495ff9d96aff380570cd1b38e05f8787c0d6d4cc6a144c2033/zeroconf-0.154.1.tar.gz"
SOURCE_SHA = "2fca3578ef75cbb4d623b35679849b7dfbb2ed956910153039354d297e1910b9"
DIST = Path("dist")


def run(*args):
    subprocess.run(args, check=True)


def notices(resources):
    folder = resources / "Notices"
    folder.mkdir(parents=True)
    candidates = [
        Path(sysconfig.get_path("stdlib")) / "LICENSE.txt",
        Path(sys.base_prefix) / "LICENSE.txt",
    ]
    notice = folder / "Python-LICENSE.txt"
    for src in candidates:
        if src.is_file():
            shutil.copyfile(src, notice)
            break
    else:
        version = platform.python_version()
        urllib.request.urlretrieve(
            f"https://raw.githubusercontent.com/python/cpython/v{version}/LICENSE",
            notice,
        )
    for name in ("Pillow", "psutil", "PyYAML", "zeroconf", "ifaddr"):
        dist = importlib.metadata.distribution(name)
        for item in dist.files:
            if item.name.lower().startswith(("copying", "license")):
                shutil.copyfile(item.locate(), folder / f"{name}-{item.stem}.txt")
    archive = folder / "zeroconf-0.154.1.tar.gz"
    urllib.request.urlretrieve(SOURCE, archive)
    if hashlib.sha256(archive.read_bytes()).hexdigest() != SOURCE_SHA:
        raise ValueError("zeroconf source digest mismatch")
    shutil.copytree("docs", resources / "Guide")
    shutil.copyfile("README.md", resources / "README.md")


def macos(arch, stage):
    # Native bundles are built on the target CPU. Preserve the framework symlinks.
    root = stage / "mac"
    app = root / "LANPrep.app"
    shutil.copytree(DIST / app.name, app, symlinks=True)
    notices(app / "Contents/Resources")
    info = app / "Contents/Info.plist"
    data = plistlib.loads(info.read_bytes())
    data.update(
        CFBundleVersion=VERSION,
        CFBundleShortVersionString=VERSION,
        NSLocalNetworkUsageDescription="LANPrep discovers paired computers and shares batches on your local network.",
        NSBonjourServices=["_lanprep._tcp"],
        LSApplicationCategoryType="public.app-category.developer-tools",
    )
    info.write_bytes(plistlib.dumps(data))
    run("lipo", app / "Contents/MacOS/LANPrep", "-verify_arch", arch)
    # PyInstaller signs the bundled libraries. Seal the modified outer bundle again.
    run("codesign", "--force", "--sign", "-", "--timestamp=none", app)
    run("codesign", "--verify", "--deep", "--strict", app)
    components = stage / "components.plist"
    run("pkgbuild", "--analyze", "--root", root, components)
    entries = plistlib.loads(components.read_bytes())
    for entry in entries:
        entry.update(BundleIsRelocatable=False, BundleOverwriteAction="upgrade")
    components.write_bytes(plistlib.dumps(entries))
    pkg = DIST / f"LANPrep-macOS-{arch}.pkg"
    run(
        "pkgbuild",
        "--root",
        root,
        "--component-plist",
        components,
        "--identifier",
        IDENTIFIER,
        "--version",
        VERSION,
        "--install-location",
        "/Applications",
        "--ownership",
        "recommended",
        pkg,
    )
    return [pkg]


def linux(stage, icon):
    bundle = DIST / "LANPrep"
    notices(bundle)
    tar = DIST / "LANPrep-Linux-amd64.tar.gz"
    with tarfile.open(tar, "w:gz", dereference=False) as archive:
        archive.add(bundle, arcname="LANPrep")
    root = stage / "linux"
    shutil.copytree(bundle, root / "opt/lanprep", symlinks=True)
    for folder in [
        "DEBIAN",
        "usr/bin",
        "usr/share/applications",
        "usr/share/icons/hicolor/256x256/apps",
    ]:
        (root / folder).mkdir(parents=True)
    (root / "usr/bin/lanprep").symlink_to("../../opt/lanprep/LANPrep")
    icon.save(root / "usr/share/icons/hicolor/256x256/apps/lanprep.png")
    (root / "usr/share/applications/lanprep.desktop").write_text(
        "[Desktop Entry]\nType=Application\nName=LANPrep\n"
        "Comment=Prepare datasets and train models across trusted computers\n"
        "Exec=/usr/bin/lanprep\nIcon=lanprep\nTerminal=false\n"
        "Categories=Development;Science;\n"
    )
    (root / "DEBIAN/control").write_text(
        f"Package: lanprep\nVersion: {VERSION}\nArchitecture: amd64\n"
        "Maintainer: LANPrep <202671774+BroCoder007@users.noreply.github.com>\n"
        "Section: science\nPriority: optional\n"
        "Depends: libc6 (>= 2.35), libstdc++6, libx11-6, libxft2, libxss1, xdg-utils\n"
        "Homepage: https://brocoder007.github.io/LANPrep/\n"
        "Description: Desktop dataset processing and model training across trusted devices\n"
    )
    deb = DIST / "LANPrep-Linux-amd64.deb"
    run("dpkg-deb", "--root-owner-group", "-Zxz", "-z5", "--build", root, deb)
    return [deb, tar]


def main():
    print(platform.platform(), ssl.OPENSSL_VERSION, "Tk", tkinter.TkVersion, flush=True)
    if not ssl.HAS_PSK:
        raise RuntimeError("This Python runtime lacks OpenSSL PSK support")
    arch = platform.machine()
    mac = sys.platform == "darwin"
    if not (
        mac
        and arch in ("arm64", "x86_64")
        or sys.platform == "linux"
        and arch == "x86_64"
    ):
        raise RuntimeError("Use a native macOS arm64/x86_64 or Linux x86_64 builder")
    with tempfile.TemporaryDirectory() as tmp:
        stage = Path(tmp)
        icon = Image.open("packaging/lanprep.ico").convert("RGBA")
        options = []
        if mac:
            icns = stage / "lanprep.icns"
            icon.save(icns)
            options = [
                "--windowed",
                "--osx-bundle-identifier",
                IDENTIFIER,
                "--icon",
                str(icns),
                "--target-arch",
                arch,
            ]
        run(
            sys.executable,
            "-m",
            "PyInstaller",
            "--noconfirm",
            "--onedir",
            "--name",
            "LANPrep",
            "--collect-all",
            "zeroconf",
            "--add-data",
            "ui:ui",
            "--add-data",
            "examples:examples",
            "--exclude-module",
            "pytest",
            "--log-level",
            "WARN",
            *options,
            "app.py",
        )
        artifacts = macos(arch, stage) if mac else linux(stage, icon)
        for path in artifacts:
            print(hashlib.sha256(path.read_bytes()).hexdigest(), path.name)


if __name__ == "__main__":
    main()
