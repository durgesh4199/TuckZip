using System.Runtime.InteropServices;
using System.Windows;
using System.Windows.Interop;
using System.Windows.Media;

namespace TuckZip;

/// Asks for a password: a new one, or the one of a locked archive. It is only kept in memory.
public partial class PasswordWindow : Window
{
    readonly bool choosing;

    [DllImport("dwmapi.dll")]
    static extern int DwmSetWindowAttribute(IntPtr window, int attribute, ref int value, int size);

    PasswordWindow(Window owner, bool choosing, string headline, string detail, string note)
    {
        InitializeComponent();
        this.choosing = choosing;
        Owner = owner;
        Headline.Text = headline;
        Detail.Text = detail;
        AgainArea.Visibility = choosing ? Visibility.Visible : Visibility.Collapsed;
        Ok.Content = choosing ? "Set Password" : "Unlock";
        Say(note, true);
        SourceInitialized += (_, _) =>
        {
            var on = 1;
            DwmSetWindowAttribute(new WindowInteropHelper(this).Handle, 20, ref on, 4);       // dark title bar
        };
        Loaded += (_, _) => Hidden.Focus();
    }

    /// Null if the user cancelled.
    internal static string? Choose(Window owner) => Ask(new(owner, true, "Lock with a password",
        "Nobody can open the archive without it. If you forget it, your files can't be recovered.", ""));

    internal static string? Unlock(Window owner, string archive, bool wrong) => Ask(new(owner, false, $"{archive} is locked",
        "Type its password to open it.", wrong ? "That password isn't right. Check Caps Lock, then try again." : ""));

    static string? Ask(PasswordWindow window) => window.ShowDialog() == true ? window.Password : null;

    bool Revealed => Reveal.IsChecked == true;
    string Password => Revealed ? Shown.Text : Hidden.Password;

    void Say(string text, bool bad)
    {
        Note.Text = text;
        Note.Foreground = bad ? new SolidColorBrush(Color.FromRgb(0xFF, 0x8A, 0x8F)) : (Brush)FindResource("Muted");
    }

    void OnChanged(object sender, RoutedEventArgs e)
    {
        var typed = Password;
        var same = !choosing || Revealed || Again.Password == typed;        // no need to repeat what you can see
        Ok.IsEnabled = typed.Length > 0 && same;
        if (choosing && !same && Again.Password.Length > 0 && !typed.StartsWith(Again.Password, StringComparison.Ordinal))
            Say("The two passwords are different.", true);
        else if (choosing && typed.Length is > 0 and < 12) Say("Short passwords are easier to guess. 12 characters or more is best.", false);
        else Say("", false);
    }

    void OnReveal(object sender, RoutedEventArgs e)
    {
        if (Revealed) Shown.Text = Hidden.Password;
        else Hidden.Password = Again.Password = Shown.Text;
        Shown.Visibility = Revealed ? Visibility.Visible : Visibility.Collapsed;
        Hidden.Visibility = Revealed ? Visibility.Collapsed : Visibility.Visible;
        AgainArea.Visibility = choosing && !Revealed ? Visibility.Visible : Visibility.Collapsed;
        if (Revealed) { Shown.Focus(); Shown.CaretIndex = Shown.Text.Length; }
        else Hidden.Focus();
        OnChanged(sender, e);
    }

    void OnOk(object sender, RoutedEventArgs e) => DialogResult = true;
}
