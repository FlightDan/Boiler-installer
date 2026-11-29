using System.Buffers.Binary;
using System.ComponentModel;
using System.IO;
using System.Runtime.InteropServices;
using System.Text;
using System.Text.Json;
using Microsoft.Win32.SafeHandles;

namespace OxpInstaller;

public static class FirmwareBoot
{
    private const string Global="{8BE4DF61-93CA-11D2-AA0D-00E098032B8C}";
    [DllImport("kernel32.dll",SetLastError=true)]private static extern bool GetFirmwareType(out uint type);
    [DllImport("kernel32.dll",CharSet=CharSet.Unicode,SetLastError=true)]private static extern uint GetFirmwareEnvironmentVariableEx(string name,string guid,byte[] data,uint size,out uint attributes);
    [DllImport("kernel32.dll",CharSet=CharSet.Unicode,SetLastError=true)]private static extern bool SetFirmwareEnvironmentVariableEx(string name,string guid,byte[] data,uint size,uint attributes);
    [DllImport("kernel32.dll")]private static extern IntPtr GetCurrentProcess();
    [DllImport("advapi32.dll",SetLastError=true)]private static extern bool OpenProcessToken(IntPtr process,uint access,out SafeFileHandle token);
    [DllImport("advapi32.dll",CharSet=CharSet.Unicode,SetLastError=true)]private static extern bool LookupPrivilegeValue(string? system,string name,out long luid);
    [StructLayout(LayoutKind.Sequential,Pack=4)]private struct Privileges{public uint Count;public long Luid;public uint Attributes;}
    [DllImport("advapi32.dll",SetLastError=true)]private static extern bool AdjustTokenPrivileges(SafeFileHandle token,bool disable,ref Privileges state,uint size,IntPtr previous,IntPtr returned);
    private static void Enable()
    {
        if(!OpenProcessToken(GetCurrentProcess(),0x28,out var token))throw new Win32Exception(Marshal.GetLastWin32Error());
        using(token){if(!LookupPrivilegeValue(null,"SeSystemEnvironmentPrivilege",out var luid))throw new Win32Exception(Marshal.GetLastWin32Error());
            var value=new Privileges{Count=1,Luid=luid,Attributes=2};
            if(!AdjustTokenPrivileges(token,false,ref value,0,IntPtr.Zero,IntPtr.Zero)||Marshal.GetLastWin32Error()!=0)throw new Win32Exception(Marshal.GetLastWin32Error());}
    }
    private static (byte[] Data,uint Attributes)? Read(string name)
    {
        var buffer=new byte[65536];var length=GetFirmwareEnvironmentVariableEx(name,Global,buffer,(uint)buffer.Length,out var attributes);
        if(length==0){var error=Marshal.GetLastWin32Error();if(error==203)return null;throw new Win32Exception(error,"Read firmware "+name);}
        return(buffer[..checked((int)length)],attributes);
    }
    private static void Write(string name,byte[] data,uint attributes)
    {if(!SetFirmwareEnvironmentVariableEx(name,Global,data,(uint)data.Length,attributes))throw new Win32Exception(Marshal.GetLastWin32Error(),"Write firmware "+name);}
    internal static void RequireSecureBootDisabled(byte[]? state)
    {
        if (state == null || state.Length != 1 || state[0] > 1)
            throw new IOException("无法确认安全启动已关闭，请以管理员身份重新检测。 / Could not verify that Secure Boot is disabled. Run as administrator and check again.");
        if (state[0] != 0)
            throw new IOException("检测到安全启动仍已开启。请在 BIOS / UEFI 中关闭 Secure Boot，返回 Windows 后重新检测；现在无法继续安装。 / Secure Boot is still enabled. Disable it in BIOS / UEFI, return to Windows and check again before continuing.");
    }
    public static void RequireSecureBootDisabled()
    {
        if(!GetFirmwareType(out var type)||type!=2)throw new IOException("需要 Windows 以 UEFI 启动才能确认安全启动状态。 / Start Windows in UEFI mode to verify Secure Boot.");
        Enable();var secure=Read("SecureBoot");
        RequireSecureBootDisabled(secure?.Data);
    }
    internal const uint NonVolatileRuntimeAttributes = 7;

    private static bool SameVariable((byte[] Data, uint Attributes)? actual, byte[] expectedData, uint expectedAttributes)
        => actual is { } value && value.Attributes == expectedAttributes && value.Data.SequenceEqual(expectedData);

