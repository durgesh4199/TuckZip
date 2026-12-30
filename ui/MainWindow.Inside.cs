using System.Globalization;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Input;

namespace TuckZip;

/// The part of the Extract tab that shows what is in the archive.
public partial class MainWindow
{
    static readonly StringComparer ByName = StringComparer.Create(CultureInfo.CurrentCulture, CompareOptions.IgnoreCase | CompareOptions.NumericOrdering);

    Node? inside;                                       // the top of the archive, or null if it isn't shown
    Node? place;                                        // the open folder
    Row[] rows = [];
    Row? pressed;
    string order = "Name";
    bool down;                                          // biggest or newest first
    CancellationTokenSource? searching;

    async void OnLook(object sender, RoutedEventArgs e)
    {
        var top = new Node("", null, true);
        await Run("Opening", new Dictionary<string, object?> { ["action"] = "list", ["archive"] = archive }, r =>
        {
            inside = top;
            (order, down) = ("Name", false);
            // Most archives have everything in one folder, so begin there.
            var start = top;
            while (start.Children is { Count: 1 } only && only.First() is { IsFolder: true } folder) start = folder;
            ArchiveCard.Visibility = Visibility.Collapsed;
            InsidePage.Visibility = Visibility.Visible;
            OpenPlace(start);
            var odd = top.Everything().Any(n => n.Why != null);
            return ($"{r.Files:N0} {(r.Files == 1 ? "file" : "files")} inside  •  {Format.Size(top.Bytes)}",
                "Tick what you want, or extract everything." + (odd ? " Some files are marked, because they may not be what they look like." : ""));
        }, top.Add);
        if (inside == top) Inside.Focus();
    }

    void CloseInside()
    {
        searching?.Cancel();
        inside = place = null;
        Search.Text = "";
        rows = [];
        Inside.ItemsSource = null;
        InsidePage.Visibility = Visibility.Collapsed;
        ArchiveCard.Visibility = Visibility.Visible;
        Refresh();
    }

    void OnCloseInside(object sender, RoutedEventArgs e)
    {
        CloseInside();
        ShowIdle();
        LookButton.Focus();
    }

    void OpenPlace(Node folder, Node? from = null)
    {
        place = folder;
        ShowRows(folder.Children.Select(n => new Row(n, n.Why ?? "")));
        var name = folder.FullName.Replace("/", "  ›  ");
        PlaceText.Text = name == "" ? "All files" : name;
        PlaceText.ToolTip = name == "" ? null : name;
        UpButton.IsEnabled = folder.Parent != null;
        if (rows.Length == 0) return;
        var row = rows.FirstOrDefault(r => r.Node == from) ?? rows[0];
        Inside.SelectedItem = row;
        Inside.ScrollIntoView(row);
        if (!Search.IsKeyboardFocusWithin) FocusRow();
    }

    void FocusRow()
    {
        Inside.UpdateLayout();
        (Inside.ItemContainerGenerator.ContainerFromItem(Inside.SelectedItem) as ListBoxItem)?.Focus();
    }

    void ShowRows(IEnumerable<Row> found)
    {
        var sorted = order switch                       // folders always come first
        {
            "Size" => found.OrderBy(r => !r.Node.IsFolder).ThenBy(r => down ? -r.Node.Bytes : r.Node.Bytes).ThenBy(r => r.Node.Name, ByName),
            "Date" => found.OrderBy(r => !r.Node.IsFolder).ThenBy(r => down ? -r.Node.Time : r.Node.Time).ThenBy(r => r.Node.Name, ByName),
            _ when down => found.OrderBy(r => !r.Node.IsFolder).ThenByDescending(r => r.Node.Name, ByName),
            _ => found.OrderBy(r => !r.Node.IsFolder).ThenBy(r => r.Node.Name, ByName),
        };
        Inside.ItemsSource = rows = [.. sorted];
        NothingText.Text = Search.Text.Trim() == "" ? "This folder is empty" : "Nothing found";
        NothingText.Visibility = rows.Length == 0 ? Visibility.Visible : Visibility.Collapsed;
        foreach (var (button, name) in new[] { (NameHead, "Name"), (SizeHead, "Size"), (DateHead, "Date") })
            button.Content = name + (order != name ? "" : down ? "  ↓" : "  ↑");
        ShowPicked();
    }

