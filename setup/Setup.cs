// The FastZip installer. Built twice by make_setup.py with the C# 5 compiler that is part of Windows:
// with the program files inside it is FastZip-Setup.exe, without them it is Uninstall.exe.
// Everything is for the current user only, so no administrator rights are needed.
//     /S   install or uninstall without a window (exit code 0 = done)
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.IO.Compression;
using System.Linq;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Runtime.InteropServices.ComTypes;
using System.Threading;
using System.Threading.Tasks;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Interop;
using System.Windows.Markup;
using System.Windows.Media;
using Microsoft.Win32;

class SetupException : Exception { public SetupException(string message) : base(message) { } }

static class Installer
{
    public static readonly string Home = Path.Combine(
        Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "Programs", "FastZip");
    static readonly string App = Path.Combine(Home, "FastZip.exe");
    static readonly string Here = Path.Combine(Home, "FastZipHere.exe");      // extracts without a window
    static readonly string FileList = Path.Combine(Home, "files.txt");
    static readonly string StartMenu = Path.Combine(
        Environment.GetFolderPath(Environment.SpecialFolder.Programs), "FastZip.lnk");
    static readonly string Desktop = Path.Combine(
        Environment.GetFolderPath(Environment.SpecialFolder.DesktopDirectory), "FastZip.lnk");
    const string UninstallKey = @"Software\Microsoft\Windows\CurrentVersion\Uninstall\FastZip";
    const string Compress = @"Software\Classes\AllFilesystemObjects\shell\FastZip";
    const string ByType = @"Software\Classes\SystemFileAssociations";
    // FastZip's own file type, which gets its icon and opens in it. Not .zst or .xz: Windows opens those itself,
    // and a second app for them gives them a blank icon until the user chooses one.
    static readonly string[] Made = { ".fzip" };
    const string Classes = @"Software\Classes\", Archive = "FastZip.Archive";
    static readonly string[] Older = { "python.txt", "menu.py", "app.pyw", "fastzip.py", "FastZip.exe" };

    public static readonly string Version = Assembly.GetExecutingAssembly().GetName().Version.ToString(2);
    public static readonly bool HasFiles = Resource("payload") != null;

    static Stream Resource(string name) { return Assembly.GetExecutingAssembly().GetManifestResourceStream(name); }

    static string[] Types()
    {
        using (var reader = new StreamReader(Resource("types")))
            return reader.ReadToEnd().Split(new[] { '\r', '\n' }, StringSplitOptions.RemoveEmptyEntries);
    }

    [DllImport("shell32.dll")]
    static extern void SHChangeNotify(int what, uint flags, IntPtr a, IntPtr b);

    public static void Open() { Process.Start(new ProcessStartInfo(App) { WorkingDirectory = Home }); }

    // Files that one of our versions put here, as full paths. Never anything outside the folder.
    static List<string> Installed()
    {
        var names = new List<string>(Older);
        if (File.Exists(FileList)) names.AddRange(File.ReadAllLines(FileList));
        return names.Where(n => n.Trim() != "").Select(n => Path.GetFullPath(Path.Combine(Home, n)))
            .Where(p => p.StartsWith(Home + "\\", StringComparison.OrdinalIgnoreCase))
            .Distinct(StringComparer.OrdinalIgnoreCase).ToList();
    }

    static void CheckNotRunning()
    {
        foreach (var path in new[] { App, Path.Combine(Home, "python", "python.exe") })
        {
            if (!File.Exists(path)) continue;
            try { using (new FileStream(path, FileMode.Open, FileAccess.ReadWrite, FileShare.None)) { } }
            catch (IOException) { throw new SetupException("FastZip is open. Close it, then try again."); }
        }
    }

    // A virus scanner may hold a new file for a moment.
    static void Retry(Action action)
    {
        for (var i = 0; ; i++)
        {
            try { action(); return; }
            catch (Exception e)
            {
                if (i == 20 || !(e is IOException || e is UnauthorizedAccessException)) throw;
                Thread.Sleep(150);
            }
        }
    }

