using System.Collections.ObjectModel;
using System.ComponentModel;
using System.Diagnostics;
using System.IO;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Text.RegularExpressions;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Controls.Primitives;
using System.Windows.Input;
using System.Windows.Interop;
using System.Windows.Media;
using System.Windows.Media.Animation;
using System.Windows.Shapes;
using System.Windows.Shell;
using Microsoft.Win32;
using Path = System.IO.Path;

namespace TuckZip;

public partial class MainWindow : Window
{
    const string OwnType = ".tuck", OldType = ".fzip", ZipType = ".zip";      // OldType: ours before version 5.0
    static readonly string[] ArchiveTypes =
        [OwnType, OldType, ".zip", ".rar", ".7z", ".tar", ".zst", ".tzst", ".gz", ".tgz", ".xz", ".txz", ".bz2", ".tbz2", ".iso", ".cab"];

    readonly ObservableCollection<Item> items = [];
    string? archive, folder, output;
    string? password;                                   // for new archives. Only in memory, like the next one
    string? unlocked;                                   // the password that worked for `archive`
    int? split;                                         // how big the parts of new archives can be, in MB
    int saveAs = 1;                                     // the type picked last in the save dialog, from 1
    CancellationTokenSource? job;
    CancellationTokenSource? estimating;
    bool estimated;                                     // for what is in the list now
    readonly Dictionary<string, JobEstimate> estimates = [];         // by level, for what is in the list now
    readonly string[] hints;                            // shown under the levels while the list is empty
    bool closing, waiting;                              // waiting: the status area shows nothing but what to do next
    Update? update;
    ReadyUpdate? ready;                                 // once it is downloaded

    // Progress of the current job.
    string verb = "";
    readonly Stopwatch clock = new();
    double lastTime, speed;
    long lastDone;

    [DllImport("dwmapi.dll")]
    static extern int DwmSetWindowAttribute(IntPtr window, int attribute, ref int value, int size);

    static bool Animate => SystemParameters.ClientAreaAnimation;

    public MainWindow()
    {
        InitializeComponent();
        hints = [.. LevelButtons.Select(b => (string)b.Tag)];
        var version = Assembly.GetExecutingAssembly().GetName().Version!;
        VersionText.Text = $"v{version.Major}.{version.Minor}";
        List.ItemsSource = items;
        Height = Math.Min(Height, SystemParameters.WorkArea.Height - 16);
        SourceInitialized += (_, _) =>
        {
            int on = 1, border = 0x00473B31;            // dark frame, #313B47 outline
            var handle = new WindowInteropHelper(this).Handle;
            Shortcut.UseId(handle);
            DwmSetWindowAttribute(handle, 20, ref on, 4);
            DwmSetWindowAttribute(handle, 34, ref border, 4);
        };
    }

    // ------------------------------------------------------------------ updates

    /// Asks GitHub in the background. The button only appears if there is a newer version.
    internal async void LookForUpdate()
    {
        update = await Update.Find(Assembly.GetExecutingAssembly().GetName().Version!);
        if (update != null) ShowUpdate();
    }

    void ShowUpdate()
    {
        UpdateButton.Content = ready == null ? $"Update to {update!.Version}" : "Install update";
        UpdateButton.ToolTip = $"TuckZip {update!.Version} is available";
        UpdateButton.IsEnabled = true;
        UpdateButton.Visibility = Visibility.Visible;
    }

    async void OnUpdate(object sender, RoutedEventArgs e)
    {
        UpdateButton.IsEnabled = false;
        try
        {
            if (ready == null)
            {
                UpdateButton.Content = "Downloading...";
                var shown = 0;
                ready = await update!.Prepare(AppContext.BaseDirectory, part =>
                {
                    if ((int)(part * 100) != shown) UpdateButton.Content = $"Downloading {shown = (int)(part * 100)}%";
                });
            }
            if (job != null) { ShowUpdate(); return; }  // it now says Install update, for when this is done
            if (ready.Setup != null) Process.Start(new ProcessStartInfo(ready.Setup) { UseShellExecute = true })?.Dispose();
            else
            {
                ready.Replace();
                var app = new ProcessStartInfo(Path.Combine(AppContext.BaseDirectory, "TuckZip.exe")) { ArgumentList = { "--updated" } };
                // Bring back what was in the window, if it fits on a command line.
                string[] open = ExtractTab.IsChecked == true ? archive == null ? [] : ["--extract", archive]
                    : items.Count == 0 ? [] : ["--compress", .. items.Select(i => i.FullPath)];
                if (open.Sum(a => a.Length + 3) < 30000) foreach (var a in open) app.ArgumentList.Add(a);
                Process.Start(app)?.Dispose();
            }
            Close();
        }
        catch (Exception error) when (error is System.Net.Http.HttpRequestException or IOException or InvalidDataException
                                          or OperationCanceledException or UnauthorizedAccessException or Win32Exception
                                          or System.Text.Json.JsonException)
        {
            if (ready is { Setup: null }) update = update! with { Small = null };       // next time with the setup file
            var replacing = ready != null;
            ready = null;
            ShowUpdate();
            if (job == null) ShowEnd(false, "The update couldn't be installed", error is InvalidDataException ? error.Message
                : replacing ? "Nothing was changed. Try again to use the setup file instead."
                : "Check your internet connection, then try again.");
        }
    }

