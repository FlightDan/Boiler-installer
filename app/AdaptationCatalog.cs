using System.IO;
using System.Security.Cryptography;
using System.Text.Json;
using System.Text.RegularExpressions;

namespace OxpInstaller;

internal sealed record AdaptationText(string En, string Zh)
{
    internal string Display => InstallerI18n.L(Zh, En);
    internal bool Valid => !string.IsNullOrWhiteSpace(En) && !string.IsNullOrWhiteSpace(Zh);
}

internal sealed record AdaptationTest(string Version, string Hardware, string Test, string Result);
internal sealed record AdaptationInstallation(string Kind, string? Group, bool Default, string[]? Dependencies);
internal sealed record AdaptationEntry(string Id, AdaptationText Name, string Category, AdaptationText Description,
    string Path, AdaptationInstallation Installation, AdaptationTest[] Tests);

internal sealed class AdaptationCatalog
{
    private const int Maximum = 2 * 1024 * 1024;
    private static readonly JsonSerializerOptions Json = new() { PropertyNamingPolicy = JsonNamingPolicy.SnakeCaseLower };
    private static readonly Regex DescriptorPath = new(@"\A(?:common|brands)/(?:[a-zA-Z0-9][a-zA-Z0-9_.-]*/)+component\.json\z");
    private static readonly Regex Identity = new(@"\A[a-z][a-z0-9-]*:[a-z0-9][a-z0-9_.-]*\z");
    private sealed record Member(string Path, int Size, string Sha256);
    private readonly string source;
    private readonly IReadOnlyDictionary<string, Member> members;
    private readonly Dictionary<string, JsonElement> details = new(StringComparer.Ordinal);
    internal IReadOnlyDictionary<string, AdaptationEntry> Entries { get; }

    private AdaptationCatalog(string source, IReadOnlyDictionary<string, Member> members,
        IReadOnlyDictionary<string, AdaptationEntry> entries)
    {
        this.source = source;
        this.members = members;
        Entries = entries;
    }

    internal static AdaptationCatalog? Load(string root)
    {
        var lockFile = Path.Combine(root, "components/model-catalog/lock.json");
        if (!File.Exists(lockFile)) return null;
        using var locked = Read(lockFile, root);
        var header = locked.RootElement;
        var version = header.GetProperty("schema_version").GetInt32();
        if (version == 1) return null;
        var origin = header.GetProperty("source");
        if (version != 2 || header.GetProperty("kind").GetString() != "ModelCatalogLock"
            || origin.GetProperty("repository").GetString() != "FlightDan/Boiler-adaptations"
            || origin.GetProperty("subtree").GetString() != ""
            || !Regex.IsMatch(origin.GetProperty("commit").GetString() ?? "", @"\A[0-9a-f]{40}\z"))
            throw new IOException("Invalid adaptation catalog source lock.");
        var members = new Dictionary<string, Member>(StringComparer.OrdinalIgnoreCase);
        foreach (var item in header.GetProperty("files").EnumerateArray())
        {
            var member = item.Deserialize<Member>(Json);
            if (member?.Path == null || member.Size is <= 0 or > Maximum
                || !Regex.IsMatch(member.Sha256 ?? "", @"\A[0-9a-f]{64}\z") || !members.TryAdd(member.Path, member))
                throw new IOException("Invalid adaptation catalog member lock.");
        }
        if (!members.ContainsKey("index.json") || !members.ContainsKey("device.json"))
            throw new IOException("The adaptation catalog and device registry must be pinned together.");
        var source = Path.Combine(root, "adaptations");
        using var index = Read(Path.Combine(source, "index.json"), source, members["index.json"]);
        var catalog = index.RootElement;
        if (catalog.GetProperty("schema_version").GetInt32() != 1 || catalog.GetProperty("kind").GetString() != "BoilerComponentCatalog")
            throw new IOException("Invalid adaptation component index.");
        var entries = new Dictionary<string, AdaptationEntry>(StringComparer.Ordinal);
        var paths = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        foreach (var item in catalog.GetProperty("components").EnumerateArray())
        {
            var entry = item.Deserialize<AdaptationEntry>(Json);
            if (entry?.Id == null || entry.Id.Length > 128 || !Identity.IsMatch(entry.Id) || entry.Name?.Valid != true
                || entry.Description?.Valid != true || entry.Tests == null || entry.Path == null
                || !DescriptorPath.IsMatch(entry.Path) || !members.ContainsKey(entry.Path) || !paths.Add(entry.Path)
                || entry.Category is not ("wireless" or "cpu" or "gpu" or "hardware" or "plugins" or "repairs")
                || entry.Installation?.Kind is not ("installer-option" or "source-only" or "engine-hooks-v1")
                || entry.Installation.Kind == "installer-option" && (entry.Installation.Group is not ("repairs" or "plugins")
                    || entry.Installation.Dependencies == null) || !entries.TryAdd(entry.Id, entry))
                throw new IOException("Invalid adaptation component index entry.");
        }
        return new(source, members, entries);
    }

