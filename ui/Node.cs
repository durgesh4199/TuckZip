using System.ComponentModel;
using System.Text.Json;

namespace FastZip;

/// A file or folder in an archive. Nothing here calls itself, because an archive can have folders thousands deep.
class Node(string name, Node? parent, bool isFolder) : INotifyPropertyChanged
{
    readonly Dictionary<string, Node> children = [];
    bool? picked = false;

    public event PropertyChangedEventHandler? PropertyChanged;

    public string Name => name;
    public Node? Parent => parent;
    public bool IsFolder { get; private set; } = isFolder;
    public bool IsProgram { get; private set; }
    public string? Why { get; private set; }            // it is suspicious
    public double Time { get; private set; }
    public int Files { get; private set; }              // with everything in it, like Bytes
    public long Bytes { get; private set; }
    public IReadOnlyCollection<Node> Children => children.Values;

    public string SizeText => IsFolder && Files == 0 ? "" : Bytes == 0 && !known ? "" : Format.Size(Bytes);
    bool known = true;
    public string DateText => Time <= 0 || Time > 250_000_000_000 ? "" : DateTimeOffset.FromUnixTimeSeconds((long)Time).LocalDateTime.ToString("d");

    /// Its name in the archive, for the engine.
    public string FullName
    {
        get
        {
            var names = new List<string>();
            for (var at = this; at.Parent != null; at = at.Parent) names.Add(at.Name);
            names.Reverse();
            return string.Join('/', names);
        }
    }

    /// Null if only some of what is in it is picked.
    public bool? Picked
    {
        get => picked;
        private set
        {
            if (picked == value) return;
            picked = value;
            PropertyChanged?.Invoke(this, new(nameof(Picked)));
        }
    }

    public void Pick(bool on)
    {
        var todo = new Stack<Node>([this]);
        while (todo.TryPop(out var node))
        {
            node.Picked = on;
            foreach (var child in node.children.Values) todo.Push(child);
        }
        for (var up = Parent; up != null; up = up.Parent)
        {
            bool all = true, none = true;
            foreach (var child in up.children.Values)
            {
                all &= child.Picked == true;
                none &= child.Picked == false;
            }
            up.Picked = all ? true : none ? false : null;
        }
    }

    /// The fewest files and folders that together are everything that is picked.
    public List<Node> AllPicked()
    {
        var found = new List<Node>();
        var todo = new Stack<Node>([this]);
        while (todo.TryPop(out var node))
            if (node.Picked == true && node.Parent != null) found.Add(node);
            else if (node.Picked != false) foreach (var child in node.children.Values) todo.Push(child);
        return found;
    }

    public IEnumerable<Node> Everything()
    {
        var todo = new Stack<Node>(children.Values);
        while (todo.TryPop(out var node))
        {
            yield return node;
            foreach (var child in node.children.Values) todo.Push(child);
        }
    }

    /// The folder closest to all of them.
    public static Node Common(List<Node> nodes)
    {
        static int Depth(Node n) { var depth = 0; while (n.Parent is { } up) { n = up; depth++; } return depth; }
        var common = nodes[0].Parent!;
        foreach (var node in nodes)
        {
            var other = node.Parent!;
            int a = Depth(common), b = Depth(other);
            for (; a > b; a--) common = common.Parent!;
            for (; b > a; b--) other = other.Parent!;
            while (common != other) (common, other) = (common.Parent!, other.Parent!);
        }
        return common;
    }

    /// Adds what the engine found to this, the top.
    public void Add(JsonElement m)
    {
        using var names = m.GetProperty("names").EnumerateArray();
        using var sizes = m.GetProperty("sizes").EnumerateArray();
        using var times = m.GetProperty("times").EnumerateArray();
        using var kinds = m.GetProperty("kinds").EnumerateArray();
        using var whys = m.GetProperty("whys").EnumerateArray();
        while (names.MoveNext() && sizes.MoveNext() && times.MoveNext() && kinds.MoveNext() && whys.MoveNext())
        {
            var node = this;
            foreach (var part in names.Current.GetString()!.Split('/'))
            {
                if (!node.children.TryGetValue(part, out var next)) node.children[part] = next = new(part, node, false);
                node.IsFolder = true;
                node = next;
            }
            node.Time = times.Current.GetDouble();
            if (kinds.Current.GetInt32() == 1) { node.IsFolder = true; continue; }
            node.IsProgram = kinds.Current.GetInt32() == 2;
            node.Why = whys.Current.GetString();
            var size = sizes.Current.GetInt64();
            node.known = size >= 0;
            int files = node.Files == 0 ? 1 : 0;        // a name can be in there twice
            var bytes = Math.Max(size, 0) - (files == 0 ? node.Bytes : 0);
            for (var up = node; up != null; up = up.Parent)
            {
                up.Files += files;
                up.Bytes += bytes;
            }
        }
    }
}

/// One line in the list. The note is a warning, or where it is.
record Row(Node Node, string Note)
{
    public string Glyph => Node.IsFolder ? "\uE8B7" : Node.IsProgram ? "\uECAA" : "\uE8A5";
    public bool HasNote => Note.Length > 0;
    public bool Suspicious => Node.Why != null;
    public string Spoken => $"{(Node.IsFolder ? "Folder" : "File")} {Node.Name}{(HasNote ? ", " + Note : "")}";
}