    public static void RequireSupported()
    {
        RequireSecureBootDisabled();
        var order = Read("BootOrder");
        if (order == null || order.Value.Data.Length % 2 != 0
            || (order.Value.Attributes & NonVolatileRuntimeAttributes) != NonVolatileRuntimeAttributes)
            throw new IOException("Cannot read firmware boot order.");
    }

    internal static Task WithWindowsBootNextAsync(Func<Task> selectWindows, Func<Task> restart)
    {
        if (!GetFirmwareType(out var type) || type != 2)
            throw new IOException(InstallerI18n.L("无法定位 Windows UEFI 启动项。请手动重启到 Windows。",
                "Could not select the Windows UEFI boot entry. Restart into Windows manually."));
        Enable();
        return WithWindowsBootNextAsync(() => Read("BootNext")?.Data, () => Write("BootNext", [], 7), selectWindows, restart);
    }

    internal static async Task WithWindowsBootNextAsync(Func<byte[]?> read, Action clear, Func<Task> selectWindows, Func<Task> restart)
    {
        if (read() != null)
            throw new IOException(InstallerI18n.L("固件已有一次性启动项。请手动重启并选择 Windows。",
                "Firmware already has a one-time boot entry. Restart manually and select Windows."));
        try { await selectWindows(); }
        catch (Exception error)
        {
            if (read() != null)
                throw new IOException(error.Message + "\n" + InstallerI18n.L("设置失败后检测到一次性启动项，请核对后再重启。",
                    "A one-time boot entry appeared after the command failed. Check it before restarting."), error);
            throw;
        }
        var selected = read();
        if (selected is not { Length: 2 }) throw new IOException("Windows Boot Manager was not set as the next firmware boot entry.");
        try { await restart(); }
        catch (Exception error)
        {
            try
            {
                if (read() is not { } current || !current.SequenceEqual(selected)) throw new IOException("The one-time firmware boot entry changed.");
                clear();
                if (read() != null) throw new IOException("Could not clear the one-time Windows boot entry.");
            }
            catch (Exception rollback) { throw new IOException(error.Message + "\n" + rollback.Message, new AggregateException(error, rollback)); }
            throw;
        }
    }

