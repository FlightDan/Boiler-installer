using System.IO;
using System.Reflection;
using System.Security.Cryptography;
using System.Text.Json;
using System.Text.Json.Nodes;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Input;
using System.Windows.Threading;

namespace OxpInstaller;

internal static class BoilerCustomBuildChecks
{
    private static AdaptationCatalog CheckPinnedCatalogDetails(string root)
    {
        var origin = Path.Combine(root, "adaptations");
        var members = new List<object>();
        JsonElement StoreComponent(string name, bool write)
        {
            var path = $"common/{name}/component.json";
            var test = new { version = "1", hardware = "Synthetic", test = "Use fixture", result = "pass" };
            var secondTest = new { version = "1", hardware = "Synthetic", test = "Check a separate behavior", result = "pass" };
            var item = new { id = "resource:" + name, name = new { en = name, zh = name }, category = "hardware",
                description = new { en = "Fixture", zh = "夹具" }, path, installation = new { kind = "source-only" },
                tests = new[] { test, secondTest } };
            var detail = JsonSerializer.SerializeToUtf8Bytes(new { schema_version = 1, kind = "BoilerComponentDescriptor",
                item.id, item.name, item.category, item.description, item.installation,
                tests = new object[] { new { test.version, test.hardware, test.test, test.result, evidence = "Fixture log",
                    limitations = new[] { "Fixture only", "No hardware validation" } }, secondTest },
                applicability = new Dictionary<string, string>(), references = Array.Empty<string>() });
            Store(path, detail, write);
            return JsonSerializer.SerializeToElement(item);
        }
        void Store(string path, byte[] raw, bool write = true)
        {
            members.Add(new { path, size = raw.Length, sha256 = Convert.ToHexString(SHA256.HashData(raw)).ToLowerInvariant() });
            if (!write) return;
            var file = Path.Combine(origin, path);
            Directory.CreateDirectory(Path.GetDirectoryName(file)!);
            File.WriteAllBytes(file, raw);
        }
        var components = new[] { StoreComponent("first", true), StoreComponent("second", false) };
        Store("index.json", JsonSerializer.SerializeToUtf8Bytes(new { schema_version = 1, kind = "BoilerComponentCatalog", components }));
        Store("device.json", [0x7b, 0x7d], false);
        var lockFile = Path.Combine(root, "components/model-catalog/lock.json");
        Directory.CreateDirectory(Path.GetDirectoryName(lockFile)!);
        File.WriteAllBytes(lockFile, JsonSerializer.SerializeToUtf8Bytes(new { schema_version = 2, kind = "ModelCatalogLock",
            source = new { repository = "FlightDan/Boiler-adaptations", subtree = "", commit = new string('a', 40) }, files = members }));
        var catalog = AdaptationCatalog.Load(root) ?? throw new IOException("Missing catalog fixture.");
        if (catalog.Entries.Count != 2 || catalog.Detail(catalog.Entries["resource:first"]).GetProperty("id").GetString() != "resource:first")
            throw new IOException("Catalog enumeration and a single detail must work without other detail files.");
        try { catalog.Detail(catalog.Entries["resource:second"]); }
        catch (IOException) { return catalog; }
        throw new IOException("The missing pinned detail was accepted.");
    }

    internal static InstallerOptionsPanel Options(MainWindow window, bool expandSettings = false)
    {
        var flags = BindingFlags.NonPublic | BindingFlags.Instance;
        if (expandSettings)
        {
            var settings = (Expander)typeof(MainWindow).GetField("customSettings", flags)!.GetValue(window)!;
            settings.IsExpanded = true;
            window.UpdateLayout();
        }
        return (InstallerOptionsPanel)typeof(MainWindow).GetField("optionsPanel", flags)!.GetValue(window)!;
    }

    internal static CheckBox? FindChoice(MainWindow window, string id)
    {
        var flags = BindingFlags.NonPublic | BindingFlags.Instance;
        var search = (TextBox)typeof(MainWindow).GetField("customSearch", flags)!.GetValue(window)!;
        search.Text = id;
        window.UpdateLayout();
        var rows = (StackPanel)typeof(MainWindow).GetField("customRows", flags)!.GetValue(window)!;
        IEnumerable<DependencyObject> Descendants(DependencyObject node)
        {
            foreach (var child in LogicalTreeHelper.GetChildren(node).OfType<DependencyObject>())
            {
                yield return child;
                foreach (var nested in Descendants(child)) yield return nested;
            }
        }
        return Descendants(rows).OfType<CheckBox>().SingleOrDefault(box => box.Tag is string tag && tag == id);
    }

    internal static bool HasVisibleChoice(MainWindow window, string id)
    {
        var flags = BindingFlags.NonPublic | BindingFlags.Instance;
        var search = (TextBox)typeof(MainWindow).GetField("customSearch", flags)!.GetValue(window)!;
        var previous = search.Text;
        try { return FindChoice(window, id)?.IsVisible == true; }
        finally { search.Text = previous; window.UpdateLayout(); }
    }

