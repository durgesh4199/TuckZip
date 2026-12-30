"""Build TuckZip-Setup.exe: one file that installs TuckZip on any 64-bit Windows 10 or 11 PC.
Also TuckZip-Update.zip, which an installed TuckZip downloads to update itself.

    python make_setup.py [--download] <empty folder for temporary files>

It holds the window with its own .NET, the engine with its own small Python, and an uninstaller.
Needs the .NET 10 SDK, and what make_menu.py needs. Nothing is downloaded, unless --download is given: then the
.NET files to include come from nuget.org. GitHub builds the releases this way, see .github/workflows/release.yml.
"""
import hashlib
import json
import os
import shutil
import subprocess
import sys
import zipfile
from importlib.util import MAGIC_NUMBER
import marshal

import make_menu
import menu

HERE = os.path.dirname(os.path.abspath(__file__))
FRAMEWORK = r"C:\Windows\Microsoft.NET\Framework64\v4.0.30319"
METADATA = os.path.join(os.environ["SystemRoot"], "System32", "WinMetadata")     # what Windows itself offers
PACKAGES = os.path.join(os.path.expanduser("~"), ".nuget", "packages")
MODULES = ("_bz2.pyd", "_ctypes.pyd", "_lzma.pyd", "_zstd.pyd", "select.pyd", "unicodedata.pyd", "libffi-8.dll")
# The files that change from version to version. Everything else is .NET, Python and their licenses.
OURS = {"TuckZip.exe", "TuckZip.dll", "TuckZip.deps.json", "TuckZip.runtimeconfig.json", "tuckzip.py",
        "TuckZipHere.exe", "Uninstall.exe", r"licenses\TuckZip-LICENSE.txt"}
LEAVE_OUT = {"test", "idlelib", "tkinter", "turtledemo", "ensurepip", "site-packages", "__pycache__", "venv",
             "pydoc_data", "lib2to3", "sqlite3", "turtle.py", "_pyrepl"}