    public static byte[] LoadOption(PreparedPartition esp)
    {
        if(esp.Type!=Guid.Parse("c12a7328-f81f-11d2-ba4b-00a0c93ec93b")||esp.Id==Guid.Empty||esp.Offset%512!=0||esp.Size%512!=0||esp.Number<1)throw new IOException("Invalid EFI partition.");
        var description=Encoding.Unicode.GetBytes("SteamOS (OXP3)\0");
        var file=Encoding.Unicode.GetBytes("\\EFI\\BOOT\\BOOTX64.EFI\0");
        var path=new byte[42+4+file.Length+4];path[0]=4;path[1]=1;BinaryPrimitives.WriteUInt16LittleEndian(path.AsSpan(2),42);
        BinaryPrimitives.WriteUInt32LittleEndian(path.AsSpan(4),(uint)esp.Number);
        BinaryPrimitives.WriteUInt64LittleEndian(path.AsSpan(8),(ulong)(esp.Offset/512));BinaryPrimitives.WriteUInt64LittleEndian(path.AsSpan(16),(ulong)(esp.Size/512));
        esp.Id.TryWriteBytes(path.AsSpan(24,16));path[40]=2;path[41]=2;
        path[42]=4;path[43]=4;BinaryPrimitives.WriteUInt16LittleEndian(path.AsSpan(44),(ushort)(4+file.Length));file.CopyTo(path,46);
        path[^4]=0x7f;path[^3]=0xff;path[^2]=4;
        var result=new byte[6+description.Length+path.Length];BinaryPrimitives.WriteUInt32LittleEndian(result,1);BinaryPrimitives.WriteUInt16LittleEndian(result.AsSpan(4),(ushort)path.Length);
        description.CopyTo(result,6);path.CopyTo(result,6+description.Length);return result;
    }
    internal static byte[] RegistrationOrder(byte[] original, ushort chosen, bool makeDefault)
    {
        if (original.Length % 2 != 0 || original.Length > 65532) throw new IOException("Invalid firmware boot order.");
        var after = new byte[original.Length + 2];
        original.CopyTo(after, makeDefault ? 2 : 0);
        BinaryPrimitives.WriteUInt16LittleEndian(after.AsSpan(makeDefault ? 0 : original.Length), chosen);
        return after;
    }
    public static void Register(PreparedPartition esp,string directory,bool makeDefault = false)
    {
        RequireSupported();
        RegisterCore(esp, directory, makeDefault, Read, Write);
    }
    // Dependency injection keeps registration/rollback checks away from real firmware.
    internal static void RegisterCore(PreparedPartition esp, string directory, bool makeDefault,
        Func<string, (byte[] Data, uint Attributes)?> read, Action<string, byte[], uint> write)
    {
        var order=read("BootOrder") ?? throw new IOException("Cannot read firmware boot order.");var entry=LoadOption(esp);
        if (order.Data.Length % 2 != 0) throw new IOException("Invalid firmware boot order.");
        var backupPath = Path.Combine(directory, "firmware-before.json");
        var resultPath = Path.Combine(directory, "firmware-result.json");
        MediaSource.Ordinary(backupPath, InstallationController.Work, false);
        MediaSource.Ordinary(resultPath, InstallationController.Work, false);
        if (File.Exists(resultPath)) throw new IOException("Firmware registration already has a result; review it before recovery.");
        if (File.Exists(backupPath))
        {
            // Physical installation/recovery holds the session and disk leases.
            // Retry only a proven clean rollback, preserving the complete prior
            // receipt. Partial or externally changed firmware needs manual review.
            try
            {
                using var priorFile = new FileStream(backupPath, FileMode.Open, FileAccess.Read, FileShare.Read);
                if (priorFile.Length <= 0 || priorFile.Length > 256 * 1024) throw new IOException("Invalid previous firmware receipt size.");
                using var prior = JsonDocument.Parse(priorFile);
                var value = prior.RootElement;
                var previousName = value.GetProperty("name").GetString();
                if (previousName == null || !System.Text.RegularExpressions.Regex.IsMatch(previousName, "^Boot6[0-9A-F]{3}$"))
                    throw new IOException("Invalid previous firmware entry name.");
                var previousNumber = Convert.ToUInt16(previousName[4..], 16);
                var original = Convert.FromBase64String(value.GetProperty("originalBootOrder").GetString()!);
                var previousEntry = Convert.FromBase64String(value.GetProperty("entry").GetString()!);
                var previousAfter = Convert.FromBase64String(value.GetProperty("newBootOrder").GetString()!);
                if (value.GetProperty("makeDefault").GetBoolean() != makeDefault || !previousEntry.SequenceEqual(entry)
                    || value.GetProperty("attributes").GetUInt32() != order.Attributes || !original.SequenceEqual(order.Data)
                    || !previousAfter.SequenceEqual(RegistrationOrder(original, previousNumber, makeDefault)) || read(previousName) != null)
                    throw new IOException("Previous firmware registration was not cleanly rolled back or its reviewed plan changed.");
            }
            catch (Exception error) when (error is JsonException or KeyNotFoundException or InvalidOperationException or FormatException or ArgumentException or OverflowException)
            { throw new IOException("Invalid previous firmware receipt; review it before recovery.", error); }
            var archived = Path.Combine(directory, "firmware-before.retry-" + Guid.NewGuid().ToString("N") + ".json");
            MediaSource.Ordinary(archived, InstallationController.Work, false);
            File.Move(backupPath, archived, false);
        }
        if ((order.Attributes & NonVolatileRuntimeAttributes) != NonVolatileRuntimeAttributes)
            throw new IOException("Firmware boot order is not non-volatile.");
        var ordered=Enumerable.Range(0,order.Data.Length/2).Select(i=>BinaryPrimitives.ReadUInt16LittleEndian(order.Data.AsSpan(i*2,2))).ToHashSet();
        ushort chosen=0;
        for(ushort i=0x6000;i<0x7000;i++){if(!ordered.Contains(i) && read("Boot"+i.ToString("X4"))==null){chosen=i;break;}}
        if(chosen==0)throw new IOException("No unused firmware entry available.");
        var name="Boot"+chosen.ToString("X4");var after=RegistrationOrder(order.Data,chosen,makeDefault);
        using(var backup=new FileStream(backupPath,FileMode.CreateNew,FileAccess.Write,FileShare.Read))
        {JsonSerializer.Serialize(backup,new {name,originalBootOrder=Convert.ToBase64String(order.Data),attributes=order.Attributes,entry=Convert.ToBase64String(entry),newBootOrder=Convert.ToBase64String(after),makeDefault});backup.Flush(true);}
        if(!SameVariable(read("BootOrder"),order.Data,order.Attributes)||read(name)!=null)throw new IOException("Firmware changed before registration.");
        try
        {
            write(name,entry,NonVolatileRuntimeAttributes);
            if(!SameVariable(read(name),entry,NonVolatileRuntimeAttributes))throw new IOException("Firmware entry readback differs.");
            if(!SameVariable(read("BootOrder"),order.Data,order.Attributes))throw new IOException("Boot order changed during registration.");
            write("BootOrder",after,order.Attributes);
            if(!SameVariable(read("BootOrder"),after,order.Attributes))throw new IOException("Firmware boot order readback differs.");
            if(!SameVariable(read(name),entry,NonVolatileRuntimeAttributes))throw new IOException("Firmware entry missing or changed after updating boot order.");
        }
        catch(Exception error)
        {
            try
            {
                if(SameVariable(read("BootOrder"),after,order.Attributes))write("BootOrder",order.Data,order.Attributes);
                if(SameVariable(read("BootOrder"),order.Data,order.Attributes) && read(name) is { } leftover)
                {
                    write(name,[],leftover.Attributes==0?NonVolatileRuntimeAttributes:leftover.Attributes);
                    if(read(name)!=null)throw new IOException("Could not remove incomplete firmware boot entry "+name+".");
                }
            }
            catch(Exception rollback)
            {
                throw new IOException(error.Message+" Firmware rollback failed: "+rollback.Message,new AggregateException(error,rollback));
            }
            throw;
        }
        using var result=new FileStream(resultPath,FileMode.CreateNew,FileAccess.Write,FileShare.Read);
        JsonSerializer.Serialize(result,new {status="registered",name,defaultPreserved=!makeDefault,makeDefault,path="\\EFI\\BOOT\\BOOTX64.EFI"});
        result.Flush(true);
    }

