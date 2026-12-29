using System.IO;
using System.Windows;

namespace FastZip;

public partial class App : Application
{
    protected override void OnStartup(StartupEventArgs e)
    {
        base.OnStartup(e);
        try { Shortcut.UseId(); }
        catch (System.Runtime.InteropServices.COMException) { }     // only the taskbar would miss it
        if (e.Args is ["--extract-here", var here])
        {
            ShutdownMode = ShutdownMode.OnExplicitShutdown;
            _ = ExtractHere(Path.GetFullPath(here));
            return;
        }
        var updated = e.Args.FirstOrDefault() == "--updated";
        var args = e.Args.Skip(updated ? 1 : 0).Select(a => a is "--compress" or "--extract" ? a : Path.GetFullPath(a)).ToArray();
        var first = SingleInstance.TryOwn();
        for (var i = 0; !first && updated && i < 100; i++)      // the old version is closing
        {
            Thread.Sleep(100);
            first = SingleInstance.TryOwn();
        }
        for (var i = 0; !first && i < 10; i++)
        {
            if (SingleInstance.HandOver(args)) { Shutdown(); return; }
            Thread.Sleep(100);                      // the other window may just be closing
            first = SingleInstance.TryOwn();
        }
        var window = new MainWindow();
        MainWindow = window;
        window.Show();
        window.Open(args);
        if (updated) window.ShowUpdated();
        window.LookForUpdate();
        if (first)
            _ = SingleInstance.Listen(a => Dispatcher.Invoke(() => { window.Open(a); window.ComeToFront(); }));
    }

    async Task ExtractHere(string archive)
    {
        var window = new QuickExtract();
        window.Closed += (_, _) => Shutdown();
        if (await window.Extract(archive)) Shutdown();
    }
}
