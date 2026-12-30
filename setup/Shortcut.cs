using System;
using System.IO;
using System.Runtime.InteropServices;
using System.Runtime.InteropServices.ComTypes;

/// Shortcuts that carry TuckZip's own id. The taskbar goes by that id, so it shows the icon of the shortcut
/// or the window, and not one it remembers for the program file from before an update.
/// The setup uses this, and TuckZip after a small update.
static class Shortcut
{
    [ComImport, Guid("00021401-0000-0000-C000-000000000046")]
    class ShellLink { }

    [ComImport, InterfaceType(ComInterfaceType.InterfaceIsIUnknown), Guid("000214F9-0000-0000-C000-000000000046")]
    interface IShellLinkW
    {
        void GetPath(IntPtr file, int size, IntPtr data, uint flags);
        void GetIDList(out IntPtr list);
        void SetIDList(IntPtr list);
        void GetDescription(IntPtr text, int size);
        void SetDescription([MarshalAs(UnmanagedType.LPWStr)] string text);
        void GetWorkingDirectory(IntPtr folder, int size);
        void SetWorkingDirectory([MarshalAs(UnmanagedType.LPWStr)] string folder);
        void GetArguments(IntPtr arguments, int size);
        void SetArguments([MarshalAs(UnmanagedType.LPWStr)] string arguments);
        void GetHotkey(out short key);
        void SetHotkey(short key);
        void GetShowCmd(out int command);
        void SetShowCmd(int command);
        void GetIconLocation(IntPtr path, int size, out int index);
        void SetIconLocation([MarshalAs(UnmanagedType.LPWStr)] string path, int index);
        void SetRelativePath([MarshalAs(UnmanagedType.LPWStr)] string path, uint reserved);
        void Resolve(IntPtr window, uint flags);
        void SetPath([MarshalAs(UnmanagedType.LPWStr)] string file);
    }

    [ComImport, InterfaceType(ComInterfaceType.InterfaceIsIUnknown), Guid("886D8EEB-8CF2-4446-8D02-CDBA1DBDCF99")]
    interface IPropertyStore
    {
        void GetCount(out uint count);
        void GetAt(uint index, out PropertyKey key);
        void GetValue(ref PropertyKey key, out PropertyText value);
        void SetValue(ref PropertyKey key, ref PropertyText value);
        void Commit();
    }

    [StructLayout(LayoutKind.Sequential, Pack = 4)]
    struct PropertyKey { public Guid Group; public uint Id; }

    [StructLayout(LayoutKind.Sequential)]
    struct PropertyText { public ushort Type, A, B, C; public IntPtr Text, D; }

    [DllImport("shell32.dll", CharSet = CharSet.Unicode, PreserveSig = false)]
    static extern void SetCurrentProcessExplicitAppUserModelID(string id);

    [DllImport("shell32.dll", CharSet = CharSet.Unicode)]
    static extern void SHChangeNotify(int what, uint flags, string item, IntPtr other);

    const string Id = "durgesh4199.TuckZip";

    [DllImport("shell32.dll", PreserveSig = false)]
    static extern void SHGetPropertyStoreForWindow(IntPtr window, ref Guid type, out IPropertyStore store);

    /// Call this before the first window opens.
    public static void UseId() { SetCurrentProcessExplicitAppUserModelID(Id); }

    /// Call this for each window before it shows. With the package for the Windows 11 menu installed, the program
    /// counts as part of that. The taskbar then takes the icon from the package, unless the window has an id itself.
    public static void UseId(IntPtr window)
    {
        var type = typeof(IPropertyStore).GUID;
        IPropertyStore store;
        try { SHGetPropertyStoreForWindow(window, ref type, out store); SetId(store); }
        catch (COMException) { }                        // only the taskbar would miss it
    }

    static void SetId(IPropertyStore store)
    {
        var key = new PropertyKey { Group = new Guid("9F4C2855-9F79-4B39-A8D0-E1D42DE1D5F3"), Id = 5 };      // AppUserModel.ID
        var value = new PropertyText { Type = 31, Text = Marshal.StringToCoTaskMemUni(Id) };
        try { store.SetValue(ref key, ref value); store.Commit(); }
        finally { Marshal.FreeCoTaskMem(value.Text); }
    }

    /// Gives the shortcuts to `target` that there are the id: in the Start menu, on the desktop and the taskbar.
    public static void Refresh(string target)
    {
        var pinned = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.ApplicationData),
            @"Microsoft\Internet Explorer\Quick Launch\User Pinned\TaskBar");
        foreach (var folder in new[] { Environment.GetFolderPath(Environment.SpecialFolder.Programs),
                                       Environment.GetFolderPath(Environment.SpecialFolder.DesktopDirectory), pinned })
        {
            var link = Path.Combine(folder, "TuckZip.lnk");
            try
            {
                if (File.Exists(link) && string.Equals(Target(link), target, StringComparison.OrdinalIgnoreCase))
                    Create(link, target, Path.GetDirectoryName(target) ?? "");
            }
            catch (COMException) { }
            catch (IOException) { }
            catch (UnauthorizedAccessException) { }
        }
        SHChangeNotify(0x00002000, 5, target, IntPtr.Zero);         // the icon of the program may be new
    }

    static string Target(string link)
    {
        var shell = (IShellLinkW)new ShellLink();
        ((IPersistFile)shell).Load(link, 0);
        var text = Marshal.AllocCoTaskMem(2 * 1024);
        try
        {
            shell.GetPath(text, 1024, IntPtr.Zero, 0);
            return Marshal.PtrToStringUni(text) ?? "";
        }
        finally { Marshal.FreeCoTaskMem(text); }
    }

    public static void Create(string link, string target, string folder)
    {
        var shell = (IShellLinkW)new ShellLink();
        shell.SetPath(target);
        shell.SetWorkingDirectory(folder);
        shell.SetDescription("Compress and extract files");
        shell.SetIconLocation(target, 0);
        SetId((IPropertyStore)shell);
        Directory.CreateDirectory(Path.GetDirectoryName(link) ?? "");
        ((IPersistFile)shell).Save(link, true);
    }
}
