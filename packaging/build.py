"""Build the Windows distribution from a clean checkout. Python 3.10 x64."""
from __future__ import annotations

import argparse
import base64
import hashlib
from importlib import metadata, util
import json
from pathlib import Path
import os
import re
import shutil
import subprocess
import sys
from zipfile import ZipFile

import requests

REPO=Path(__file__).resolve().parents[1]
PKG=REPO/"packaging"
BUILD=REPO/"build"
OUT=REPO/"dist/MimiCue"
ENGINE=BUILD/"engine"
DOWNLOAD=BUILD/"downloads"
VERSION=json.loads((REPO/"extension/manifest.json").read_bytes())["version"]
NSIS_URL="https://github.com/electron-userland/electron-builder-binaries/releases/download/nsis-3.0.4.1/nsis-3.0.4.1.7z"
NSIS_DIGEST="VKMiizYdmNdJOWpRGz4trl4lD++BvYP2irAXpMilheUP0pc93iKlWAoP843Vlraj8YG19CVn0j+dCo/hURz9+Q=="


def check(path, item):
    return (path.is_file() and path.stat().st_size==item["size"] and
            hashlib.sha256(path.read_bytes()).hexdigest()==item["sha256"])


def get(item):
    DOWNLOAD.mkdir(parents=True,exist_ok=True)
    path=DOWNLOAD/item["name"]
    if not check(path,item):
        for url in item["urls"]:
            accept="application/vnd.github.raw+json" if "/contents/" in url else "application/octet-stream"
            try:
                r=requests.get(url,headers={"Accept":accept},timeout=(12,95))
                r.raise_for_status()
                path.write_bytes(r.content)
                if check(path,item):
                    break
            except requests.RequestException:
                continue
        if not check(path,item):
            raise RuntimeError("Could not verify "+path.name)
    return path


def engine():
    for role,item in json.loads((PKG/"bundle.json").read_bytes()).items():
        path=get(item)
        dest=ENGINE/role
        if role=="vad":
            ENGINE.mkdir(parents=True,exist_ok=True)
            shutil.copyfile(path,ENGINE/path.name)
            continue
        dest.mkdir(parents=True,exist_ok=True)
        needed={"llama":"llama-server.exe","speech":"speech.exe"}[role]
        with ZipFile(path) as z:
            for part in z.infolist():
                name=Path(part.filename).name
                if name.lower().endswith(".dll") or name==needed or name.startswith("LICENSE"):
                    (dest/name).write_bytes(z.read(part))
        if not (dest/needed).is_file():
            raise RuntimeError(needed+" missing")


def licenses():
    dest=OUT/"LICENSES"
    shutil.copytree(REPO/"LICENSES",dest,dirs_exist_ok=True)
    shutil.copyfile(REPO/"LICENSE",OUT/"LICENSE.txt")
    shutil.copyfile(REPO/"THIRD_PARTY.md",OUT/"THIRD_PARTY.md")
    shutil.copyfile(Path(sys.base_prefix)/"LICENSE.txt",dest/"Python.txt")
    for dist in metadata.distributions():
        name=dist.metadata["Name"]
        for path in dist.files or []:
            if path.name.lower().startswith(("license","licence","copying","notice","thirdpartynotices")):
                real=dist.locate_file(path)
                if real.is_file() and path.suffix.lower() not in (".py",".pyd",".dll",".pyc"):
                    folder=dest/"python"/name
                    folder.mkdir(parents=True,exist_ok=True)
                    outfile=folder/path.name
                    if outfile.is_file() and outfile.read_bytes()!=real.read_bytes():
                        outfile=folder/(hashlib.sha256(real.read_bytes()).hexdigest()[:8]+"-"+path.name)
                    shutil.copyfile(real,outfile)
    # These data files are shipped with CPython on Windows.
    for tcl in ("tcl8.6","tk8.6"):
        f=Path(sys.base_prefix)/"tcl"/tcl/"license.terms"
        if f.is_file():
            shutil.copyfile(f,dest/(tcl+".txt"))


def freeze():
    so=Path(util.find_spec("sherpa_onnx").origin).parent/"lib"
    data=REPO/"src/rtsubs"
    args=[sys.executable,"-m","PyInstaller","--noconfirm","--windowed","--onedir","--noupx",
          "--name","MimiCue","--paths",str(REPO/"src"),"--icon",str(PKG/"mimicue.ico"),
          "--distpath",str(OUT.parent),"--workpath",str(BUILD/"work"),"--specpath",str(BUILD),
          "--collect-submodules","websockets","--hidden-import","sherpa_onnx.lib._sherpa_onnx",
          "--hidden-import","onnxruntime.capi.onnxruntime_pybind11_state","--log-level","WARN",
          "--version-file",str(PKG/"version.txt")]
    for n in ("onnxruntime.dll","sherpa-onnx-c-api.dll","sherpa-onnx-cxx-api.dll"):
        args+=["--add-binary",str(so/n)+os.pathsep+"sherpa_onnx/lib"]
    for sub in ("translate/opencc","assets"):
        args+=["--add-data",str(data/sub)+os.pathsep+"rtsubs/"+sub]
    for n in ("scipy","pytest","matplotlib","mypy","IPython","soundcard","PySide6","pyaudiowpatch"):
        args+=["--exclude-module",n]
    subprocess.run([*args,str(PKG/"launcher.py")],cwd=REPO,check=True)
    shutil.copytree(ENGINE,OUT/"engine",dirs_exist_ok=True)
    shutil.copytree(REPO/"extension",OUT/"extension",dirs_exist_ok=True)
    licenses()


def nsis():
    if os.environ.get("MAKENSIS"):
        return os.environ["MAKENSIS"]
    if shutil.which("makensis"):
        return shutil.which("makensis")
    archive=DOWNLOAD/"nsis.7z"
    if not archive.exists():
        r=requests.get(NSIS_URL,timeout=60)
        r.raise_for_status()
        archive.write_bytes(r.content)
    if base64.b64encode(hashlib.sha512(archive.read_bytes()).digest()).decode()!=NSIS_DIGEST:
        raise RuntimeError("Invalid NSIS archive")
    directory=BUILD/"nsis"
    directory.mkdir(exist_ok=True,parents=True)
    subprocess.run(["tar","-xf",str(archive),"-C",str(directory)],check=True)
    return directory/"makensis.exe"


def installer():
    # Generate an exact allowlist for uninstallation. Never delete a user-chosen tree.
    entries=sorted(OUT.rglob("*"))
    rel=lambda p:str(p.relative_to(OUT)).replace("$","$$")
    files=[f'Delete "$INSTDIR\\{rel(p)}"' for p in entries if p.is_file()]
    folders=[f'RMDir "$INSTDIR\\{rel(p)}"' for p in reversed(entries) if p.is_dir()]
    (BUILD/"uninstall.nsh").write_text("\n".join(files+folders)+"\n",encoding="utf-8-sig")
    subprocess.run([str(nsis()),"/V2",f"/DVERSION={VERSION}",str(PKG/"installer.nsi")],check=True,cwd=PKG)
    artifact=OUT.parent/f"MimiCue-{VERSION}-Setup-x64.exe"
    print(artifact.name,artifact.stat().st_size,hashlib.sha256(artifact.read_bytes()).hexdigest())


if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("--only",choices=("engine","freeze","installer"))
    opt=p.parse_args()
    for fn in (engine,freeze,installer):
        if not opt.only or opt.only==fn.__name__:
            fn()
