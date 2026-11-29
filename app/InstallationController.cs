using System.ComponentModel;
using System.Diagnostics;
using System.IO;
using System.Security.Principal;
using System.Text.Json;
using System.Text;
using System.Text.RegularExpressions;

namespace OxpInstaller;

public sealed record InstallationRequest(InstallationTargetKind Kind, string Source, bool Prepared, SelectedOptions? Options = null, PartitionSelection? PlannedPartition = null, bool Physical = false, bool UpgradeTo310 = false, RefindChoice? Refind = null, string? InitialDeckPassword = null, bool MakeDefaultBoot = false, string Mode = "custom", string? ExpectedSourceSha256 = null, OfficialSourceBinding? OfficialSource = null, bool CleanupTemporaryFiles = false, bool? UseVirtualizationAcceleration = null, ReviewedSourceBinding? ReviewedSource = null);
public sealed record InstallationProgress(string Stage, string Message, double? Percent = null, string? Step = null, string? FailureType = null);
public sealed record InstallationSession(int Schema, string Id, InstallationTargetKind Kind, string Source, bool Prepared,
    string Status, string Stage, string? Deployment, string? Error, DateTime UpdatedUtc, SelectedOptions? Options = null, bool Physical = false, RefindChoice? Refind = null, bool MakeDefaultBoot = false,
    string? DesktopRebootScript = null, string? DesktopRebootWarning = null, bool CleanupTemporaryFiles = false, bool TemporaryFilesCleaned = false, string? CleanupWarning = null);
public sealed record PartitionJob(int Schema, string Nonce, string Scope, InstallationTargetKind Kind, MediaSource Source, string? RecoveryState = null, PhysicalPlan? PhysicalPlan = null, HomeCopyProfile? HomeCopy = null, string? RecoveryDigest = null,
    [property: System.Text.Json.Serialization.JsonIgnore(Condition = System.Text.Json.Serialization.JsonIgnoreCondition.WhenWritingNull)] bool? UseVirtualizationAcceleration = null);
public sealed record PartitionJobResult(string Status, string? Error);

internal sealed class InstallationProgressJournal
{
    private readonly TextWriter writer;
    private readonly Func<DateTime> utcNow;
    private readonly Func<long> timestamp;
    private readonly long timestampFrequency;
    private readonly long startedAt;

    internal InstallationProgressJournal(TextWriter writer, Func<DateTime>? utcNow = null,
        Func<long>? timestamp = null, long? timestampFrequency = null)
    {
        this.writer = writer;
        this.utcNow = utcNow ?? (() => DateTime.UtcNow);
        this.timestamp = timestamp ?? Stopwatch.GetTimestamp;
        this.timestampFrequency = timestampFrequency ?? Stopwatch.Frequency;
        if (this.timestampFrequency <= 0) throw new ArgumentOutOfRangeException(nameof(timestampFrequency));
        startedAt = this.timestamp();
    }

    internal void Write(InstallationProgress value)
    {
        lock (writer)
        {
            var elapsedMs = (long)((timestamp() - startedAt) * 1000d / timestampFrequency);
            writer.WriteLine(JsonSerializer.Serialize(new
            {
                utc = utcNow(), value.Stage, value.Step, value.Percent, value.Message, elapsedMs
            }));
        }
    }
}