    internal async void ShowUpdated()
    {
        var version = Assembly.GetExecutingAssembly().GetName().Version!;
        Headline.Text = $"TuckZip is now version {version.ToString(2)}";
        await ReadyUpdate.Finish(AppContext.BaseDirectory, version);
    }

    // ------------------------------------------------------------ opening files

    /// Handles command line arguments, ours or those of a second TuckZip.
    internal void Open(string[] args)
    {
        var compress = args.Contains("--compress");
        var extract = args.Contains("--extract");
        var paths = args.Where(a => a is not ("--compress" or "--extract")).ToArray();
        if (paths.Length == 0) return;
        if (extract || !compress && paths.Length == 1 && IsArchive(paths[0])) SetArchive(paths[0]);
        else Add(paths);
    }

    internal void ComeToFront()
    {
        if (WindowState == WindowState.Minimized) WindowState = WindowState.Normal;
        Activate();
    }

    static bool IsArchive(string path) =>
        File.Exists(path) && ArchiveTypes.Any(t => Whole(path).EndsWith(t, StringComparison.OrdinalIgnoreCase));

    /// The name without the number at the end, as in name.tuck.001.
    static string Whole(string path) => Regex.Replace(path, @"\.[0-9]{3}$", "");

    void Add(IEnumerable<string> paths)
    {
        CompressTab.IsChecked = true;
        foreach (var path in paths)
        {
            var full = Path.GetFullPath(path);
            if (Path.GetPathRoot(full) != full) full = full.TrimEnd('\\');
            if ((File.Exists(full) || Directory.Exists(full))
                && !items.Any(i => i.FullPath.Equals(full, StringComparison.OrdinalIgnoreCase)))
                items.Add(new Item(full));
        }
        if (job == null && items.Count > 0) ShowIdle();
        Refresh();
        Estimate();
    }

    void Remove(IEnumerable<Item> gone)
    {
        foreach (var item in gone.ToList())
        {
            item.StopCounting();
            items.Remove(item);
        }
        Refresh();
        Estimate();
    }

    void SetArchive(string path)
    {
        ExtractTab.IsChecked = true;
        if (job != null) return;
        if (!IsArchive(path))
        {
            var type = Directory.Exists(path) ? "folders" : Path.GetExtension(path) is { Length: > 0 } x ? x + " files" : "this file";
            ShowEnd(false, $"TuckZip can't extract {type}",
                "It opens ZIP, RAR, 7Z, TAR, ZST, XZ, GZ, BZ2, ISO and CAB files.");
            return;
        }
        string whole = Whole(path), first = whole + ".001";
        var parts = new List<string>();
        if (whole != path && File.Exists(first))
        {
            path = first;                               // the others are found from this one
            for (var next = first; File.Exists(next); next = $"{whole}.{parts.Count + 1:000}") parts.Add(next);
        }
        if (path != archive) unlocked = null;
        archive = path;
        CloseInside();
        ArchiveIcon.Text = "\uF012";
        ArchiveName.Text = Path.GetFileName(parts.Count > 0 ? whole : path);
        ArchiveName.ToolTip = path;
        ArchiveInfo.Text = (parts.Count > 0 ? $"{parts.Count:N0} {(parts.Count == 1 ? "part" : "parts")}  •  {Format.Size(parts.Sum(p => new FileInfo(p).Length))}" : Format.Size(new FileInfo(path).Length))
            + (FromInternet(path) ? "  •  From the internet. If you don't know the sender, scan it first." : "");
        ShowIdle();
        Refresh();
    }

