using System.IO;
using System.IO.Compression;
using System.Security.Cryptography;
using System.Text.Json;

namespace OxpInstaller;

internal sealed record ImportedImage(string Path, bool Prepared, string Sha256, JsonElement? Manifest);

internal static class BoilerImage
{
    internal static long RequiredTargetCapacity(PreparedDisk layout)
    {
        var system = layout.System;
        var span = checked(system[^1].Offset + system[^1].Size - system[0].Offset);
        return Math.Max(PartitionInventory.Minimum, checked((span + PartitionInventory.MiB - 1) / PartitionInventory.MiB * PartitionInventory.MiB));
    }

    internal static ulong RawImportBudget(long imageBytes, bool physical, bool includeInspection = false, ulong? dataBytes = null) =>
        Math.Max(MediaSpace.InstallationBudget(physical, false), checked((dataBytes ?? (ulong)imageBytes) * (includeInspection ? 3ul : 2ul) + 8ul * PartitionInventory.GiB));

    internal static ulong ArchiveImportBudget(long compressedBytes, long expandedBytes, bool physical, bool includeInspection = false) =>
        Math.Max(MediaSpace.InstallationBudget(physical, false),
            // Expanded data is sparsely streamed with per-write reserve checks;
            // its logical capacity does not predict real disk allocation.
            checked((ulong)compressedBytes * (includeInspection ? 2ul : 1ul) + 8ul * PartitionInventory.GiB));

    internal static ulong WorkspaceBudget(string input, bool physical, bool includeInspection = false)
    {
        if (File.Exists(input))
        {
            if (input.EndsWith(".img", StringComparison.OrdinalIgnoreCase))
            {
                using var source = new FileStream(input, FileMode.Open, FileAccess.Read, FileShare.Read);
                return RawImportBudget(source.Length, physical, includeInspection, RawImageStaging.SparseDataUpperBound(source, CancellationToken.None));
            }
            if (input.EndsWith(".zip", StringComparison.OrdinalIgnoreCase))
            {
                using var archive = ImageImportStreams.OpenZip(input, allowManifest: true);
                var (image, _) = ImageImportStreams.ZipEntries(archive, allowManifest: true);
                return ArchiveImportBudget(new FileInfo(input).Length, image.Length, physical, includeInspection);
            }
        }
        // BZip2 does not declare its expanded length. Its expansion and each
        // subsequent stage enforce actual byte/space limits while streaming.
        return MediaSpace.InstallationBudget(physical, false);
    }

    internal static void ValidateReviewedBinding(ReviewedSourceBinding binding)
    {
        if (binding.Length <= 0 || !System.Text.RegularExpressions.Regex.IsMatch(binding.Sha256 ?? "", "^[0-9a-f]{64}$"))
            throw new IOException("Invalid reviewed source image identity.");
        if (binding.SnapshotPath != null)
        {
            if (!binding.HasValidSnapshot())
                throw new IOException("Source image changed after review; inspect and confirm again.");
            ValidateSelection(binding.SnapshotPath);
            return;
        }
        var path = InputDiscovery.SafePath(binding.Path);
        ValidateSelection(path);
        var file = new FileInfo(path);
        if (!file.Exists || file.Length != binding.Length || file.LastWriteTimeUtc.Ticks != binding.LastWriteUtcTicks)
            throw new IOException("Source image changed after review; inspect and confirm again.");
    }

