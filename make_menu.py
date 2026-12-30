"""Build the native parts, next to this file: FastZipHere.exe, which does "Extract here" for small archives,
and the Windows 11 right-click entry, FastZipMenu.dll and FastZipMenu.msix.

    python make_menu.py <empty folder for temporary files>

Needs Visual Studio with C++ and the Windows SDK. Nothing is downloaded.
"""
import glob
import os
import re
import shutil
import struct
import subprocess
import sys
import zipfile

import menu

HERE = os.path.dirname(os.path.abspath(__file__))
CLASS = "7c0f1f0e-6b0a-4c55-9d3b-2f7a5e9c41d8"          # FastZip's own id for this menu entry; never change it
VERSION = "2.7.0"           # of the package, not the app: raise it when shell/AppxManifest.xml changes
X86 = os.environ["ProgramFiles(x86)"]


def run(command, **options):
    done = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace", **options)
    if done.returncode:
        sys.exit(done.stdout)
    return done.stdout


def app_version():
    """Such as 4.0."""
    with open(os.path.join(HERE, "ui", "FastZip.csproj"), encoding="utf-8-sig") as f:
        return re.search(r"<Version>(\d+\.\d+)\.0</Version>", f.read())[1]


def details(name, about):
    """What Windows shows under Properties, Details."""
    version = app_version() + ".0.0"
    texts = {"CompanyName": "FastZip", "FileDescription": about, "FileVersion": version, "InternalName": name,
             "OriginalFilename": name, "ProductName": "FastZip", "ProductVersion": version,
             "LegalCopyright": "MIT License"}
    return ('1 VERSIONINFO FILEVERSION {0} PRODUCTVERSION {0} FILEOS 0x40004L FILETYPE 1L\nBEGIN\n'
            'BLOCK "StringFileInfo"\nBEGIN\nBLOCK "040904b0"\nBEGIN\n{1}END\nEND\n'
            'BLOCK "VarFileInfo"\nBEGIN\nVALUE "Translation", 0x409, 1200\nEND\nEND\n').format(
                version.replace(".", ","), "".join(f'VALUE "{k}", "{v}"\n' for k, v in texts.items()))


def logo():
    """The largest picture in the app's icon, which is a PNG."""
    with open(os.path.join(HERE, "ui", "FastZip.ico"), "rb") as f:
        data = f.read()
    pictures = [struct.unpack_from("<BBBBHHII", data, 6 + 16 * i) for i in range(struct.unpack_from("<H", data, 4)[0])]
    size, start = max(p[6:8] for p in pictures if data[p[7]:p[7] + 4] == b"\x89PNG")
    return data[start:start + size]


def contents(package):
    """What is inside, without the dates, so an unchanged package can be recognised."""
    try:
        with zipfile.ZipFile(package) as z:
            return z.read("AppxBlockMap.xml")
    except FileNotFoundError:
        return None


def build(work):
    vs = run([os.path.join(X86, "Microsoft Visual Studio", "Installer", "vswhere.exe"), "-latest", "-products", "*",
              "-requires", "Microsoft.VisualStudio.Component.VC.Tools.x86.x64", "-property", "installationPath"]).strip()
    if not vs:
        sys.exit("Visual Studio with C++ is needed.")
    with open(os.path.join(work, "types.h"), "w", encoding="utf-8") as f:
        f.write('static const wchar_t* const kTypes[] = {%s};\n' % ", ".join(f'L"{t}"' for t in menu.TYPES)
                + f'static const wchar_t kClass[] = L"{{{CLASS}}}";\n')
    with open(os.path.join(work, "menu.def"), "w") as f:
        f.write("EXPORTS\n DllGetClassObject PRIVATE\n DllCanUnloadNow PRIVATE\n")
    with open(os.path.join(work, "build.cmd"), "w") as f:
        f.write(f'@call "{vs}\\VC\\Auxiliary\\Build\\vcvars64.bat" >nul || exit /b 1\n'
                f'@cl /nologo /std:c++17 /O1 /W4 /MT /EHsc /LD /utf-8 /I. "{HERE}\\shell\\FastZipMenu.cpp" '
                '/Fe:FastZipMenu.dll /link /DEF:menu.def /Brepro ole32.lib shell32.lib shlwapi.lib user32.lib '
                '|| exit /b 1\n'
                f'@rc /nologo /fo here.res here.rc || exit /b 1\n'
                f'@cl /nologo /std:c++17 /O2 /W4 /MT /EHsc /utf-8 "{HERE}\\shell\\FastZipHere.cpp" here.res '
                '/Fe:FastZipHere.exe /link /SUBSYSTEM:WINDOWS /Brepro ole32.lib oleaut32.lib shell32.lib shlwapi.lib user32.lib\n')
    with open(os.path.join(work, "here.rc"), "w", encoding="utf-8") as f:
        for number, icon in ((1, ("ui", "FastZip.ico")), (2, ("shell", "Archive.ico"))):       # 2 is for archives
            f.write('%d ICON "%s"\n' % (number, os.path.join(HERE, *icon).replace("\\", "\\\\")))
        f.write(details("FastZipHere.exe", "FastZip Extract Here"))
    print(run(["cmd", "/d", "/c", ".\\build.cmd"], cwd=work).strip())

    package = os.path.join(work, "package")
    os.makedirs(package)
    with open(os.path.join(HERE, "shell", "AppxManifest.xml"), encoding="utf-8") as f:
        text = f.read().replace("@VERSION@", VERSION).replace("@CLASS@", CLASS)
    with open(os.path.join(package, "AppxManifest.xml"), "w", encoding="utf-8") as f:
        f.write(text)
    with open(os.path.join(package, "logo.png"), "wb") as f:
        f.write(logo())
    tool = sorted(glob.glob(os.path.join(X86, "Windows Kits", "10", "bin", "10.*", "x64", "makeappx.exe")))[-1]
    run([tool, "pack", "/o", "/nv", "/d", package, "/p", os.path.join(work, "FastZipMenu.msix")])
    for name in menu.NEW_MENU + ("FastZipHere.exe",):
        # A different package needs an administrator to install it, so only replace it if it really changed.
        if not name.endswith(".msix") or contents(os.path.join(work, name)) != contents(os.path.join(HERE, name)):
            shutil.copy2(os.path.join(work, name), HERE)
        print(name, os.path.getsize(os.path.join(HERE, name)), "bytes")


if __name__ == "__main__":
    if len(sys.argv) != 2 or (os.path.isdir(sys.argv[1]) and os.listdir(sys.argv[1])):
        sys.exit(__doc__)
    os.makedirs(sys.argv[1], exist_ok=True)
    build(os.path.abspath(sys.argv[1]))