    /// Whether Windows noted that this file was downloaded.
    static bool FromInternet(string path)
    {
        try { return File.ReadAllText(path + ":Zone.Identifier") is var text && (text.Contains("ZoneId=3") || text.Contains("ZoneId=4")); }
        catch (Exception e) when (e is IOException or UnauthorizedAccessException or NotSupportedException or ArgumentException) { return false; }
    }

    // ---------------------------------------------------------- buttons and drops

    void OnAddFiles(object sender, RoutedEventArgs e)
    {
        var dialog = new OpenFileDialog { Title = "Add files", Multiselect = true };
        if (dialog.ShowDialog(this) == true) Add(dialog.FileNames);
    }

    void OnAddFolder(object sender, RoutedEventArgs e)
    {
        var dialog = new OpenFolderDialog { Title = "Add folder", Multiselect = true };
        if (dialog.ShowDialog(this) == true) Add(dialog.FolderNames);
    }

    void OnRemoveOne(object sender, RoutedEventArgs e) => Remove([(Item)((FrameworkElement)sender).DataContext]);
    void OnRemoveSelected(object sender, RoutedEventArgs e) => Remove(List.SelectedItems.Cast<Item>());
    void OnSelection(object sender, SelectionChangedEventArgs e) => Refresh();

    void OnListKey(object sender, KeyEventArgs e)
    {
        if (e.Key == Key.Delete && job == null) Remove(List.SelectedItems.Cast<Item>());
    }

    void OnPickArchive(object sender, RoutedEventArgs e)
    {
        var dialog = new OpenFileDialog
        {
            Title = "Choose an archive",
            Filter = $"Archives|{string.Join(';', ArchiveTypes.Select(t => "*" + t))};*.001|All files|*.*",
        };
        if (dialog.ShowDialog(this) == true) SetArchive(dialog.FileName);
    }

    void OnPickFolder(object sender, RoutedEventArgs e)
    {
        var dialog = new OpenFolderDialog { Title = "Extract to" };
        if (dialog.ShowDialog(this) != true) return;
        folder = dialog.FolderName;
        Refresh();
    }

    void OnDrag(object sender, DragEventArgs e)
    {
        var ok = job == null && e.Data.GetDataPresent(DataFormats.FileDrop);
        e.Effects = ok ? DragDropEffects.Copy : DragDropEffects.None;
        e.Handled = true;
        HighlightDrop(ok);
    }

    void OnDragLeave(object sender, DragEventArgs e) => HighlightDrop(false);

    void OnDrop(object sender, DragEventArgs e)
    {
        HighlightDrop(false);
        if (job != null || e.Data.GetData(DataFormats.FileDrop) is not string[] { Length: > 0 } paths) return;
        if (ExtractTab.IsChecked == true) SetArchive(paths[0]);
        else Add(paths);
    }

    void HighlightDrop(bool on)
    {
        foreach (var line in new[] { DropLine, ArchiveDropLine })
        {
            line.Stroke = on ? (Brush)FindResource("Accent") : new SolidColorBrush(Color.FromArgb(0x59, 255, 255, 255));
            line.Fill = on ? new SolidColorBrush(Color.FromArgb(0x1C, 0x46, 0xC2, 0xF5)) : null;
        }
    }

    void OnTab(object sender, RoutedEventArgs e)
    {
        if (ExtractPage == null) return;                // still loading
        var compress = CompressTab.IsChecked == true;
        CompressPage.Visibility = compress ? Visibility.Visible : Visibility.Collapsed;
        ExtractPage.Visibility = compress ? Visibility.Collapsed : Visibility.Visible;
        if (job == null) ShowIdle();
    }

