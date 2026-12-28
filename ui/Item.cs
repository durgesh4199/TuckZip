using System.ComponentModel;
using System.IO;

namespace FastZip;

/// One file or folder in the list. Folder sizes are counted in the background.
sealed class Item : INotifyPropertyChanged
{
    public event PropertyChangedEventHandler? PropertyChanged;
    readonly CancellationTokenSource stop = new();

    public string FullPath { get; }
    public string Title { get; }
    public bool IsFolder { get; }
    public string Details { get; private set; }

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
            Details = $"{(kind == "" ? "File" : kind + " file")}  •  {Format.Size(new FileInfo(path).Length)}";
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

    public static string Time(double seconds)
    {
        var t = TimeSpan.FromSeconds(Math.Ceiling(seconds));
        return t.TotalHours >= 1 ? $"{(int)t.TotalHours}:{t:mm\\:ss}" : $"{t:m\\:ss}";
    }
}
