using System.IO;
using System.Windows;
using System.Windows.Automation;
using System.Windows.Controls;
using System.Windows.Media;

namespace FinEduApp;

public partial class SettingsWindow : Window
{
    internal sealed record NavPage(string Title, string Icon, bool HasContent)
    {
        public override string ToString() => Title;
    }

    private static readonly NavPage[] Pages = [
        new("密钥设置", "\uE72E", true),
        new("关于 FinEdu", "\uE946", false)
    ];

    private readonly Status initial;
    private readonly Backend service;
    private readonly CancellationToken lifetime;
    private KeySettings? keyPage;
    private FrameworkElement? aboutPage;
    private bool initialized;
    internal Status Current { get; private set; }
    internal bool Changed => Current != initial;

    internal SettingsWindow(Backend service, Status status, CancellationToken lifetime)
    {
        InitializeComponent();
        this.service = service;
        this.lifetime = lifetime;
        initial = status;
        Current = status;
        Nav.ItemsSource = Pages;
        Nav.SelectedIndex = 0;
        initialized = true;
        Select(Pages[0]);
    }

    private void NavChanged(object sender, SelectionChangedEventArgs e)
    {
        if (initialized && Nav.SelectedItem is NavPage page) Select(page);
    }

    private void Select(NavPage page)
    {
        PageTitle.Text = page.Title;
        if (!page.HasContent) { Page.Content = aboutPage ??= CreateAboutPage(); return; }
        keyPage ??= CreateKeyPage();
        Page.Content = keyPage;
    }

    private KeySettings CreateKeyPage()
    {
        var view = new KeySettings(service, Current, lifetime);
        view.StatusChanged += status => Current = status;
        return view;
    }

    private FrameworkElement CreateAboutPage()
    {
        var meta = AppMeta.Load();
        var ink = (Brush)FindResource("Ink");
        var muted = (Brush)FindResource("Muted");
        var teal = (Brush)FindResource("Teal");
        var line = (Brush)FindResource("Line");
        var panel = new StackPanel { MaxWidth = 480, HorizontalAlignment = HorizontalAlignment.Left, VerticalAlignment = VerticalAlignment.Top };
        panel.Children.Add(new TextBlock { Text = $"{meta.Name} AI 教育工作台", FontSize = 19, FontWeight = FontWeights.Bold, Foreground = ink });
        var version = meta.Version.Length > 0
            ? $"版本 {meta.Version}" + (meta.Codename.Length > 0 ? $"（{meta.Codename}）" : "")
            : "版本未知";
        var versionText = new TextBlock { Text = version, Margin = new Thickness(0, 8, 0, 14), Foreground = teal, FontSize = 13 };
        AutomationProperties.SetAutomationId(versionText, "AboutVersion");
        panel.Children.Add(versionText);
        panel.Children.Add(new TextBlock { Text = meta.Description, TextWrapping = TextWrapping.Wrap, Foreground = muted });

        var dataDir = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "FinEduApp");
        panel.Children.Add(AboutCard(ink, muted, line, "本机数据", [
            $"数据目录：{dataDir}",
            "账户数据 account.json：只保存加盐口令哈希，不含明文口令。",
            "密钥密文 secret.dpapi：由当前 Windows 账户的 DPAPI 与登录口令派生的熵加密，没有正确口令无法解开。",
            "对话与任务记录只保存在内存中，关闭应用后即清空。"
        ]));
        panel.Children.Add(AboutCard(ink, muted, line, "第三方许可", [
            "Markdown 与 LaTeX 渲染使用 Markdig、WpfMath 等开源组件，许可与移植范围见仓库 THIRD_PARTY_NOTICES.md。",
            "思考档位滑块为项目自有 WPF 自绘设计，仅风格参考 Codex，不参考或移植其他开源项目。"
        ]));
        return panel;
    }

    private static Border AboutCard(Brush ink, Brush muted, Brush line, string title, string[] lines)
    {
        var stack = new StackPanel();
        stack.Children.Add(new TextBlock { Text = title, FontWeight = FontWeights.SemiBold, FontSize = 13, Foreground = ink });
        foreach (var text in lines)
            stack.Children.Add(new TextBlock { Text = text, Margin = new Thickness(0, 6, 0, 0), FontSize = 13, Foreground = muted, TextWrapping = TextWrapping.Wrap });
        return new Border
        {
            Background = new SolidColorBrush(Color.FromRgb(0xF3, 0xF6, 0xF6)),
            BorderBrush = line,
            BorderThickness = new Thickness(1),
            CornerRadius = new CornerRadius(10),
            Padding = new Thickness(14, 12, 14, 12),
            Margin = new Thickness(0, 16, 0, 0),
            Child = stack
        };
    }
}