    void Refresh()
    {
        var idle = job == null;
        EmptyHint.Visibility = items.Count == 0 ? Visibility.Visible : Visibility.Collapsed;
        ListArea.Visibility = items.Count == 0 ? Visibility.Collapsed : Visibility.Visible;
        AddButtons.IsEnabled = Levels.IsEnabled = BrowseButton.IsEnabled = FolderButton.IsEnabled = idle;
        RemoveButton.IsEnabled = List.SelectedItems.Count > 0;
        CompressButton.IsEnabled = idle && items.Count > 0;
        Separate.Visibility = items.Count > 1 ? Visibility.Visible : Visibility.Collapsed;
        Recovery.IsEnabled = !(Each && Zip.IsChecked == true);         // not possible in a ZIP file
        Zip.Visibility = Each ? Visibility.Visible : Visibility.Collapsed;
        SeparateArea.IsEnabled = idle;
        CompressText.Text = (Each ? $"Compress into {items.Count:N0} archives" : "Compress") + (password != null ? " with password" : "");
        ExtractButton.IsEnabled = ScanButton.IsEnabled = TestButton.IsEnabled = idle && archive != null;
        LookButton.Visibility = archive != null ? Visibility.Visible : Visibility.Collapsed;
        LookButton.IsEnabled = InsidePage.IsEnabled = idle;
        if (inside == null) ExtractText.Text = "Extract";
        var target = folder ?? Path.GetDirectoryName(archive);
        FolderText.Text = target ?? "Same folder as the archive";
        FolderText.ToolTip = target;
    }

    // ------------------------------------------------------------------- jobs

    /// The path to save to. An ending the user typed wins over the type picked in the dialog.
    static string WithType(string path, string picked, string standard)
    {
        bool Ends(string type) => path.EndsWith(type, StringComparison.OrdinalIgnoreCase);
        if (Ends(picked) || Ends(standard) || Ends(ZipType)) return path;
        return (Ends(OwnType) || Ends(OldType) ? path[..^OwnType.Length] : path) + picked;       // both are as long
    }

    async void OnCompress(object sender, RoutedEventArgs e)
    {
        var mode = Level;
        var standard = mode == "maximum" ? ".tar.xz" : ".tar.zst";       // the same file, by the name other programs know
        var estimate = estimates.GetValueOrDefault(mode);
        var first = items[0];
        var paths = items.Select(i => i.FullPath).ToArray();
        long? most = split is { } mb ? (long)mb << 20 : null;
        if (!Each && estimate != null && estimate.Packed / most > 990)
        {
            ShowEnd(false, "That would make too many parts", "TuckZip makes at most 999 parts. Untick Split into parts and tick it again to choose a bigger size.");
            return;
        }
        if (Each)
        {
            var place = new OpenFolderDialog { Title = $"Where to save the {items.Count} archives", InitialDirectory = Path.GetDirectoryName(first.FullPath) ?? "" };
            if (place.ShowDialog(this) != true || !SpaceAt(place.FolderName, estimate, Zip.IsChecked == true)) return;
            await Run("Compressing", new
            {
                action = "create_each", paths, folder = place.FolderName, ending = Zip.IsChecked == true ? ZipType : OwnType,
                mode, rates = estimate?.Rates, recovery = Recovery.IsChecked == true, sizes = items.Select(i => i.Size).ToArray(),
                password, split = most,
            }, r => Packed(r, $"{r.Archives:N0} {(r.Archives == 1 ? "archive" : "archives")} made  •  ", $"Saved in {place.FolderName}"));
            return;
        }
        var name = first.IsFolder ? Path.GetFileName(first.FullPath) : Path.GetFileNameWithoutExtension(first.FullPath);
        var dialog = new SaveFileDialog
        {
            Title = "Save archive as", FilterIndex = password != null && saveAs == 3 ? 1 : saveAs,
            Filter = $"TuckZip archive (*{OwnType})|*{OwnType}|ZIP file, {(password == null ? "opens on any PC" : "file names stay visible")} (*{ZipType})|*{ZipType}"
                + (password == null ? $"|Standard archive (*{standard})|*{standard}" : ""), OverwritePrompt = false, AddExtension = false,
            FileName = name is "" or null ? "archive" : name,
            InitialDirectory = Path.GetDirectoryName(first.FullPath) ?? "",
        };
        if (dialog.ShowDialog(this) != true) return;
        saveAs = dialog.FilterIndex;
        var target = WithType(dialog.FileName, saveAs == 2 ? ZipType : saveAs == 3 ? standard : OwnType, standard);
        var zip = target.EndsWith(ZipType, StringComparison.OrdinalIgnoreCase);
        if (password != null && !zip && !target.EndsWith(OwnType, StringComparison.OrdinalIgnoreCase))
        {
            ShowEnd(false, "This type can't have a password", $"Save it as {OwnType} or {ZipType}, or untick Password.");
            return;
        }
        if ((File.Exists(target) || split != null && File.Exists(target + ".001")) && MessageBox.Show(this, $"{Path.GetFileName(target)} already exists.\nReplace it?", "TuckZip",
                MessageBoxButton.YesNo, MessageBoxImage.Warning, MessageBoxResult.No) != MessageBoxResult.Yes) return;
        if (!SpaceAt(target, estimate, zip)) return;
        await Run("Compressing", new { action = "create", paths, archive = target, mode, rates = estimate?.Rates, recovery = Recovery.IsChecked == true, password, split = most },
            r => Packed(r, "", $"Saved as {r.Path}" + (zip && Recovery.IsChecked == true ? "\nWithout recovery data, as ZIP files can't have that." : "")));
    }

