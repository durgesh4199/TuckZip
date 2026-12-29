using System.ComponentModel;
using System.Diagnostics;
using System.IO;
using System.Text;
using System.Text.Json;

namespace FastZip;

/// Part (0 to 1) is how far the work is, and Left the seconds it still takes, if that is known.
record JobProgress(long Done, long Total, string Name, double Part, double? Left);
record JobResult(string Path, int Files, long Original, long Packed, double Seconds, int Archives, bool Repaired, string[] Problems);
/// Rates go back to the engine when it compresses the same files, so it knows what to expect.
record JobEstimate(string Mode, double Seconds, long Packed, double Saved, JsonElement Rates);
class EngineException(string message) : Exception(message);

/// Runs fastzip.py as a hidden child process. The protocol is described in its serve().
static class Engine
{
    public static async Task<JobResult> Run(object request, Action<JobProgress> progress, CancellationToken cancel,
        Action<JobEstimate>? estimate = null)
    {
        var home = AppContext.BaseDirectory;
        var bundled = Path.Combine(home, "python", "python.exe");   // comes with the setup file
        var chosen = Path.Combine(home, "python.txt");      // written by menu.py
        var python = File.Exists(bundled) ? bundled
            : File.Exists(chosen) ? File.ReadAllText(chosen).Trim() : "python";
        var start = new ProcessStartInfo(python)
        {
            ArgumentList = { "-I", Path.Combine(home, "fastzip.py"), "serve" },
            CreateNoWindow = true,
            UseShellExecute = false,
            RedirectStandardInput = true,
            RedirectStandardOutput = true,
            RedirectStandardError = true,
            StandardInputEncoding = new UTF8Encoding(false),
            StandardOutputEncoding = Encoding.UTF8,
        };
        Process process;
        try { process = Process.Start(start)!; }
        catch (Win32Exception) { throw new EngineException("Python was not found. FastZip needs Python 3.14 or newer."); }

        using (process)
        {
            var errors = process.StandardError.ReadToEndAsync(CancellationToken.None);
            JobResult? result = null;
            string? failure = null;
            var cancelled = false;
            try
            {
                await process.StandardInput.WriteAsync(JsonSerializer.Serialize(request) + "\n");
                await process.StandardInput.FlushAsync(CancellationToken.None);
            }
            catch (IOException) { }                         // it ended already; explained below
            using (cancel.Register(() =>
            {
                try { process.StandardInput.Close(); }
                catch (IOException) { }
            }))
            {
                while (await process.StandardOutput.ReadLineAsync(CancellationToken.None) is { } line)
                {
                    using var json = JsonDocument.Parse(line);
                    var m = json.RootElement;
                    string Text(string key) => m.GetProperty(key).GetString()!;
                    long Number(string key) => m.GetProperty(key).GetInt64();
                    switch (Text("type"))
                    {
                        case "progress":
                            progress(new(Number("done"), Number("total"), Text("name"), m.GetProperty("part").GetDouble(),
                                m.GetProperty("left") is { ValueKind: JsonValueKind.Number } left ? left.GetDouble() : null));
                            break;
                        case "estimate":
                            estimate?.Invoke(new(Text("mode"), m.GetProperty("seconds").GetDouble(), Number("packed"), m.GetProperty("saved").GetDouble(), m.GetProperty("rates").Clone()));
                            break;
                        case "done":
                            result = new(Text("path"), (int)Number("files"), Number("original"), Number("packed"),
                                m.GetProperty("seconds").GetDouble(), (int)Number("archives"), m.GetProperty("repaired").GetBoolean(),
                                [.. m.GetProperty("problems").EnumerateArray().Select(p => p.GetString()!)]);
                            break;
                        case "cancelled": cancelled = true; break;
                        case "error": failure = Text("message"); break;
                    }
                }
                await process.WaitForExitAsync(CancellationToken.None);
            }
            if (result != null) return result;
            if (cancelled) throw new OperationCanceledException();
            var detail = await errors;
            throw new EngineException(failure ?? (detail.Contains("ModuleNotFoundError")
                ? "FastZip needs Python 3.14 or newer."
                : "The compression engine stopped unexpectedly. " + detail.Trim().Split('\n')[^1]));
        }
    }
}