    static void RemoveFiles(string keep)
    {
        var files = Installed();
        foreach (var path in files)
            if (path != keep && File.Exists(path)) Retry(() => File.Delete(path));
        foreach (var folder in files.Select(Path.GetDirectoryName).Distinct(StringComparer.OrdinalIgnoreCase)
                                    .OrderByDescending(f => f.Length))
            if (folder.Length > Home.Length && Directory.Exists(folder) && !Directory.EnumerateFileSystemEntries(folder).Any())
                Directory.Delete(folder);
        foreach (var name in new[] { "old", "update" })             // left by an update that was interrupted
            if (Directory.Exists(Path.Combine(Home, name))) Retry(() => Directory.Delete(Path.Combine(Home, name), true));
        if (File.Exists(FileList)) File.Delete(FileList);
    }

    public static void Install(bool desktop, Action<double> progress)
    {
        if (!Environment.Is64BitOperatingSystem) throw new SetupException("FastZip needs a 64-bit version of Windows.");
        CheckNotRunning();
        var fresh = Home + ".new";                    // unpack next to it, then swap: a failure changes nothing
        var names = new List<string>();
        long total, done = 0;
        try
        {
            if (Directory.Exists(fresh)) Directory.Delete(fresh, true);
            Directory.CreateDirectory(fresh);
            using (var zip = new ZipArchive(Resource("payload"), ZipArchiveMode.Read))
            {
                total = zip.Entries.Sum(e => e.Length);
                var buffer = new byte[1 << 20];
                foreach (var entry in zip.Entries)
                {
                    var name = entry.FullName.Replace('/', '\\');
                    var path = Path.Combine(fresh, name);
                    Directory.CreateDirectory(Path.GetDirectoryName(path));
                    using (var from = entry.Open())
                    using (var to = File.Create(path))
                        for (int n; (n = from.Read(buffer, 0, buffer.Length)) > 0; progress(0.95 * done / total))
                        {
                            to.Write(buffer, 0, n);
                            done += n;
                        }
                    names.Add(name);
                }
            }
            CheckNotRunning();
            Directory.CreateDirectory(Home);
            RemoveFiles(null);
            File.WriteAllLines(FileList, names.Concat(new[] { "files.txt" }));
            foreach (var name in names)
            {
                var to = Path.Combine(Home, name);
                Directory.CreateDirectory(Path.GetDirectoryName(to));
                Retry(() => { if (File.Exists(to)) File.Delete(to); File.Move(Path.Combine(fresh, name), to); });
            }
        }
        finally
        {
            try { if (Directory.Exists(fresh)) Directory.Delete(fresh, true); }
            catch (IOException) { }
            catch (UnauthorizedAccessException) { }
        }

        AddEntry(Compress, "Compress with FastZip", "--compress", false);
        foreach (var type in Types())
        {
            AddEntry(ByType + "\\" + type + @"\shell\FastZipExtractHere", "Extract here with FastZip", null, true);
            AddEntry(ByType + "\\" + type + @"\shell\FastZipExtract", "Extract with FastZip...", "--extract", true);
        }
        SetValue(Classes + Archive, "FastZip archive");
        SetValue(Classes + Archive + @"\DefaultIcon", "\"" + Here + "\",-2");
        SetValue(Classes + Archive + @"\shell\open\command", "\"" + App + "\" \"%1\"");
        foreach (var type in Made)
            using (var key = Registry.CurrentUser.CreateSubKey(Classes + type))
                if (string.IsNullOrEmpty(key.GetValue("") as string)) key.SetValue("", Archive);   // or another app has it
        Shortcut.Create(StartMenu, App, Home);
        if (desktop) Shortcut.Create(Desktop, App, Home);
        using (var key = Registry.CurrentUser.CreateSubKey(UninstallKey))
        {
            var remove = "\"" + Path.Combine(Home, "Uninstall.exe") + "\"";
            key.SetValue("DisplayName", "FastZip");
            key.SetValue("DisplayVersion", Version);
            key.SetValue("Publisher", "FastZip");
            key.SetValue("DisplayIcon", App);
            key.SetValue("InstallLocation", Home);
            key.SetValue("UninstallString", remove);
            key.SetValue("QuietUninstallString", remove + " /S");
            key.SetValue("EstimatedSize", (int)(total / 1024), RegistryValueKind.DWord);
            key.SetValue("NoModify", 1, RegistryValueKind.DWord);
            key.SetValue("NoRepair", 1, RegistryValueKind.DWord);
            if (desktop) key.SetValue("DesktopShortcut", 1, RegistryValueKind.DWord);
        }
        SHChangeNotify(0x08000000, 0, IntPtr.Zero, IntPtr.Zero);
        progress(1);
    }

