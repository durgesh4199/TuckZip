"""Add or remove the FastZip entries in File Explorer, for this user only.

"Compress with FastZip" appears on files and folders, "Extract with FastZip" on archives.

    python menu.py install
    python menu.py remove
"""
import ctypes
import os
import shutil
import sys
import winreg

HERE = os.path.dirname(os.path.abspath(__file__))
HOME = os.path.join(os.environ["LOCALAPPDATA"], "Programs", "FastZip")
FILES = ("FastZip.exe", "fastzip.py", "menu.py")
MADE = ("python.txt", "app.pyw")      # written at install; the first version's window
COMPRESS = r"Software\Classes\AllFilesystemObjects\shell\FastZip"     # files and folders
BY_TYPE = r"Software\Classes\SystemFileAssociations"
# Explorer only looks at the last part of a name, so .tar.gz is listed as .gz.
TYPES = (".zip", ".rar", ".7z", ".tar", ".zst", ".tzst", ".gz", ".tgz", ".xz", ".txz", ".bz2", ".tbz2",
         ".iso", ".cab")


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


def install():
    app = os.path.join(HOME, "FastZip.exe")
    os.makedirs(HOME, exist_ok=True)
    if os.path.normcase(HERE) != os.path.normcase(HOME):
        try:
            for name in FILES:
                shutil.copy2(os.path.join(HERE, name), HOME)
        except PermissionError:
            sys.exit("Error: close FastZip first, then run this again.")
    old = os.path.join(HOME, "app.pyw")
    if os.path.exists(old):
        os.remove(old)
    with open(os.path.join(HOME, "python.txt"), "w", encoding="utf-8") as f:
        f.write(sys.executable)             # the engine runs on this Python
    add_entry(COMPRESS, "Compress with FastZip", f'"{app}" --compress "%1"', app)
    for ext in TYPES:
        add_entry(rf"{BY_TYPE}\{ext}\shell\FastZipExtract", "Extract with FastZip",
                  f'"{app}" --extract "%1"', app, single=True)
    refresh_explorer()
    print("Installed Compress and Extract entries for", app)


def remove():
    delete_key(COMPRESS + r"\command")
    delete_key(COMPRESS)
    for ext in TYPES:
        parent = rf"{BY_TYPE}\{ext}"
        delete_key(parent + r"\shell\FastZipExtract\command")
        delete_key(parent + r"\shell\FastZipExtract")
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