    /// Whether each item in the list gets its own archive.
    bool Each => Separate.IsChecked == true && items.Count > 1;

    void OnLock(object sender, RoutedEventArgs e)
    {
        password = Lock.IsChecked == true ? PasswordWindow.Choose(this) : null;
        Lock.IsChecked = password != null;
        Refresh();
    }

    void OnSplit(object sender, RoutedEventArgs e)
    {
        split = Split.IsChecked == true ? SplitWindow.Choose(this) : null;
        Split.IsChecked = split != null;
        Split.Content = split is { } size ? $"Parts of {SplitWindow.Text(size)}" : "Split into parts";
    }

    void OnSeparate(object sender, RoutedEventArgs e)
    {
        Refresh();
        if (waiting) ShowIdle();
    }

    /// The estimates are for .tuck. A ZIP file is usually bigger.
    double Needed(JobEstimate e, bool zip) => e.Packed * (zip ? 1.2 : Recovery.IsChecked == true ? 1.09 : 1.03);

    /// False if there may not be enough space and the user doesn't want to try.
    bool SpaceAt(string target, JobEstimate? estimate, bool zip) =>
        estimate == null || Disk.Free(target) is not { } free || free >= Needed(estimate, zip) || MessageBox.Show(this,
            $"There may not be enough space on {Disk.Name(target)}\n\nThis needs about {Format.Size(Needed(estimate, zip))}, and {Format.Size(free)} is free."
            + "\n\nTry anyway?", "TuckZip", MessageBoxButton.YesNo, MessageBoxImage.Warning, MessageBoxResult.No) == MessageBoxResult.Yes;

    (string, string) Packed(JobResult r, string start, string where)
    {
        var saved = r.Original > 0 ? 100 * (1 - (double)r.Packed / r.Original) : 0;
        output = r.Path;
        return ($"{start}{Format.Size(r.Original)} is now {Format.Size(r.Packed)}"
            + (saved >= 0.5 ? $"  •  {saved:0}% smaller" : "  •  already compressed, no space saved"),
            $"Took {Seconds(r.Seconds)}. {(password != null ? "Locked with your password. " : "")}"
            + (r.Parts > r.Archives ? $"Split into {r.Parts:N0} parts, so keep them together. " : "") + where);
    }

    async void OnExtract(object sender, RoutedEventArgs e)
    {
        var target = folder ?? Path.GetDirectoryName(archive!)!;
        var request = new Dictionary<string, object?> { ["action"] = "extract", ["archive"] = archive, ["folder"] = target };
        AddPicked(request);
        await Run("Extracting", request, r =>
        {
            output = r.Path;
            return ($"Extracted {r.Files:N0} {(r.Files == 1 ? "file" : "files")}  •  {Format.Size(r.Original)}{(r.Repaired ? "  •  damage repaired" : "")}",
                $"{(r.Repaired ? "The archive is damaged, so make a new one from these files." : $"Took {Seconds(r.Seconds)}.")} Saved in {r.Path}");
        });
    }

    async void OnScan(object sender, RoutedEventArgs e) =>
        await Run("Scanning", new Dictionary<string, object?> { ["action"] = "scan", ["archive"] = archive }, r =>
            r.Threats.Length > 0 ? ("Microsoft Defender found a problem", "Don't extract this archive. If you don't trust where it came from, delete it.")
            : r.Problems.Length > 0 ? ("No threats found in what could be checked", "Some of it couldn't be checked, so be careful.")
            : ("No threats found", $"Microsoft Defender checked {r.Files:N0} {(r.Files == 1 ? "file" : "files")}. No scan can find everything, so only open files you trust."));

