"""Add or remove the TuckZip entries in File Explorer, for this user only.

"Compress with TuckZip" appears on files and folders, "Extract with TuckZip" on archives.

    python menu.py install
    python menu.py remove
"""
import ctypes
import filecmp
import os
import shutil
import subprocess
import sys
import winreg

HERE = os.path.dirname(os.path.abspath(__file__))
HOME = os.path.join(os.environ["LOCALAPPDATA"], "Programs", "TuckZip")
NEW_MENU = ("TuckZipMenu.dll", "TuckZipMenu.msix")      # for the main right-click menu in Windows 11
FILES = ("TuckZip.exe", "TuckZipHere.exe", "tuckzip.py", "menu.py") + NEW_MENU
MADE = ("python.txt", "app.pyw", "TuckZipMenu.old")      # written at install; the first version's window
COMPRESS = r"Software\Classes\AllFilesystemObjects\shell\TuckZip"     # files and folders
BY_TYPE = r"Software\Classes\SystemFileAssociations"
# Explorer only looks at the last part of a name, so .tar.gz is listed as .gz.
TYPES = (".tuck", ".fzip", ".zip", ".rar", ".7z", ".tar", ".zst", ".tzst", ".gz", ".tgz", ".xz", ".txz", ".bz2",
         ".tbz2", ".iso", ".cab")

# TuckZip's own file type, which gets its icon and opens in it. Not .zst or .xz: Windows opens those itself,
# and a second app for them gives them a blank icon until the user chooses one.
CLASSES = "Software\\Classes\\"
MADE_TYPES = (".tuck", ".fzip")             # .fzip is what they were called before version 5.0
ARCHIVE = "TuckZip.Archive"
# The part of Windows 11 that shows .tar.zst files as folders. setup/ArchiveType.cs does the same.
FOLDER = "{0C1FD748-B888-443D-9EC3-AD7E22D48808}"
OPEN_FOLDER = "{11dbb47c-a525-400b-9e80-a54615a090c0}"


def refresh_explorer():
    ctypes.windll.shell32.SHChangeNotify(0x08000000, 0, None, None)


def add_entry(key, text, line, app, single=False):
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, key) as k:
        winreg.SetValueEx(k, "MUIVerb", 0, winreg.REG_SZ, text)
        winreg.SetValueEx(k, "Icon", 0, winreg.REG_SZ, app)
        if single:                          # the Extract tab takes one archive at a time
            winreg.SetValueEx(k, "MultiSelectModel", 0, winreg.REG_SZ, "Single")
        winreg.SetValue(k, "command", winreg.REG_SZ, line)


def delete_key(key, only_if_empty=False):
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key) as k:
            subkeys, values, _ = winreg.QueryInfoKey(k)
        if not only_if_empty or subkeys == values == 0:
            winreg.DeleteKey(winreg.HKEY_CURRENT_USER, key)
    except FileNotFoundError:
        pass


def add_types(app):
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, CLASSES + ARCHIVE) as k:
        winreg.SetValue(k, None, winreg.REG_SZ, "TuckZip archive")
        winreg.SetValue(k, "DefaultIcon", winreg.REG_SZ, f'"{os.path.join(HOME, "TuckZipHere.exe")}",-2')
        winreg.SetValue(k, r"shell\open\command", winreg.REG_SZ, f'"{app}" "%1"')
        try:
            winreg.CloseKey(winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, "CLSID\\" + FOLDER))
        except FileNotFoundError:
            pass                                            # older Windows: open it in TuckZip
        else:
            winreg.SetValue(k, "CLSID", winreg.REG_SZ, FOLDER)
            with winreg.CreateKey(k, r"shell\open\command") as command:
                winreg.SetValueEx(command, None, 0, winreg.REG_EXPAND_SZ, r"%SystemRoot%\Explorer.exe /idlist,%I,%L")
                winreg.SetValueEx(command, "DelegateExecute", 0, winreg.REG_SZ, OPEN_FOLDER)
    for ext in MADE_TYPES:
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, CLASSES + ext) as k:
            if not winreg.QueryValue(k, None):              # leave it if another app has it
                winreg.SetValue(k, None, winreg.REG_SZ, ARCHIVE)


def remove_types():
    for ext in MADE_TYPES:
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, CLASSES + ext, 0, winreg.KEY_READ | winreg.KEY_WRITE) as k:
                if winreg.QueryValue(k, None) == ARCHIVE:
                    winreg.DeleteValue(k, "")
        except FileNotFoundError:
            continue
        delete_key(CLASSES + ext, only_if_empty=True)
    for name in (r"\shell\open\command", r"\shell\open", r"\shell", r"\DefaultIcon", r"\CLSID", ""):
        delete_key(CLASSES + ARCHIVE + name)


