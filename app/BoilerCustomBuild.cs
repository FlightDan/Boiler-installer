using System.IO;
using System.Text;
using System.Text.Json;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Input;
using System.Windows.Media;
using System.Windows.Threading;

namespace OxpInstaller;

public partial class MainWindow
{
    private sealed record BuildRow(string Id, string Name, string Category, CheckBox Source, OptionItem? Generic = null,
        AdaptationEntry? Adaptation = null);
    private enum BuildValidation { Untested, BuildOrVm, Hardware, Recorded }
    private StackPanel? customBuild, customRows, customPlanActions, customSelected;
    private DockPanel? customSidebar;
    private Border? customSelectedSection;
    private TextBox? customSearch, customPaste;
    private Grid? customColumns;
    private StackPanel? customPastePanel;
    private Button? customApplyPlan;
    private TextBlock? customSearchHint;
    private TextBlock? customStatus;
    private ComboBox? customModel;
    private WrapPanel? customTabs;
    private CheckBox? customSelectedOnlyFilter;
    private Expander? customSettings;
    private StackPanel? customGraphicsHost;
    private string customCategory = "wireless";
    private bool customBuildSwitchingDevice, customBuildRefreshing, customBuildRefreshQueued;
    private int customPage;
    private bool CustomBuildBusy => operation != null || DownloadsBusy || sourceInspectionBusy || inputInspectionBusy || inputAssociationBusy;

