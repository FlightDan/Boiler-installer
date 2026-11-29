using System.IO;
using System.Security.Cryptography;

namespace OxpInstaller;

internal sealed class SourceSnapshot(string path, string sha256, FileStream? lease = null) : IDisposable
{
    internal string Path { get; } = path;
    internal string Sha256 { get; } = sha256;
    internal bool HasLease => lease != null;
    public void Dispose() => lease?.Dispose();

    internal static async Task<SourceSnapshot> MoveVerifiedAsync(string source, string destination, long length, string expected, CancellationToken token)
    {
        File.Move(source, destination);
        OfficialSystem.CleanupStagedSnapshot(source);
        return await VerifyOwnedAsync(destination, length, expected, token);
    }

    internal static async Task<SourceSnapshot> VerifyOwnedAsync(string path, long length, string expected, CancellationToken token)
    {
        try { return await VerifyAsync(path, length, expected, token); }
        catch { ImageImportStreams.RemoveOwned(path); throw; }
    }

    internal static async Task<SourceSnapshot> VerifyAsync(string path, long length, string expected, CancellationToken token)
    {
        var file = new FileStream(path, FileMode.Open, FileAccess.Read, FileShare.Read, 1024 * 1024, FileOptions.SequentialScan);
        try
        {
            if (file.Length != length) throw new IOException("Staged source size differs from the reviewed source.");
            using var input = RawImageStaging.SparseRead(file, token);
            var digest = Convert.ToHexString(await SHA256.HashDataAsync(input, token)).ToLowerInvariant();
            if (digest != expected) throw new IOException("Staged source differs from the reviewed source.");
            return new SourceSnapshot(path, digest, file);
        }
        catch { file.Dispose(); throw; }
    }
}

internal sealed record SourceFileDigest(string Path, long Length, long LastWriteUtcTicks, string Sha256)
{
    internal static Task<SourceFileDigest> ComputeAsync(string path, CancellationToken token) => Task.Run(async () =>
    {
        token.ThrowIfCancellationRequested();
        path = InputDiscovery.SafePath(path);
        var stamp = new FileInfo(path); var length = stamp.Length; var ticks = stamp.LastWriteTimeUtc.Ticks;
        using var source = new FileStream(path, FileMode.Open, FileAccess.Read, FileShare.Read, 1024 * 1024,
            FileOptions.SequentialScan);
        if (length == 0 || source.Length != length) throw new IOException("The source file is empty or changed before reading.");
        using var input = RawImageStaging.SparseRead(source, token);
        using var sha256 = IncrementalHash.CreateHash(HashAlgorithmName.SHA256);
        var buffer = new byte[1024 * 1024];
        int count;
        while ((count = await input.ReadAsync(buffer, token)) != 0)
            sha256.AppendData(buffer, 0, count);
        token.ThrowIfCancellationRequested();
        stamp.Refresh();
        if (input.Position != length || source.Length != length || !stamp.Exists || stamp.Length != length || stamp.LastWriteTimeUtc.Ticks != ticks)
            throw new IOException(PartitionInventory.L("镜像在校验时改变，请重新选择。", "The image changed during verification. Select it again."));
        return new SourceFileDigest(path, length, ticks, Convert.ToHexString(sha256.GetHashAndReset()).ToLowerInvariant());
    }, token);
}