    static void SetValue(string path, string value)
    {
        using (var key = Registry.CurrentUser.CreateSubKey(path)) key.SetValue("", value);
    }

    static void AddEntry(string path, string text, string option, bool single)
    {
        using (var key = Registry.CurrentUser.CreateSubKey(path))
        {
            key.SetValue("MUIVerb", text);
            key.SetValue("Icon", App);
            if (single) key.SetValue("MultiSelectModel", "Single");
            using (var command = key.CreateSubKey("command"))
                command.SetValue("", option == null ? "\"" + Here + "\" \"%1\"" : "\"" + App + "\" " + option + " \"%1\"");
        }
    }

    static void DeleteIfEmpty(string path)
    {
        using (var key = Registry.CurrentUser.OpenSubKey(path))
            if (key == null || key.SubKeyCount > 0 || key.ValueCount > 0) return;
        Registry.CurrentUser.DeleteSubKey(path, false);
    }

    public static void Uninstall(Action<double> progress)
    {
        CheckNotRunning();
        var self = Assembly.GetExecutingAssembly().Location;
        RemoveFiles(self);
        Registry.CurrentUser.DeleteSubKeyTree(Compress, false);
        foreach (var type in Types())
        {
            Registry.CurrentUser.DeleteSubKeyTree(ByType + "\\" + type + @"\shell\FastZipExtractHere", false);
            Registry.CurrentUser.DeleteSubKeyTree(ByType + "\\" + type + @"\shell\FastZipExtract", false);
            DeleteIfEmpty(ByType + "\\" + type + @"\shell");         // other programs may use these
            DeleteIfEmpty(ByType + "\\" + type);
        }
        foreach (var type in Made)
        {
            using (var key = Registry.CurrentUser.OpenSubKey(Classes + type, true))
                if (key != null && key.GetValue("") as string == Archive) key.DeleteValue("");
            DeleteIfEmpty(Classes + type);
        }
        Registry.CurrentUser.DeleteSubKeyTree(Classes + Archive, false);
        using (var key = Registry.CurrentUser.OpenSubKey(UninstallKey))
            if (key != null && key.GetValue("DesktopShortcut") != null) File.Delete(Desktop);
        File.Delete(StartMenu);
        Registry.CurrentUser.DeleteSubKeyTree(UninstallKey, false);
        SHChangeNotify(0x08000000, 0, IntPtr.Zero, IntPtr.Zero);
        progress(1);
    }

    // A running program can't delete itself, but it can be moved. The copy left in the temporary folder is
    // small, and the next uninstall replaces it. The program folder only goes if nothing else is in it.
    public static void RemoveSelf()
    {
        var self = Assembly.GetExecutingAssembly().Location;
        var folder = Path.GetDirectoryName(self);
        if (!string.Equals(folder, Home, StringComparison.OrdinalIgnoreCase)) return;
        try
        {
            var aside = Path.Combine(Path.GetTempPath(), "FastZip-Uninstall.exe");
            Environment.CurrentDirectory = Path.GetTempPath();          // or this program keeps the folder in use
            File.Delete(aside);
            File.Move(self, aside);
            Directory.Delete(folder);
        }
        catch (IOException) { }
        catch (UnauthorizedAccessException) { }
    }
}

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

    public static void Create(string link, string target, string folder)
    {
        var shell = (IShellLinkW)new ShellLink();
        shell.SetPath(target);
        shell.SetWorkingDirectory(folder);
        shell.SetDescription("Compress and extract files");
        Directory.CreateDirectory(Path.GetDirectoryName(link));
        ((IPersistFile)shell).Save(link, true);
    }
}

