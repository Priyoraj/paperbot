"""Builds PaperBot's live demo, a static site for GitHub Pages:

    python scripts/build_demo.py --out _site

The demo runs PaperBot's own code in the visitor's browser with Pyodide (Python compiled to
WebAssembly); demo/paperbot_demo.py says what is real and what is simulated. The site has:

  index.html, demo.css, demo.js, worker.js   the demo page (from demo/)
  request.html      PaperBot's request page (paperbot/assets/request_page.html) set up for the
                    demo: it sends to the demo PaperBot instead of opening Gmail or Outlook
  app.zip           the paperbot package (without the Windows app) and demo/paperbot_demo.py
  pyodide/          the Pyodide runtime, downloaded once and checked against its SHA-256
  wheels/           the pure-Python packages PaperBot needs, from PyPI, checked against the
                    hashes in demo/requirements.txt
"""
from __future__ import annotations

import argparse
import ast
import hashlib
import json
import shutil
import subprocess
import sys
import tarfile
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEMO = ROOT / "demo"
CACHE = ROOT / ".demo-cache"

PYODIDE_VERSION = "314.0.8"
PYODIDE_CORE = (f"https://github.com/pyodide/pyodide/releases/download/{PYODIDE_VERSION}/"
                f"pyodide-core-{PYODIDE_VERSION}.tar.bz2")
PYODIDE_SHA256 = "ff3e5f9d9bc8e98ff30b99515535fc24d375994f47a978c61975d653e162ca37"
PYODIDE_FILES = ("pyodide.mjs", "pyodide.asm.mjs", "pyodide.asm.wasm", "python_stdlib.zip",
                 "pyodide-lock.json")
PAGE_FILES = ("index.html", "demo.css", "demo.js", "worker.js", "request-bridge.js")


def log(msg: str) -> None:
    print(msg, flush=True)


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def demo_constants() -> dict:
    """OWNER, OWNER_NAME and SUBJECT from demo/paperbot_demo.py, read without importing it."""
    tree = ast.parse((DEMO / "paperbot_demo.py").read_text(encoding="utf-8"))
    found = {}
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and \
                isinstance(node.targets[0], ast.Name) and isinstance(node.value, ast.Constant):
            found[node.targets[0].id] = node.value.value
    return {k: found[k] for k in ("OWNER", "OWNER_NAME", "SUBJECT")}


def pyodide(out: Path, local: Path | None) -> None:
    dest = out / "pyodide"
    dest.mkdir(parents=True)
    if local:
        for name in PYODIDE_FILES:
            shutil.copy2(local / name, dest / name)
        log(f"  Pyodide: copied from {local}")
        return
    CACHE.mkdir(exist_ok=True)
    arc = CACHE / f"pyodide-core-{PYODIDE_VERSION}.tar.bz2"
    if not arc.exists() or sha256(arc) != PYODIDE_SHA256:
        log(f"  downloading {PYODIDE_CORE}")
        urllib.request.urlretrieve(PYODIDE_CORE, arc)
    if sha256(arc) != PYODIDE_SHA256:
        arc.unlink()
        sys.exit("Pyodide download doesn't match its SHA-256; stopped")
    with tarfile.open(arc, "r:bz2") as tf:
        for name in PYODIDE_FILES:
            member = tf.getmember(f"pyodide/{name}")
            with tf.extractfile(member) as src, open(dest / name, "wb") as dst:
                shutil.copyfileobj(src, dst)
    log(f"  Pyodide {PYODIDE_VERSION}: checked and unpacked")


def wheels(out: Path) -> None:
    dest = out / "wheels"
    subprocess.check_call([
        sys.executable, "-m", "pip", "download", "--quiet", "--disable-pip-version-check",
        "--require-hashes", "-r", str(DEMO / "requirements.txt"), "--no-deps",
        "--only-binary=:all:", "--platform", "any", "--python-version", "3.14",
        "--implementation", "py", "-d", str(dest)])
    names = sorted(p.name for p in dest.glob("*.whl"))
    (dest / "index.json").write_text(json.dumps(names), encoding="utf-8")
    log(f"  packages: {', '.join(n.split('-')[0] for n in names)}")


def app_zip(out: Path) -> None:
    """The paperbot package without the Windows app (gui/ needs tkinter), and the demo."""
    with zipfile.ZipFile(out / "app.zip", "w", zipfile.ZIP_DEFLATED) as z:
        for path in sorted((ROOT / "paperbot").rglob("*.py")):
            rel = path.relative_to(ROOT)
            if "gui" not in rel.parts:
                z.write(path, rel.as_posix())
        z.write(DEMO / "paperbot_demo.py", "paperbot_demo.py")


def request_page(out: Path) -> None:
    """The colleague request page, with the demo mailbox in it and the demo's send button."""
    c = demo_constants()
    blob = json.dumps({"to": c["OWNER"], "name": c["OWNER_NAME"], "subject": c["SUBJECT"]},
                      ensure_ascii=True).replace("</", "<\\/")
    html = (ROOT / "paperbot" / "assets" / "request_page.html").read_text(encoding="utf-8")
    start, end = html.index("/*CONFIG*/"), html.index("/*END*/")
    html = html[:start] + "/*CONFIG*/" + blob + html[end:]
    html = html.replace("</body>", '<script src="request-bridge.js"></script>\n</body>', 1)
    (out / "request.html").write_text(html, encoding="utf-8")


def build(out: Path, local_pyodide: Path | None) -> None:
    out = out.resolve()
    if out == ROOT or ROOT.is_relative_to(out):
        sys.exit("--out must be a folder of its own")
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    log(f"Building the demo in {out}")
    for name in PAGE_FILES:
        shutil.copy2(DEMO / name, out / name)
    shutil.copy2(ROOT / "paperbot" / "assets" / "paperbot-256.png", out / "paperbot.png")
    request_page(out)
    app_zip(out)
    pyodide(out, local_pyodide)
    wheels(out)
    (out / ".nojekyll").write_text("", encoding="utf-8")
    size = sum(p.stat().st_size for p in out.rglob("*") if p.is_file())
    log(f"Done: {size / 1e6:.1f} MB")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--out", type=Path, default=ROOT / "_site", help="output folder (replaced)")
    ap.add_argument("--pyodide", type=Path, help=f"a folder that already has Pyodide "
                    f"{PYODIDE_VERSION}'s files, instead of downloading them")
    args = ap.parse_args()
    build(args.out, args.pyodide)


if __name__ == "__main__":
    main()
