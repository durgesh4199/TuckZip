using System.ComponentModel;
using System.Diagnostics;
using System.IO;
using System.Text;
using System.Text.Json;
using System.Windows;

namespace TuckZip;

/// Part (0 to 1) is how far the work is, and Left the seconds it still takes, if that is known.
record JobProgress(long Done, long Total, string Name, double Part, double? Left);
record JobResult(string Path, int Files, long Original, long Packed, double Seconds, int Archives, int Parts, bool Repaired, string[] Problems,
    string[] Warnings, string[] Threats);
/// Rates go back to the engine when it compresses the same files, so it knows what to expect.
record JobEstimate(string Mode, double Seconds, long Packed, double Saved, JsonElement Rates);
class EngineException(string message) : Exception(message);
/// The archive unpacks to so much that the user should decide.
class HugeException(string message) : EngineException(message);
/// The archive needs a password, or got a wrong one.
class LockedException(bool wrong) : EngineException("The archive needs a password.") { public bool Wrong => wrong; }

/// Runs tuckzip.py as a hidden child process. The protocol is described in its serve().
static class Engine
{
    /// Like Run, for jobs that may need an answer from the user before they can go on.
    public static async Task<JobResult> RunAsking(Window owner, Dictionary<string, object?> request, Action<JobProgress> progress,
        CancellationToken cancel, Action<JsonElement>? entries = null)
    {
        while (true)
        {
            try { return await Run(request, progress, cancel, entries: entries); }
            catch (HugeException e) when (!request.ContainsKey("huge"))
            {
                var text = e.Message + "\n\nOnly go on if you trust where it came from. Unpack it anyway?";
                owner.Show();                               // a question needs a window to belong to
                if (MessageBox.Show(owner, text, "TuckZip", MessageBoxButton.YesNo, MessageBoxImage.Warning, MessageBoxResult.No)
                    != MessageBoxResult.Yes) throw new EngineException("You chose not to unpack it, so nothing was saved.");
                request["huge"] = true;
            }
            catch (LockedException e)
            {
                owner.Show();
                request["password"] = PasswordWindow.Unlock(owner, Path.GetFileName((string)request["archive"]!), e.Wrong)
                    ?? throw new OperationCanceledException();
            }
        }
    }

    public static async Task<JobResult> Run(object request, Action<JobProgress> progress, CancellationToken cancel,
        Action<JobEstimate>? estimate = null, Action<JsonElement>? entries = null)
    {
        var home = AppContext.BaseDirectory;
        var bundled = Path.Combine(home, "python", "python.exe");   // comes with the setup file
        var chosen = Path.Combine(home, "python.txt");      // written by menu.py
        var python = File.Exists(bundled) ? bundled
            : File.Exists(chosen) ? File.ReadAllText(chosen).Trim() : "python";
        var start = new ProcessStartInfo(python)
        {
            ArgumentList = { "-I", Path.Combine(home, "tuckzip.py"), "serve" },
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
        catch (Win32Exception) { throw new EngineException("Python was not found. TuckZip needs Python 3.14 or newer."); }

        using (process)
        {
            var errors = process.StandardError.ReadToEndAsync(CancellationToken.None);
            JobResult? result = null;
            string? failure = null, huge = null;
            bool? locked = null;                            // true if the password was wrong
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
                        case "entries": entries?.Invoke(m); break;
                        case "done":
                            string[] List(string key) => [.. m.GetProperty(key).EnumerateArray().Select(p => p.GetString()!)];
                            result = new(Text("path"), (int)Number("files"), Number("original"), Number("packed"),
                                m.GetProperty("seconds").GetDouble(), (int)Number("archives"), (int)Number("parts"), m.GetProperty("repaired").GetBoolean(),
                                List("problems"), List("warnings"), List("threats"));
                            break;
                        case "cancelled": cancelled = true; break;
                        case "locked": locked = m.GetProperty("wrong").GetBoolean(); break;
                        case "huge": huge = Text("message"); break;
                        case "error": failure = Text("message"); break;
                    }
                }
                await process.WaitForExitAsync(CancellationToken.None);
            }
            if (result != null) return result;
            if (cancelled) throw new OperationCanceledException();
            if (locked is { } wrong) throw new LockedException(wrong);
            if (huge != null) throw new HugeException(huge);
            var detail = await errors;
            throw new EngineException(failure ?? (detail.Contains("ModuleNotFoundError")
                ? "TuckZip needs Python 3.14 or newer."
                : "The compression engine stopped unexpectedly. " + detail.Trim().Split('\n')[^1]));
        }
    }
}
