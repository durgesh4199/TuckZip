using System;
using System.IO;
using System.Runtime.InteropServices;
using Microsoft.Win32;

/// TuckZip's own file type: .tuck, and .fzip from before version 5.0. Not .zst or .xz: Windows
/// opens those itself, and a second app for them gives them a blank icon until the user chooses one.
/// Also .001, the first part of a split archive, if no other program opens that.
/// The setup uses this, and TuckZip after a small update. menu.py does the same for .tuck and .fzip.
static class ArchiveType
{
    public const string Classes = @"Software\Classes\", Name = "TuckZip.Archive";
    static readonly string[] Endings = { ".tuck", ".fzip" };
    const string Part = "TuckZip.Part", PartEnding = ".001";
    const string OldName = "FastZip.Archive", OldPart = "FastZip.Part";         // from when TuckZip was called FastZip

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
            type.SetValue("", "TuckZip archive");
            using (var icon = type.CreateSubKey("DefaultIcon"))
                icon.SetValue("", "\"" + Path.Combine(home, "TuckZipHere.exe") + "\",-2");
            using (var open = type.CreateSubKey(@"shell\open\command"))
                if (folders)
                {
                    using (var folder = type.CreateSubKey("CLSID")) folder.SetValue("", Folder);
                    open.SetValue("", @"%SystemRoot%\Explorer.exe /idlist,%I,%L", RegistryValueKind.ExpandString);
                    open.SetValue("DelegateExecute", OpenFolder);
                }
                else                            // older Windows: open it in TuckZip
                {
                    type.DeleteSubKeyTree("CLSID", false);
                    open.SetValue("", "\"" + Path.Combine(home, "TuckZip.exe") + "\" \"%1\"");
                    open.DeleteValue("DelegateExecute", false);
                }
        }
        foreach (var ending in Endings)
            using (var key = Registry.CurrentUser.CreateSubKey(Classes + ending))
                if (IsFree(key, OldName)) key.SetValue("", Name);       // or another app has it
        using (var type = Registry.CurrentUser.CreateSubKey(Classes + Part))
        {
            type.SetValue("", "First part of an archive");
            using (var icon = type.CreateSubKey("DefaultIcon"))
                icon.SetValue("", "\"" + Path.Combine(home, "TuckZipHere.exe") + "\",-2");
            using (var open = type.CreateSubKey(@"shell\open\command"))
                open.SetValue("", "\"" + Path.Combine(home, "TuckZip.exe") + "\" \"%1\"");
        }
        bool taken;
        using (var key = Registry.ClassesRoot.OpenSubKey(PartEnding)) taken = key != null && !IsFree(key, OldPart);
        if (!taken)
            using (var key = Registry.CurrentUser.CreateSubKey(Classes + PartEnding)) key.SetValue("", Part);
        SHChangeNotify(0x08000000, 0, IntPtr.Zero, IntPtr.Zero);
    }

    static bool IsFree(RegistryKey ending, string old)
    {
        var type = ending.GetValue("") as string;
        return string.IsNullOrEmpty(type) || type == old;
    }

    public static void Remove()
    {
        foreach (var pair in new[] { new[] { Endings[0], Name }, new[] { Endings[1], Name }, new[] { PartEnding, Part } })
        {
            bool empty;
            using (var key = Registry.CurrentUser.OpenSubKey(Classes + pair[0], true))
            {
                if (key != null && key.GetValue("") as string == pair[1]) key.DeleteValue("");
                empty = key != null && key.SubKeyCount == 0 && key.ValueCount == 0;     // other programs may use it
            }
            if (empty) Registry.CurrentUser.DeleteSubKey(Classes + pair[0], false);
            Registry.CurrentUser.DeleteSubKeyTree(Classes + pair[1], false);
        }
    }
}
