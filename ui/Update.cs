using System.Diagnostics;
using System.IO;
using System.IO.Compression;
using System.Net.Http;
using System.Security.Cryptography;
using System.Text.Json;
using Microsoft.Win32;

namespace TuckZip;

/// A file of a release, with the SHA-256 that GitHub lists for it.
record Asset(string Url, long Size, string Sha256);

/// A newer version on the GitHub releases page. `Small` holds only TuckZip's own files.
record Update(Version Version, Asset Setup, Asset? Small)
{
    const string Latest = "https://api.github.com/repos/durgesh4199/TuckZip/releases/latest";
    const string Files = "https://github.com/durgesh4199/TuckZip/releases/download/";
    const string SetupName = "TuckZip-Setup.exe", SmallName = "TuckZip-Update.zip";
    const int BiggestSmall = 50 << 20;

    static readonly HttpClient Web = new() { DefaultRequestHeaders = { { "User-Agent", "TuckZip" } } };

    /// The update for `current`, or null if there is none or GitHub can't be reached.
    public static async Task<Update?> Find(Version current)
    {
        try
        {
            using var limit = new CancellationTokenSource(TimeSpan.FromSeconds(15));
            return Read(await Web.GetStringAsync(Latest, limit.Token), current);
        }
        catch (Exception e) when (e is HttpRequestException or OperationCanceledException or JsonException
                                      or InvalidOperationException or KeyNotFoundException) { return null; }
    }

    internal static Update? Read(string answer, Version current)
    {
        using var json = JsonDocument.Parse(answer);
        var release = json.RootElement;
        if (!Version.TryParse(release.GetProperty("tag_name").GetString()?.TrimStart('v'), out var version)
            || version <= new Version(current.Major, current.Minor)) return null;
        Asset? Get(string name)
        {
            foreach (var file in release.GetProperty("assets").EnumerateArray())
            {
                if (file.GetProperty("name").GetString() != name) continue;
                var url = file.GetProperty("browser_download_url").GetString() ?? "";
                var hash = file.TryGetProperty("digest", out var digest) ? digest.GetString() ?? "" : "";
                if (url.StartsWith(Files, StringComparison.Ordinal) && hash.StartsWith("sha256:"))
                    return new(url, file.GetProperty("size").GetInt64(), hash[7..]);
            }
            return null;
        }
        return Get(SetupName) is { } setup ? new(version, setup, Get(SmallName)) : null;
    }

    /// Gets the update ready: the small one if that is enough for the TuckZip in `home`, otherwise the setup file.
    public async Task<ReadyUpdate> Prepare(string home, Action<double> progress)
    {
        if (Small is { Size: < BiggestSmall } && ReadyUpdate.CanReplace(home))
        {
            using var zip = new MemoryStream();
            await Download(Small, zip, progress);
            if (await Task.Run(() => ReadyUpdate.Stage(home, zip)) is { } ready) return ready;
        }
        var folder = Directory.CreateTempSubdirectory("TuckZip-Update-").FullName;
        try
        {
            var path = Path.Combine(folder, SetupName);
            await using (var to = File.Create(path)) await Download(Setup, to, progress);
            return new(path, home, []);
        }
        catch
        {
            ReadyUpdate.Discard(folder);
            throw;
        }
    }

    /// Fails unless it is exactly the file GitHub lists.
    static async Task Download(Asset asset, Stream to, Action<double> progress)
    {
        using var answer = await Web.GetAsync(asset.Url, HttpCompletionOption.ResponseHeadersRead);
        answer.EnsureSuccessStatusCode();
        using var hash = IncrementalHash.CreateHash(HashAlgorithmName.SHA256);
        await using var from = await answer.Content.ReadAsStreamAsync();
        var buffer = new byte[1 << 17];
        long done = 0;
        while (true)
        {
            using var stalled = new CancellationTokenSource(TimeSpan.FromSeconds(30));
            var n = await from.ReadAsync(buffer, stalled.Token);
            if (n == 0) break;
            await to.WriteAsync(buffer.AsMemory(0, n));
            hash.AppendData(buffer, 0, n);
            if ((done += n) > asset.Size) break;
            progress((double)done / asset.Size);
        }
        if (!Convert.ToHexString(hash.GetHashAndReset()).Equals(asset.Sha256, StringComparison.OrdinalIgnoreCase))
            throw new InvalidDataException("The download was incomplete or changed on the way, so it was deleted.");
    }
}