public static partial class InstallationController
{
    public const long Capacity = 80L * 1024 * 1024 * 1024;
    public static string Work => InstallerWorkspace.DirectoryPath;
    public static void Save(string path, InstallationSession state)
    {
        MediaSource.Ordinary(path, Work, false);
        MediaSource.Ordinary(path + ".tmp", Work, false);
        using (var file = new FileStream(path + ".tmp", FileMode.Create, FileAccess.Write, FileShare.None))
        { JsonSerializer.Serialize(file, state, new JsonSerializerOptions { WriteIndented = true }); file.Flush(true); }
        File.Move(path + ".tmp", path, true);
    }
    public static InstallationSession? Latest()
    {
        if (!Directory.Exists(Work)) return null;
        foreach (var directory in Directory.GetDirectories(Work, "install-session-*").OrderByDescending(Directory.GetLastWriteTimeUtc))
        {
            try
            {
                var path = Path.Combine(directory, "session.json"); MediaSource.Ordinary(path, Work);
                if (new FileInfo(path).Length > 65536) continue;
                var state = JsonSerializer.Deserialize<InstallationSession>(File.ReadAllText(path));
                if (state?.Schema == 1 && "install-session-" + state.Id == Path.GetFileName(directory) && Regex.IsMatch(state.Id, "^[0-9a-f]{32}$")) return state;
            }
            catch (Exception e) when (e is IOException or JsonException or UnauthorizedAccessException) { }
        }
        return null;
    }
    public static string SessionDirectory(InstallationSession state) => Path.Combine(Work, "install-session-" + state.Id);
    public static void ValidateRequest(InstallationRequest request)
    {
        if (request.Mode is not ("custom" or "vanilla" or "imported" or "local")) throw new IOException("Unknown installation mode.");
        if (request.Mode == "imported" && request.UpgradeTo310) throw new IOException("Imported images cannot be silently upgraded.");
        if (request.ExpectedSourceSha256 != null && !Regex.IsMatch(request.ExpectedSourceSha256, "^[0-9a-f]{64}$"))
            throw new IOException("Invalid reviewed source image SHA-256.");
        if (request.ReviewedSource != null)
        {
            BoilerImage.ValidateReviewedBinding(request.ReviewedSource);
            if (!string.Equals(Path.GetFullPath(InputDiscovery.SafePath(request.Source)), Path.GetFullPath(InputDiscovery.SafePath(request.ReviewedSource.Path)), StringComparison.OrdinalIgnoreCase))
                throw new IOException("Reviewed source path differs from installation request.");
            if (request.ExpectedSourceSha256 != null && request.ExpectedSourceSha256 != request.ReviewedSource.Sha256)
                throw new IOException("Reviewed source SHA-256 bindings disagree.");
        }
        if (request.Mode == "local" && (!request.UpgradeTo310 || request.Prepared || request.OfficialSource == null
            || !Regex.IsMatch(request.ExpectedSourceSha256 ?? request.ReviewedSource?.Sha256 ?? "", "^[0-9a-f]{64}$")))
            throw new IOException(PartitionInventory.L("本地安装需要检查并确认官方恢复镜像和 SteamOS 3.10 系统镜像两个文件。", "Local installation requires reviewed official recovery and SteamOS 3.10 system image files."));
        if (request.OfficialSource != null)
        {
            if (!request.UpgradeTo310 || request.Prepared || request.Mode == "imported") throw new IOException("Unexpected SteamOS 3.10 source binding.");
            OfficialSystem.ValidateBinding(request.OfficialSource);
        }
        if (request.Options != null && request.Options.InstallMode != request.Mode) throw new IOException("Installation mode and component plan disagree.");
        if (request.Physical && request.Options is null)
            throw new IOException("实际安装缺少配置，请重新选择安装内容。 / Physical installation options are required for system update protection.");
        if (request.MakeDefaultBoot && (!request.Physical || request.Kind != InstallationTargetKind.InternalShared))
            throw new IOException("仅内置实盘安装可修改当前电脑的默认启动项。 / Only internal physical installation can change this PC's default boot entry.");
        if (request.PlannedPartition != null)
        {
            if (!request.Physical && request.Kind != InstallationTargetKind.InternalShared) throw new IOException("A shared-space plan cannot be used for an external whole-disk rehearsal.");
            request.PlannedPartition.Target();
        }
        if(request.Physical && (request.PlannedPartition==null || request.PlannedPartition.Example)) throw new IOException("实际安装必须选择真实磁盘的未分配空间。 / Select real unallocated disk space.");
        if (request.Options != null)
        {
            InstallerOptions.Validate(request.Options);
            InstallerOptions.ValidateDeploymentPolicy(request.Options);
        }
        SharedStorage.ValidateSelection(request.Options?.StorageMounts, request.PlannedPartition?.Snapshot);
        if (request.Options?.SetDeckPassword == true)
        {
            var password = request.InitialDeckPassword;
            if (string.IsNullOrEmpty(password) || password.Length < 8 || Encoding.UTF8.GetByteCount(password) > 255 || password.Any(c => c is '\0' or '\r' or '\n'))
                throw new IOException(InstallerI18n.L("deck 密码至少 8 个字符，最多 255 个 UTF-8 字节。", "The deck password must be at least 8 characters and at most 255 UTF-8 bytes."));
        }
        else if (request.InitialDeckPassword != null) throw new IOException("A deck password was supplied while password setup is disabled.");
        if (request.Refind != null) RefindInstallation.Validate(request.Refind, request.PlannedPartition);
        if (!Enum.IsDefined(request.Kind)) throw new IOException("请选择安装位置。");
        var validationSource = request.ReviewedSource is { SnapshotPath: string stagedSource } && request.ReviewedSource.HasValidSnapshot()
            ? stagedSource : request.Source;
        if (string.IsNullOrWhiteSpace(validationSource) || !File.Exists(validationSource)) throw new IOException("请选择存在的系统镜像。");
        if (request.Prepared)
        {
            using var image = new PreparedDiskImage(validationSource);
            if (image.Layout.Size != Capacity) throw new IOException("演练需要本工具生成的 80 GiB 预部署镜像。");
        }
        else if (request.Mode == "imported") BoilerImage.ValidateSelection(validationSource);
        else RecoveryImage.ValidateSelection(validationSource);
        if (!request.Prepared && request.UpgradeTo310 && request.OfficialSource == null) OfficialSystem.RequirePreparedSource();
        Directory.CreateDirectory(Work);
        MediaSpace.RequireAvailable(Work, MediaSpace.WorkspaceRequirement(request.Source, request.Physical, request.Prepared,
            request.Mode == "imported", request.ReviewedSource,
            !request.Prepared && request.UpgradeTo310 ? request.OfficialSource?.Path : null, request.OfficialSource));
    }
    public static async Task<InstallationSession> RunAsync(InstallationRequest request, Action<InstallationProgress> report, Action<string> log,
        CancellationToken token, Action<InstallationSession>? created = null)
        => await WithInstallationLogAsync("install", log, async trace => { var state = await RunCoreAsync(request,
            update => { trace.Progress(update); report(update); }, trace.Write, token, state =>
            {
                trace.Write($"\nINSTALL_SESSION={Path.Combine(SessionDirectory(state), "session.json")}\n");
                created?.Invoke(state);
            }); return await Task.Run(() => InstallationTemporaryFiles.Complete(state, trace.Write)); });