    internal static async Task<ReviewedSourceBinding> StageReviewedSourceAsync(string input, bool prepared, CancellationToken token)
    {
        token.ThrowIfCancellationRequested();
        var safePath = InputDiscovery.SafePath(input);
        if (prepared)
        {
            using var image = new PreparedDiskImage(safePath);
            if (image.Layout.Size != InstallationController.Capacity)
                throw new IOException("演练需要本工具生成的 80 GiB 预部署镜像。");
        }
        else ValidateSelection(safePath);
        var before = new FileInfo(safePath);
        if (!before.Exists || before.Length <= 0)
            throw new IOException("The selected image changed during verification.");
        Directory.CreateDirectory(InstallationController.Work);
        var stageDir = System.IO.Path.Combine(InstallationController.Work, ".source-stage-" + Guid.NewGuid().ToString("N"));
        MediaSource.Ordinary(stageDir, InstallationController.Work, false);
        Directory.CreateDirectory(stageDir);
        string? stagedPath = null;
        try
        {
            using var snapshot = await SnapshotAsync(before.FullName, stageDir, token);
            stagedPath = snapshot.Path;
            var after = new FileInfo(safePath);
            if (!after.Exists || after.Length != before.Length || after.LastWriteTimeUtc.Ticks != before.LastWriteTimeUtc.Ticks)
                throw new IOException("The selected image changed during verification.");
            var snapInfo = new FileInfo(snapshot.Path);
            return new(before.FullName, snapshot.Sha256, before.Length, before.LastWriteTimeUtc.Ticks, snapInfo.FullName, snapInfo.LastWriteTimeUtc.Ticks);
        }
        catch
        {
            if (stagedPath != null) OfficialSystem.CleanupStagedSnapshot(stagedPath);
            else OfficialSystem.CleanupEmptyStageDirectory(stageDir);
            throw;
        }
    }

    internal static async Task<SourceSnapshot> SnapshotAsync(string input, string directory, CancellationToken token, ReviewedSourceBinding? reviewed = null)
    {
        token.ThrowIfCancellationRequested();
        if (reviewed != null)
        {
            ValidateReviewedBinding(reviewed);
            if (reviewed.SnapshotPath != null)
            {
                Directory.CreateDirectory(directory);
                var fullSnap = System.IO.Path.GetFullPath(reviewed.SnapshotPath);
                var fullDir = System.IO.Path.GetFullPath(directory);
                if (string.Equals(System.IO.Path.GetDirectoryName(fullSnap), fullDir, StringComparison.OrdinalIgnoreCase))
                    return await SourceSnapshot.VerifyAsync(fullSnap, reviewed.Length, reviewed.Sha256, token);
                var destination = System.IO.Path.Combine(fullDir, System.IO.Path.GetFileName(fullSnap));
                MediaSource.Ordinary(destination, InstallationController.Work, false);
                if (string.Equals(System.IO.Path.GetPathRoot(fullSnap), System.IO.Path.GetPathRoot(destination), StringComparison.OrdinalIgnoreCase))
                {
                    return await SourceSnapshot.MoveVerifiedAsync(fullSnap, destination, reviewed.Length, reviewed.Sha256, token);
                }
                var copyBinding = new ReviewedSourceBinding(fullSnap, reviewed.Sha256, reviewed.Length, reviewed.SnapshotLastWriteUtcTicks!.Value);
                var copied = await SnapshotAsync(fullSnap, fullDir, token, copyBinding);
                OfficialSystem.CleanupStagedSnapshot(fullSnap);
                return copied;
            }
        }
        var suffix = input.EndsWith(".img.bz2", StringComparison.OrdinalIgnoreCase) ? ".img.bz2" : input.EndsWith(".zip", StringComparison.OrdinalIgnoreCase) ? ".img.zip" : ".img";
        Directory.CreateDirectory(directory);
        var output = System.IO.Path.Combine(directory, "source-" + Guid.NewGuid().ToString("N") + suffix);
        MediaSource.Ordinary(output, InstallationController.Work, false);
        // Copy and hash the same held handle. A parent junction may be rebound
        // while that handle is open, so never reopen the input by path afterward.
        using var source = new FileStream(input, FileMode.Open, FileAccess.Read, FileShare.Read, 1024 * 1024, false);
        if (reviewed != null && source.Length != reviewed.Length)
            throw new IOException("Source image changed after review; inspect and confirm again.");
        var allocated = suffix == ".img" ? RawImageStaging.SparseDataUpperBound(source, token) : null;
        var owned = false;
        try
        {
            using var target = new FileStream(output, FileMode.CreateNew, FileAccess.Write, FileShare.None, 1024 * 1024, false);
            owned = true;
            var sparse = RawImageStaging.TryMakeSparse(target);
            MediaSpace.RequireAvailable(directory, checked((sparse ? allocated ?? (ulong)source.Length : (ulong)source.Length) + PartitionInventory.GiB));
            if (sparse) target.SetLength(source.Length);
            using var inputStream = RawImageStaging.SparseRead(source, token);
            using var hash = IncrementalHash.CreateHash(HashAlgorithmName.SHA256);
            var buffer = new byte[1024 * 1024]; int size;
            while ((size = await inputStream.ReadAsync(buffer, token)) != 0)
            {
                hash.AppendData(buffer, 0, size);
                MediaSpace.RequireAvailable(directory, checked((ulong)size + PartitionInventory.GiB + 65536));
                await RawImageStaging.WriteSparseAsync(target, buffer.AsMemory(0, size), sparse, token);
            }
            target.SetLength(target.Position);
            await target.FlushAsync(token);
            if (target.Length != source.Length) throw new IOException("Source size changed during snapshot.");
            var computed = Convert.ToHexString(hash.GetHashAndReset()).ToLowerInvariant();
            if (reviewed != null)
            {
                var stamp = new FileInfo(reviewed.Path);
                if (!stamp.Exists || stamp.Length != reviewed.Length || stamp.LastWriteTimeUtc.Ticks != reviewed.LastWriteUtcTicks
                    || computed != reviewed.Sha256)
                    throw new IOException("Source image changed after review; inspect and confirm again.");
            }
            return new SourceSnapshot(output, computed);
        }
        catch { if (owned) ImageImportStreams.RemoveOwned(output); throw; }
    }
    internal static void ValidateSelection(string path)
    {
        if (!File.Exists(path)) throw new IOException("请选择现有镜像。 / Select an existing image.");
        if (path.EndsWith(".img", StringComparison.OrdinalIgnoreCase)) RecoveryImage.ValidateRaw(path, true);
        else if (!path.EndsWith(".zip", StringComparison.OrdinalIgnoreCase) && !path.EndsWith(".img.bz2", StringComparison.OrdinalIgnoreCase))
            throw new IOException("支持 IMG、IMG.ZIP、IMG.BZ2 和 Boiler ZIP 包。 / Supported: IMG, IMG.ZIP, IMG.BZ2 and Boiler ZIP.");
    }

