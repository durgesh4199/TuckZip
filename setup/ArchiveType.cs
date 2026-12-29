using System;
using System.IO;
using System.Runtime.InteropServices;
using Microsoft.Win32;

/// FastZip's own file type, .fzip. Not .zst or .xz: Windows opens those itself, and a second app for them
/// gives them a blank icon until the user chooses one.
/// The setup uses this, and FastZip after a small update. menu.py does the same.
static class ArchiveType
{
    public const string Classes = @"Software\Classes\", Name = "FastZip.Archive", Ending = ".fzip";

    // The part of Windows 11 that shows .tar.zst files as folders. It goes by what is in a file, not by its name.
    const string Folder = "{0C1FD748-B888-443D-9EC3-AD7E22D48808}";
    const string OpenFolder = "{11dbb47c-a525-400b-9e80-a54615a090c0}";

    [DllImport("shell32.dll")]
    static extern void SHChangeNotify(int what, uint flags, IntPtr a, IntPtr b);

    public static void Register(string home)
    {
        bool folders;
        using (var key = Registry.ClassesRoot.OpenSubKey(@"CLSID\" + Folder + @"\InProcServer32")) folders = key != null;
        using (var type = Registry.CurrentUser.CreateSubKey(Classes + Name))
        {
            type.SetValue("", "FastZip archive");
            using (var icon = type.CreateSubKey("DefaultIcon"))
                icon.SetValue("", "\"" + Path.Combine(home, "FastZipHere.exe") + "\",-2");
            using (var open = type.CreateSubKey(@"shell\open\command"))
                if (folders)
                {
                    using (var folder = type.CreateSubKey("CLSID")) folder.SetValue("", Folder);
                    open.SetValue("", @"%SystemRoot%\Explorer.exe /idlist,%I,%L", RegistryValueKind.ExpandString);
                    open.SetValue("DelegateExecute", OpenFolder);
                }
                else                            // older Windows: open it in FastZip
                {
                    type.DeleteSubKeyTree("CLSID", false);
                    open.SetValue("", "\"" + Path.Combine(home, "FastZip.exe") + "\" \"%1\"");
                    open.DeleteValue("DelegateExecute", false);
                }
        }
        using (var key = Registry.CurrentUser.CreateSubKey(Classes + Ending))
            if (string.IsNullOrEmpty(key.GetValue("") as string)) key.SetValue("", Name);       // or another app has it
        SHChangeNotify(0x08000000, 0, IntPtr.Zero, IntPtr.Zero);
    }
}
