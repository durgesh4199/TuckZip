using System.ComponentModel;
using System.Diagnostics;
using System.IO;
using System.Runtime.InteropServices;
using System.Windows;
using System.Windows.Interop;

namespace TuckZip;

/// "Extract here": unpacks next to the archive without opening TuckZip. This small window
/// only appears if that takes a moment, or if something went wrong.
public partial class QuickExtract : Window
{
    readonly CancellationTokenSource job = new();
    bool running = true;

    [DllImport("dwmapi.dll")]
    static extern int DwmSetWindowAttribute(IntPtr window, int attribute, ref int value, int size);

    public QuickExtract()
    {
        InitializeComponent();
        SourceInitialized += (_, _) =>
        {
            var on = 1;
            var handle = new WindowInteropHelper(this).Handle;
            Shortcut.UseId(handle);
            DwmSetWindowAttribute(handle, 20, ref on, 4);     // dark title bar
        };
    }

    /// Returns true if everything was extracted or the user cancelled, so there is nothing left to show.
    internal async Task<bool> Extract(string archive)
    {
        Headline.Text = $"Extracting {Path.GetFileName(archive)}";
        Detail.Text = "Starting...";
        var work = Engine.RunAsking(this, new() { ["action"] = "extract", ["archive"] = archive, ["folder"] = Path.GetDirectoryName(archive) },
            OnProgress, job.Token);
        if (await Task.WhenAny(work, Task.Delay(600)) != work) Show();
        try
        {
            var result = await work;
            var helper = Path.Combine(AppContext.BaseDirectory, "TuckZipHere.exe");
            try { Process.Start(new ProcessStartInfo(helper) { ArgumentList = { "--show", result.Path } })?.Dispose(); }
            catch (Win32Exception) { }                  // it only highlights the new folder
            if (result.Problems.Length + result.Warnings.Length == 0 && !result.Repaired) return true;
            if (result.Warnings.Length > 0)
            {
                ShowEnd($"Extracted, but be careful with {result.Warnings.Length:N0} {(result.Warnings.Length == 1 ? "file" : "files")}",
                    "Only open them if you trust where they came from."
                    + (result.Problems.Length > 0 ? $" {result.Problems.Length:N0} skipped or incomplete." : ""), [.. result.Warnings, .. result.Problems]);
                return false;
            }
            if (result.Problems.Length == 0)
            {
                ShowEnd("Extracted, and damage was repaired", $"The archive is damaged, so make a new one from the files in {result.Path}", []);
                return false;
            }
            ShowEnd($"{result.Problems.Length:N0} {(result.Problems.Length == 1 ? "item was" : "items were")} skipped or incomplete",
                $"The rest is in {result.Path}", result.Problems);
        }
        catch (OperationCanceledException) { return true; }
        catch (EngineException e) { ShowEnd($"Couldn't extract {Path.GetFileName(archive)}", e.Message, []); }
        finally { running = false; }
        return false;
    }

    void OnProgress(JobProgress p)
    {
        if (job.IsCancellationRequested || p.Total <= 0) return;
        var part = Math.Clamp(p.Part, 0, 1);
        Bar.Value = part;
        Taskbar.ProgressState = System.Windows.Shell.TaskbarItemProgressState.Normal;
        Taskbar.ProgressValue = part;
        Detail.Text = $"{(int)(part * 100)}%  •  {Format.Size(p.Done)} of {Format.Size(p.Total)}" + (p.Left is { } left ? $"  •  {Format.Left(left)}" : "");
    }

    void ShowEnd(string headline, string detail, string[] problems)
    {
        running = false;
        Headline.Text = headline;
        Headline.TextWrapping = Detail.TextWrapping = TextWrapping.Wrap;
        Detail.Text = detail;
        Bar.Visibility = Visibility.Collapsed;
        Taskbar.ProgressState = System.Windows.Shell.TaskbarItemProgressState.None;
        Problems.ItemsSource = problems.Length > 8 ? [.. problems.Take(8), $"and {problems.Length - 8:N0} more"] : problems;
        Problems.Visibility = problems.Length > 0 ? Visibility.Visible : Visibility.Collapsed;
        Stop.Content = "Close";
        Stop.IsEnabled = true;
        Show();
        Activate();
    }

    void OnStop(object sender, RoutedEventArgs e) => Close();

    void OnClosing(object? sender, CancelEventArgs e)
    {
        if (!running) return;
        e.Cancel = true;                                // Extract ends by itself once the engine has stopped
        Stop.IsEnabled = false;
        Detail.Text = "Cancelling...";
        job.Cancel();
    }
}