    private void CreateCustomBuild()
    {
        customBuild = new StackPanel { Name = "CustomBuild" };
        ComponentOptionsHost.Children.Remove(optionsPanel);
        customSettings = new Expander { Content = optionsPanel, Margin = new(0, 16, 0, 0), HorizontalContentAlignment = HorizontalAlignment.Stretch };
        ComponentOptionsHost.Children.Insert(0, customBuild);
        ComponentOptionsHost.Children.Add(customSettings);
        optionsPanel.Children.Remove(optionsPanel.FirmwareNetworkNotice);
        ComponentOptionsHost.Children.Insert(0, optionsPanel.FirmwareNetworkNotice);
        optionsPanel.Children.Remove(optionsPanel.AccountAccessPanel);
        ComponentOptionsHost.Children.Insert(0, optionsPanel.AccountAccessPanel);
        var filters = new Grid { Margin = new(0, 0, 0, 12) };
        filters.ColumnDefinitions.Add(new ColumnDefinition());
        filters.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(12) });
        filters.ColumnDefinitions.Add(new ColumnDefinition());
        customModel = new ComboBox { Name = "CustomBuildModel", MinHeight = 48, VerticalAlignment = VerticalAlignment.Bottom };
        customModel.Style = TryFindResource("SourceDropdown") as Style;
        customModel.SelectionChanged += async (_, _) => await SwitchCustomBuildModelAsync();
        filters.Children.Add(customModel);
        var searchField = new StackPanel();
        Grid.SetColumn(searchField, 2);
        filters.Children.Add(searchField);
        customSearchHint = new TextBlock { TextWrapping = TextWrapping.Wrap, Foreground = BoilerBrush("#61728A"), Margin = new(0, 0, 0, 4) };
        searchField.Children.Add(customSearchHint);
        customSearch = new TextBox { Name = "CustomBuildSearch", MinHeight = 48, Padding = new(8), VerticalContentAlignment = VerticalAlignment.Center };
        System.Windows.Automation.AutomationProperties.SetLabeledBy(customSearch, customSearchHint);
        customSearch.TextChanged += (_, _) => { customPage = 0; RenderCustomBuildRows(); };
        searchField.Children.Add(customSearch);
        customBuild.Children.Add(filters);
        customTabs = new WrapPanel { Margin = new(0, 0, 0, 8) }; customBuild.Children.Add(customTabs);
        RoutedEventHandler filterChanged = (_, e) => { e.Handled = true; customPage = 0; RenderCustomBuildRows(); };
        customSelectedOnlyFilter!.Checked += filterChanged;
        customSelectedOnlyFilter.Unchecked += filterChanged;
        optionsPanel.Children.Remove(optionsPanel.GraphicsExpander);
        customGraphicsHost = new StackPanel { Name = "CustomGraphicsHost" };
        customGraphicsHost.Children.Add(optionsPanel.GraphicsExpander);
        customBuild.Children.Add(customGraphicsHost);
        customColumns = new Grid(); customBuild.Children.Add(customColumns);
        customRows = new StackPanel { Name = "CustomBuildRows" };
        customPlanActions = new StackPanel();
        customSelected = new StackPanel { Name = "CustomBuildSelected" };
        customSidebar = new DockPanel();
        var planSection = CreateCustomBuildSection(customPlanActions);
        DockPanel.SetDock(planSection, Dock.Top);
        customSidebar.Children.Add(planSection);
        var selectedScroll = new ScrollViewer
        {
            Content = customSelected, MaxHeight = 240, VerticalAlignment = VerticalAlignment.Top,
            VerticalScrollBarVisibility = ScrollBarVisibility.Auto, HorizontalScrollBarVisibility = ScrollBarVisibility.Disabled,
            PanningMode = PanningMode.VerticalOnly
        };
        selectedScroll.PreviewMouseWheel += (_, e) =>
        {
            // Let the page take over once the wheel reaches either end of the list.
            if (e.Delta > 0 ? selectedScroll.VerticalOffset > 0 : selectedScroll.VerticalOffset < selectedScroll.ScrollableHeight) return;
            e.Handled = true;
            PageScroll.RaiseEvent(new MouseWheelEventArgs(e.MouseDevice, e.Timestamp, e.Delta) { RoutedEvent = MouseWheelEvent });
        };
        customSelectedSection = CreateCustomBuildSection(selectedScroll);
        customSelectedSection.Margin = new(0);
        customSidebar.Children.Add(customSelectedSection);
        DockPanel.SetDock(currentHardwarePanel!, Dock.Top);
        optionsPanel.GeneralCustomComponents.Children.Remove(currentHardwarePanel!);
        customColumns.Children.Add(customRows); customColumns.Children.Add(customSidebar);
        customColumns.SizeChanged += (_, e) => { if (e.WidthChanged) LayoutCustomBuildColumns(); };
        LayoutCustomBuildColumns();
        customPaste = new TextBox { Name = "CustomBuildPaste", AcceptsReturn = true, TextWrapping = TextWrapping.Wrap, MinHeight = 80,
            MaxHeight = 160, VerticalScrollBarVisibility = ScrollBarVisibility.Auto, Margin = new(0, 0, 0, 8) };
        customApplyPlan = new Button { Name = "CustomBuildApplyPlan", MinHeight = 44, HorizontalAlignment = HorizontalAlignment.Left };
        customApplyPlan.Click += (_, _) =>
        {
            try
            {
                ApplyCustomBuildPlan(customPaste.Text);
                customPaste.Clear();
                customPastePanel!.Visibility = Visibility.Collapsed;
                customStatus!.Text = PartitionInventory.L("已应用方案。", "Plan applied.");
            }
            catch (InvalidOperationException error) { customStatus!.Text = error.Message; }
        };
        customPastePanel = new StackPanel { Visibility = Visibility.Collapsed, Margin = new(0, 4, 0, 0) };
        customPastePanel.Children.Add(customPaste);
        customPastePanel.Children.Add(customApplyPlan);
        var statusStyle = new Style(typeof(TextBlock));
        statusStyle.Triggers.Add(new Trigger
        {
            Property = TextBlock.TextProperty, Value = "", Setters = { new Setter(VisibilityProperty, Visibility.Collapsed) }
        });
        customStatus = new TextBlock { Style = statusStyle, TextWrapping = TextWrapping.Wrap, Foreground = BoilerBrush("#61728A"), Margin = new(0, 6, 0, 0) };
        foreach (var pair in optionsPanel.OptionBoxes) if (pair.Key != SsdBootRepair.Option) pair.Value.Visibility = Visibility.Collapsed;
        RefreshCustomBuild();
    }

    private static Border CreateCustomBuildSection(UIElement child) => new()
    {
        Child = child, Background = BoilerBrush("#F4F6FA"), BorderBrush = BoilerBrush("#DFE6F0"),
        BorderThickness = new(1), CornerRadius = new(8), Padding = new(10), Margin = new(0, 0, 0, 12)
    };

    // Proxy controls only change presentation. Their authoritative source controls
    // report actual selection changes through the existing handlers.
    private bool IsCustomBuildPresentationElement(object? source) => source is DependencyObject element
        && (customBuild != null && (ReferenceEquals(element, customBuild) || customBuild.IsAncestorOf(element))
            || source is System.Windows.Controls.Primitives.ToggleButton { TemplatedParent: Expander expander }
                && ReferenceEquals(expander, customSettings));

    private static string PublicBuildId(string id) => id.Contains(':') ? id : "generic:" + id;
    private List<BuildRow> CustomBuildRows()
    {
        var rows = new List<BuildRow>();
        var catalog = InstallerOptions.Catalog;
        var adaptations = InstallerOptions.Adaptations;
        AdaptationEntry? Entry(string id) => adaptations?.Entries.GetValueOrDefault(id);
        var modelReferences = ModelComponentCatalogIds();
        var genericIds = catalog.Repairs.Concat(catalog.Plugins).Select(item => item.Id).ToHashSet(StringComparer.Ordinal);
        foreach (var item in catalog.Repairs.Concat(catalog.Plugins))
        {
            if (item.Id == SsdBootRepair.Option && (!SsdTargetMatches() || HasSsdProvider())) continue;
            if (!optionsPanel.OptionBoxes.TryGetValue(item.Id, out var box)) continue;
            var entry = Entry(item.Id);
            var category = entry?.Category ?? BuildCategory(item.Id, catalog.Plugins.Contains(item));
            rows.Add(new(PublicBuildId(item.Id), InstallerI18n.L(item.Zh, item.En), category, box, item, entry));
        }
        foreach (var pair in deviceComponentChoices.Where(p => p.Key != deviceLegacyBridge))
        {
            var ssdRepair = pair.Value.Tag is JsonElement component && SsdBootRepair.IsProvider(component);
            if (ssdRepair && !SsdTargetMatches()) continue;
            var guideId = pair.Key[(pair.Key.LastIndexOf(':') + 1)..];
            var entry = Entry(pair.Key) ?? (modelReferences.TryGetValue(guideId, out var catalogId) ? Entry(catalogId) : null);
            var category = ssdRepair ? "hardware" : entry?.Category ?? BuildCategory(pair.Key, IsStaticDeckyConsumer(pair.Value));
            rows.Add(new(PublicBuildId(pair.Key), BuildName(pair.Value, pair.Key), category, pair.Value, Adaptation: entry));
        }
        foreach (var pair in deviceLegacyChoices)
        {
            var item = (JsonElement)pair.Value.Tag;
            var entry = Entry(pair.Key);
            var category = entry?.Category ?? BuildCategory(pair.Key, item.TryGetProperty("category", out var value) && value.GetString() == "plugins");
            rows.Add(new(PublicBuildId(pair.Key), PreviewText(item, "name", pair.Key), category, pair.Value, Adaptation: entry));
        }
        if (adaptations != null)
        {
            var represented = rows.Select(row => row.Adaptation?.Id ?? row.Id).ToHashSet(StringComparer.Ordinal);
            foreach (var entry in adaptations.Entries.Values)
                if (!genericIds.Contains(entry.Id) && represented.Add(entry.Id))
                    rows.Add(new(entry.Id, entry.Name.Display, entry.Category, new CheckBox { IsEnabled = false }, Adaptation: entry));
        }
        return rows;
    }
    private Dictionary<string, string> ModelComponentCatalogIds()
    {
        var ids = new Dictionary<string, string>(StringComparer.Ordinal);
        if (modelCatalog is not JsonElement catalog || CustomBuildModelId() is not string identity || identity == "generic") return ids;
        var model = catalog.GetProperty("models").EnumerateArray()
            .FirstOrDefault(entry => entry.GetProperty("id").GetString() == identity);
        if (model.ValueKind != JsonValueKind.Object) return ids;
        foreach (var item in model.GetProperty("components").EnumerateArray())
            if (item.TryGetProperty("catalog_id", out var reference) && reference.GetString() is string id)
                ids.Add(item.GetProperty("id").GetString()!, id);
        return ids;
    }
    private void LayoutCustomBuildColumns()
    {
        var wide = customColumns!.ActualWidth >= 680;
        var hardware = currentHardwarePanel!;
        Panel destination = wide ? customSidebar! : customBuild!;
        if (ReferenceEquals(hardware.Parent, destination)) return;

        if (hardware.Parent is Panel previous) previous.Children.Remove(hardware);
        destination.Children.Insert(wide ? 0 : destination.Children.IndexOf(customTabs!), hardware);
        customColumns.ColumnDefinitions.Clear(); customColumns.RowDefinitions.Clear();
        if (wide)
        {
            customColumns.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(5, GridUnitType.Star) });
            customColumns.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(3, GridUnitType.Star) });
            Grid.SetColumn(customSidebar!, 1); Grid.SetRow(customSidebar!, 0); customSidebar!.Margin = new(12, 0, 0, 0);
        }
        else
        {
            customColumns.RowDefinitions.Add(new RowDefinition { Height = GridLength.Auto }); customColumns.RowDefinitions.Add(new RowDefinition { Height = GridLength.Auto });
            Grid.SetColumn(customSidebar!, 0); Grid.SetRow(customSidebar!, 1); customSidebar!.Margin = new(0, 12, 0, 0);
        }
    }
    private static string BuildCategory(string id, bool plugin)
    {
        var name = id.ToLowerInvariant();
        if (new[] { "wifi", "wireless", "bluetooth", "be201" }.Any(name.Contains)) return "wireless";
        if (InstallerOptions.IsCpuOption(name) || name is "oxp3:oxp3-cpu" or "oxp3:native-tdp" or "onexplayer:intel-microcode") return "cpu";
        if (new[] { "xevma", "xe-dsb", "hdr" }.Any(name.Contains)) return "gpu";
        if (new[] { "slot-switch", "refind", "windows-reboot" }.Any(name.Contains) || name == "oxp3:manager") return "repairs";
        if (plugin || new[] { "partition-mount", "gamescope-env", "keyboard", "flathub", "split-lock", "maintenance", "decky", "opti", "waydroid", "lsfg" }.Any(name.Contains)) return "plugins";
        return "hardware";
    }
    private static string BuildGroup(string id, string category)
    {
        var name = id.ToLowerInvariant();
        if (category == "repairs") return "repairs";
        if (category == "plugins") return "apps";
        if (category is "wireless" or "cpu" or "gpu") return category;
        if (new[] { "display", "screen" }.Any(name.Contains)) return "display";
        if (new[] { "power", "fan", "battery", "performance", "tdp" }.Any(name.Contains)) return "power";
        if (new[] { "input", "key", "button", "gyro", "controller", "multifunction" }.Any(name.Contains)) return "input";
        return "other";
    }
    private static string BuildGroupLabel(string group) => group switch
    {
        "wireless" => PartitionInventory.L("无线与蓝牙", "Wi-Fi & Bluetooth"),
        "cpu" => "CPU",
        "gpu" => "GPU",
        "display" => PartitionInventory.L("屏幕与显示", "Screen & display"),
        "power" => PartitionInventory.L("电源与性能", "Power & performance"),
        "input" => PartitionInventory.L("输入与按键", "Input & controls"),
        "repairs" => PartitionInventory.L("其他修复", "Other repairs"),
        "apps" => PartitionInventory.L("插件与应用", "Plugins & apps"),
        _ => PartitionInventory.L("其他硬件", "Other hardware")
    };
    private static string BuildName(CheckBox box, string fallback)
    {
        if (box.Tag is JsonElement item && item.TryGetProperty("name", out var name)) return LocalizedValue(name);
        return fallback;
    }
    private void QueueCustomBuildRefresh()
    {
        if (customBuild == null || customBuildRefreshing || customBuildRefreshQueued) return;
        customBuildRefreshQueued = true;
        Dispatcher.BeginInvoke(DispatcherPriority.Background, new Action(() => { customBuildRefreshQueued = false; if (step == 2) RefreshCustomBuild(); }));
    }
    private void RefreshCustomBuild()
    {
        if (customBuild == null || customBuildRefreshing) return;
        var focusedId = (System.Windows.Input.Keyboard.FocusedElement as CheckBox)?.Tag as string;
        customBuildRefreshing = true;
        try
        {
            customSearchHint!.Text = PartitionInventory.L("搜索构件", "Search components");
            System.Windows.Automation.AutomationProperties.SetName(customSelectedSection!.Child, PartitionInventory.L("已选清单", "Selected components"));
            System.Windows.Automation.AutomationProperties.SetName(customPaste!, PartitionInventory.L("方案信息", "Plan information"));
            customSettings!.Header = PartitionInventory.L("其他设置", "Other settings");
            customApplyPlan!.Content = PartitionInventory.L("应用清单", "Apply list");
            customApplyPlan.IsEnabled = !CustomBuildBusy;
            customModel!.Items.Clear();
            var modelPrompt = PartitionInventory.L("选择其他机型…", "Choose another device…");
            var currentModel = selectedDevicePackage != null && displayedDeviceMetadata is JsonElement metadata
                ? DeviceLabel(metadata) : selectedDevicePackage;
            customModel.Items.Add(new ComboBoxItem { Content = currentModel ?? modelPrompt });
            System.Windows.Automation.AutomationProperties.SetName(customModel, modelPrompt);
            if (deviceList != null)
                foreach (var item in deviceList.Items.OfType<ComboBoxItem>().Where(i => i.Tag is JsonElement))
                    customModel.Items.Add(new ComboBoxItem { Content = ((TextBlock)item.Content).Text, Tag = item });
            customModel.SelectedIndex = 0;
            customModel.IsEnabled = installMode == "custom" && !CustomBuildBusy && !customBuildSwitchingDevice;
            customTabs!.Children.Clear();
            foreach (var (id, zh, en) in new[] { ("wireless", "无线", "Wireless"), ("cpu", "CPU", "CPU"), ("gpu", "GPU", "GPU"), ("hardware", "其他硬件", "Other hardware"), ("plugins", "插件应用", "Plugins & apps"), ("repairs", "其他修复", "Other repairs") })
            {
                var button = new Button { Content = PartitionInventory.L(zh, en), Margin = new(0, 0, 6, 6), MinHeight = 40, Padding = new(10, 4, 10, 4), FontWeight = customCategory == id ? FontWeights.SemiBold : FontWeights.Normal, Background = customCategory == id ? BoilerBrush("#2968D9") : Brushes.White, Foreground = customCategory == id ? Brushes.White : BoilerBrush("#192B43") };
                button.Click += (_, _) => { customCategory = id; customPage = 0; RefreshCustomBuild(); }; customTabs.Children.Add(button);
            }
            customSelectedOnlyFilter!.Content = PartitionInventory.L("仅显示已选", "Selected only");
            customGraphicsHost!.Visibility = customCategory == "gpu" ? Visibility.Visible : Visibility.Collapsed;
            if (deviceComponentsPanel != null) deviceComponentsPanel.Visibility = Visibility.Collapsed;
            RenderCustomBuildRows();
            if (focusedId != null)
                customRows!.Children.OfType<Border>().Select(b => ((StackPanel)b.Child).Children[0]).OfType<Grid>()
                    .SelectMany(g => g.Children.OfType<CheckBox>()).FirstOrDefault(c => (string?)c.Tag == focusedId)?.Focus();
        }
        finally { customBuildRefreshing = false; }
    }
    private string BuildDetails(BuildRow row, AdaptationCatalog? catalog)
    {
        var parts = new List<string>();
        if (row.Adaptation is AdaptationEntry entry && catalog != null)
        {
            var detail = catalog.Detail(entry);
            parts.Add(entry.Description.Display);
            var installation = detail.GetProperty("installation");
            if (installation.TryGetProperty("version", out var version) && version.GetString() is string release)
                parts.Add(PartitionInventory.L("构件版本 ", "Component version ") + release);
            if (installation.TryGetProperty("provenance", out var provenance) && provenance.GetString() is string source)
                parts.Add(source);
            var references = detail.GetProperty("references").EnumerateArray().Select(value => value.GetString()).ToArray();
            if (references.Length > 0)
                parts.Add(PartitionInventory.L("来源文件\n", "Source files\n") + string.Join("\n", references));
            foreach (var test in detail.GetProperty("tests").EnumerateArray())
            {
                var summary = string.Join(" · ", new[] { "test", "result", "hardware", "version" }.Select(key => test.GetProperty(key).GetString()));
                if (test.TryGetProperty("evidence", out var evidence) && evidence.ValueKind != JsonValueKind.Null)
                    summary += "\n" + DeviceText(evidence);
                if (test.TryGetProperty("limitations", out var limitations))
                {
                    var scope = DeviceText(limitations);
                    if (!string.IsNullOrWhiteSpace(scope))
                        summary += "\n" + PartitionInventory.L("测试限制：", "Test limitations: ") + scope;
                }
                parts.Add(summary);
            }
            if (row.Generic == null && row.Source.Tag == null)
                parts.Add(PartitionInventory.L("当前安装包没有提供此构件的可用载荷。", "The current installer package has no usable payload for this component."));
        }
        if (row.Source.Tag is JsonElement item)
        {
            foreach (var key in new[] { "description", "reason", "legacy_notes", "migration_status", "dependencies" })
                if (item.TryGetProperty(key, out var value) && value.ValueKind is not JsonValueKind.Null and not JsonValueKind.Undefined)
                {
                    var text = DeviceText(value);
                    if (!string.IsNullOrWhiteSpace(text) && text != "[]") parts.Add(key + ": " + text);
                }
        }
        if (row.Generic is OptionItem generic)
        {
            if (!generic.Available) parts.Add(InstallerI18n.L(generic.UnavailableZh ?? "不可用", generic.UnavailableEn ?? "Unavailable"));
            if (generic.Dependencies.Length > 0) parts.Add(PartitionInventory.L("依赖：", "Dependencies: ") + string.Join(", ", generic.Dependencies.Select(PublicBuildId)));
        }
        return string.Join("\n", parts);
    }

    private static (BuildValidation Status, string? Model, string? Scope) GetAdaptationValidation(BuildRow row, string? packageDigest)
    {
        if (row.Adaptation?.Tests is { Length: > 0 } tests)
            return (BuildValidation.Recorded, null, string.Join("\n", tests.Select(test => test.Test + " · " + test.Result)));
        return GetBuildValidation(row.Id, row.Generic != null, packageDigest);
    }

    private static (BuildValidation Status, string? Model, string? Scope) GetBuildValidation(string id, bool generic, string? packageDigest)
    {
        // docs/FIRMWARE_VM_20261119.md covers the generic install, verification and recovery paths.
        if (generic && id is "microcode:amd" or "microcode:intel") return (BuildValidation.BuildOrVm, null, null);

        // docs/ONEXPLAYER_MICROCODE_20261119.md covers the physical OXP3 B-slot update.
        // The retained brand verification record binds that result to this OXP3 manifest.
        if (id == "onexplayer:intel-microcode" && string.Equals(packageDigest,
            "8c5a51ffbdce0b2b57d60e99865d14d465dc6a82f06378a42ef19705c184ed9f", StringComparison.OrdinalIgnoreCase))
            return (BuildValidation.Hardware, "OXP3", PartitionInventory.L("B 槽微码升级、重启与校验", "B-slot microcode update, reboot, and verification"));

        return (BuildValidation.Untested, null, null);
    }

    private static System.Windows.Shapes.Path BuildGlyph(string geometry, Brush stroke) => new()
    {
        Data = Geometry.Parse(geometry), Stroke = stroke, StrokeThickness = 1.5,
        StrokeStartLineCap = PenLineCap.Round, StrokeEndLineCap = PenLineCap.Round, StrokeLineJoin = PenLineJoin.Round,
        Width = 14, Height = 14, VerticalAlignment = VerticalAlignment.Center, IsHitTestVisible = false
    };

    private static StackPanel CreateBuildValidationBadge(BuildValidation status, string? model, string? scope)
    {
        var label = status switch
        {
            BuildValidation.Hardware => PartitionInventory.L("实机测试通过", "Hardware tested"),
            BuildValidation.BuildOrVm => PartitionInventory.L("编译或虚拟机验证通过", "Build or VM verified"),
            BuildValidation.Recorded => PartitionInventory.L("有测试记录", "Test records available"),
            _ => InstallerOptions.Adaptations == null ? PartitionInventory.L("未测试", "Untested")
                : PartitionInventory.L("暂无记录", "No test records")
        };
        var accent = BoilerBrush(status == BuildValidation.Hardware ? "#4C765B" : "#718092");
        var badge = new StackPanel { Orientation = Orientation.Horizontal,
            VerticalAlignment = VerticalAlignment.Center, Background = Brushes.Transparent, Margin = new(8, 0, 0, 0) };
        badge.Children.Add(BuildGlyph(status switch
        {
            BuildValidation.Recorded => "M 4,4 L 10,4 M 4,7 L 10,7 M 4,10 L 10,10",
            BuildValidation.Untested => "M 4,7 L 10,7",
            _ => "M 2,7 L 5.5,10.5 L 12,3.5"
        }, accent));
        if (status == BuildValidation.Hardware && !string.IsNullOrWhiteSpace(model))
        {
            badge.Children.Add(new TextBlock { Text = model, Foreground = accent, FontSize = 11,
                Margin = new(4, 0, 0, 0), VerticalAlignment = VerticalAlignment.Center });
            label += " · " + model;
        }
        if (!string.IsNullOrWhiteSpace(scope)) label += " · " + scope;
        badge.ToolTip = label;
        System.Windows.Automation.AutomationProperties.SetName(badge, label);
        return badge;
    }

    private Border CreateCustomBuildCard(BuildRow row, AdaptationCatalog? catalog)
    {
        var source = row.Source;
        var check = new CheckBox { Tag = row.Id, Content = new TextBlock { Text = row.Name, TextWrapping = TextWrapping.Wrap },
            IsChecked = source.IsChecked, IsEnabled = source.IsEnabled && !CustomBuildBusy, MinHeight = 44, Margin = new(0) };
        System.Windows.Automation.AutomationProperties.SetName(check, row.Name);
        check.Checked += (_, _) => SetBuildRow(row, true, new());
        check.Unchecked += (_, _) => SetBuildRow(row, false, new());

        var state = source.IsEnabled ? source.IsChecked == true ? PartitionInventory.L("已选择", "Selected")
            : PartitionInventory.L("可选择", "Available") : PartitionInventory.L("不可用", "Unavailable");
        var details = new TextBlock {
            Visibility = Visibility.Collapsed, Foreground = BoilerBrush("#61728A"), Margin = new(24, 2, 8, 8), TextWrapping = TextWrapping.Wrap };
        var open = PartitionInventory.L("展开详情", "Show details");
        var close = PartitionInventory.L("收起详情", "Hide details");
        var chevron = BuildGlyph("M 5,3 L 9,7 L 5,11", BoilerBrush("#718092"));
        chevron.RenderTransformOrigin = new Point(0.5, 0.5);
        var toggle = new Button { Content = chevron, MinWidth = 44, MinHeight = 44, Padding = new(0), Margin = new(0), Background = Brushes.Transparent };
        var (validation, model, scope) = GetAdaptationValidation(row, selectedDeviceDigest);
        var badge = CreateBuildValidationBadge(validation, model, scope);
        void SetDetailsLabel(string label)
        {
            toggle.ToolTip = label;
            System.Windows.Automation.AutomationProperties.SetName(toggle, label + " · " + row.Name);
        }
        SetDetailsLabel(open);
        System.Windows.Automation.AutomationProperties.SetHelpText(toggle, (string)badge.ToolTip);
        toggle.Click += (_, _) =>
        {
            var expanded = details.Visibility == Visibility.Collapsed;
            if (expanded && details.Text.Length == 0)
            {
                string notes;
                try { notes = BuildDetails(row, catalog); }
                catch (Exception error) when (error is IOException or UnauthorizedAccessException or JsonException or KeyNotFoundException or InvalidOperationException)
                {
                    notes = PartitionInventory.L("无法验证此构件的目录详情。", "The component details could not be verified.");
                }
                details.Text = BuildGroupLabel(BuildGroup(row.Id, row.Category)) + " · " + state + (notes.Length == 0 ? "" : "\n" + notes);
            }
            details.Visibility = expanded ? Visibility.Visible : Visibility.Collapsed;
            chevron.RenderTransform = expanded ? new RotateTransform(90) : Transform.Identity;
            SetDetailsLabel(expanded ? close : open);
        };
        var header = new Grid();
        header.ColumnDefinitions.Add(new ColumnDefinition());
        if (row.Category == "wireless" && row.Adaptation is { } entry)
        {
            header.ColumnDefinitions.Add(new ColumnDefinition());
            var summary = new TextBlock { Text = entry.Description.Display, Foreground = BoilerBrush("#61728A"),
                VerticalAlignment = VerticalAlignment.Center, TextWrapping = TextWrapping.Wrap, Margin = new(12, 4, 8, 4) };
            Grid.SetColumn(summary, 1);
            header.Children.Add(summary);
        }
        var badgeColumn = header.ColumnDefinitions.Count;
        header.ColumnDefinitions.Add(new ColumnDefinition { Width = GridLength.Auto });
        header.ColumnDefinitions.Add(new ColumnDefinition { Width = GridLength.Auto });
        header.Children.Add(check);
        Grid.SetColumn(badge, badgeColumn);
        header.Children.Add(badge);
        Grid.SetColumn(toggle, badgeColumn + 1);
        header.Children.Add(toggle);
        var content = new StackPanel();
        content.Children.Add(header);
        content.Children.Add(details);
        return new Border { Background = Brushes.White, BorderBrush = BoilerBrush("#DFE6F0"), BorderThickness = new(1),
            CornerRadius = new(8), Padding = new(8, 6, 8, 6), Margin = new(0, 0, 0, 8), Child = content };
    }

    private void RenderCustomBuildRows()
    {
        if (customRows == null || customSelectedOnlyFilter == null || customSelected == null || customPlanActions == null) return;
        var rows = CustomBuildRows();
        customRows.Children.Clear(); customPlanActions.Children.Clear(); customSelected.Children.Clear();
        var query = customSearch!.Text.Trim();
        var selected = rows.Where(IsEffectiveBuildSelection).ToArray();
        var graphicsSelected = optionsPanel.Selection.GraphicsProfile != null;
        var graphicsName = graphicsSelected && optionsPanel.GraphicsChoice.SelectedItem is ComboBoxItem { Content: TextBlock label }
            ? label.Text : null;
        if (customCategory == "cpu" && query.Length == 0)
            customRows.Children.Add(new TextBlock { Text = PartitionInventory.L("微码和调频默认不选择。启动时启用内核调频驱动；实际支持由内核和 BIOS 决定。请核对安装目标的 CPU 厂商。Intel 微码来自 Intel 官方仓库。", "Microcode and CPU frequency are unselected by default. The kernel frequency driver is activated at boot when supported by the kernel and BIOS. Check the CPU vendor of the installation target. Intel microcode comes from Intel’s official repository."), TextWrapping = TextWrapping.Wrap, Margin = new(0, 0, 0, 8) });
        if (customCategory == "repairs" && query.Length == 0 && deviceLegacyUpdateHold is CheckBox updateHold)
        {
            var hold = new CheckBox
            {
                Content = new TextBlock { Text = ((TextBlock)updateHold.Content).Text, TextWrapping = TextWrapping.Wrap },
                ToolTip = updateHold.ToolTip, IsChecked = updateHold.IsChecked, IsEnabled = !CustomBuildBusy, MinHeight = 48
            };
            hold.Checked += (_, _) => { if (!CustomBuildBusy) updateHold.IsChecked = true; };
            hold.Unchecked += (_, _) => { if (!CustomBuildBusy) updateHold.IsChecked = false; };
            customRows.Children.Add(hold);
        }

        var results = rows.Where(r => (query.Length > 0 || r.Category == customCategory)
            && (customSelectedOnlyFilter.IsChecked != true || IsEffectiveBuildSelection(r))
            && (query.Length == 0 || r.Id.Contains(query, StringComparison.OrdinalIgnoreCase) || r.Name.Contains(query, StringComparison.OrdinalIgnoreCase)
                || r.Adaptation?.Description.Display.Contains(query, StringComparison.OrdinalIgnoreCase) == true))
            .OrderByDescending(r => r.Source.IsEnabled).ThenBy(r => r.Generic != null).ThenBy(r => r.Name, StringComparer.CurrentCultureIgnoreCase).ToArray();
        var pages = Math.Max(1, (results.Length + 7) / 8); customPage = Math.Clamp(customPage, 0, pages - 1);
        customRows.Children.Add(new TextBlock { Text = InstallerI18n.Format($"{results.Length} 项 · 第 {customPage + 1} / {pages} 页", $"{results.Length} items · Page {customPage + 1} / {pages}"), Margin = new(0, 4, 0, 8), Foreground = BoilerBrush("#61728A") });
        var adaptations = InstallerOptions.Adaptations;
        foreach (var row in results.Skip(customPage * 8).Take(8)) customRows.Children.Add(CreateCustomBuildCard(row, adaptations));
        if (results.Length == 0)
        {
            var empty = query.Length > 0 || customSelectedOnlyFilter.IsChecked == true
                ? PartitionInventory.L("没有符合筛选条件的构件。", "No components match the filters.")
                : PartitionInventory.L("当前配置没有此类构件。", "The current configuration offers no components in this category.");
            customRows.Children.Add(new TextBlock { Text = empty, TextWrapping = TextWrapping.Wrap });
            if (query.Length > 0) { var clear = new Button { Content = PartitionInventory.L("清除搜索", "Clear search"), HorizontalAlignment = HorizontalAlignment.Left, MinHeight = 36 }; clear.Click += (_, _) => customSearch.Text = ""; customRows.Children.Add(clear); }
        }
        if (pages > 1)
        {
            var nav = new WrapPanel();
            var previous = new Button { Content = PartitionInventory.L("上一页", "Previous"), IsEnabled = customPage > 0, MinHeight = 36, Margin = new(0, 0, 8, 0) };
            var next = new Button { Content = PartitionInventory.L("下一页", "Next"), IsEnabled = customPage + 1 < pages, MinHeight = 36 };
            previous.Click += (_, _) => { customPage--; RenderCustomBuildRows(); }; next.Click += (_, _) => { customPage++; RenderCustomBuildRows(); };
            nav.Children.Add(previous); nav.Children.Add(next); customRows.Children.Add(nav);
        }
        var count = selected.Length + (graphicsSelected ? 1 : 0);
        customSelectedSection!.Visibility = count > 0 ? Visibility.Visible : Visibility.Collapsed;
        customPlanActions.Children.Add(new TextBlock { Text = InstallerI18n.Format($"已选择 {count} 项", $"Selected: {count}"), FontWeight = FontWeights.SemiBold, Margin = new(0, 0, 0, 8) });
        var actions = new WrapPanel();
        void AddAction(string zh, string en, Action action, bool enabled = true)
        {
            var button = new Button { Content = PartitionInventory.L(zh, en), IsEnabled = enabled, MinHeight = 44, Padding = new(8, 4, 8, 4), Margin = new(0, 0, 6, 6) };
            button.Click += (_, _) => { try { action(); } catch (Exception error) { customStatus!.Text = error.Message; } }; actions.Children.Add(button);
        }
        AddAction("复制方案信息", "Copy plan information", () => { Clipboard.SetText(CustomBuildPlan()); customStatus!.Text = PartitionInventory.L("方案信息已复制。", "Plan information copied."); });
        AddAction("粘贴方案信息", "Paste plan information", () =>
        {
            customStatus!.Text = "";
            customPastePanel!.Visibility = Visibility.Visible;
            customPaste!.Focus();
            customPaste.Text = Clipboard.GetText();
            customPaste.CaretIndex = customPaste.Text.Length;
        }, !CustomBuildBusy);
        AddAction("清空清单", "Clear selection", ClearCustomBuildSelection, !CustomBuildBusy);
        customPlanActions.Children.Add(actions);
        customPlanActions.Children.Add(customPastePanel!); customPlanActions.Children.Add(customStatus!);
        void AddSelected(string label, Action removeSelection)
        {
            var line = new DockPanel { Margin = new(0, 2, 0, 2) };
            var remove = new Button { Content = PartitionInventory.L("移除", "Remove"), IsEnabled = !CustomBuildBusy, MinHeight = 36, Margin = new(6, 0, 0, 0) };
            DockPanel.SetDock(remove, Dock.Right); line.Children.Add(remove);
            line.Children.Add(new TextBlock { Text = label, TextWrapping = TextWrapping.Wrap, VerticalAlignment = VerticalAlignment.Center });
            remove.Click += (_, _) => removeSelection();
            customSelected.Children.Add(line);
        }
        if (graphicsName != null) AddSelected(graphicsName, () => { optionsPanel.GraphicsChoice.SelectedIndex = 0; QueueCustomBuildRefresh(); });
        foreach (var row in selected)
            AddSelected(row.Name, () => SetBuildRow(row, false, new()));
    }
    private void ClearCustomBuildSelection()
    {
        if (CustomBuildBusy) return;
        foreach (var row in CustomBuildRows().Where(r => r.Source.IsEnabled)) SetBuildRow(row, false, new());
        optionsPanel.GraphicsChoice.SelectedIndex = 0;
        QueueCustomBuildRefresh();
    }

    private void SetBuildRow(BuildRow row, bool selected, HashSet<string> seen)
    {
        if (CustomBuildBusy || !seen.Add(row.Id)) return;
        var rows = CustomBuildRows();
        if (!selected && row.Id == SleepSwitcherId) restoreSleepSwitcherWithDecky = false;
        row.Source.IsChecked = selected && row.Source.IsEnabled;
        if (row.Generic == null) return;
        if (selected)
            foreach (var dep in row.Generic.Dependencies)
                if (rows.FirstOrDefault(r => r.Generic?.Id == dep) is BuildRow dependency) SetBuildRow(dependency, true, seen);
        if (!selected)
            foreach (var dependent in rows.Where(r => r.Generic?.Dependencies.Contains(row.Generic.Id) == true)) SetBuildRow(dependent, false, seen);
    }
    private bool IsEffectiveBuildSelection(BuildRow row) => row.Source.IsChecked == true && !(row.Id == "core:decky" && deviceLegacyChoices.TryGetValue("oxp3:decky", out var legacyDecky) && legacyDecky.IsChecked == true);
    private string CustomBuildIds() => string.Join("\n", CustomBuildRows().Where(IsEffectiveBuildSelection).Select(r => r.Id).Concat(optionsPanel.Selection.GraphicsProfile is string graphics ? new[] { graphics } : Array.Empty<string>()).OrderBy(id => id, StringComparer.Ordinal));
    private string CustomBuildModelId() => selectedDevicePackage == null ? "generic"
        : displayedDeviceMetadata is JsonElement metadata && metadata.TryGetProperty("id", out var id)
            ? id.GetString() ?? selectedDevicePackage : selectedDevicePackage;
    private string CustomBuildPlan() => $"model: {CustomBuildModelId()}\npackage-sha256: {selectedDeviceDigest ?? "none"}\n{CustomBuildIds()}";

    private void ApplyCustomBuildPlan(string input)
    {
        using var reader = new StringReader(input.TrimStart());
        var model = reader.ReadLine();
        if (model?.StartsWith("name:", StringComparison.Ordinal) == true) model = reader.ReadLine();
        if (model?.StartsWith("model:", StringComparison.Ordinal) != true)
        {
            ApplyCustomBuildIds(input);
            return;
        }

        var package = reader.ReadLine();
        if (package?.StartsWith("package-sha256:", StringComparison.Ordinal) != true)
            throw new InvalidOperationException(PartitionInventory.L("方案不完整，请重新复制方案信息。", "The plan is incomplete. Copy the plan information again."));
        if (!string.Equals(model["model:".Length..].Trim(), CustomBuildModelId(), StringComparison.Ordinal)
            || !string.Equals(package["package-sha256:".Length..].Trim(), selectedDeviceDigest ?? "none", StringComparison.OrdinalIgnoreCase))
            throw new InvalidOperationException(PartitionInventory.L("请先选择与此方案相同的机型和机型包版本。", "Select the same model and model package version as this plan first."));
        ApplyCustomBuildSelection(reader.ReadToEnd(), replace: true);
    }

    private void ApplyCustomBuildIds(string input) => ApplyCustomBuildSelection(input, replace: false);

    private void ApplyCustomBuildSelection(string input, bool replace)
    {
        if (CustomBuildBusy) throw new InvalidOperationException(PartitionInventory.L("当前任务进行中，请稍后再修改。", "A task is in progress; change selections afterwards."));
        var ids = input.Split(new[] { '\r', '\n', ',', ';', ' ', '\t' }, StringSplitOptions.RemoveEmptyEntries).Distinct(StringComparer.Ordinal).ToArray();
        if (ids.Length == 0 && !replace) throw new InvalidOperationException(PartitionInventory.L("请先粘贴方案信息。", "Paste plan information first."));
        var gpuIds = ids.Where(id => id.StartsWith("graphics:", StringComparison.Ordinal)).ToArray();
        if (gpuIds.Length > 1 || ids.Count(InstallerOptions.CpuComponents.Contains) > 1 || ids.Count(InstallerOptions.CpuFrequencyComponents.Contains) > 1)
            throw new InvalidOperationException(PartitionInventory.L("只能选择一个 CPU 厂商和一个 GPU 型号；未更改任何选择。", "Choose at most one CPU vendor and one GPU profile; no selections were changed."));
        var gpuChoice = gpuIds.Length == 0 ? null : optionsPanel.GraphicsChoice.Items.OfType<ComboBoxItem>().FirstOrDefault(item => (string?)item.Tag == gpuIds[0]);
        if (gpuIds.Length > 0 && (gpuChoice == null || !optionsPanel.GenericHardwareAllowed))
            throw new InvalidOperationException(PartitionInventory.L("GPU 型号不可用；未更改任何选择。", "GPU profile unavailable; no selections were changed."));
        ids = ids.Except(gpuIds).ToArray();
        var rows = CustomBuildRows();
        var byId = rows.GroupBy(r => r.Id, StringComparer.Ordinal).ToDictionary(g => g.Key, g => g.ToArray(), StringComparer.Ordinal);
        if (ids.Any(id => !byId.TryGetValue(id, out var choices) || choices.Length != 1
            || (!choices[0].Source.IsEnabled && !(replace && IsEffectiveBuildSelection(choices[0])))))
            throw new InvalidOperationException(PartitionInventory.L("列表包含未知、不可用或不属于当前机型的项目；未更改任何选择。", "The list contains an unknown, unavailable, or wrong-model item; no selections were changed."));
        // Validate the complete dependency closure before touching any source control.
        bool CanSelect(BuildRow row, HashSet<string> seen)
        {
            if (!seen.Add(row.Id)) return true;
            if (!row.Source.IsEnabled) return replace && IsEffectiveBuildSelection(row);
            if (IsStaticDeckyConsumer(row.Source) && deviceLegacyBridge != null && (!deviceLegacyChoices.TryGetValue("oxp3:decky", out var provider) || !provider.IsEnabled)) return false;
            return row.Generic == null || row.Generic.Dependencies.All(dep =>
                rows.FirstOrDefault(r => r.Generic?.Id == dep) is BuildRow dependency && CanSelect(dependency, seen));
        }
        if (ids.Any(id => !CanSelect(byId[id][0], new())))
            throw new InvalidOperationException(PartitionInventory.L("项目依赖不可用；未更改任何选择。", "A required dependency is unavailable; no selections were changed."));
        if (replace)
        {
            if (ids.Concat(gpuIds).OrderBy(id => id, StringComparer.Ordinal).SequenceEqual(CustomBuildIds().Split('\n', StringSplitOptions.RemoveEmptyEntries))) return;
            ClearCustomBuildSelection();
        }
        foreach (var id in ids)
            if (byId[id][0].Source.IsEnabled) SetBuildRow(byId[id][0], true, new());
        if (gpuChoice != null) optionsPanel.GraphicsChoice.SelectedItem = gpuChoice;
        QueueCustomBuildRefresh();
    }
    private async Task SwitchCustomBuildModelAsync()
    {
        if (customBuildRefreshing || customBuildSwitchingDevice || CustomBuildBusy || customModel?.SelectedItem is not ComboBoxItem { Tag: ComboBoxItem target } || deviceList == null) return;
        var previous = deviceList.SelectedItem;
        var requestedId = ((JsonElement)target.Tag).GetProperty("id").GetString();
        customBuildSwitchingDevice = true; customModel.IsEnabled = false;
        try
        {
            updatingDeviceList = true; deviceList.SelectedItem = target; updatingDeviceList = false;
            if (!CanUseChosenDevice) throw new InvalidOperationException(PartitionInventory.L("该机型只有适配指南或当前不可用。", "This model is guide-only or unavailable."));
            await DeviceAction(SelectChosenDeviceAsync);
            if (deviceActionError != null) throw new InvalidOperationException(deviceActionError);
            if (selectedDevicePackage == null || displayedDeviceMetadata is not JsonElement applied || !applied.TryGetProperty("id", out var appliedId) || appliedId.GetString() != requestedId)
                throw new InvalidOperationException(PartitionInventory.L("机型包未应用，当前方案保持不变。", "The package was not applied; the current plan remains unchanged."));
        }
        catch (Exception error)
        {
            updatingDeviceList = true; deviceList.SelectedItem = previous; updatingDeviceList = false;
            customStatus!.Text = error.Message;
        }
        finally { updatingDeviceList = false; customBuildSwitchingDevice = false; RefreshCustomBuild(); }
    }
}