static class Program
{
    [DllImport("dwmapi.dll")]
    static extern int DwmSetWindowAttribute(IntPtr window, int attribute, ref int value, int size);

    [STAThread]
    static int Main(string[] args)
    {
        var install = Installer.HasFiles;
        if (args.Any(a => a.Equals("/S", StringComparison.OrdinalIgnoreCase)))
        {
            try
            {
                if (install) Installer.Install(false, p => { });
                else { Installer.Uninstall(p => { }); Installer.RemoveSelf(); }
                return 0;
            }
            catch (Exception) { return 1; }
        }
        new Application().Run(MakeWindow(install));
        return 0;
    }

    static Window MakeWindow(bool install)
    {
        var window = (Window)XamlReader.Parse(Layout);
        var title = (TextBlock)window.FindName("Heading");
        var text = (TextBlock)window.FindName("Body");
        var desktop = (CheckBox)window.FindName("Desktop");
        var bar = (ProgressBar)window.FindName("Bar");
        var go = (Button)window.FindName("Go");
        var close = (Button)window.FindName("Cancel");
        bool busy = false, done = false;

        window.Title = install ? "FastZip Setup" : "Uninstall FastZip";
        title.Text = install ? "Install FastZip " + Installer.Version : "Uninstall FastZip?";
        text.Text = install
            ? "Compress files quickly, and extract ZIP, RAR, 7Z and more.\n\n" +
              "This also adds \"Compress with FastZip\" and \"Extract with FastZip\" to the right-click menu. " +
              "It installs for your account only."
            : "This removes the program and its right-click menu entries. Your files and archives stay where they are.";
        desktop.Visibility = install ? Visibility.Visible : Visibility.Collapsed;
        go.Content = install ? "Install" : "Uninstall";

        close.Click += (s, e) => window.Close();
        window.Closing += (s, e) => e.Cancel = busy;
        window.Closed += (s, e) => { if (done && !install) Installer.RemoveSelf(); };
        window.SourceInitialized += (s, e) =>
        {
            var on = 1;
            DwmSetWindowAttribute(new WindowInteropHelper(window).Handle, 20, ref on, 4);      // dark title bar
        };
        go.Click += async (s, e) =>
        {
            if (done)
            {
                try { Installer.Open(); window.Close(); }
                catch (Exception error) { text.Text = "FastZip couldn't be opened. " + error.Message; }
                return;
            }
            var shortcut = desktop.IsChecked == true;
            busy = true;
            go.IsEnabled = close.IsEnabled = desktop.IsEnabled = false;
            bar.Value = 0;
            bar.Visibility = Visibility.Visible;
            var report = new Progress<double>(p => bar.Value = p);
            string problem = null;
            try
            {
                await Task.Run(() =>
                {
                    Action<double> progress = ((IProgress<double>)report).Report;
                    if (install) Installer.Install(shortcut, progress); else Installer.Uninstall(progress);
                });
                done = true;
            }
            catch (Exception error) { problem = error.Message; }
            busy = false;
            close.IsEnabled = desktop.IsEnabled = true;
            bar.Visibility = Visibility.Hidden;
            if (!done)
            {
                title.Text = install ? "FastZip wasn't installed" : "FastZip wasn't fully removed";
                text.Text = problem;
                go.Content = "Try again";
                go.IsEnabled = true;
                return;
            }
            desktop.Visibility = Visibility.Collapsed;
            close.Content = "Close";
            title.Text = install ? "FastZip is installed" : "FastZip is removed";
            text.Text = install
                ? "Open it from the Start menu, or right-click any file or folder. " +
                  "On Windows 11, the entries are under \"Show more options\"."
                : "You can close this window.";
            go.Content = "Open FastZip";
            go.IsEnabled = install;
            go.Visibility = install ? Visibility.Visible : Visibility.Collapsed;
        };
        return window;
    }

