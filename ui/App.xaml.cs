using System.IO;
using System.Windows;

namespace FastZip;

public partial class App : Application
{
    protected override void OnStartup(StartupEventArgs e)
    {
        base.OnStartup(e);
        var args = e.Args.Select(a => a is "--compress" or "--extract" ? a : Path.GetFullPath(a)).ToArray();
        var first = SingleInstance.TryOwn();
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
        if (first)
            _ = SingleInstance.Listen(a => Dispatcher.Invoke(() => { window.Open(a); window.ComeToFront(); }));
    }
}
