using System.IO;
using System.Net.Http;
using System.Security.Cryptography;
using System.Text.Json;

namespace FastZip;

/// A newer version on the GitHub releases page.
record Update(Version Version, string Url, long Size, string Sha256)
{
    const string Latest = "https://api.github.com/repos/durgesh4199/FastZip/releases/latest";
    const string Files = "https://github.com/durgesh4199/FastZip/releases/download/";
    const string Setup = "FastZip-Setup.exe";

    static readonly HttpClient Web = new() { DefaultRequestHeaders = { { "User-Agent", "FastZip" } } };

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
        foreach (var file in release.GetProperty("assets").EnumerateArray())
        {
            if (file.GetProperty("name").GetString() != Setup) continue;
            var url = file.GetProperty("browser_download_url").GetString() ?? "";
            var hash = file.TryGetProperty("digest", out var digest) ? digest.GetString() ?? "" : "";
            if (!url.StartsWith(Files, StringComparison.Ordinal) || !hash.StartsWith("sha256:")) return null;
            return new(version, url, file.GetProperty("size").GetInt64(), hash[7..]);
        }
        return null;
    }

    /// Downloads the setup file and returns its path. It is only kept if it is exactly the file GitHub lists.
    public async Task<string> Download(Action<double> progress)
    {
        var folder = Directory.CreateTempSubdirectory("FastZip-Update-").FullName;
        var path = Path.Combine(folder, Setup);
        try
        {
            using var answer = await Web.GetAsync(Url, HttpCompletionOption.ResponseHeadersRead);
            answer.EnsureSuccessStatusCode();
            using var hash = IncrementalHash.CreateHash(HashAlgorithmName.SHA256);
            await using (var from = await answer.Content.ReadAsStreamAsync())
            await using (var to = File.Create(path))
            {
                var buffer = new byte[1 << 17];
                long done = 0;
                while (true)
                {
                    using var stalled = new CancellationTokenSource(TimeSpan.FromSeconds(30));
                    var n = await from.ReadAsync(buffer, stalled.Token);
                    if (n == 0) break;
                    await to.WriteAsync(buffer.AsMemory(0, n));
                    hash.AppendData(buffer, 0, n);
                    if ((done += n) > Size) break;
                    progress((double)done / Size);
                }
            }
            if (!Convert.ToHexString(hash.GetHashAndReset()).Equals(Sha256, StringComparison.OrdinalIgnoreCase))
                throw new InvalidDataException("The download was incomplete or changed on the way, so it was deleted.");
            return path;
        }
        catch
        {
            try { Directory.Delete(folder, true); }
            catch (Exception e) when (e is IOException or UnauthorizedAccessException) { }
            throw;
        }
    }
}
