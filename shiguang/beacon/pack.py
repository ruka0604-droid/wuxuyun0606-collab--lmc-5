"""Build a reproducible zipapp containing the UI, native host and user service."""
from pathlib import Path
import zipfile
import sys

base = Path(__file__).resolve().parent
target = Path(sys.argv[1]) if len(sys.argv)>1 else Path("Shiguang-Beacon-0.4.1.zip")
sources = ["__main__.py","beacon.py","bridge.py","shiguang-beacon.service","README.md"]
sources += ["extension/"+name for name in ("manifest.json","panel.html","style.css","panel.js","worker.js","coast.svg")]
sources += [f"extension/{state}{size}.png" for state in ("on","off") for size in (16,32,48,128)]
with zipfile.ZipFile(target, "x") as z:
    for name in sources:
        z.writestr(zipfile.ZipInfo(name), (base/name).read_bytes(), compress_type=zipfile.ZIP_DEFLATED)
    for name in ("LICENSE","NOTICE","LICENSING.md","COMMERCIAL-LICENSE.md"):
        z.writestr(zipfile.ZipInfo(name), (base.parents[1]/name).read_bytes(), compress_type=zipfile.ZIP_DEFLATED)
print(target)