    async void OnTest(object sender, RoutedEventArgs e) =>
        await Run("Checking", new Dictionary<string, object?> { ["action"] = "test", ["archive"] = archive }, r => (r.Repaired ? "Damaged, but it can be repaired" : "No damage found",
            r.Repaired ? "Extract it to get your files back, then make a new archive." : r.Files > 0 ? $"All {r.Files:N0} files can be read." : "Everything in it can be read."));

    static string Seconds(double s) => s < 60 ? $"{s:0.0} seconds" : $"{Format.Time(s)} minutes";

    // -------------------------------------------------------------- estimates

    RadioButton[] LevelButtons => [Instant, Turbo, Balanced, Maximum];
    string Level => (LevelButtons.FirstOrDefault(b => b.IsChecked == true) ?? Balanced).Name.ToLowerInvariant();

    void OnLevel(object sender, RoutedEventArgs e)
    {
        if (waiting) ShowIdle();
    }

    /// Says how much space the archive needs, and how much there is where it goes unless the user picks another place.
    void ShowSpace()
    {
        if (!estimates.TryGetValue(Level, out var e) || Disk.Free(items[0].FullPath) is not { } free) return;
        var drive = Disk.Name(items[0].FullPath);
        var fits = free >= e.Packed * 1.03;
        Headline.Text = fits ? "Ready" : $"Not enough space on {drive}";
        Detail.Text = $"{(Each ? "The archives need" : "The archive needs")} about {Format.Size(e.Packed)}, and {Format.Size(free)} is free on {drive}"
            + (fits ? "" : "\nSave it on another drive, or free up some space.");
    }

    /// Shows under each level how long it would take and what it would save.
    async void Estimate()
    {
        estimating?.Cancel();
        estimated = false;
        estimates.Clear();
        if (waiting) ShowIdle();
        var buttons = LevelButtons;
        for (var i = 0; i < buttons.Length; i++) buttons[i].Tag = items.Count == 0 ? hints[i] : "Estimating...";
        if (items.Count == 0 || job != null) return;    // Run starts it again when it is done
        var mine = estimating = new();
        try
        {
            await Task.Delay(300, mine.Token);          // more may be added right after this
            var paths = items.Select(i => i.FullPath).ToArray();
            await Engine.Run(new { action = "estimate", paths }, _ => { }, mine.Token, e =>
            {
                if (mine.IsCancellationRequested) return;
                estimates[e.Mode] = e;
                if (e.Mode == Level && waiting) ShowIdle();
                buttons.First(b => b.Name.Equals(e.Mode, StringComparison.OrdinalIgnoreCase)).Tag =
                    $"{Format.About(e.Seconds)}\n{(e.Saved < 1 ? "Same size" : $"{e.Saved:0}% smaller")}";
            });
            if (!mine.IsCancellationRequested) estimated = true;
        }
        catch (OperationCanceledException) { }
        catch (EngineException)
        {
            if (mine.IsCancellationRequested) return;
            estimated = true;                           // compressing will say what is wrong
            for (var i = 0; i < buttons.Length; i++) buttons[i].Tag = hints[i];
        }
    }

    async Task Run(string what, object request, Func<JobResult, (string, string)> describe, Action<System.Text.Json.JsonElement>? entries = null)
    {
        job = new();
        estimating?.Cancel();                           // the job needs the whole processor
        verb = what;
        output = null;
        ShowRunning();
        Refresh();
        try
        {
            var asking = request as Dictionary<string, object?>;
            if (asking != null && unlocked != null) asking["password"] = unlocked;
            var result = asking != null
                ? await Engine.RunAsking(this, asking, OnProgress, job.Token, entries) : await Engine.Run(request, OnProgress, job.Token);
            if (asking != null) unlocked = asking.GetValueOrDefault("password") as string;
            var (headline, detail) = describe(result);
            ShowEnd(result.Threats.Length == 0, headline, detail, result);
        }
        catch (OperationCanceledException)
        {
            ShowIdle();
            Headline.Text = "Cancelled";
            Detail.Text = what == "Extracting" ? "Any files that were already extracted have been kept."
                : what != "Compressing" ? "The archive wasn't changed." : Each ? "Archives that were already finished have been kept." : "Nothing was saved.";
        }
        catch (EngineException e) { ShowEnd(false, what switch
        {
            "Compressing" => "Couldn't compress", "Extracting" => "Couldn't extract", "Scanning" => "Couldn't scan for viruses", "Opening" => "Couldn't look inside", _ => "This archive has a problem",
        }, e.Message); }
        finally
        {
            job.Dispose();
            job = null;
            Refresh();
            if (closing) Close();
            else if (!estimated) Estimate();
        }
    }