    internal sealed record RestartVerification(bool Proceed, bool Rebound, string Name, int OldSlot, int NewSlot);

    internal static int LoadOptionPartitionNumber(ReadOnlySpan<byte> option)
    {
        if (option.Length < 54) throw new IOException("Invalid SteamOS firmware boot option length.");
        var pathLength = BinaryPrimitives.ReadUInt16LittleEndian(option.Slice(4, 2));
        var start = option.Length - pathLength;
        if (start < 6 || pathLength < 46 || option[start] != 4 || option[start + 1] != 1
            || BinaryPrimitives.ReadUInt16LittleEndian(option.Slice(start + 2, 2)) != 42)
            throw new IOException("Invalid SteamOS firmware device path.");
        var number = BinaryPrimitives.ReadUInt32LittleEndian(option.Slice(start + 4, 4));
        if (number is < 1 or > 128) throw new IOException("Invalid SteamOS firmware GPT slot ordinal.");
        return (int)number;
    }

    internal static RestartVerification VerifyBeforeRestart(string? deployment, bool makeDefault, Func<string, int, int, bool> confirmSlotRebind)
    {
        if (string.IsNullOrWhiteSpace(deployment))
            throw new IOException(InstallerI18n.L("缺少部署记录，无法在重启前核验固件启动项。", "Deployment receipt is missing; cannot verify firmware boot entry before restarting."));
        var directory = Path.GetFullPath(deployment);
        var statePath = Path.Combine(directory, "physical-state.json");
        MediaSource.Ordinary(statePath, InstallationController.Work);
        if (new FileInfo(statePath).Length > 1024 * 1024) throw new IOException("Oversized physical deployment journal.");
        var state = JsonSerializer.Deserialize<PhysicalRecoveryState>(File.ReadAllText(statePath), new JsonSerializerOptions { PropertyNameCaseInsensitive = true })
            ?? throw new IOException("Missing physical deployment journal.");
        if (state.Phase != "written-awaiting-device-boot" || state.Plan.Kind != InstallationTargetKind.InternalShared || state.Plan.MakeDefaultBoot != makeDefault)
            throw new IOException("Physical deployment journal does not match the completed internal installation.");
        RequireSupported();
        PhysicalGpt liveGpt;
        PreparedPartition liveEsp;
        try
        {
            liveGpt = PhysicalGpt.ReadDisk(state.Device.Number, state.Device, state.Plan.DiskId);
            liveGpt.RequirePreserved(state.Plan.Preserved);
            foreach (var added in state.Plan.Added) _ = liveGpt.ForFirmware(added);
            liveEsp = liveGpt.ForFirmware(state.Plan.Added.Single(p => p.Name == "esp"));
        }
        catch (Exception error)
        {
            throw new IOException(InstallerI18n.L(
                "检测到安装完成后目标磁盘或分区已发生非预期变化，已取消重启：",
                "The target disk or SteamOS/preserved partitions changed unexpectedly after installation; restart cancelled: ") + error.Message, error);
        }
        return VerifyOrRebindEntryCore(directory, makeDefault, liveEsp, Read, Write, confirmSlotRebind);
    }

