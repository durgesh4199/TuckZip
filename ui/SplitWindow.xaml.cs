using System.Globalization;
using System.Runtime.InteropServices;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Interop;

namespace FastZip;

/// Asks how big the parts of an archive can be, in MB.
public partial class SplitWindow : Window
{
    static int last = 18;                               // what was picked before

    [DllImport("dwmapi.dll")]
    static extern int DwmSetWindowAttribute(IntPtr window, int attribute, ref int value, int size);

    SplitWindow(Window owner)
    {
        InitializeComponent();
        Owner = owner;
        foreach (var (button, size) in Sizes) if (size == last) button.IsChecked = true;
        if (Size == null) { Number.Text = last.ToString(CultureInfo.InvariantCulture); Other.IsChecked = true; }
        SourceInitialized += (_, _) =>
        {
            var on = 1;
            DwmSetWindowAttribute(new WindowInteropHelper(this).Handle, 20, ref on, 4);       // dark title bar
        };
    }

    // 4 GB is just too much for the file system of those USB sticks.
    (RadioButton, int)[] Sizes => [(Email, 18), (Web, 100), (Usb, 4095)];

    int? Size
    {
        get
        {
            foreach (var (button, size) in Sizes) if (button.IsChecked == true) return size;
            return int.TryParse(Number.Text, NumberStyles.None, CultureInfo.InvariantCulture, out var typed) && typed > 0 ? typed : null;
        }
    }

    /// Null if the user cancelled.
    internal static int? Choose(Window owner)
    {
        var window = new SplitWindow(owner);
        if (window.ShowDialog() != true) return null;
        return last = window.Size!.Value;
    }

    internal static string Text(int size) => size == 4095 ? "4 GB" : $"{size:N0} MB";

    void OnPick(object sender, RoutedEventArgs e)
    {
        if (Ok == null) return;                         // still loading
        SizeArea.Visibility = Other.IsChecked == true ? Visibility.Visible : Visibility.Collapsed;
        if (Other.IsChecked == true) { Number.Focus(); Number.SelectAll(); }
        OnNumber(sender, e);
    }

    void OnNumber(object sender, RoutedEventArgs e) => Ok.IsEnabled = Size != null;
    void OnOk(object sender, RoutedEventArgs e) => DialogResult = true;
}