/// A downloaded update: a setup file to run, or files waiting in the "update" folder to take the place of ours.
record ReadyUpdate(string? Setup, string Home, string[] Names)
{
    const string New = "update", Old = "old", FileList = "files.txt";

    /// Only an installed copy is updated in place. files.txt and Uninstall.exe come from the setup.
    public static bool CanReplace(string home) =>
        File.Exists(Path.Combine(home, FileList)) && File.Exists(Path.Combine(home, "Uninstall.exe"));

    /// Unpacks the files that differ. Null if anything outside the small update differs too, such as .NET or Python.
    internal static ReadyUpdate? Stage(string home, Stream stream)
    {
        using var zip = new ZipArchive(stream, ZipArchiveMode.Read);
        using var list = zip.GetEntry("update.json")?.Open() ?? throw new InvalidDataException("The update is incomplete.");
        var wanted = JsonSerializer.Deserialize<Dictionary<string, string>>(list)!;     // every installed file: SHA-256
        var root = Path.GetFullPath(home).TrimEnd('\\') + "\\";
        var staging = Path.Combine(home, New);
        Discard(staging);
        try
        {
            var names = new List<string>();
            foreach (var (name, hash) in wanted)
            {
                var path = Path.GetFullPath(Path.Combine(root, name));
                if (!path.StartsWith(root, StringComparison.OrdinalIgnoreCase)) throw new InvalidDataException("The update is damaged.");
                if (File.Exists(path) && Hash(path) == hash) continue;
                if (zip.GetEntry(name.Replace('\\', '/')) is not { } entry) { Discard(staging); return null; }
                var fresh = Path.Combine(staging, name);
                Directory.CreateDirectory(Path.GetDirectoryName(fresh)!);
                entry.ExtractToFile(fresh);
                if (Hash(fresh) != hash) throw new InvalidDataException("The update is damaged.");
                names.Add(name);
            }
            return new(null, home, [.. names]);
        }
        catch
        {
            Discard(staging);
            throw;
        }
    }

    static string Hash(string path)
    {
        using var file = File.OpenRead(path);
        return Convert.ToHexStringLower(SHA256.HashData(file));
    }

    /// Swaps the files. Windows lets a program in use be renamed, so TuckZip can do this to itself.
    /// If one of them fails, the others are put back.
    public void Replace()
    {
        var old = Path.Combine(Home, Old);
        Discard(old);
        var moved = new List<(string From, string To)>();
        void Move(string from, string to)
        {
            Directory.CreateDirectory(Path.GetDirectoryName(to)!);
            File.Move(from, to);
            moved.Add((from, to));
        }
        try
        {
            foreach (var name in Names)
            {
                var path = Path.Combine(Home, name);
                if (File.Exists(path)) Move(path, Path.Combine(old, name));
                Move(Path.Combine(Home, New, name), path);
            }
            var list = Path.Combine(Home, FileList);
            var known = File.ReadAllLines(list);
            File.WriteAllLines(list, known.Union(Names, StringComparer.OrdinalIgnoreCase));      // for the uninstaller
        }
        catch
        {
            for (var i = moved.Count - 1; i >= 0; i--) File.Move(moved[i].To, moved[i].From);
            Discard(Path.Combine(Home, New));
            Discard(old);
            throw;
        }
        Discard(Path.Combine(Home, New));
    }

    /// After the restart: remove the old files and do what else the setup would have done in Windows.
    public static async Task Finish(string home, Version version)
    {
        using (var key = Registry.CurrentUser.OpenSubKey(@"Software\Microsoft\Windows\CurrentVersion\Uninstall\TuckZip", true))
            if (home.TrimEnd('\\').Equals(key?.GetValue("InstallLocation") as string, StringComparison.OrdinalIgnoreCase))
            {
                key!.SetValue("DisplayVersion", version.ToString(2));
                ArchiveType.Register(home);
                Shortcut.Refresh(Path.Combine(home, "TuckZip.exe"));
            }
        for (var i = 0; i < 20 && !Discard(Path.Combine(home, Old)); i++) await Task.Delay(500);     // the old TuckZip is still closing
    }

    internal static bool Discard(string folder)
    {
        try { if (Directory.Exists(folder)) Directory.Delete(folder, true); return true; }
        catch (Exception e) when (e is IOException or UnauthorizedAccessException) { return false; }
    }
}