def run(*command):
    done = subprocess.run(command, cwd=HERE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace")
    if done.returncode:
        sys.exit(done.stdout)


def bundle_python(to):
    os.makedirs(to)
    base = sys.base_prefix
    for name in ("python.exe", "python3.dll", "python314.dll", "vcruntime140.dll", "vcruntime140_1.dll", "LICENSE.txt"):
        shutil.copy2(os.path.join(base, name), to)
    for name in MODULES:
        shutil.copy2(os.path.join(base, "DLLs", name), to)
    lib = os.path.join(base, "Lib")
    with zipfile.ZipFile(os.path.join(to, "python314.zip"), "w", zipfile.ZIP_STORED) as z:     # the setup compresses it
        for folder, folders, names in os.walk(lib):
            folders[:] = sorted(f for f in folders if f not in LEAVE_OUT)
            for name in sorted(names):
                if name.endswith(".py") and name not in LEAVE_OUT:
                    path = os.path.join(folder, name)
                    inside = os.path.relpath(path, lib).replace("\\", "/")
                    with open(path, "rb") as f:
                        code = compile(f.read(), inside, "exec", dont_inherit=True)
                    z.writestr(zipfile.ZipInfo(inside + "c"), MAGIC_NUMBER + bytes(12) + marshal.dumps(code))
    with open(os.path.join(to, "python314._pth"), "w", encoding="utf-8") as f:
        f.write("python314.zip\n.\n")           # look nowhere else, so another Python can't interfere


def compile_setup(output, work, payload=None):
    run(os.path.join(FRAMEWORK, "csc.exe"), "/nologo", "/target:winexe", "/optimize+", "/platform:anycpu",
        "/out:" + output, "/lib:" + os.path.join(FRAMEWORK, "WPF"),
        "/win32icon:" + os.path.join(HERE, "ui", "TuckZip.ico"),
        "/win32manifest:" + os.path.join(HERE, "setup", "app.manifest"),
        *(f"/reference:{name}.dll" for name in ("PresentationFramework", "PresentationCore", "WindowsBase",
                                                "System.Xaml", "System.IO.Compression", "System.Runtime")),
        *(f"/reference:{os.path.join(METADATA, name)}.winmd" for name in ("Windows.Foundation", "Windows.ApplicationModel",
                                                                          "Windows.Management")),
        "/resource:" + os.path.join(work, "types.txt") + ",types",
        *(["/resource:" + payload + ",payload"] if payload else []),
        os.path.join(work, "Version.cs"), os.path.join(HERE, "setup", "ArchiveType.cs"),
        os.path.join(HERE, "setup", "Shortcut.cs"),
        os.path.join(HERE, "setup", "Setup.cs"))


def build_app(work, version, download):
    """Everything that is installed, in work/app."""
    app, source = os.path.join(work, "app"), "https://api.nuget.org/v3/index.json"
    if not download:
        source = os.path.join(work, "no-downloads")
        os.makedirs(source)
    # .NET stays in separate files, so that an update only needs OURS.
    run("dotnet", "publish", os.path.join("ui", "TuckZip.csproj"), "-c", "Release", "--artifacts-path",
        os.path.join(work, "build"), "-o", app, "-p:SelfContained=true", "-p:PublishSingleFile=false",
        "-p:RestoreSources=" + source, "-p:NuGetAudit=false", "-p:Version=" + version + ".0")
    shutil.copy2(os.path.join(HERE, "tuckzip.py"), app)
    shutil.copy2(os.path.join(HERE, "TuckZipHere.exe"), app)
    bundle_python(os.path.join(app, "python"))
    notices = os.path.join(PACKAGES, "microsoft.netcore.app.runtime.win-x64")
    notices = os.path.join(notices, sorted(os.listdir(notices))[-1])
    os.makedirs(os.path.join(app, "licenses"))
    for name in ("LICENSE.TXT", "THIRD-PARTY-NOTICES.TXT"):
        shutil.copy2(os.path.join(notices, name), os.path.join(app, "licenses", "dotnet-" + name))
    shutil.copy2(os.path.join(HERE, "LICENSE"), os.path.join(app, "licenses", "TuckZip-LICENSE.txt"))

    with open(os.path.join(work, "types.txt"), "w", encoding="utf-8") as f:
        f.write("\n".join(menu.TYPES))
    with open(os.path.join(work, "Version.cs"), "w", encoding="utf-8") as f:
        f.write('using System.Reflection;\n[assembly: AssemblyTitle("TuckZip Setup")]\n'
                f'[assembly: AssemblyProduct("TuckZip")]\n[assembly: AssemblyVersion("{version}.0.0")]\n')
    compile_setup(os.path.join(app, "Uninstall.exe"), work)
    return app


def files(app):
    for folder, _, names in os.walk(app):
        for name in names:
            path = os.path.join(folder, name)
            yield path, os.path.relpath(path, app)


def make_update(app, output):
    """OURS, and the SHA-256 of every installed file, so TuckZip can tell if this is all it needs."""
    hashes = {}
    with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        for path, name in files(app):
            with open(path, "rb") as f:
                hashes[name] = hashlib.file_digest(f, "sha256").hexdigest()
            if name in OURS:
                z.write(path, name)
        if missing := OURS - hashes.keys():
            sys.exit(f"Missing: {missing}")
        z.writestr("update.json", json.dumps(hashes, indent=0))


def main():
    folders = [a for a in sys.argv[1:] if a != "--download"]
    if len(folders) != 1 or (os.path.isdir(folders[0]) and os.listdir(folders[0])):
        sys.exit(__doc__)
    work, version = os.path.abspath(folders[0]), make_menu.app_version()
    os.makedirs(os.path.join(work, "menu"))
    make_menu.build(os.path.join(work, "menu"))         # TuckZipHere.exe; the menu itself must be signed first
    app = build_app(work, version, "--download" in sys.argv)

    payload = os.path.join(work, "payload.zip")
    with zipfile.ZipFile(payload, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        for path, name in files(app):
            z.write(path, name)
    output = os.path.join(HERE, "TuckZip-Setup.exe")
    compile_setup(output, work, payload)
    small = os.path.join(HERE, "TuckZip-Update.zip")
    make_update(app, small)
    for path in (output, small):
        print(f"{path}: {os.path.getsize(path) / 1e6:.1f} MB")


if __name__ == "__main__":
    main()