    private static JsonDocument Read(string path, string scope, Member? expected = null)
    {
        MediaSource.Ordinary(path, scope);
        using var stream = new FileStream(path, FileMode.Open, FileAccess.Read, FileShare.Read);
        if (stream.Length is <= 0 or > Maximum || expected != null && stream.Length != expected.Size)
            throw new IOException("Adaptation catalog size differs from its lock.");
        var raw = new byte[(int)stream.Length];
        stream.ReadExactly(raw);
        if (expected != null && !Convert.ToHexString(SHA256.HashData(raw)).Equals(expected.Sha256, StringComparison.OrdinalIgnoreCase))
            throw new IOException("Adaptation catalog bytes differ from the pinned snapshot.");
        return JsonDocument.Parse(raw);
    }

    internal JsonElement Detail(AdaptationEntry entry)
    {
        if (details.TryGetValue(entry.Id, out var cached)) return cached;
        using var file = Read(Path.Combine(source, entry.Path), source, members[entry.Path]);
        var detail = file.RootElement;
        var installation = detail.GetProperty("installation").Deserialize<AdaptationInstallation>(Json);
        if (detail.GetProperty("schema_version").GetInt32() != 1 || detail.GetProperty("kind").GetString() != "BoilerComponentDescriptor"
            || detail.GetProperty("id").GetString() != entry.Id || detail.GetProperty("category").GetString() != entry.Category
            || detail.GetProperty("name").Deserialize<AdaptationText>(Json) != entry.Name
            || detail.GetProperty("description").Deserialize<AdaptationText>(Json) != entry.Description
            || detail.GetProperty("references").ValueKind != JsonValueKind.Array
            || detail.GetProperty("applicability").ValueKind != JsonValueKind.Object
            || installation?.Kind != entry.Installation.Kind || installation.Group != entry.Installation.Group
            || installation.Default != entry.Installation.Default
            || !(installation.Dependencies ?? []).SequenceEqual(entry.Installation.Dependencies ?? [])
            || !(detail.GetProperty("tests").Deserialize<AdaptationTest[]>(Json) ?? []).SequenceEqual(entry.Tests))
            throw new IOException("Adaptation detail differs from the verified summary.");
        return details[entry.Id] = detail.Clone();
    }

    internal OptionCatalog WithOptions(OptionCatalog legacy)
    {
        OptionItem[] Group(OptionItem[] supported, string group) => supported.Where(option =>
            Entries.TryGetValue(option.Id, out var entry) && entry.Installation.Kind == "installer-option"
                && entry.Installation.Group == group).Select(option =>
        {
            var entry = Entries[option.Id];
            return option with { En = entry.Name.En, Zh = entry.Name.Zh, Default = entry.Installation.Default,
                Dependencies = entry.Installation.Dependencies! };
        }).ToArray();
        return legacy with { Repairs = Group(legacy.Repairs, "repairs"), Plugins = Group(legacy.Plugins, "plugins") };
    }
}