    internal static async Task<ImportedImage> ImportAsync(string input, string session, Action<string> log, CancellationToken token)
    {
        ValidateSelection(input);
        var output = System.IO.Path.Combine(session, "imported.img");
        var manifestFile = System.IO.Path.Combine(session, "import-image-manifest.json");
        var outputOwned = false; var manifestOwned = false;
        JsonElement? manifest = null;
        // The expanded image is hashed while it is written. Re-reading it only to
        // record a value with no expected counterpart would be pure work.
        string? streamedHash = null;
        try
        {
            if (input.EndsWith(".zip", StringComparison.OrdinalIgnoreCase))
            {
                using var archive = ImageImportStreams.OpenZip(input, allowManifest: true);
                var (image, metadata) = ImageImportStreams.ZipEntries(archive, allowManifest: true);
                MediaSpace.RequireAvailable(session, checked((ulong)(metadata?.Length ?? 0) + ImageImportStreams.ReserveBytes));
                if (metadata != null)
                {
                    using (var stream = metadata.Open())
                        await ImageImportStreams.CopyOwnedAsync(stream, manifestFile, token, expected: metadata.Length, maximum: 1024 * 1024);
                    manifestOwned = true;
                    await BoilerProtocol.RunAsync(["validate", manifestFile], token);
                    using var doc = JsonDocument.Parse(await File.ReadAllTextAsync(manifestFile, token));
                    manifest = doc.RootElement.Clone();
                    if (manifest.Value.GetProperty("kind").GetString() != "ImageManifest" || manifest.Value.GetProperty("architecture").GetString() != "x86_64" || manifest.Value.GetProperty("image").GetProperty("path").GetString() != image.Name
                        || manifest.Value.GetProperty("image").GetProperty("size").GetInt64() != image.Length)
                        throw new IOException("Unsupported or inconsistent image manifest.");
                }
                using var source = image.Open();
                using var hasher = IncrementalHash.CreateHash(HashAlgorithmName.SHA256);
                await ImageImportStreams.CopyOwnedAsync(source, output, token, expected: image.Length, sha256: hasher);
                streamedHash = Convert.ToHexString(hasher.GetHashAndReset()).ToLowerInvariant();
                outputOwned = true;
            }
            else if (input.EndsWith(".img.bz2", StringComparison.OrdinalIgnoreCase))
            {
                var extracted = await Backend.ImportAsync(input, log, token, allowPrepared: true);
                try { MediaSource.Ordinary(output, InstallationController.Work, false); File.Move(extracted, output); outputOwned = true; }
                catch { ImageImportStreams.RemoveOwned(extracted); throw; }
            }
            else
            {
                using var source = new FileStream(input, FileMode.Open, FileAccess.Read, FileShare.Read, 1024 * 1024, false);
                using var hasher = IncrementalHash.CreateHash(HashAlgorithmName.SHA256);
                await ImageImportStreams.CopyOwnedAsync(source, output, token, expected: source.Length, sha256: hasher);
                streamedHash = Convert.ToHexString(hasher.GetHashAndReset()).ToLowerInvariant();
                outputOwned = true;
            }
            RecoveryImage.ValidateRaw(output, true);
            var hash = streamedHash ?? "";
            if (manifest is { } value && !string.Equals(value.GetProperty("image").GetProperty("sha256").GetString(), hash, StringComparison.Ordinal))
                throw new IOException("镜像哈希不匹配。 / Image hash does not match manifest.");
            var prepared = RecoveryImage.IsPrepared(output);
            if (manifest is { } m && m.GetProperty("layout").GetString() != (prepared ? "steamos-ab" : "steamos-recovery"))
                throw new IOException("Image layout differs from manifest.");
            log($"Imported {(prepared ? "A/B image" : "recovery image")}; SHA256={(hash.Length == 0 ? "not-recorded" : hash)}\n");
            return new(output, prepared, hash, manifest);
        }
        catch
        {
            if (outputOwned) ImageImportStreams.RemoveOwned(output);
            if (manifestOwned) ImageImportStreams.RemoveOwned(manifestFile);
            throw;
        }
    }