    private static async Task<T> WithInstallationLogAsync<T>(string kind, Action<string> log, Func<InstallationLog, Task<T>> action)
    {
        using var trace = new InstallationLog(kind, log);
        trace.Write($"Installation log: {trace.LogPath}\nWorkspace: {Work}\n");
        try
        {
            var result = await action(trace);
            if (result is InstallationSession state)
                trace.Write($"\nINSTALL_STATUS={state.Status}\nDeployment: {state.Deployment}\n");
            return result;
        }
        catch (Exception error) { trace.Write(error.ToString() + Environment.NewLine); throw; }
    }

    private static async Task<InstallationSession> RunCoreAsync(InstallationRequest request, Action<InstallationProgress> report, Action<string> log,
        CancellationToken token, Action<InstallationSession>? created)
    {
        // Flows through preparation and boot checks for this run, including nested guest calls.
        GuestResourcesPolicy.InstallationAcceleration.Value = request.UseVirtualizationAcceleration;
        ValidateRequest(request); token.ThrowIfCancellationRequested();
        request = request with { Options = request.Options ?? new(1, [], [], InstallerI18n.Language, "system", InstallMode: request.Mode) };
        var commonSsdSelected = request.Options.Repairs.Contains(SsdBootRepair.Option);
        var offeredSsdProvider = SsdBootRepair.Provider(request.Options, selectedOnly: false);
        var selectedSsdProvider = SsdBootRepair.Provider(request.Options, selectedOnly: true);
        if (commonSsdSelected && offeredSsdProvider != null)
            throw new IOException("The selected package provides SSD repair; select its component instead of the common fallback.");
        var ssdIdentity = commonSsdSelected ? SsdBootRepair.Option : selectedSsdProvider;
        var ssdSelected = ssdIdentity != null;
        if (ssdSelected && !request.Options.Plugins.Contains("core:maintenance"))
            throw new IOException("SSD boot repair requires retained core maintenance.");
        var ssdBinding = ssdSelected && request.Physical ? SsdBootRepair.FromSelection(request.PlannedPartition!) : null;
        if (ssdSelected && (request.Mode != "custom" || ssdBinding?.Disposition != "match"))
            throw new IOException("SSD boot repair requires an explicitly selected custom plan and the reviewed supported physical SSD.");
        if (ssdSelected && request.Options.DeviceLegacyOptions?.Repairs.Contains("oxp3:gm7-resume") == true)
            throw new IOException("The legacy GM7 boot repair is unavailable.");
        if (ssdSelected && request.Options.DeviceLegacyOptions?.Repairs.Contains("oxp3:split-lock") == true
            && !SsdBootRepair.SupportsFixedModelEfi(request.Options))
            throw new IOException("The selected split-lock repair requires an updated fixed EFI bridge for SSD handoff. / 所选 split-lock 修复需要与 SSD 移交匹配的固定 EFI 桥接。");
        if (request.Physical && request.Options?.StorageMounts is { Length: > 0 } mounts)
        {
            using var inventoryTimeout = CancellationTokenSource.CreateLinkedTokenSource(token);
            inventoryTimeout.CancelAfter(TimeSpan.FromSeconds(30));
            var fresh = await Backend.PowerShellAsync("read-disks.ps1", [], _ => { }, inventoryTimeout.Token);
            SharedStorage.Revalidate(mounts, request.PlannedPartition!.Snapshot, fresh);
        }
        Directory.CreateDirectory(Work);
        var id = Guid.NewGuid().ToString("N"); var directory = Path.Combine(Work, "install-session-" + id); Directory.CreateDirectory(directory);
        using var temporaryScope = InstallationTemporaryFiles.UseSession(directory);
        using var snapshot = await BoilerImage.SnapshotAsync(request.Source, directory, token, request.ReviewedSource);
        if (request.ExpectedSourceSha256 != null && snapshot.Sha256 != request.ExpectedSourceSha256)
        {
            ImageImportStreams.RemoveOwned(snapshot.Path);
            throw new IOException("Source image changed after review; inspect and confirm again.");
        }
        var expectedSource = request.ExpectedSourceSha256 ?? request.ReviewedSource?.Sha256;
        using var copiedSourceLease = !snapshot.HasLease && expectedSource != null
            ? await SourceSnapshot.VerifyOwnedAsync(snapshot.Path, request.ReviewedSource?.Length ?? new FileInfo(snapshot.Path).Length, expectedSource, token)
            : null;
        request = request with { Source = snapshot.Path };
        var journal = Path.Combine(directory, "session.json");
        using var sessionLease = LeaseSession(directory);
        var state = new InstallationSession(1, id, request.Kind, Path.GetFullPath(request.Source), request.Prepared, "running", "preparing", null, null, DateTime.UtcNow, request.Options, request.Physical, request.Refind, request.MakeDefaultBoot, CleanupTemporaryFiles: request.CleanupTemporaryFiles);
        Save(journal, state); created?.Invoke(state);
        var progress = new InstallationProgressTracker();
        using var progressLog = new StreamWriter(new FileStream(Path.Combine(directory, "progress.jsonl"), FileMode.CreateNew, FileAccess.Write, FileShare.Read)) { AutoFlush = true };
        var progressJournal = new InstallationProgressJournal(progressLog);
        var publish = report; var step = "01.01";
        report = value =>
        {
            value = value with { Percent = value.Percent ?? progress.Percent, Step = value.Step ?? step };
            progressJournal.Write(value);
            publish(value);
        };
        void Phase(string phase, string text, string code)
        { step = code; state = state with { Stage = phase, UpdatedUtc = DateTime.UtcNow }; Save(journal, state); report(new(phase, text)); }
        try
        {
            if (request.PlannedPartition != null)
                await File.WriteAllTextAsync(Path.Combine(directory, "partition-plan.json"), JsonSerializer.Serialize(new {
                    scope = request.Physical ? "reviewed unallocated physical range" : "independent virtual disk", allowPhysicalWrite = request.Physical,
                    selection = request.PlannedPartition, after = PartitionInventory.After(request.PlannedPartition)
                }, new JsonSerializerOptions { WriteIndented = true }), token);
            var image = request.Source;
            JsonElement[]? ssdResults = null;
            string? ssdSelection = null, ssdPayload = null;
            JsonElement? importedManifest = null;
            var importedPrepared = false;
            if (request.Mode == "imported")
            {
                Phase("preparing", "正在校验并复制预制镜像… / Validating and copying prebuilt image…", "01.01");
                var importedImage = await BoilerImage.ImportAsync(request.Source, directory, log, token);
                image = importedImage.Path; importedPrepared = importedImage.Prepared;
                importedManifest = importedImage.Manifest;
                await File.WriteAllTextAsync(Path.Combine(directory, "import.json"), JsonSerializer.Serialize(new { sha256 = importedImage.Sha256, prepared = importedPrepared, manifest = importedImage.Manifest }), token);
            }
            if (!request.Prepared && !importedPrepared)
            {
                Phase("preparing", "正在解压并准备系统镜像…", "01.01");
                var imported = await Backend.ImportAsync(image, log, token);
                progress.Advance("preparing", 2d / 32);
                if(request.UpgradeTo310)
                {
                    Phase("preparing","正在准备官方 SteamOS 3.10 系统…", "01.02");
                    imported = await OfficialSystem.PrepareAsync(imported, directory, log, token, update =>
                    {
                        step = update.Step;
                        report(new("preparing", update.Message,
                            progress.Advance("preparing", (2 + 10 * update.Fraction) / 32), update.Step));
                    }, request.OfficialSource);
                }
                progress.Advance("preparing", 12d / 32);
                Phase("preparing", "正在创建独立测试盘…", "01.03");
                var fixture = await Backend.CreateFixtureAsync(log, token,
                    request.Kind == InstallationTargetKind.ExternalDisk ? "external" : "production");
                progress.Advance("preparing", 16d / 32);
                Phase("preparing", "正在准备 SteamOS 系统，这一步可能需要较长时间…", "01.04");
                await Backend.GuestAsync("deployment-test", imported, false, log, token, fixture: fixture);
                progress.Advance("preparing", 29d / 32);
                Phase("preparing", "正在导出可写入的系统内容…", "01.05");
                image = Path.Combine(directory, "prepared.img");
                await RawImageStaging.ConvertAsync(QcowReadOnlyGraph.Filename(fixture), image, log, token);
            }
            progress.Advance("preparing", 1);
            token.ThrowIfCancellationRequested();
            // Existing SSD ledgers contain destination identity and cannot be rebound.
            // Inspect the immutable input before any selected repair can write.
            await Backend.GuestAsync("source-info", image, false, log, token);
            if (request.Options is { } options && request.Mode != "imported")
            {
                // The checked official local pair only needs the SteamOS baseline.
                var integrationOptions = request.Mode == "local"
                    ? new SelectedOptions(1, [], [], options.InstallerLanguage, "system", InstallMode: "vanilla")
                    : options;
                var expected = Math.Max(1, 2 * ComponentOutcome.Expected(integrationOptions).Count);
                var componentMessage = request.Mode == "local"
                    ? PartitionInventory.L("正在准备 Steam 首次启动的网络配置…", "Preparing networking for Steam's first launch…")
                    : InstallerI18n.T("正在配置所选修复、插件与 KDE 语言…");
                Phase("components", componentMessage, "02.01");
                void ComponentLog(string text)
                {
                    log(text);
                    bool changed;
                    lock (progress) changed = progress.ObserveComponents(text, expected, request.Physical);
                    if (changed)
                    {
                        step = progress.ComponentStep;
                        report(new("components", componentMessage + "\n" + PartitionInventory.L("最近完成：", "Last completed: ") + progress.ComponentDetail, progress.Percent));
                    }
                }
                var optionPayload = JsonSerializer.SerializeToNode(integrationOptions, new JsonSerializerOptions { PropertyNamingPolicy = JsonNamingPolicy.SnakeCaseLower })!;
                if (request.Physical && request.PlannedPartition != null)
                {
                    var repairDisk = PartitionInventory.Read(request.PlannedPartition.Snapshot).Single(d => d.Number == request.PlannedPartition.Disk);
                    optionPayload["_target_disk"] = JsonSerializer.SerializeToNode(new { model = repairDisk.Model, bus = repairDisk.Bus });
                }
                if (ssdSelected)
                {
                    optionPayload["_ssd_binding"] = ssdBinding == null
                        ? JsonSerializer.SerializeToNode(new { kind = "nonphysical" })
                        : JsonSerializer.SerializeToNode(new { kind = "physical", bus = ssdBinding.Bus, model = ssdBinding.Model,
                            serial = ssdBinding.Serial, disposition = ssdBinding.Disposition });
                    optionPayload["_ssd_component"] = ssdIdentity;
                }
                var repairSelection = optionPayload.ToJsonString();
                // Never edit a selected prebuilt image in place.
                var selectedImage = image;
                if (request.Prepared) {
                    selectedImage = Path.Combine(directory, "selected-options.img");
                    await RawImageStaging.ConvertAsync(image, selectedImage, log, token);
                }
                MediaSpace.RequireAvailable(directory, 8ul * 1024 * 1024 * 1024);
                var firmwarePayload = await FirmwareDownloads.PrepareAsync(selectedImage, directory, repairSelection, ComponentLog, token);
                var resultFile = await Backend.GuestAsync("integration", selectedImage, true, ComponentLog, token,
                    selection: repairSelection,
                    secureInput: integrationOptions.SetDeckPassword ? request.InitialDeckPassword : null, integrationPayload: firmwarePayload);
                await File.WriteAllTextAsync(Path.Combine(directory, "components.log"), resultFile, token);
                var componentResults = resultFile.Split('\n').Select(x => x.Trim()).Where(x => x.StartsWith("OXP_COMPONENT_RESULT=", StringComparison.Ordinal)).Select(x => JsonDocument.Parse(x[21..]).RootElement.Clone()).ToArray();
                await File.WriteAllTextAsync(Path.Combine(directory, "components.json"), JsonSerializer.Serialize(componentResults, new JsonSerializerOptions { WriteIndented = true }), token);
                ComponentOutcome.Validate(componentResults, integrationOptions, ssdBinding, ssdIdentity);
                if (ssdSelected) { ssdResults = componentResults; ssdSelection = repairSelection; ssdPayload = firmwarePayload; }
                var slotPlans = resultFile.Split('\n').Select(x => x.Trim()).Where(x => x.StartsWith("BOILER_INSTALL_PLAN_JSON=", StringComparison.Ordinal))
                    .Select(x => JsonDocument.Parse(x["BOILER_INSTALL_PLAN_JSON=".Length..]).RootElement.Clone()).ToArray();
                if (slotPlans.Length != 2 || slotPlans.Select(p => p.GetProperty("slot").GetString()).Distinct().Count() != 2)
                    throw new IOException("Both slot installation plans are required.");
                foreach (var plan in slotPlans)
                {
                    var planFile = Path.Combine(directory, "install-plan-" + plan.GetProperty("slot").GetString() + ".json");
                    await File.WriteAllTextAsync(planFile, plan.GetRawText(), token);
                    await BoilerProtocol.RunAsync(["validate", planFile], token);
                }
                if(request.Physical)
                {
                    progress.Advance("components", .88);
                    componentMessage = PartitionInventory.L("正在独立复核 A/B 系统槽的组件…", "Independently verifying components on both system slots…");
                    Phase("components", componentMessage, "02.03");
                    await Backend.GuestAsync("integration-verify",selectedImage,false,ComponentLog,token,
                        selection:repairSelection, integrationPayload:firmwarePayload);
                }
                image = selectedImage;
            }
            progress.Advance("components", 1);
            if (request.Refind != null)
            {
                Phase("bootloader", "正在安装 rEFInd 并保存原启动文件… / Installing rEFInd and preserving the original loader…", "03.01");
                if ((request.Options == null && request.Prepared) || importedPrepared)
                {
                    var copy = Path.Combine(directory, "refind-prepared.img");
                    await RawImageStaging.ConvertAsync(image, copy, log, token);
                    image = copy;
                }
                await RefindInstallation.StageAsync(image,directory,request.Refind,request.PlannedPartition,log,token);
            }
            progress.Advance("bootloader", 1);
            if (request.Physical)
            {
                Phase("preparing", PartitionInventory.L("正在按所选容量调整 SteamOS 数据空间…", "Preparing SteamOS data space for the selected capacity…"), "01.06");
                image = await PreparedCapacity.ExpandAsync(image, directory, request.PlannedPartition!.Capacity, log, token,
                    preserveInput: string.Equals(Path.GetFullPath(image), Path.GetFullPath(snapshot.Path), StringComparison.OrdinalIgnoreCase));
            }
            if (ssdSelected)
            {
                // Recheck the final image after all later boot/capacity edits.
                Phase("preparing", PartitionInventory.L("正在复核扩容后的 A/B 系统槽与 SSD 启动修复…", "Verifying both resized SteamOS slots and the SSD boot repair…"), "01.06.01");
                await Backend.GuestAsync("integration-verify", image, false, log, token,
                    selection: ssdSelection!, integrationPayload: ssdPayload!);
            }
            if (!ssdSelected)
                await Backend.GuestAsync("source-info", image, false, log, token);
            JsonElement exportPlan;
            if (request.Mode == "local")
            {
                using var localPlan = JsonDocument.Parse(await File.ReadAllTextAsync(Path.Combine(directory, "install-plan-A.json"), token));
                var officialMetaPath = Path.Combine(directory, "official-source.json");
                string? officialSha = request.OfficialSource?.Sha256;
                if (officialSha == null && File.Exists(officialMetaPath))
                {
                    using var officialDoc = JsonDocument.Parse(await File.ReadAllTextAsync(officialMetaPath, token));
                    if (officialDoc.RootElement.TryGetProperty("sha256", out var shaProp)) officialSha = shaProp.GetString();
                }
                exportPlan = JsonSerializer.SerializeToElement(new { schema_version = 1, kind = "InstallPlan", mode = "vanilla", source_mode = "local",
                    components = Array.Empty<object>(), steam_dns = localPlan.RootElement.GetProperty("steam_dns"),
                    upgrade_to_310 = true, build_version = ReleaseInfo.DisplayVersion,
                    source_sha256 = snapshot.Sha256, official_source_sha256 = officialSha });
            }
            else if (request.Mode == "imported")
                exportPlan = importedManifest is { } importedMetadata && importedMetadata.TryGetProperty("install_plan", out var prior)
                    ? prior.Clone() : JsonSerializer.SerializeToElement(new { schema_version = 1, kind = "InstallPlan", mode = "imported", components = Array.Empty<object>(), component_ownership = "unknown-preserved" });
            else
            {
                using var savedPlan = JsonDocument.Parse(await File.ReadAllTextAsync(Path.Combine(directory, "install-plan-A.json"), token));
                using var otherSlot = JsonDocument.Parse(await File.ReadAllTextAsync(Path.Combine(directory, "install-plan-B.json"), token));
                var combined = System.Text.Json.Nodes.JsonNode.Parse(savedPlan.RootElement.GetRawText())!;
                combined["slot_b"] = System.Text.Json.Nodes.JsonNode.Parse(otherSlot.RootElement.GetRawText());
                combined["upgrade_to_310"] = request.UpgradeTo310;
                combined["build_version"] = ReleaseInfo.DisplayVersion;
                exportPlan = JsonSerializer.SerializeToElement(combined);
            }
            await File.WriteAllTextAsync(Path.Combine(directory, "boiler-image.json"), JsonSerializer.Serialize(new { schema_version = 1, image, install_plan = exportPlan }), token);
            Phase("preparing", PartitionInventory.L("正在检查准备镜像与写入计划…", "Checking the prepared image and write plan…"), "01.07");
            using var prepared = new PreparedDiskImage(image); // Keep the reviewed source immutable across the helper lifetime.
            if (ssdSelected) ComponentOutcome.ValidateSsdLayout(ssdResults!, prepared.Layout, ssdIdentity!);
            progress.SetPartitions(prepared.Layout.System.Select(p => (p.Name, p.Size)));
            PhysicalPlan? physical=request.Physical?PhysicalInstallation.Plan(request.PlannedPartition!,request.Kind,prepared.Layout):null;
            if (physical != null) physical = physical with { MakeDefaultBoot = request.MakeDefaultBoot, SsdRepair = ssdBinding };
            HomeCopyProfile? homeCopy = null;
            if (physical != null)
            {
                var readiness = await Backend.GuestAsync("physical-readiness", image, false, log, token, selection: Ext4HomeCopyPlan.Selection);
                var homePlan = Ext4HomeCopyPlan.FromTranscript(readiness, prepared);
                homeCopy = homePlan.Profile;
                progress.SetPartitions(prepared.Layout.System.Select(p => (p.Name, p.Name == "home" ? homePlan.UsedBytes : p.Size)));
            }
            Phase("permission", request.Physical?"即将请求管理员权限，核对并写入已确认的实际磁盘空间。":"即将请求 Windows 管理员权限，用于创建和写入新的虚拟测试盘。", "04.00");
            var nonce = Guid.NewGuid().ToString("N"); var deployment = Path.Combine(Work, "partition-deploy-" + nonce); Directory.CreateDirectory(deployment);
            state = state with { Deployment = deployment }; Save(journal, state);
            var jobPath = Path.Combine(deployment, "partition-job.json");
            using var boundJob = HelperRequestBinding.Create(jobPath, HelperRequestBinding.Partition,
                new PartitionJob(request.Physical ? 2 : 1, nonce, request.Physical ? "reviewed-physical-range" : "new-virtual-disk-only",
                    request.Kind, prepared.Identity, PhysicalPlan: physical, HomeCopy: homeCopy, UseVirtualizationAcceleration: request.UseVirtualizationAcceleration), token);
            var result = await RunHelperAsync(jobPath, boundJob.Digest, nonce, text =>
            {
                if (state.Stage == "permission") Phase("writing", request.Physical?"正在写入已确认的磁盘空间…":"正在写入虚拟测试盘…", "04.00");
                log(text + Environment.NewLine);
                var pieces = text.Split(':');
                if (text.StartsWith("PARTITION_PROGRESS=", StringComparison.Ordinal) && pieces.Length == 5
                    && long.TryParse(pieces[2], out var written) && long.TryParse(pieces[3], out var verified) && long.TryParse(pieces[4], out var size) && size > 0)
                {
                    progress.ObservePartition(text);
                    step = InstallationProgressTracker.PartitionStep(pieces[0][19..], pieces[1]);
                    report(new("writing", PartitionInventory.L(pieces[1] == "verifying" ? "正在读回核对：" : "正在写入：", pieces[1] == "verifying" ? "Reading back: " : "Writing: ") + pieces[0][19..]));
                }
                else if (text.StartsWith("PARTITION_DEPLOYED=", StringComparison.Ordinal))
                {
                    progress.ObservePartition(text); step = InstallationProgressTracker.PartitionStep(text[19..], "verifying");
                    report(new("writing", PartitionInventory.L("已完成写入与核对：", "Written and verified: ") + text[19..]));
                }
                else if (text == "PARTITION_PHASE=preserving") report(new("writing", "正在准备测试盘布局…"));
                else if (text == "PARTITION_PHASE=registering-boot")
                {
                    step = "04.90";
                    report(new("writing", request.MakeDefaultBoot
                        ? PartitionInventory.L("正在登记并设置默认启动入口…", "Registering and setting the default boot entry…")
                        : PartitionInventory.L("正在登记 SteamOS 启动入口…", "Registering the SteamOS boot entry…")));
                }
            }, token);
            if (result.Status == "cancelled") throw new OperationCanceledException(token);
            if (result.Status != "complete") throw new IOException(result.Error ?? "分区写入未完成。");
            token.ThrowIfCancellationRequested();
            if(request.Physical)
            {
                var desktop = SteamOSDesktop.Install(request.Kind, deployment, log, state.Options?.InstallerLanguage ?? InstallerI18n.Language);
                state = state with { DesktopRebootScript = desktop.Path, DesktopRebootWarning = desktop.Warning };
                state=state with {Status="awaiting-device-boot",Stage="awaiting-device-boot",UpdatedUtc=DateTime.UtcNow}; Save(journal,state);
                report(new("complete","已完成磁盘写入及读回，请通过掌机启动菜单选择 SteamOS，完成首次实机启动验证。",progress.Complete(), "04.99"));
                return state;
            }
            progress.Advance("writing", 1);
            Phase("booting", "分区写入和读回已完成，正在启动独立虚拟机验证 SteamOS…", "05.01");
            await PartitionDeploymentChecks.ProveBootAsync(deployment, request.Kind, log, token, request.Refind?.Timeout == 0);
            state = state with { Status = "complete", Stage = "complete", UpdatedUtc = DateTime.UtcNow }; Save(journal, state);
            report(new("complete", "演练完成：SteamOS 已启动至登录提示。", progress.Complete(), "05.99"));
        }
        catch (Exception error)
        {
            var denied = error is Win32Exception { NativeErrorCode: 1223 };
            state = state with { Status = error is OperationCanceledException || denied ? "cancelled" : "failed", Error = denied ? "管理员权限请求已取消。" : error.Message, UpdatedUtc = DateTime.UtcNow };
            Save(journal, state); log(error.ToString()); report(new(state.Status, state.Error!, FailureType: FeedbackDiagnostic.Classify(error)));
        }
        return state;
    }
    public static string EventName(string nonce) => @"Local\Oxp3Partition-" + nonce;
    private static async Task<PartitionJobResult> RunHelperAsync(string path, string expectedDigest, string nonce, Action<string> log, CancellationToken token)
    {
        token.ThrowIfCancellationRequested();
        using var signal = new EventWaitHandle(false, EventResetMode.ManualReset, EventName(nonce));
        using var registration = token.Register(() => signal.Set());
        var admin = new WindowsPrincipal(WindowsIdentity.GetCurrent()).IsInRole(WindowsBuiltInRole.Administrator);
        var start = new ProcessStartInfo(Path.Combine(Backend.Root, "runtime/dotnet/dotnet.exe"))
        { UseShellExecute = !admin, CreateNoWindow = admin, WindowStyle = ProcessWindowStyle.Hidden };
        if (!admin) start.Verb = "runas";
        start.ArgumentList.Add(Backend.AppAssemblyPath);
        start.ArgumentList.Add("--partition-helper"); start.ArgumentList.Add(path); start.ArgumentList.Add(expectedDigest);
        using var process = Process.Start(start) ?? throw new IOException("无法启动分区写入助手。");
        var logPath = Path.Combine(Path.GetDirectoryName(path)!, "helper.jsonl"); long offset = 0; string pending = "";
        async Task ReadLog()
        {
            if (!File.Exists(logPath)) return;
            using var file = new FileStream(logPath, FileMode.Open, FileAccess.Read, FileShare.ReadWrite); file.Position = offset;
            using var reader = new StreamReader(file); pending += await reader.ReadToEndAsync(); offset = file.Position;
            var lines = pending.Split('\n'); pending = lines[^1];
            foreach (var line in lines[..^1]) if (!string.IsNullOrWhiteSpace(line)) log(JsonSerializer.Deserialize<string>(line)!);
        }
        try
        {
            while (!process.HasExited) { await ReadLog(); await Task.Delay(100); }
            await process.WaitForExitAsync(); await ReadLog();
            var resultPath = Path.Combine(Path.GetDirectoryName(path)!, "helper-result.json");
            if (!File.Exists(resultPath)) throw new IOException("写入助手意外结束。保留任务记录，不能视为完成。");
            var result = JsonSerializer.Deserialize<PartitionJobResult>(await File.ReadAllTextAsync(resultPath)) ?? throw new IOException("缺少写入结果。");
            if ((process.ExitCode == 0) != (result.Status == "complete") || (process.ExitCode == 2) != (result.Status == "cancelled")) throw new IOException("写入结果与进程退出状态不一致。");
            return result;
        }
        finally { if (!process.HasExited) { signal.Set(); await process.WaitForExitAsync(); } }
    }
    public static async Task<int> ExecuteHelperAsync(string path, string expectedDigest)
    {
        path = Path.GetFullPath(path); MediaSource.Ordinary(path, Work);
        if (Path.GetFileName(path) != "partition-job.json") throw new IOException("Invalid partition job path.");
        var job = HelperRequestBinding.Parse<PartitionJob>(HelperRequestBinding.ReadVerified(path, HelperRequestBinding.Partition, expectedDigest, HelperRequestBinding.SmallLimit));
        if (job.Schema is not (1 or 2) || job.Schema == 1 && job.HomeCopy != null
            || job.Schema == 2 && (job.Scope != "reviewed-physical-range" || job.HomeCopy == null)
            || job.Scope is not ("new-virtual-disk-only" or "resume-owned-vhd-only" or "reviewed-physical-range") || !Enum.IsDefined(job.Kind) || !Regex.IsMatch(job.Nonce, "^[0-9a-f]{32}$")
            || Path.GetFileName(Path.GetDirectoryName(path)!) != "partition-deploy-" + job.Nonce) throw new IOException("Unsupported deployment job.");
        if ((job.Scope=="reviewed-physical-range") != (job.PhysicalPlan!=null) || job.PhysicalPlan!=null && (job.RecoveryState!=null || job.PhysicalPlan.Kind!=job.Kind)) throw new IOException("Invalid physical installation job.");
        if (job.Scope == "new-virtual-disk-only" && job.RecoveryState != null
            || job.Scope == "resume-owned-vhd-only" && (string.IsNullOrEmpty(job.RecoveryState) || Path.GetFileName(job.RecoveryState) != "state.json"))
            throw new IOException("Unsupported recovery job.");
        byte[]? recoverySnapshot = null;
        if (job.RecoveryState != null)
        {
            MediaSource.Ordinary(job.RecoveryState, Work);
            recoverySnapshot = HelperRequestBinding.ReadVerified(job.RecoveryState, HelperRequestBinding.Recovery, job.RecoveryDigest, HelperRequestBinding.SmallLimit);
        }
        else if (job.RecoveryDigest != null) throw new IOException("Unexpected recovery digest.");
        // Do not create even a diagnostic log until both request commitments are
        // verified. Pass these objects through; never re-read their paths to parse.
        return await InstallationLog.CaptureHelperAsync(() => ExecuteVerifiedHelperAsync(path, job, recoverySnapshot));
    }
    private static async Task<int> ExecuteVerifiedHelperAsync(string path, PartitionJob job, byte[]? recoverySnapshot)
    {
        GuestResourcesPolicy.InstallationAcceleration.Value = job.UseVirtualizationAcceleration;
        using var signal = EventWaitHandle.OpenExisting(EventName(job.Nonce));
        using var cancellation = new CancellationTokenSource();
        if (signal.WaitOne(0)) cancellation.Cancel();
        await using var poll = new Timer(_ => { if (signal.WaitOne(0)) cancellation.Cancel(); }, null, 0, 100);
        var directory = Path.GetDirectoryName(path)!;
        var logPath = Path.Combine(directory, "helper.jsonl"); MediaSource.Ordinary(logPath, Work, false);
        using var writer = new StreamWriter(new FileStream(logPath, FileMode.CreateNew, FileAccess.Write, FileShare.Read)) { AutoFlush = true };
        var result = new PartitionJobResult("failed", null);
        try
        {
            cancellation.Token.ThrowIfCancellationRequested();
            if (!new WindowsPrincipal(WindowsIdentity.GetCurrent()).IsInRole(WindowsBuiltInRole.Administrator)) throw new IOException("Administrator helper required.");
            using var image = new PreparedDiskImage(job.Source.Path);
            if (image.Identity != job.Source) throw new IOException("Prepared image changed after review.");
            cancellation.Token.ThrowIfCancellationRequested();
            Action<string> report = line => { lock (writer) writer.WriteLine(JsonSerializer.Serialize(line)); };
            if(job.PhysicalPlan!=null) await PhysicalInstallation.ApplyAsync(image,job.PhysicalPlan,directory,report,cancellation.Token,homeCopy:job.HomeCopy);
            else if (job.RecoveryState != null)
                await ResumePreparedAsync(image, job.Kind, job.RecoveryState, report, cancellation.Token, recoverySnapshot);
            else await PartitionDeploymentChecks.WritePreparedAsync(job.Source.Path, job.Kind, directory, report, cancellation.Token);
            result = new("complete", null);
        }
        catch (Exception error) { writer.WriteLine(JsonSerializer.Serialize(error.ToString())); result = new(error is OperationCanceledException ? "cancelled" : "failed", error.Message); }
        var resultPath = Path.Combine(directory, "helper-result.json"); MediaSource.Ordinary(resultPath, Work, false);
        using (var output = new FileStream(resultPath, FileMode.CreateNew, FileAccess.Write, FileShare.None))
        { await JsonSerializer.SerializeAsync(output, result); output.Flush(true); }
        return result.Status == "complete" ? 0 : result.Status == "cancelled" ? 2 : 1;
    }
}