    void OnProgress(JobProgress p)
    {
        if (job is not { IsCancellationRequested: false } || p.Total <= 0) return;
        var part = Math.Clamp(p.Part, 0, 1);
        double now = clock.Elapsed.TotalSeconds, gap = now - lastTime;
        if (gap >= 0.4)
        {
            var current = (p.Done - lastDone) / gap;
            speed = speed == 0 ? current : speed * 0.75 + current * 0.25;
            (lastTime, lastDone) = (now, p.Done);
        }
        var percent = (int)(part * 100);
        MoveBar(part * 100);
        Bar.Tag = percent >= 12 ? $"{percent}%" : "";
        Taskbar.ProgressValue = part;
        var facts = new List<string> { $"{percent}%" };
        if (speed > 0) facts.Add($"{Format.Size(speed)}/s");
        if (p.Left is { } left && percent < 100) facts.Add(Format.Left(left));
        facts.Add($"{Format.Size(p.Done)} of {Format.Size(p.Total)}");
        Headline.Text = string.Join("  •  ", facts);
        Detail.Text = p.Name == "" ? "Finishing..." : $"{verb}: {p.Name}";
    }

    void MoveBar(double value)
    {
        if (Animate) Bar.BeginAnimation(RangeBase.ValueProperty, new DoubleAnimation(value, TimeSpan.FromMilliseconds(180)));
        else Bar.Value = value;
    }

    // ------------------------------------------------------------ status area

    void ShowRunning()
    {
        clock.Restart();
        (lastTime, lastDone, speed) = (0, 0, 0);
        Bar.BeginAnimation(RangeBase.ValueProperty, null);
        Bar.Value = 0;
        Bar.Tag = "";
        Set(bar: true, cancel: true);
        CancelButton.IsEnabled = true;
        Headline.Text = "Starting...";
        Detail.Text = "Looking through your files";
        Taskbar.ProgressValue = 0;
        Taskbar.ProgressState = TaskbarItemProgressState.Normal;
        Decorate(true);
    }

    void ShowIdle()
    {
        Set();
        waiting = true;
        Headline.Text = "Ready";
        Detail.Text = CompressTab.IsChecked == true
            ? items.Count == 0 ? "Add files or a folder to begin." : "Choose a level, then press Compress."
            : archive == null ? "Choose an archive to begin."
            : inside != null ? "Tick what you want, or extract everything." : "Extract everything, or look inside to pick some files.";
        if (CompressTab.IsChecked == true) ShowSpace();
    }

    void ShowEnd(bool ok, string headline, string detail, JobResult? result = null)
    {
        Set(icon: true, show: ok && output != null);
        string[] threats = result?.Threats ?? [], warnings = result?.Warnings ?? [], problems = result?.Problems ?? [];
        var warn = warnings.Length + problems.Length > 0;
        StatusIcon.Text = !ok ? "\uEA39" : warn ? "\uE7BA" : "\uE930";
        StatusIcon.Foreground = new SolidColorBrush(!ok ? Color.FromRgb(0xFF, 0x8A, 0x8F)
            : warn ? Color.FromRgb(0xFF, 0xC8, 0x5C) : Color.FromRgb(0x56, 0xD9, 0x8A));
        Headline.Text = headline;
        Headline.FontWeight = FontWeights.SemiBold;
        Detail.Text = detail;
        Detail.ToolTip = detail;
        if (!warn && threats.Length == 0) return;
        var notes = new List<string>();
        if (warnings.Length > 0) notes.Add($"Be careful with {warnings.Length:N0} {(warnings.Length == 1 ? "file" : "files")}");
        if (problems.Length > 0) notes.Add($"{problems.Length:N0} {(problems.Length == 1 ? "item was" : "items were")} skipped or incomplete");
        if (threats.Length == 0) Detail.Text = $"{string.Join("  •  ", notes)}, listed below\n{detail}";       // first, as a long path may not fit
        Problems.ItemsSource = new[] { threats, warnings, problems }.SelectMany(list => list).ToArray();
        Problems.Visibility = Visibility.Visible;
    }

