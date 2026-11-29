using System.IO;
using System.Windows;

namespace OxpInstaller;

public partial class MainWindow
{
    internal static string BootResultGuidance(InstallationSession state)
    {
        var guidance = state.Kind == InstallationTargetKind.InternalShared && state.MakeDefaultBoot
        ? PartitionInventory.L("已将 SteamOS (OXP3) 设为固件默认启动项。重启后进入启动管理器；如安装了 rEFInd，请在菜单选择系统。进入 Windows 时如要求 BitLocker 恢复密钥，请使用安装前保存的密钥。验证 Windows 正常启动后恢复 BitLocker 保护。", "SteamOS (OXP3) is now the default firmware boot entry. Restart to open the boot manager; if rEFInd is installed, select a system in its menu. Use your saved recovery key if Windows requests BitLocker recovery. Resume BitLocker protection after verifying Windows boots successfully.")
        : PartitionInventory.L("固件默认启动顺序未改变，重启可能仍进入 Windows。请在设备 UEFI 启动菜单中选择 SteamOS (OXP3) 或外部安装盘。Windows 可能要求 BitLocker 恢复密钥；验证正常启动后恢复保护。", "The firmware boot order is unchanged and restart may still boot Windows. Select SteamOS (OXP3) or the external installation disk in the UEFI boot menu. Windows may request the BitLocker recovery key; resume protection after successful boot verification.");
        if (state.Kind == InstallationTargetKind.InternalShared)
            guidance += "\n" + PartitionInventory.L("首次重启进入 SteamOS 前，请勿在磁盘管理中新建、删除或调整同盘分区（Windows 重排 GPT 槽位会使已登记的固件启动项失效）。", "Before booting SteamOS for the first time, do not create, delete or resize partitions on this disk in Disk Management (Windows GPT slot reordering invalidates the registered firmware boot entry).");
        if (state.DesktopRebootScript != null)
            guidance += "\n" + PartitionInventory.L("已创建桌面重启脚本：", "Desktop restart script created: ") + state.DesktopRebootScript;
        if (state.DesktopRebootWarning != null)
            guidance += "\n" + PartitionInventory.L("系统写入已完成，但桌面重启脚本未创建：", "System writing completed, but the desktop restart script could not be created: ") + state.DesktopRebootWarning;
        return guidance;
    }
    private async void RestartToSteamOS(object sender, RoutedEventArgs e)
    {
        if (operation != null || DownloadsBusy || session is not { Physical: true, Status: "awaiting-device-boot" or "complete" }) return;
        var defaultBoot = session.Kind == InstallationTargetKind.InternalShared && session.MakeDefaultBoot;
        if (MessageBox.Show(this,
            defaultBoot ? PartitionInventory.L("已设置默认启动项。请先保存其他程序中的工作；重启后进入 SteamOS / rEFInd。现在重启？", "The default boot entry is set. Save your work first; restart will boot SteamOS / rEFInd. Restart now?")
                : PartitionInventory.L("即将重启当前电脑并进入固件设置。请先保存其他程序中的工作，然后在启动菜单中选择 SteamOS 或安装目标设备。现在重启？", "This PC will restart into firmware settings. Save your work first, then select SteamOS or the installation device in the boot menu. Restart now?"),
            PartitionInventory.L("重启到 SteamOS", "Restart to SteamOS"), MessageBoxButton.OKCancel, MessageBoxImage.Question,
            MessageBoxResult.Cancel) != MessageBoxResult.OK) return;
        RestartButton.IsEnabled = false;
        operation = new CancellationTokenSource();
        string? restartLog = null;
        try
        {
            var directory = InstallationController.SessionDirectory(session);
            MediaSource.Ordinary(directory, InstallationController.Work, false);
            if (session.Kind == InstallationTargetKind.InternalShared)
            {
                var currentSession = session;
                var check = await Task.Run(() => FirmwareBoot.VerifyBeforeRestart(currentSession.Deployment, currentSession.MakeDefaultBoot,
                    (entryName, oldSlot, newSlot) => Dispatcher.Invoke(() => MessageBox.Show(this,
                        InstallerI18n.Format(
                            $"检测到安装完成后同盘分区表顺序发生了变化（SteamOS EFI 分区的 GPT 槽位由 {oldSlot} 变为 {newSlot}，常见于重启前新建分区并分配盘符）。\n\n已核实全部 8 个 SteamOS 分区与原有保留分区完好无损。若不更新固件启动项，主板 BIOS 可能无法显示或引导 SteamOS。\n\n是否现在将固件启动项 {entryName} 及桌面重启脚本同步更新为槽位 {newSlot} 并继续重启？",
                            $"The GPT partition slot order on this disk changed after installation (the SteamOS EFI partition moved from GPT slot {oldSlot} to {newSlot}, which commonly happens when creating a partition and drive letter before restarting).\n\nAll 8 SteamOS partitions and preserved partitions are verified intact. Without updating the firmware boot entry, BIOS may hide or skip SteamOS.\n\nUpdate firmware boot entry {entryName} and the desktop restart script to GPT slot {newSlot} and restart now?"),
                        PartitionInventory.L("更新 SteamOS 启动项槽位", "Update SteamOS boot entry slot"),
                        MessageBoxButton.OKCancel, MessageBoxImage.Warning, MessageBoxResult.Cancel) == MessageBoxResult.OK)));
                if (!check.Proceed) return;
                if (check.Rebound)
                {
                    Log($"FIRMWARE_BOOT_REBOUND={check.Name}:{check.OldSlot}->{check.NewSlot}{Environment.NewLine}");
                    var desktop = await Task.Run(() => SteamOSDesktop.Install(currentSession.Kind, currentSession.Deployment!, Log,
                        currentSession.Options?.InstallerLanguage ?? InstallerI18n.Language));
                    session = session with
                    {
                        DesktopRebootScript = desktop.Path ?? session.DesktopRebootScript,
                        DesktopRebootWarning = desktop.Warning,
                        UpdatedUtc = DateTime.UtcNow
                    };
                    InstallationController.Save(Path.Combine(directory, "session.json"), session);
                    ShowResult(session);
                }
            }
            if (session.CleanupTemporaryFiles && CleanupTemporaryFiles.IsChecked == true)
            {
                session = await Task.Run(() => InstallationTemporaryFiles.Complete(session, Log));
                if (session.CleanupWarning != null)
                {
                    ValidationMessage.Text = PartitionInventory.L("临时文件未完整清理：", "Temporary file cleanup is incomplete: ") + session.CleanupWarning
                        + "\n" + PartitionInventory.L("请关闭占用文件的程序后重试；也可取消清理选项后重启。", "Close programs using these files and retry, or uncheck cleanup before restarting.");
                    return;
                }
            }
            restartLog = Path.Combine(directory, "restart-" + Guid.NewGuid().ToString("N") + ".jsonl");
            await InstallerRestart.RunAsync(InstallerRestart.StartInfo(defaultBoot), restartLog);
        }
        catch (Exception error)
        {
            ValidationMessage.Text = PartitionInventory.L("写入已完成，但未能重启：", "Writing completed, but restart failed: ") + error.Message;
            if (restartLog != null) ValidationMessage.Text += "\n" + PartitionInventory.L("诊断日志：", "Diagnostic log: ") + restartLog;
        }
        finally { FinishOperation(); }
    }
}