    internal static RestartVerification VerifyOrRebindEntryCore(string directory, bool makeDefault, PreparedPartition liveEsp,
        Func<string, (byte[] Data, uint Attributes)?> read, Action<string, byte[], uint> write, Func<string, int, int, bool> confirmSlotRebind)
    {
        var backupPath = Path.Combine(directory, "firmware-before.json");
        var resultPath = Path.Combine(directory, "firmware-result.json");
        MediaSource.Ordinary(backupPath, InstallationController.Work);
        MediaSource.Ordinary(resultPath, InstallationController.Work);
        string name;
        ushort chosen;
        byte[] savedEntry, originalBootOrder, recordedNewBootOrder;
        uint recordedAttributes;
        try
        {
            using var resultDoc = JsonDocument.Parse(File.ReadAllText(resultPath));
            using var backupDoc = JsonDocument.Parse(File.ReadAllText(backupPath));
            var resultRoot = resultDoc.RootElement;
            var backupRoot = backupDoc.RootElement;
            name = resultRoot.GetProperty("name").GetString() ?? "";
            if (resultRoot.GetProperty("status").GetString() != "registered"
                || !System.Text.RegularExpressions.Regex.IsMatch(name, "^Boot6[0-9A-F]{3}$")
                || backupRoot.GetProperty("name").GetString() != name
                || resultRoot.GetProperty("makeDefault").GetBoolean() != makeDefault
                || backupRoot.GetProperty("makeDefault").GetBoolean() != makeDefault)
                throw new IOException("Inconsistent firmware registration receipt.");
            chosen = Convert.ToUInt16(name[4..], 16);
            savedEntry = Convert.FromBase64String(backupRoot.GetProperty("entry").GetString()!);
            originalBootOrder = Convert.FromBase64String(backupRoot.GetProperty("originalBootOrder").GetString()!);
            recordedNewBootOrder = Convert.FromBase64String(backupRoot.GetProperty("newBootOrder").GetString()!);
            recordedAttributes = backupRoot.GetProperty("attributes").GetUInt32();
        }
        catch (Exception error) when (error is JsonException or KeyNotFoundException or InvalidOperationException or FormatException or OverflowException)
        {
            throw new IOException("Invalid firmware registration receipt.", error);
        }
        var savedSlot = LoadOptionPartitionNumber(savedEntry);
        if (!LoadOption(liveEsp with { Number = savedSlot }).SequenceEqual(savedEntry))
            throw new IOException("Saved firmware receipt does not match the installed SteamOS EFI partition.");
        var order = read("BootOrder") ?? throw new IOException(InstallerI18n.L("无法读取固件启动顺序（BootOrder），已取消重启。", "Cannot read firmware BootOrder; restart cancelled."));
        if (order.Data.Length % 2 != 0 || (order.Attributes & NonVolatileRuntimeAttributes) != NonVolatileRuntimeAttributes)
            throw new IOException(InstallerI18n.L("固件启动顺序（BootOrder）格式或持久化属性异常，已取消重启。", "Firmware BootOrder is malformed or not non-volatile; restart cancelled."));
        var ordered = Enumerable.Range(0, order.Data.Length / 2)
            .Select(i => BinaryPrimitives.ReadUInt16LittleEndian(order.Data.AsSpan(i * 2, 2))).ToArray();
        if (!ordered.Contains(chosen))
            throw new IOException(InstallerI18n.Format(
                $"固件启动顺序中已找不到 SteamOS 启动项 {name}，可能被固件或第三方软件移除，已取消重启。",
                $"SteamOS boot entry {name} is missing from firmware BootOrder; restart cancelled."));
        if (makeDefault && ordered[0] != chosen)
            throw new IOException(InstallerI18n.Format(
                $"固件默认首位启动项已不再是 {name}，已取消直接重启。",
                $"SteamOS boot entry {name} is no longer first in firmware BootOrder; restart cancelled."));
        if (read(name) is not { } currentEntry)
            throw new IOException(InstallerI18n.Format(
                $"固件中未找到已登记的 SteamOS 启动项 {name}，已取消重启。",
                $"Registered SteamOS firmware boot entry {name} is missing in NVRAM; restart cancelled."));
        if (currentEntry.Attributes != NonVolatileRuntimeAttributes)
            throw new IOException(InstallerI18n.Format(
                $"固件启动项 {name} 属性异常（0x{currentEntry.Attributes:X}），重启后无法持久保存，已取消重启。",
                $"Firmware boot entry {name} has non-persistent attributes (0x{currentEntry.Attributes:X}); restart cancelled."));
        var liveEntry = LoadOption(liveEsp);
        if (liveEsp.Number == savedSlot)
        {
            if (!currentEntry.Data.SequenceEqual(liveEntry))
                throw new IOException(InstallerI18n.Format(
                    $"固件启动项 {name} 内容已被外部修改，已取消重启。",
                    $"Firmware boot entry {name} contents changed externally; restart cancelled."));
            return new(true, false, name, savedSlot, liveEsp.Number);
        }
        if (!currentEntry.Data.SequenceEqual(savedEntry))
            throw new IOException(InstallerI18n.Format(
                $"磁盘 GPT 槽位（{savedSlot} → {liveEsp.Number}）与固件启动项 {name} 均已变化，无法确认归属，已取消重启。",
                $"Both disk GPT slot ({savedSlot} -> {liveEsp.Number}) and firmware boot entry {name} changed; ownership cannot be verified, restart cancelled."));
        if (!confirmSlotRebind(name, savedSlot, liveEsp.Number))
            return new(false, false, name, savedSlot, liveEsp.Number);
        var rebindReceipt = Path.Combine(directory, "firmware-rebind-" + Guid.NewGuid().ToString("N") + ".json");
        MediaSource.Ordinary(rebindReceipt, InstallationController.Work, false);
        using (var receipt = new FileStream(rebindReceipt, FileMode.CreateNew, FileAccess.Write, FileShare.Read))
        {
            JsonSerializer.Serialize(receipt, new
            {
                utc = DateTime.UtcNow,
                name,
                oldSlot = savedSlot,
                newSlot = liveEsp.Number,
                previousEntry = Convert.ToBase64String(savedEntry),
                updatedEntry = Convert.ToBase64String(liveEntry),
                bootOrder = Convert.ToBase64String(order.Data),
                attributes = order.Attributes
            });
            receipt.Flush(true);
        }
        if (!SameVariable(read(name), savedEntry, NonVolatileRuntimeAttributes)
            || !SameVariable(read("BootOrder"), order.Data, order.Attributes))
            throw new IOException("Firmware changed before updating SteamOS GPT slot.");
        try
        {
            write(name, liveEntry, NonVolatileRuntimeAttributes);
            if (!SameVariable(read(name), liveEntry, NonVolatileRuntimeAttributes))
                throw new IOException("Firmware entry readback differs after GPT slot update.");
            if (!SameVariable(read("BootOrder"), order.Data, order.Attributes))
                throw new IOException("Firmware boot order changed during GPT slot update.");
        }
        catch (Exception error)
        {
            try
            {
                if (SameVariable(read("BootOrder"), order.Data, order.Attributes)
                    && !SameVariable(read(name), savedEntry, NonVolatileRuntimeAttributes))
                {
                    write(name, savedEntry, NonVolatileRuntimeAttributes);
                    if (!SameVariable(read(name), savedEntry, NonVolatileRuntimeAttributes))
                        throw new IOException("Could not restore previous firmware boot entry " + name + ".");
                }
            }
            catch (Exception rollback)
            {
                throw new IOException(error.Message + " Firmware rollback failed: " + rollback.Message, new AggregateException(error, rollback));
            }
            throw;
        }
        var archived = Path.Combine(directory, "firmware-before.rebind-" + Guid.NewGuid().ToString("N") + ".json");
        var tempBackup = backupPath + ".tmp";
        MediaSource.Ordinary(archived, InstallationController.Work, false);
        MediaSource.Ordinary(tempBackup, InstallationController.Work, false);
        File.Copy(backupPath, archived, false);
        using (var updated = new FileStream(tempBackup, FileMode.Create, FileAccess.Write, FileShare.None))
        {
            JsonSerializer.Serialize(updated, new
            {
                name,
                originalBootOrder = Convert.ToBase64String(originalBootOrder),
                attributes = recordedAttributes,
                entry = Convert.ToBase64String(liveEntry),
                newBootOrder = Convert.ToBase64String(recordedNewBootOrder),
                makeDefault
            });
            updated.Flush(true);
        }
        File.Move(tempBackup, backupPath, true);
        return new(true, true, name, savedSlot, liveEsp.Number);
    }
}