    void Set(bool bar = false, bool cancel = false, bool icon = false, bool show = false)
    {
        static Visibility V(bool on) => on ? Visibility.Visible : Visibility.Collapsed;
        waiting = false;
        Bar.Visibility = V(bar);
        CancelButton.Visibility = V(cancel);
        StatusIcon.Visibility = V(icon);
        ShowButton.Visibility = V(show);
        Problems.Visibility = Visibility.Collapsed;
        Problems.ItemsSource = null;
        Headline.FontWeight = FontWeights.Normal;
        Detail.ToolTip = null;
        if (bar) return;
        Taskbar.ProgressState = TaskbarItemProgressState.None;
        Decorate(false);
    }

    /// The moving shine and sparks on the bar, only while working and if Windows animations are on.
    void Decorate(bool on)
    {
        Bar.ApplyTemplate();
        var shine = (TranslateTransform)Bar.Template.FindName("ShineMove", Bar);
        var sparks = (Canvas)Bar.Template.FindName("Sparks", Bar);
        sparks.Children.Clear();
        shine.BeginAnimation(TranslateTransform.XProperty, null);
        if (!on || !Animate) return;
        shine.BeginAnimation(TranslateTransform.XProperty,
            new DoubleAnimation(-1, 1, TimeSpan.FromSeconds(2.2)) { RepeatBehavior = RepeatBehavior.Forever });
        for (var i = 0; i < 14; i++)
        {
            var size = 2 + Random.Shared.NextDouble() * 3;
            var dot = new Ellipse { Width = size, Height = size, Fill = Brushes.White, Opacity = 0 };
            Canvas.SetTop(dot, 3 + Random.Shared.NextDouble() * 15);
            var from = Random.Shared.NextDouble() * 620;
            var time = TimeSpan.FromSeconds(1.6 + Random.Shared.NextDouble() * 2);
            var begin = TimeSpan.FromSeconds(Random.Shared.NextDouble() * 2);
            dot.BeginAnimation(Canvas.LeftProperty,
                new DoubleAnimation(from, from + 50, time) { RepeatBehavior = RepeatBehavior.Forever, BeginTime = begin });
            dot.BeginAnimation(OpacityProperty,
                new DoubleAnimationUsingKeyFrames
                {
                    KeyFrames = { new LinearDoubleKeyFrame(0, KeyTime.FromPercent(0)), new LinearDoubleKeyFrame(0.7, KeyTime.FromPercent(0.5)), new LinearDoubleKeyFrame(0, KeyTime.FromPercent(1)) },
                    Duration = time, RepeatBehavior = RepeatBehavior.Forever, BeginTime = begin,
                });
            sparks.Children.Add(dot);
        }
    }

    void OnCancel(object sender, RoutedEventArgs e) => CancelJob();

    void CancelJob()
    {
        CancelButton.IsEnabled = false;
        Headline.Text = "Cancelling...";
        job?.Cancel();
    }

    void OnShow(object sender, RoutedEventArgs e)
    {
        if (output != null && (File.Exists(output) || Directory.Exists(output)))
            Process.Start(new ProcessStartInfo("explorer.exe", $"/select,\"{output}\""))?.Dispose();
    }

    // ----------------------------------------------------------------- window

    void OnMinimize(object sender, RoutedEventArgs e) => WindowState = WindowState.Minimized;
    void OnMaximize(object sender, RoutedEventArgs e) =>
        WindowState = WindowState == WindowState.Maximized ? WindowState.Normal : WindowState.Maximized;
    void OnCloseClick(object sender, RoutedEventArgs e) => Close();

    void OnStateChanged(object? sender, EventArgs e)
    {
        var max = WindowState == WindowState.Maximized;
        Root.Margin = new Thickness(max ? 8 : 0);       // Windows hangs maximized windows over the edge
        MaxButton.Content = max ? "\uE923" : "\uE922";
    }

    /// On a small screen the list needs the space more than the hint below it.
    void OnSize(object sender, SizeChangedEventArgs e) =>
        MoreHint.Visibility = e.NewSize.Height < 780 ? Visibility.Collapsed : Visibility.Visible;

    void OnClosing(object? sender, CancelEventArgs e)
    {
        if (job == null) return;
        e.Cancel = true;
        if (closing || MessageBox.Show(this, "TuckZip is still working. Stop and close?", "TuckZip",
                MessageBoxButton.YesNo, MessageBoxImage.Question, MessageBoxResult.No) != MessageBoxResult.Yes) return;
        if (job == null) { Dispatcher.BeginInvoke(Close); return; }     // finished while the question was open
        closing = true;
        CancelJob();
    }
}