def package(script):
    """Windows 11's main right-click menu only shows apps that register a package. True if it worked."""
    if sys.getwindowsversion().build < 22000:
        return False
    shell = os.path.join(os.environ["SystemRoot"], r"System32\WindowsPowerShell\v1.0\powershell.exe")
    done = subprocess.run([shell, "-NoProfile", "-NonInteractive", "-Command",
                           "$ErrorActionPreference = 'Stop'; $ProgressPreference = 'SilentlyContinue'; " + script],
                          stdin=subprocess.DEVNULL, capture_output=True, text=True, errors="replace",
                          env=dict(os.environ, TUCKZIP_HOME=HOME))
    if done.returncode:
        print(done.stderr.strip())
    return done.returncode == 0


def remove_package():
    package("Get-AppxPackage TuckZip.Menu | Remove-AppxPackage")


def same(name):
    old = os.path.join(HOME, name)
    return os.path.exists(old) and filecmp.cmp(os.path.join(HERE, name), old, shallow=False)


def has_package():
    return package("if (-not (Get-AppxPackage TuckZip.Menu)) { exit 1 }")


def add_package():
    return package('Add-AppxPackage -Path "$env:TUCKZIP_HOME\\TuckZipMenu.msix" '
                   '-ExternalLocation $env:TUCKZIP_HOME -AllowUnsigned')


def install():
    app = os.path.join(HOME, "TuckZip.exe")
    os.makedirs(HOME, exist_ok=True)
    # Adding the package needs an administrator until it is signed, so keep it unless the package itself changed.
    names = [name for name in FILES if not same(name)]
    if "TuckZipMenu.msix" in names:
        remove_package()
    used, aside = os.path.join(HOME, "TuckZipMenu.dll"), os.path.join(HOME, "TuckZipMenu.old")
    if "TuckZipMenu.dll" in names and os.path.exists(used):
        os.replace(used, aside)             # Windows may have it loaded: that allows a new name, not a new content
    if os.path.normcase(HERE) != os.path.normcase(HOME):
        try:
            for name in names:
                shutil.copy2(os.path.join(HERE, name), HOME)
        except PermissionError:
            sys.exit("Error: close TuckZip first, then run this again.")
    old = os.path.join(HOME, "app.pyw")
    if os.path.exists(old):
        os.remove(old)
    with open(os.path.join(HOME, "python.txt"), "w", encoding="utf-8") as f:
        f.write(sys.executable)             # the engine runs on this Python
    add_entry(COMPRESS, "Compress with TuckZip", f'"{app}" --compress "%1"', app)
    for ext in TYPES:
        add_entry(rf"{BY_TYPE}\{ext}\shell\TuckZipExtractHere", "Extract here with TuckZip",
                  f'"{os.path.join(HOME, "TuckZipHere.exe")}" "%1"', app, single=True)
        add_entry(rf"{BY_TYPE}\{ext}\shell\TuckZipExtract", "Extract with TuckZip...",
                  f'"{app}" --extract "%1"', app, single=True)
    add_types(app)
    try:
        os.remove(aside)
    except OSError:
        pass                                # gone already, or Windows still uses it: the next install removes it
    main_menu = has_package() or add_package()
    refresh_explorer()
    print("Installed Compress and Extract entries for", app)
    print("Main right-click menu:", "added" if main_menu else "not added, use Show more options")


def remove():
    remove_package()
    delete_key(COMPRESS + r"\command")
    delete_key(COMPRESS)
    remove_types()
    for ext in TYPES:
        parent = rf"{BY_TYPE}\{ext}"
        for name in ("TuckZipExtract", "TuckZipExtractHere"):
            delete_key(rf"{parent}\shell\{name}\command")
            delete_key(rf"{parent}\shell\{name}")
        delete_key(parent + r"\shell", only_if_empty=True)     # other programs may use these
        delete_key(parent, only_if_empty=True)
    refresh_explorer()
    if os.path.isdir(HOME):
        shutil.rmtree(os.path.join(HOME, "__pycache__"), ignore_errors=True)
        for name in FILES + MADE:
            if os.path.exists(os.path.join(HOME, name)):
                os.remove(os.path.join(HOME, name))
        try:
            os.rmdir(HOME)
        except OSError:
            pass                    # something else is in there, leave it
    print("Removed.")


if __name__ == "__main__":
    if sys.argv[1:] == ["install"]:
        install()
    elif sys.argv[1:] == ["remove"]:
        remove()
    else:
        sys.exit(__doc__)