    internal static async Task<string> ExportAsync(string image, string destination, object plan, CancellationToken token)
    {
        token.ThrowIfCancellationRequested();
        if (plan is JsonElement metadata && metadata.ValueKind == JsonValueKind.Object
            && (metadata.TryGetProperty("ssd_repair", out _) || metadata.TryGetProperty("slot_b", out var second)
                && second.ValueKind == JsonValueKind.Object && second.TryGetProperty("ssd_repair", out _)))
            throw new IOException("This image contains destination-bound SSD records; prepare again from an unbound original system source.");
        if (File.Exists(destination) || File.Exists(destination + ".partial")) throw new IOException("Export destination already exists.");
        bool prepared;
        try { RecoveryImage.ValidateRaw(image, true); prepared = RecoveryImage.IsPrepared(image); }
        catch (IOException) { using var owned = new PreparedDiskImage(image); prepared = true; }
        using var rawSource = prepared ? null : File.OpenRead(image);
        using Stream source = prepared ? new BoilerExportStream(image) : RawImageStaging.SparseRead(rawSource!, token);
        var hash = Convert.ToHexString(await SHA256.HashDataAsync(source, token)).ToLowerInvariant();
        source.Position = 0;
        var manifest = new { schema_version = 1, kind = "ImageManifest", id = "image:steamos", version = "0.1.0", architecture = "x86_64", layout = prepared ? "steamos-ab" : "steamos-recovery",
            image = new { path = "system.img", size = source.Length, sha256 = hash }, install_plan = plan };
        var validation = System.IO.Path.Combine(InstallationController.Work, "export-manifest-" + Guid.NewGuid().ToString("N") + ".json");
        await File.WriteAllTextAsync(validation, JsonSerializer.Serialize(manifest), token);
        try { await BoilerProtocol.RunAsync(["validate", validation], token); }
        finally { File.Delete(validation); }
        var partial = destination + ".partial";
        var partialOwned = false;
        try
        {
            using (var file = new FileStream(partial, FileMode.CreateNew))
            {
                partialOwned = true;
                using var archive = new ZipArchive(file, ZipArchiveMode.Create);
                using (var entry = archive.CreateEntry("system.img", CompressionLevel.Fastest).Open()) await source.CopyToAsync(entry, token);
                using (var entry = archive.CreateEntry("image-manifest.json").Open()) await JsonSerializer.SerializeAsync(entry, manifest, cancellationToken: token);
            }
            token.ThrowIfCancellationRequested();
            File.Move(partial, destination);
            return destination;
        }
        catch { if (partialOwned) File.Delete(partial); throw; }
    }
}
