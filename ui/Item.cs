using System.ComponentModel;
using System.IO;
using System.Runtime.InteropServices;

namespace TuckZip;

/// One file or folder in the list. Folder sizes are counted in the background.
sealed class Item : INotifyPropertyChanged
{
    public event PropertyChangedEventHandler? PropertyChanged;
    readonly CancellationTokenSource stop = new();

    public string FullPath { get; }
    public string Title { get; }
    public bool IsFolder { get; }
    public string Details { get; private set; }
    public long Size { get; private set; }              // 0 until it is counted

    public Item(string path)
    {
        FullPath = path;
        Title = Shorten(path);
        IsFolder = Directory.Exists(path);
        if (IsFolder)
        {
            Details = "Folder  •  counting...";
            _ = Count();
        }
        else
        {
            var kind = Path.GetExtension(path).TrimStart('.').ToUpperInvariant();
            Details = $"{(kind == "" ? "File" : kind + " file")}  •  {Format.Size(Size = new FileInfo(path).Length)}";
        }
    }

    /// Long paths lose their middle, never the name at the end.
    static string Shorten(string path)
    {
        const int limit = 62;
        if (path.Length <= limit) return path;
        var name = Path.GetFileName(path);
        var room = limit - name.Length - 2;
        return room < 4 ? name : path[..room] + "…\\" + name;
    }

    async Task Count()
    {
        try
        {
            var (files, bytes) = await Task.Run(() =>
            {
                var options = new EnumerationOptions
                {
                    RecurseSubdirectories = true, IgnoreInaccessible = true,
                    AttributesToSkip = FileAttributes.ReparsePoint,
                };
                long n = 0, sum = 0;
                foreach (var f in new DirectoryInfo(FullPath).EnumerateFiles("*", options))
                {
                    stop.Token.ThrowIfCancellationRequested();
                    n++;
                    sum += f.Length;
                }
                return (n, sum);
            });
            Size = bytes;
            var unity = Directory.Exists(Path.Combine(FullPath, "Assets"))
                && Directory.Exists(Path.Combine(FullPath, "ProjectSettings"));
            Details = $"Folder  •  {Format.Size(bytes)}  •  {files:N0} {(files == 1 ? "file" : "files")}"
                + (unity ? "  •  Unity Project" : "");
        }
        catch (OperationCanceledException) { return; }
        catch (Exception e) when (e is IOException or UnauthorizedAccessException) { Details = "Folder"; }
        PropertyChanged?.Invoke(this, new(nameof(Details)));
    }

    public void StopCounting() => stop.Cancel();
}

/// Free space on the drive that a file or folder is on, or would be on.
static class Disk
{
    [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    static extern bool GetDiskFreeSpaceEx(string folder, out ulong free, IntPtr total, IntPtr allFree);

    /// Null if Windows can't tell, as with some network drives.
    public static double? Free(string path) =>
        Path.GetPathRoot(path) is { Length: > 0 } root && GetDiskFreeSpaceEx(root.TrimEnd('\\') + "\\", out var free, 0, 0) ? free : null;

    public static string Name(string path) => Path.GetPathRoot(path)!.TrimEnd('\\');
}

static class Format
{
    public static string Size(double bytes)
    {
        string[] units = ["bytes", "KB", "MB", "GB", "TB"];
        var i = 0;
        while (bytes >= 1024 && i < units.Length - 1) { bytes /= 1024; i++; }
        return i == 0 ? $"{bytes:0} bytes" : $"{bytes:0.0} {units[i]}";
    }

    public static string About(double seconds) => seconds switch
    {
        < 1 => "Under 1 sec",
        < 59.5 => $"About {seconds:0} sec",
        < 3570 => $"About {seconds / 60:0} min",
        _ => $"About {seconds / 3600:0.#} hours",
    };

    /// Rounded more the longer it takes, so the text stays calm.
    public static string Left(double seconds)
    {
        int tens = (int)Math.Round(seconds / 10) * 10, minutes = (int)Math.Round(seconds / 300) * 5;
        return seconds switch
        {
            < 5 => "a few seconds left",
            < 55 => $"about {Math.Round(seconds / 5) * 5:0} sec left",
            < 595 => $"about {tens / 60} min{(tens % 60 > 0 ? $" {tens % 60} sec" : "")} left",
            < 3450 => $"about {seconds / 60:0} min left",
            _ => $"about {minutes / 60} hr{(minutes % 60 > 0 ? $" {minutes % 60} min" : "")} left",
        };
    }

    public static string Time(double seconds)
    {
        var t = TimeSpan.FromSeconds(Math.Ceiling(seconds));
        return t.TotalHours >= 1 ? $"{(int)t.TotalHours}:{t:mm\\:ss}" : $"{t:m\\:ss}";
    }
}