    const string Layout = @"
<Window xmlns='http://schemas.microsoft.com/winfx/2006/xaml/presentation' xmlns:x='http://schemas.microsoft.com/winfx/2006/xaml'
        Width='520' Height='370' ResizeMode='CanMinimize' WindowStartupLocation='CenterScreen' UseLayoutRounding='True'
        FontFamily='Segoe UI Variable Text, Segoe UI' FontSize='14' Foreground='#F1F5F9' Background='#17202B'>
  <Window.Resources>
    <Style TargetType='Button'>
      <Setter Property='Height' Value='42'/>
      <Setter Property='MinWidth' Value='120'/>
      <Setter Property='Foreground' Value='#F1F5F9'/>
      <Setter Property='Background' Value='#0FFFFFFF'/>
      <Setter Property='BorderBrush' Value='#1FFFFFFF'/>
      <Setter Property='Template'>
        <Setter.Value>
          <ControlTemplate TargetType='Button'>
            <Border x:Name='Face' CornerRadius='10' Background='{TemplateBinding Background}'
                    BorderBrush='{TemplateBinding BorderBrush}' BorderThickness='1'>
              <ContentPresenter Margin='18,0' HorizontalAlignment='Center' VerticalAlignment='Center'/>
            </Border>
            <ControlTemplate.Triggers>
              <Trigger Property='IsMouseOver' Value='True'><Setter TargetName='Face' Property='Opacity' Value='0.85'/></Trigger>
              <Trigger Property='IsKeyboardFocused' Value='True'><Setter TargetName='Face' Property='BorderBrush' Value='#FFFFFF'/></Trigger>
              <Trigger Property='IsEnabled' Value='False'><Setter Property='Opacity' Value='0.42'/></Trigger>
            </ControlTemplate.Triggers>
          </ControlTemplate>
        </Setter.Value>
      </Setter>
    </Style>
  </Window.Resources>
  <Grid Margin='32,28,32,28'>
    <Grid.RowDefinitions>
      <RowDefinition Height='Auto'/><RowDefinition/><RowDefinition Height='Auto'/><RowDefinition Height='Auto'/><RowDefinition Height='Auto'/>
    </Grid.RowDefinitions>
    <StackPanel Orientation='Horizontal'>
      <Path Width='28' Height='28' Stretch='Uniform' Fill='#5DB9F2' VerticalAlignment='Center'
            Data='M22,2 C15,2.2 9.4,4.6 6.6,9 C4.9,11.7 4.6,14.4 4.9,16.6 L2,21.4 L3.3,22 L6.2,17.9 C8.8,18 11.6,17.2 13.6,15.6 L11.4,15.1 L15.8,13.7 C17.2,12.2 18.2,10.6 19,8.9 L16.4,9 L20,6.4 C20.8,4.8 21.5,3.3 22,2 Z M17.6,5.8 C13.2,8.6 9.6,12.2 6.9,16.4 L6.2,16 C8.8,11.7 12.6,8 17.6,5.8 Z'/>
      <TextBlock x:Name='Heading' FontSize='22' FontWeight='SemiBold' Margin='14,0,0,2' VerticalAlignment='Center'/>
    </StackPanel>
    <TextBlock x:Name='Body' Grid.Row='1' Margin='0,18,0,0' TextWrapping='Wrap' LineHeight='21' Foreground='#A7B2BF'/>
    <CheckBox x:Name='Desktop' Grid.Row='2' Foreground='#F1F5F9' VerticalContentAlignment='Center' Content='Add a desktop shortcut'/>
    <ProgressBar x:Name='Bar' Grid.Row='3' Height='6' Maximum='1' Margin='0,16,0,0' BorderThickness='0'
                 Background='#1FFFFFFF' Foreground='#46C2F5' Visibility='Hidden'/>
    <StackPanel Grid.Row='4' Orientation='Horizontal' HorizontalAlignment='Right' Margin='0,18,0,0'>
      <Button x:Name='Cancel' Content='Cancel' IsCancel='True'/>
      <Button x:Name='Go' IsDefault='True' Margin='12,0,0,0' Background='#46C2F5' Foreground='#0A1826' FontWeight='SemiBold'/>
    </StackPanel>
  </Grid>
</Window>";
}
