using System.IO;
using System.IO.Pipes;
using System.Runtime.InteropServices;
using System.Text.Json;

namespace FastZip;

/// Explorer starts one process per selected file. The first one keeps the window,
/// the others hand it their arguments and exit.
static class SingleInstance
{
    static readonly string Name = $"FastZip-{Environment.UserName}-{Environment.GetEnvironmentVariable("FASTZIP_INSTANCE")}";
    static Mutex? owned;

    [DllImport("user32.dll")]
    static extern bool AllowSetForegroundWindow(int processId);

    public static bool TryOwn()
    {
        var mutex = new Mutex(false, @"Local\" + Name);
        bool mine;
        try { mine = mutex.WaitOne(0); }
        catch (AbandonedMutexException) { mine = true; }
        if (mine) owned = mutex; else mutex.Dispose();
        return mine;
    }

    public static bool HandOver(string[] args)
    {
        try
        {
            using var pipe = new NamedPipeClientStream(".", Name, PipeDirection.InOut, PipeOptions.CurrentUserOnly);
            pipe.Connect(3000);
            AllowSetForegroundWindow(-1);
            using var reader = new StreamReader(pipe);
            using var writer = new StreamWriter(pipe) { AutoFlush = true };
            writer.WriteLine(JsonSerializer.Serialize(args));
            return reader.ReadLine() == "ok";
        }
        catch (Exception e) when (e is IOException or TimeoutException or UnauthorizedAccessException) { return false; }
    }

    public static async Task Listen(Action<string[]> received)
    {
        while (true)
        {
            try
            {
                using var pipe = new NamedPipeServerStream(Name, PipeDirection.InOut, 1,
                    PipeTransmissionMode.Byte, PipeOptions.Asynchronous | PipeOptions.CurrentUserOnly);
                await pipe.WaitForConnectionAsync();
                using var timeout = new CancellationTokenSource(5000);
                using var reader = new StreamReader(pipe, leaveOpen: true);
                var line = await reader.ReadLineAsync(timeout.Token);
                if (line != null && JsonSerializer.Deserialize<string[]>(line) is { } args)
                {
                    received(args);
                    await pipe.WriteAsync("ok\n"u8.ToArray(), timeout.Token);
                    pipe.WaitForPipeDrain();
                }
            }
            catch (Exception e) when (e is IOException or OperationCanceledException or JsonException)
            {
                await Task.Delay(50);
            }
        }
    }
}
