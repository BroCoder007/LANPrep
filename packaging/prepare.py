"""Bundle dependency notices, offline documentation and an exact uninstall list."""

import hashlib
import importlib.metadata
import shutil
import sys
import urllib.request
import zipfile
from pathlib import Path

root = Path("dist/LANPrep")
licenses = root / "Notices"
licenses.mkdir(exist_ok=True)
shutil.copyfile(Path(sys.base_prefix) / "LICENSE.txt", licenses / "Python-LICENSE.txt")
for name in ["Pillow", "psutil", "PyYAML", "zeroconf", "ifaddr"]:
    dist = importlib.metadata.distribution(name)
    for item in dist.files:
        if item.name.lower().startswith(("copying", "license")):
            shutil.copyfile(item.locate(), licenses / (name + "-" + item.stem + ".txt"))

src = Path("build/zeroconf-0.154.1.tar.gz")
if not src.exists():
    urllib.request.urlretrieve(
        "https://files.pythonhosted.org/packages/66/84/bfbf32f777495ff9d96aff380570cd1b38e05f8787c0d6d4cc6a144c2033/zeroconf-0.154.1.tar.gz",
        src,
    )
if (
    hashlib.sha256(src.read_bytes()).hexdigest()
    != "2fca3578ef75cbb4d623b35679849b7dfbb2ed956910153039354d297e1910b9"
):
    raise ValueError("Source digest mismatch")
shutil.copy(src, licenses)
shutil.copytree("docs", root / "Guide", dirs_exist_ok=True)
shutil.copyfile("README.md", root / "README.md")
with (
    zipfile.ZipFile("dist/LANPrep-Portable.zip", "w", zipfile.ZIP_DEFLATED) as z,
    Path("build/uninstall.nsh").open("w", encoding="utf-8-sig") as script,
):
    for item in sorted(root.rglob("*"), reverse=True):
        relative = str(item.relative_to(root)).replace("$", "$$")
        if item.is_file():
            z.write(item, item.relative_to("dist"))
            print(f'Delete "$INSTDIR\\{relative}"', file=script)
        else:
            print(f'RMDir "$INSTDIR\\{relative}"', file=script)