    internal static async Task<string> RunAsync(bool captureScreenshots = true)
    {
        var originalLanguage = InstallerI18n.Language;
        var captures = new List<string>();
        var visualBlocked = new List<string>();
        var directory = Path.Combine(InstallationController.Work, "work", "custom-build-checks-" + Guid.NewGuid().ToString("N"));
        Directory.CreateDirectory(directory);
        var fixtureCatalog = CheckPinnedCatalogDetails(directory);
        var window = new MainWindow(rehearsal: true) { Width = 1060, Height = 720, WindowState = WindowState.Normal, ShowActivated = false,
            DeviceIndexLoaderForChecks = _ => Task.FromResult(BoilerDeviceChecks.IndexResponse()),
            ModelCatalogLoaderForChecks = _ => Task.FromResult((JsonElement)typeof(BoilerModelCatalogChecks).GetMethod("Catalog", BindingFlags.NonPublic | BindingFlags.Static)!.Invoke(null, new object[] { true })!), DeviceHardwareReaderForChecks = () => null,
            CurrentHardwareReaderForChecks = () => [] };
        var type = typeof(MainWindow);
        object? Call(string name, params object?[] args) => type.GetMethod(name, BindingFlags.NonPublic | BindingFlags.Instance)!.Invoke(window, args);
        T Field<T>(string name) => (T)type.GetField(name, BindingFlags.NonPublic | BindingFlags.Instance)!.GetValue(window)!;
        void Require(bool condition, string name) { if (!condition) throw new InvalidOperationException(name); }
        try
        {
            ((PartitionPicker)window.FindName("PartitionSelector")).AutomaticReadEnabled = false;
            window.Show(); window.BoilerModeForChecks("custom");
            var options = Field<InstallerOptionsPanel>("optionsPanel");
            Call("ChooseGenericInstallation");
            var settings = Field<Expander>("customSettings");
            Require(options.FirmwareNetworkNotice.Parent == (StackPanel)window.FindName("ComponentOptionsHost")
                && options.FirmwareNetworkNotice.Visibility == Visibility.Visible && !settings.IsExpanded,
                "network notice is visible above collapsed settings");
            window.PreviewStep(2);
            var model = Field<ComboBox>("customModel");
            var searchField = Field<TextBox>("customSearch");
            var hardwarePanel = Field<Border>("currentHardwarePanel");
            var selectedOnly = Field<CheckBox>("customSelectedOnlyFilter");
            var tabs = Field<WrapPanel>("customTabs");
            var labels = new[] { PartitionInventory.L("无线", "Wireless"), "CPU", "GPU", PartitionInventory.L("其他硬件", "Other hardware"),
                PartitionInventory.L("插件应用", "Plugins & apps"), PartitionInventory.L("其他修复", "Other repairs") };
            Require(tabs.Children.OfType<Button>().Select(button => (string)button.Content).SequenceEqual(labels)
                && ReferenceEquals(selectedOnly.Parent, Field<Button>("currentHardwareDetectButton").Parent),
                "category-navigation-is-flat-and-selection-filter-is-beside-detection");
            void SelectCategory(int index) => tabs.Children.OfType<Button>().ElementAt(index).RaiseEvent(new RoutedEventArgs(Button.ClickEvent));
            var rows = Field<StackPanel>("customRows");
            HashSet<string> VisibleIds() => rows.Children.OfType<Border>().Select(border => ((StackPanel)border.Child).Children.OfType<Grid>().Single()
                .Children.OfType<CheckBox>().Single().Tag as string ?? "").ToHashSet(StringComparer.Ordinal);
            var adaptations = InstallerOptions.Adaptations;
            var indexedWireless = adaptations?.Entries.Values.Where(entry => entry.Category == "wireless"
                && entry.Installation.Kind == "source-only").Select(entry => entry.Id) ?? [];
            Require(VisibleIds().SetEquals(InstallerOptions.WirelessComponents.Concat(indexedWireless)),
                "wireless-tab-shows-supported-options-and-indexed-source-references");
            var firstCard = (StackPanel)rows.Children.OfType<Border>().First().Child;
            var firstHeader = firstCard.Children.OfType<Grid>().Single();
            var toggle = firstHeader.Children.OfType<Button>().Single();
            var details = firstCard.Children.OfType<TextBlock>().Single();
            var untested = adaptations == null ? PartitionInventory.L("未测试", "Untested") : PartitionInventory.L("暂无记录", "No test records");
            Require(toggle.Content is System.Windows.Shapes.Path && details.Visibility == Visibility.Collapsed && details.Text.Length == 0
                && Equals(firstHeader.Children.OfType<StackPanel>().Single().ToolTip, untested)
                && System.Windows.Automation.AutomationProperties.GetHelpText(toggle) == untested,
                "unverified-wireless-card-uses-a-muted-icon-with-an-accessible-description");
            toggle.RaiseEvent(new RoutedEventArgs(Button.ClickEvent));
            Require(details.Visibility == Visibility.Visible, "chevron-expands-details-in-place");
            toggle.RaiseEvent(new RoutedEventArgs(Button.ClickEvent));
            Require(details.Visibility == Visibility.Collapsed, "chevron-collapses-details-in-place");
            var fixtureEntry = fixtureCatalog.Entries["resource:first"];
            var fixtureRow = Activator.CreateInstance(type.GetNestedType("BuildRow", BindingFlags.NonPublic)!,
                fixtureEntry.Id, fixtureEntry.Name.Display, fixtureEntry.Category, new CheckBox { IsEnabled = false }, null, fixtureEntry)!;
            var fixtureCard = (StackPanel)((Border)Call("CreateCustomBuildCard", fixtureRow, fixtureCatalog)!).Child;
            var fixtureDetails = fixtureCard.Children.OfType<TextBlock>().Single();
            Require(fixtureDetails.Text.Length == 0, "test-limitations-are-not-loaded-into-the-collapsed-card");
            fixtureCard.Children.OfType<Grid>().Single().Children.OfType<Button>().Single().RaiseEvent(new RoutedEventArgs(Button.ClickEvent));
            var fixtureText = "Use fixture · pass · Synthetic · 1\nFixture log\n"
                + PartitionInventory.L("测试限制：", "Test limitations: ") + "Fixture only\nNo hardware validation\n"
                + "Check a separate behavior · pass · Synthetic · 1";
            Require(fixtureDetails.Visibility == Visibility.Visible && fixtureDetails.Text.Contains(fixtureText, StringComparison.Ordinal),
                "expanded-card-shows-evidence-and-limitations-only-on-their-test-record");
            SelectCategory(1);
            var microcodeCards = rows.Children.OfType<Border>().Select(border => ((StackPanel)border.Child).Children.OfType<Grid>().Single())
                .Where(header => header.Children.OfType<CheckBox>().Single().Tag is "microcode:amd" or "microcode:intel").ToArray();
            var microcodeLabel = PartitionInventory.L("编译或虚拟机验证通过", "Build or VM verified");
            Require(microcodeCards.Length == 2 && microcodeCards.All(header => Equals(header.Children.OfType<StackPanel>().Single().ToolTip,
                microcodeLabel)), "microcode-cards-display-evidence-for-the-active-catalog-format");
            var readEvidence = type.GetMethod("GetBuildValidation", BindingFlags.NonPublic | BindingFlags.Static)!;
            var verified = (System.Runtime.CompilerServices.ITuple)readEvidence.Invoke(null, ["onexplayer:intel-microcode", false,
                "8c5a51ffbdce0b2b57d60e99865d14d465dc6a82f06378a42ef19705c184ed9f"])!;
            var otherPackage = (System.Runtime.CompilerServices.ITuple)readEvidence.Invoke(null, ["onexplayer:intel-microcode", false,
                "76bff374c0e5b9377980e713758bf8630f608d4a9522d76ada995eeba9187293"])!;
            Require(verified[0]?.ToString() == "Hardware" && Equals(verified[1], "OXP3") && verified[2] is string
                && otherPackage[0]?.ToString() == "Untested", "physical-evidence-is-bound-to-the-tested-oxp3-package");
            var createBadge = type.GetMethod("CreateBuildValidationBadge", BindingFlags.NonPublic | BindingFlags.Static)!;
            var hardwareBadge = (StackPanel)createBadge.Invoke(null, [verified[0], verified[1], verified[2]])!;
            var hardwareColor = ((System.Windows.Media.SolidColorBrush)hardwareBadge.Children.OfType<System.Windows.Shapes.Path>().Single().Stroke).Color;
            Require(hardwareBadge.Children.OfType<TextBlock>().Single().Text == "OXP3" && hardwareColor.G > hardwareColor.R,
                "hardware-badge-uses-muted-green-with-optional-model-abbreviation");
            SelectCategory(4);
            Require(VisibleIds().SetEquals(["core:decky", "core:maintenance"]), "plugins-tab-merges-system-tools-and-plugins");
            SelectCategory(0);
            Require(Field<TextBlock>("currentHardwareStatus").Visibility == Visibility.Collapsed,
                "hardware-button-has-no-idle-copy");
            foreach (var (width, wide) in new[] { (1280, true), (640, false), (1280, true) })
            {
                window.Width = width;
                await window.Dispatcher.InvokeAsync(() => window.UpdateLayout(), DispatcherPriority.ApplicationIdle);
                var modelOrigin = model.TranslatePoint(new Point(), window);
                var searchOrigin = searchField.TranslatePoint(new Point(), window);
                Require(modelOrigin.X + model.ActualWidth <= searchOrigin.X
                    && Math.Abs(modelOrigin.Y - searchOrigin.Y) <= 1
                    && Math.Abs(model.ActualWidth - searchField.ActualWidth) <= 1,
                    $"model-selector-and-search-share-one-row-{width}");
                var host = Field<Panel>(wide ? "customSidebar" : "customBuild");
                Require(ReferenceEquals(hardwarePanel.Parent, host)
                    && (wide || host.Children.IndexOf(hardwarePanel) < host.Children.IndexOf(tabs)),
                    $"hardware-detector-moves-with-available-width-{width}");
                var sidebar = Field<DockPanel>("customSidebar");
                var planSection = (Border)sidebar.Children[sidebar.Children.Count - 2];
                var selectedSection = (Border)sidebar.Children[sidebar.Children.Count - 1];
                Require(planSection.IsVisible && selectedSection.IsVisible
                    && Math.Abs(planSection.ActualWidth - selectedSection.ActualWidth) <= 1
                    && planSection.TranslatePoint(new Point(0, planSection.ActualHeight), sidebar).Y < selectedSection.TranslatePoint(new Point(), sidebar).Y,
                    $"plan-and-selection-have-separate-aligned-sections-{width}");
                Require(((ScrollViewer)selectedSection.Child).ComputedVerticalScrollBarVisibility == Visibility.Collapsed,
                    $"short-selection-has-no-scrollbar-{width}");
            }
            window.Width = 1060;
            var defaultPlan = (string)Call("CustomBuildPlan")!;
            Call("ApplyCustomBuildPlan", "model: generic\r\npackage-sha256: none\r\n");
            Require((string)Call("CustomBuildIds")! == "", "empty-plan-restores-an-empty-selection");
            var paste = Field<TextBox>("customPaste");
            paste.Text = "name: Legacy example\r\n" + defaultPlan.Replace("\n", "\r\n");
            Field<Button>("customApplyPlan").RaiseEvent(new RoutedEventArgs(Button.ClickEvent));
            Require(paste.Text.Length == 0 && (string)Call("CustomBuildPlan")! == defaultPlan, "copied-plan-round-trips-through-the-apply-button");
            options.OptionBoxes["wifi:intel"].IsChecked = true;
            Call("ApplyCustomBuildPlan", defaultPlan);
            Require((string)Call("CustomBuildPlan")! == defaultPlan, "complete-plan-replaces-extra-items");
            var languages = (ComboBox)window.FindName("InstallerLanguage");
            foreach (var (language, width) in new[] { ("zh-CN", 1060), ("en-US", 640) })
            {
                languages.SelectedItem = languages.Items.OfType<ComboBoxItem>().Single(item => (string)item.Tag == language);
                window.Width = width; window.UpdateLayout();
                if (adaptations != null)
                {
                    var wifi = FindChoice(window, "wifi:intel") ?? throw new InvalidOperationException("Intel Wi-Fi card missing");
                    var header = (Grid)wifi.Parent;
                    var wirelessSummary = header.Children.OfType<TextBlock>().Single();
                    var badge = header.Children.OfType<StackPanel>().Single();
                    var chevron = header.Children.OfType<Button>().Single();
                    var collapsedDetail = ((StackPanel)header.Parent).Children.OfType<TextBlock>().Single();
                    var description = adaptations.Entries["wifi:intel"].Description;
                    Require(wirelessSummary.Text == (language == "zh-CN" ? description.Zh : description.En)
                        && wirelessSummary.Visibility == Visibility.Visible && wirelessSummary.TextWrapping == TextWrapping.Wrap
                        && Grid.GetColumn(wifi) < Grid.GetColumn(wirelessSummary) && Grid.GetColumn(wirelessSummary) < Grid.GetColumn(badge)
                        && Grid.GetColumn(badge) < Grid.GetColumn(chevron)
                        && collapsedDetail.Visibility == Visibility.Collapsed && collapsedDetail.Text.Length == 0,
                        $"wireless-summary-is-localized-between-name-and-validation-{language}");
                    searchField.Clear();
                    window.UpdateLayout();
                }
                if (captureScreenshots)
                {
                    var path = Path.Combine(directory, "firmware-network-" + language + ".png");
                    try { await BoilerUiChecks.CaptureAsync((FrameworkElement)window.Content, path); captures.Add(path); }
                    catch (IOException error) { visualBlocked.Add(error.Message); break; }
                }
            }
            window.Width = 1060;
            languages.SelectedItem = languages.Items.OfType<ComboBoxItem>().Single(item => (string)item.Tag == originalLanguage);
            var indexPath = Path.Combine(Backend.Root, "cache", "model-bundles", "manifest.json");
            var bytes = BundledModelManifest.Read("device:oxp3");
            var digest = Convert.ToHexString(SHA256.HashData(bytes)).ToLowerInvariant();
            using var index = JsonDocument.Parse(await File.ReadAllBytesAsync(indexPath));
            var entry = index.RootElement.GetProperty("packages").EnumerateArray().Single(p => p.GetProperty("id").GetString() == "device:oxp3");
            Require(bytes.Length == entry.GetProperty("manifest_size").GetInt64() && digest == entry.GetProperty("manifest_sha256").GetString(), "fixture lock");
            using var document = JsonDocument.Parse(bytes);
            var prepared = type.GetNestedType("PreparedDeviceSelection", BindingFlags.NonPublic)!;
            void Commit(JsonElement package, string sha) => Call("CommitDeviceSelection", Activator.CreateInstance(prepared, sha[..24], sha, "developer-session", package, null)!);
            Commit(document.RootElement.Clone(), digest);
            window.PreviewStep(2);
            var pageScroll = (ScrollViewer)window.FindName("PageScroll");
            var selectedScroll = (ScrollViewer)Field<Border>("customSelectedSection").Child;
            var selectedRows = (StackPanel)selectedScroll.Content;
            void WheelSelection(int delta)
            {
                var wheel = new MouseWheelEventArgs(Mouse.PrimaryDevice, Environment.TickCount, delta) { RoutedEvent = Mouse.PreviewMouseWheelEvent };
                selectedRows.RaiseEvent(wheel);
                if (wheel.Handled) return;
                wheel.RoutedEvent = Mouse.MouseWheelEvent;
                selectedRows.RaiseEvent(wheel);
            }
            foreach (var width in new[] { 1280, 640 })
            {
                window.Width = width;
                pageScroll.ScrollToTop();
                selectedScroll.ScrollToTop();
                await window.Dispatcher.InvokeAsync(window.UpdateLayout, DispatcherPriority.ApplicationIdle);
                var selectedCount = ((string)Call("CustomBuildIds")!).Split('\n', StringSplitOptions.RemoveEmptyEntries).Length;
                Require(selectedCount > 6 && selectedRows.Children.Count == selectedCount
                    && selectedRows.Children.OfType<DockPanel>().Count() == selectedCount
                    && selectedScroll.ComputedVerticalScrollBarVisibility == Visibility.Visible,
                    $"large-selection-shows-all-rows-in-its-own-scrollbar-{width}");
                WheelSelection(-120);
                await window.Dispatcher.InvokeAsync(window.UpdateLayout, DispatcherPriority.ApplicationIdle);
                Require(selectedScroll.VerticalOffset > 0 && pageScroll.VerticalOffset == 0,
                    $"wheel-scrolls-selection-independently-{width}");
                selectedScroll.ScrollToBottom();
                await window.Dispatcher.InvokeAsync(window.UpdateLayout, DispatcherPriority.ApplicationIdle);
                var lastRow = (DockPanel)selectedRows.Children[selectedCount - 1];
                Require(lastRow.TranslatePoint(new Point(0, lastRow.ActualHeight), selectedScroll).Y <= selectedScroll.ViewportHeight + 1,
                    $"last-selection-and-remove-button-are-reachable-{width}");
                WheelSelection(-120);
                await window.Dispatcher.InvokeAsync(window.UpdateLayout, DispatcherPriority.ApplicationIdle);
                Require(pageScroll.VerticalOffset > 0, $"wheel-reaches-page-at-selection-boundary-{width}");
                if (captureScreenshots)
                {
                    selectedScroll.ScrollToTop();
                    selectedScroll.BringIntoView();
                    var path = Path.Combine(directory, $"selected-components-{width}.png");
                    try { await BoilerUiChecks.CaptureAsync((FrameworkElement)window.Content, path); captures.Add(path); }
                    catch (IOException error) { visualBlocked.Add(error.Message); }
                }
            }
            window.Width = 1060;
            selectedScroll.ScrollToTop();
            pageScroll.ScrollToTop();
            SelectCategory(2);
            Require(new[] { "oxp3:xevmafix", "oxp3:xe-dsb", "oxp3:hdr" }.All(VisibleIds().Contains), "gpu-tab-shows-model-graphics-and-display-choices");
            SelectCategory(4);
            Require(new[] { "oxp3:opti2xmx", "oxp3:partition-mount", "oxp3:keyboard" }.All(VisibleIds().Contains), "plugins-tab-keeps-model-system-tools");
            SelectCategory(5);
            Require(new[] { "oxp3:slot-switch", "oxp3:windows-reboot", "oxp3:refind" }.All(VisibleIds().Contains), "other-repairs-keeps-former-boot-components");
            var hold = rows.Children.OfType<CheckBox>().Single();
            var originalHold = hold.IsChecked;
            hold.IsChecked = originalHold != true;
            Require(Field<CheckBox>("deviceLegacyUpdateHold").IsChecked == hold.IsChecked, "other-repairs-keeps-the-first-update-setting");
            hold.IsChecked = originalHold;
            SelectCategory(0);
            var boxes = Field<Dictionary<string, CheckBox>>("deviceLegacyChoices");
            var deviceComponents = Field<Dictionary<string, CheckBox>>("deviceComponentChoices");
            BoilerWirelessHardware.Device Hardware(Guid classGuid, string id) => new(classGuid, "fixture", "fixture", [id], []);
            var negativeHardware = BoilerCustomComponentHardware.Match([
                new(BoilerWirelessHardware.NetworkClass, "Intel Wi-Fi 7 BE201", "Intel", ["PCI\\VEN_8086&DEV_FFFF"], []),
                Hardware(BoilerGraphicsHardware.DisplayClass, "PCI\\VEN_1002&DEV_B081"),
                Hardware(Guid.Empty, "HDAUDIO\\FUNC_01&VEN_10EC&DEV_0246"),
                Hardware(Guid.Empty, "ACPI\\10EC5281\\0"),
                Hardware(Guid.Empty, "ACPI\\BF63113\\0"),
                Hardware(Guid.Empty, "USB\\FTE3600\\0")]);
            Require(negativeHardware.Results.All(result => result.State == BoilerCustomComponentHardware.MatchState.NotFound),
                "current-pc-matcher-rejects-friendly-name-vendor-and-nearby-id-guessing");
            var otherIntel = BoilerCustomComponentHardware.Match([
                Hardware(BoilerGraphicsHardware.DisplayClass, "PCI\\VEN_8086&DEV_B081")]);
            Require(otherIntel.Results.Single(result => result.ComponentId == "intel-xevma").State == BoilerCustomComponentHardware.MatchState.Candidate,
                "other-intel-display-is-candidate-without-claiming-xe-driver");
            var idsBeforeHardwareDetection = (string)Call("CustomBuildIds")!;
            var planBeforeHardwareDetection = (string)Call("CustomBuildPlan")!;
            var componentSelectionsBeforeDetection = deviceComponents.ToDictionary(pair => pair.Key, pair => pair.Value.IsChecked);
            var optionSelectionsBeforeDetection = options.OptionBoxes.ToDictionary(pair => pair.Key, pair => pair.Value.IsChecked);
            window.CurrentHardwareReaderForChecks = () => [
                Hardware(BoilerGraphicsHardware.DisplayClass, "PCI\\VEN_8086&DEV_B080&SUBSYS_00000000"),
                Hardware(BoilerWirelessHardware.NetworkClass, "PCI\\VEN_8086&DEV_A840&SUBSYS_00000000"),
                Hardware(Guid.Empty, "HDAUDIO\\FUNC_01&VEN_10EC&DEV_0245&SUBSYS_00000000"),
                Hardware(Guid.Empty, "ACPI\\VEN_10EC&DEV_5280\\0")];
            var detectHardware = Field<Button>("currentHardwareDetectButton");
            detectHardware.RaiseEvent(new RoutedEventArgs(Button.ClickEvent));
            for (var attempt = 0; attempt < 100 && Field<bool>("currentHardwareDetectionBusy"); attempt++)
                await window.Dispatcher.InvokeAsync(() => { }, DispatcherPriority.ApplicationIdle);
            var hardwareDetection = Field<BoilerCustomComponentHardware.Detection>("currentHardwareDetection");
            Require(hardwareDetection.Results.Select(result => result.State).SequenceEqual([
                BoilerCustomComponentHardware.MatchState.Matched,
                BoilerCustomComponentHardware.MatchState.Candidate,
                BoilerCustomComponentHardware.MatchState.Matched,
                BoilerCustomComponentHardware.MatchState.Candidate,
                BoilerCustomComponentHardware.MatchState.NotFound,
                BoilerCustomComponentHardware.MatchState.NotFound]), "current-pc-custom-hardware-results-are-bounded-and-typed");
            var componentAliases = new Dictionary<string, string[]>(StringComparer.Ordinal)
            {
                ["intel-xevma"] = ["resource:intel-xevmafix-724", "oxp3:xevmafix", "x2-mini:xevmafix", "generic:xevmafix"],
                ["intel-be201-firmware"] = ["resource:intel-be201-firmware", "wifi:intel"],
                ["realtek-alc245-speaker"] = ["resource:oxp3-speaker-route", "oxp3:speaker-route"],
                ["bmi260-gyro"] = ["resource:bmi260-gyro"],
                ["fingerprint-bf63112"] = [],
                ["fingerprint-fte3600"] = []
            };
            var enabledBuildIds = ((System.Collections.IEnumerable)Call("CustomBuildRows")!).Cast<object>()
                .Where(row => ((CheckBox)row.GetType().GetProperty("Source")!.GetValue(row)!).IsEnabled)
                .Select(row => (string)row.GetType().GetProperty("Id")!.GetValue(row)!)
                .ToHashSet(StringComparer.Ordinal);
            bool HasAvailableComponent(string componentId) => componentAliases[componentId].Any(enabledBuildIds.Contains);
            Require(hardwareDetection.Results.Where(result => result.State == BoilerCustomComponentHardware.MatchState.Matched).Any(result => HasAvailableComponent(result.ComponentId))
                && hardwareDetection.Results.Any(result => !HasAvailableComponent(result.ComponentId)),
                "current-pc-availability-fixture-includes-available-and-not-provided-results");
            var hardwareResultRows = Field<StackPanel>("currentHardwareResults");
            foreach (var language in new[] { "zh-CN", "en-US" })
            {
                InstallerI18n.SetLanguage(language); Call("RefreshCurrentHardwareUi");
                // The selected brand package may itself provide the BE201 resource;
                // that is a model component, not the hidden generic wireless option.
                var be201ModelChoice = deviceComponents.TryGetValue("resource:intel-be201-firmware", out var be201Choice)
                    && be201Choice.IsEnabled;
                var be201Text = be201ModelChoice
                    ? language == "en-US" ? "The selected model includes BE201 firmware. Adjust it in the component list." : "所选机型包含 BE201 固件，可在构件列表调整。"
                    : language == "en-US" ? "BE201 on the destination is unconfirmed; firmware will not be installed." : "目标是否为 BE201 尚未确认，暂不安装固件。";
                var availabilityByComponent = hardwareResultRows.Children.OfType<StackPanel>()
                    .ToDictionary(row => (string)row.Tag!, row => row.Children.OfType<TextBlock>().Single(text => Equals(text.Tag, "availability")).Text, StringComparer.Ordinal);
                foreach (var result in hardwareDetection.Results)
                {
                    var expected = result.ComponentId == "intel-be201-firmware"
                        ? be201Text
                        : language == "en-US"
                        ? HasAvailableComponent(result.ComponentId) ? "Related component: currently available (select it manually)." : "Related component: not currently provided. Detection does not establish Linux-driver or hardware support."
                        : HasAvailableComponent(result.ComponentId) ? "对应构件：当前可选（请手动选择）。" : "对应构件：尚未提供。识别结果不代表 Linux 驱动或硬件支持。";
                    Require(availabilityByComponent[result.ComponentId] == expected,
                        $"current-pc-related-component-availability-localizes-{result.ComponentId}-{language}");
                }
                Require(options.RepairsExpander.Visibility == Visibility.Collapsed && !options.OptionBoxes["wifi:intel"].IsEnabled
                    && availabilityByComponent["intel-be201-firmware"] == be201Text,
                    $"current-pc-hidden-generic-wireless-is-not-advertised-as-available-{language}");
            }
            InstallerI18n.SetLanguage(originalLanguage); Call("RefreshCurrentHardwareUi");
            Require((string)Call("CustomBuildIds")! == idsBeforeHardwareDetection
                && (string)Call("CustomBuildPlan")! == planBeforeHardwareDetection
                && componentSelectionsBeforeDetection.All(pair => deviceComponents[pair.Key].IsChecked == pair.Value)
                && optionSelectionsBeforeDetection.All(pair => options.OptionBoxes[pair.Key].IsChecked == pair.Value),
                "current-pc-matching-results-do-not-change-component-selections");
            var idsBeforeHardwareRefresh = (string)Call("CustomBuildIds")!;
            await (Task)Call("DetectCurrentHardwareAsync")!;
            Require((string)Call("CustomBuildIds")! == idsBeforeHardwareRefresh, "current-pc-repeat-detection-preserves-custom-ids");
            var idsBeforeHardwareError = (string)Call("CustomBuildIds")!;
            window.CurrentHardwareReaderForChecks = () => throw new IOException("fixture current-pc inventory failure");
            await (Task)Call("DetectCurrentHardwareAsync")!;
            Require(Field<string>("currentHardwareDetectionError") != null && detectHardware.IsEnabled
                && (string)Call("CustomBuildIds")! == idsBeforeHardwareError
                && (string)Call("CustomBuildPlan")! == planBeforeHardwareDetection, "current-pc-error-retry-keeps-component-selections");
            window.CurrentHardwareReaderForChecks = () => [];
            var idsBeforeEmptyInventory = (string)Call("CustomBuildIds")!;
            await (Task)Call("DetectCurrentHardwareAsync")!;
            Require(Field<BoilerCustomComponentHardware.Detection>("currentHardwareDetection").Results.All(result => result.State == BoilerCustomComponentHardware.MatchState.NotFound)
                && (string)Call("CustomBuildIds")! == idsBeforeEmptyInventory
                && (string)Call("CustomBuildPlan")! == planBeforeHardwareDetection, "current-pc-empty-inventory-keeps-component-selections");
            var bmiForms = BoilerCustomComponentHardware.Match([
                Hardware(Guid.Empty, "ACPI\\10EC5280\\0"),
                Hardware(Guid.Empty, "ACPI\\VEN_10EC&DEV_5280\\0")]);
            Require(bmiForms.Results.Single(result => result.ComponentId == "bmi260-gyro").State == BoilerCustomComponentHardware.MatchState.Candidate,
                "current-pc-bmi260-acpi-short-and-long-forms-remain-candidates");
            var sensorForms = BoilerCustomComponentHardware.Match([
                Hardware(Guid.Empty, "ACPI\\BF63112\\0"),
                Hardware(Guid.Empty, "ACPI\\FTE3600\\0")]);
            // Both sensors present must yield two independent candidates, never one
            // collapsed result that silently hides whichever sensor lost the race.
            Require(sensorForms.Results.Single(result => result.ComponentId == "fingerprint-bf63112") is
                    { State: BoilerCustomComponentHardware.MatchState.Candidate, RawId: "ACPI\\BF63112\\0" }
                && sensorForms.Results.Single(result => result.ComponentId == "fingerprint-fte3600") is
                    { State: BoilerCustomComponentHardware.MatchState.Candidate, RawId: "ACPI\\FTE3600\\0" },
                "current-pc-fingerprint-acpi-hids-report-independent-runtime-unverified-candidates");
            var sensorOnlyFte = BoilerCustomComponentHardware.Match([Hardware(Guid.Empty, "ACPI\\FTE3600\\0")]);
            Require(sensorOnlyFte.Results.Single(result => result.ComponentId == "fingerprint-bf63112").State == BoilerCustomComponentHardware.MatchState.NotFound
                && sensorOnlyFte.Results.Single(result => result.ComponentId == "fingerprint-fte3600").State == BoilerCustomComponentHardware.MatchState.Candidate,
                "current-pc-fte-only-inventory-does-not-impersonate-bf63112");
            var before = boxes.ToDictionary(p => p.Key, p => p.Value.IsChecked);
            var ids = (string)Call("CustomBuildIds")!;
            try { Call("ApplyCustomBuildIds", ids + "\nwrong-model:unknown"); throw new InvalidOperationException("invalid IDs accepted"); }
            catch (TargetInvocationException error) when (error.InnerException is InvalidOperationException) { }
            Require(before.All(p => boxes[p.Key].IsChecked == p.Value), "invalid paste must be atomic");
            foreach (var box in boxes.Values) box.IsChecked = false;
            Call("ApplyCustomBuildIds", "oxp3:opti2xmx");
            Require(boxes["oxp3:opti2xmx"].IsChecked == true && boxes["oxp3:decky"].IsChecked == true && options.OptionBoxes["core:decky"].IsChecked == true, "legacy dependency and provider closure");
            Require(!((string)Call("CustomBuildIds")!).Contains("core:decky", StringComparison.Ordinal), "effective provider export");
            var preserved = options.OptionBoxes["core:maintenance"].IsChecked;
            Call("ApplyCustomBuildIds", "oxp3:opti2xmx");
            Require(options.OptionBoxes["core:maintenance"].IsChecked == preserved, "append preserves unrelated selection");
            var proxy = FindChoice(window, "oxp3:opti2xmx")!;
            proxy.IsChecked = false;
            await window.Dispatcher.InvokeAsync(() => { }, DispatcherPriority.ApplicationIdle);
            Require(!((string)Call("CustomBuildIds")!).Contains("oxp3:opti2xmx", StringComparison.Ordinal), "proxy removal updates IDs");
            var summary = Field<StackPanel>("customSelected");
            Require(!summary.Children.OfType<TextBox>().Any(), "selection-list-does-not-expose-id-or-name-fields");
            FindChoice(window, "oxp3:opti2xmx")!.IsChecked = true;
            await window.Dispatcher.InvokeAsync(() => { }, DispatcherPriority.ApplicationIdle);
            Require(FindChoice(window, "oxp3:decky")!.IsChecked == true, "dependency proxy refreshed");
            var modelPlan = (string)Call("CustomBuildPlan")!;
            FindChoice(window, "oxp3:opti2xmx")!.IsChecked = false;
            Call("ApplyCustomBuildPlan", modelPlan);
            Require((string)Call("CustomBuildPlan")! == modelPlan && options.OptionBoxes["core:decky"].IsChecked == true,
                "model-plan-round-trip-preserves-effective-provider");
            type.GetField("reviewSeen", BindingFlags.NonPublic | BindingFlags.Instance)!.SetValue(window, true);
            var consent = (CheckBox)window.FindName("PhysicalConsent"); consent.IsChecked = true;
            Call("RefreshCustomBuild");
            Require(Field<bool>("reviewSeen") && consent.IsChecked == true, "model selector refresh preserves review and consent");
            Field<WrapPanel>("customTabs").Children.OfType<Button>().ElementAt(1).RaiseEvent(new RoutedEventArgs(Button.ClickEvent));
            Require(Field<bool>("reviewSeen") && consent.IsChecked == true, "category tab preserves review and consent");
            selectedOnly.IsChecked = true;
            await window.Dispatcher.InvokeAsync(() => { }, DispatcherPriority.ApplicationIdle);
            Require(Field<bool>("reviewSeen") && consent.IsChecked == true, "presentation refresh preserves review and consent");
            selectedOnly.IsChecked = false;
            FindChoice(window, "oxp3:opti2xmx")!.IsChecked = false;
            await window.Dispatcher.InvokeAsync(() => { }, DispatcherPriority.ApplicationIdle);
            Require(!Field<bool>("reviewSeen") && consent.IsChecked != true, "real source selection invalidates review and consent");
            FindChoice(window, "oxp3:opti2xmx")!.IsChecked = true;
            await window.Dispatcher.InvokeAsync(() => { }, DispatcherPriority.ApplicationIdle);
            var unavailable = boxes.FirstOrDefault(p => !p.Value.IsEnabled);
            if (unavailable.Key != null)
            {
                before = boxes.ToDictionary(p => p.Key, p => p.Value.IsChecked);
                try { Call("ApplyCustomBuildIds", "oxp3:opti2xmx\n" + unavailable.Key); throw new InvalidOperationException("unavailable ID accepted"); }
                catch (TargetInvocationException error) when (error.InnerException is InvalidOperationException) { }
                Require(before.All(p => boxes[p.Key].IsChecked == p.Value), "unavailable paste must be atomic");
            }
            var synthetic = JsonNode.Parse(bytes)!.AsObject();
            synthetic["components"]!.AsArray().Add(JsonNode.Parse("{\"id\":\"fixture:opt-in\",\"name\":{\"en\":\"Fixture\",\"zh\":\"Fixture\"},\"selection_policy\":\"explicit-opt-in\",\"files\":[]}")!);
            using var syntheticDoc = JsonDocument.Parse(synthetic.ToJsonString());
            Commit(syntheticDoc.RootElement.Clone(), new string('f', 64));
            Require(Field<Dictionary<string, CheckBox>>("deviceComponentChoices")["fixture:opt-in"].IsChecked != true, "explicit opt-in default");
            options.PasswordInput.Password = "private-test-password";
            var plan = (string)Call("CustomBuildPlan")!;
            Require(!plan.Contains("private-test-password", StringComparison.Ordinal) && !plan.Contains("developer-session", StringComparison.Ordinal)
                && !plan.StartsWith("name:", StringComparison.Ordinal), "plan contains only component selections and model binding");
            foreach (var invalid in new[] { plan.Replace(new string('f', 64), new string('d', 64)), plan + "\nunknown:component", "model: generic" })
            {
                try { Call("ApplyCustomBuildPlan", invalid); throw new IOException("invalid plan accepted"); }
                catch (TargetInvocationException error) when (error.InnerException is InvalidOperationException) { }
                Require((string)Call("CustomBuildPlan")! == plan, "invalid-complete-plan-keeps-current-selection");
            }
            var search = Field<TextBox>("customSearch"); search.Text = "fixture:opt-in";
            Require(FindChoice(window, "fixture:opt-in") is { Content: TextBlock { Text: "Fixture" } }, "global ID search returns a card labelled by name");
            search.Text = "no-such-custom-build-item";
            Require(!rows.Children.OfType<Border>().Any(), "search excludes unrelated rows");
            search.Text = ""; Commit(document.RootElement.Clone(), digest);
            var hardwareCaption = (TextBlock)detectHardware.Content;
            var hardwareComponentName = type.GetMethod("CurrentHardwareName", BindingFlags.NonPublic | BindingFlags.Static)!;
            foreach (var language in new[] { "zh-CN", "en-US" })
            {
                InstallerI18n.SetLanguage(language); Call("RefreshCustomBuild");
                Call("RefreshCurrentHardwareUi");
                var expectedTitle = language == "en-US" ? "Auto-select matching hardware" : "自动勾选匹配硬件";
                var expectedSpeaker = language == "en-US" ? "Realtek ALC245 speaker" : "Realtek ALC245 扬声器";
                var expectedGyro = language == "en-US" ? "BMI260 gyro" : "BMI260 陀螺仪";
                Require(hardwareCaption.Text == expectedTitle,
                    $"current-pc-hardware-detection-labels-localize-{language}");
                Require((string)hardwareComponentName.Invoke(null, ["realtek-alc245-speaker"])! == expectedSpeaker
                    && (string)hardwareComponentName.Invoke(null, ["bmi260-gyro"])! == expectedGyro,
                    $"current-pc-hardware-component-names-localize-{language}");
                if (!captureScreenshots) continue;
                foreach (var size in new[] { new Size(1060, 720), new Size(640, 480) })
                {
                    window.Width = size.Width; window.Height = size.Height; window.PreviewStep(2);
                    await window.Dispatcher.InvokeAsync(() => { window.UpdateLayout(); }, DispatcherPriority.ApplicationIdle);
                    var path = Path.Combine(directory, $"{language}-{size.Width}x{size.Height}.png");
                    try { await BoilerUiChecks.CaptureAsync((FrameworkElement)window.Content, path); captures.Add(path); }
                    catch (IOException error)
                    {
                        visualBlocked.Add($"{Path.GetFileName(path)}: {error.Message}");
                        break;
                    }
                }
                if (visualBlocked.Count > 0) break;
            }
            return JsonSerializer.Serialize(new { passed = true, visual_acceptance = !captureScreenshots ? "not-requested" : visualBlocked.Count == 0 ? "captures-produced-needs-review" : "blocked-empty-render", visualBlocked, checks = new[] { "fixture-lock", "current-pc-matcher-negative-identities", "current-pc-custom-hardware-results", "current-pc-related-component-availability", "current-pc-hidden-generic-wireless-not-advertised", "current-pc-detection-preserves-custom-ids", "current-pc-repeat-detection-preserves-custom-ids", "current-pc-error-retry-preserves-custom-ids", "current-pc-empty-inventory-preserves-custom-ids", "current-pc-bmi260-acpi-forms", "current-pc-hardware-detection-labels-localize", "current-pc-hardware-component-names-localize", "invalid-and-unavailable-paste-atomic", "legacy-dependency-provider", "effective-provider-export", "append-preserves-selection", "selection-invalidates-review-and-consent", "explicit-opt-in", "secret-free-plan", "global-id-search" }, captures });
        }
        finally { window.Close(); InstallerI18n.SetLanguage(originalLanguage); }
    }
}