    /// After something was ticked or unticked, or other files are shown.
    void ShowPicked()
    {
        if (inside == null) return;
        AllBox.IsEnabled = rows.Length > 0;
        AllBox.IsChecked = rows.Length == 0 || rows.All(r => r.Node.Picked == false) ? false
            : rows.All(r => r.Node.Picked == true) ? true : null;
        var picked = inside.AllPicked();
        int files = picked.Sum(n => n.Files);
        ExtractText.Text = inside.Picked == true || picked.Count == 0 ? "Extract All"
            : files == 0 ? "Extract Selected"
            : $"Extract {files:N0} {(files == 1 ? "File" : "Files")}  •  {Format.Size(picked.Sum(n => n.Bytes))}";
    }

    /// Tells the engine what to extract, if it isn't everything.
    void AddPicked(Dictionary<string, object?> request)
    {
        if (inside == null || inside.Picked != null || inside.AllPicked() is not { Count: > 0 } picked) return;
        request["only"] = picked.Select(n => n.FullName).ToArray();
        request["base"] = Node.Common(picked).FullName;
    }

    void Toggle(Row row)
    {
        row.Node.Pick(row.Node.Picked != true);
        ShowPicked();
    }

    void OpenRow(Row row)
    {
        if (!row.Node.IsFolder) { Toggle(row); return; }
        place = row.Node;                               // so clearing the search shows this
        if (Search.Text != "") Search.Text = "";
        OpenPlace(row.Node);
    }

    void OnTick(object sender, RoutedEventArgs e) => Toggle((Row)((FrameworkElement)sender).DataContext);

    void OnTickAll(object sender, RoutedEventArgs e)
    {
        var on = !rows.All(r => r.Node.Picked == true);
        foreach (var row in rows) row.Node.Pick(on);
        ShowPicked();
    }

    // The second click of a double click would hit whatever is in that place in the folder that just opened.
    void OnRowDown(object sender, MouseButtonEventArgs e) =>
        pressed = e.ClickCount == 1 ? ((FrameworkElement)sender).DataContext as Row : null;

    void OnRowUp(object sender, MouseButtonEventArgs e)
    {
        if (pressed is { } row && row.Equals(((FrameworkElement)sender).DataContext)) OpenRow(row);
        pressed = null;
    }

    void OnInsideKey(object sender, KeyEventArgs e)
    {
        if (e.Key == Key.Back) OnUp(sender, e);
        else if (Inside.SelectedItem is Row row && e.Key == Key.Enter) OpenRow(row);
        else if (Inside.SelectedItem is Row other && e.Key == Key.Space) Toggle(other);
        else return;
        e.Handled = true;
    }

    void OnUp(object sender, RoutedEventArgs e)
    {
        if (Search.Text != "") Search.Text = "";
        else if (place?.Parent is { } up) OpenPlace(up, place);
    }

    void OnSort(object sender, RoutedEventArgs e)
    {
        var name = sender == SizeHead ? "Size" : sender == DateHead ? "Date" : "Name";
        (order, down) = (name, order == name ? !down : name != "Name");
        ShowRows(rows);
    }

    async void OnSearch(object sender, TextChangedEventArgs e)
    {
        SearchHint.Visibility = Search.Text == "" ? Visibility.Visible : Visibility.Collapsed;
        searching?.Cancel();
        if (inside == null) return;
        var words = Search.Text.Split(' ', StringSplitOptions.RemoveEmptyEntries);
        if (words.Length == 0) { OpenPlace(place!); return; }
        var mine = searching = new();
        try { await Task.Delay(150, mine.Token); }      // while typing
        catch (OperationCanceledException) { return; }
        ShowRows(inside.Everything().Where(n => words.All(w => n.Name.Contains(w, StringComparison.CurrentCultureIgnoreCase)))
            .Select(n => new Row(n, n.Why ?? (n.Parent!.Parent == null ? "" : "in " + n.Parent.FullName))));
        PlaceText.Text = $"{rows.Length:N0} found";
        PlaceText.ToolTip = null;
        UpButton.IsEnabled = true;
        if (rows.Length > 0) Inside.SelectedIndex = 0;
    }

    void OnSearchKey(object sender, KeyEventArgs e)
    {
        if (e.Key == Key.Escape) Search.Text = "";
        else if (e.Key == Key.Down && rows.Length > 0) FocusRow();
        else return;
        e.Handled = true;
    }
}
