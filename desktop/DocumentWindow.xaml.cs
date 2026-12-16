using System.IO;
using System.Windows;
using System.Windows.Automation;

namespace FinEduApp;

/// <summary>
/// In-app Markdown + LaTeX document preview used for delivered Markdown files.
/// </summary>
public partial class DocumentWindow : Window
{
    private readonly string? path;
    private readonly string markdown;

    internal DocumentWindow(string path) : this(path, File.ReadAllText(path), null) { }

    /// <summary>In-app preview for a study report; no file is opened and the external-open button is hidden.</summary>
    internal static DocumentWindow ForReport(string week, string markdown)
    {
        var title = "周报 · " + week;
        var window = new DocumentWindow(null, markdown, title);
        window.PreviewLabel.Text = "学习周报 · 应用内预览";
        window.OpenExternal.Visibility = Visibility.Collapsed;
        return window;
    }

    private DocumentWindow(string? path, string markdown, string? reportTitle)
    {
        InitializeComponent();
        this.path = path;
        this.markdown = markdown;
        if (reportTitle == null)
        {
            Title = "FinEdu 文档预览";
            AutomationProperties.SetName(this, "FinEdu 文档预览");
            TitleText.Text = "文档预览 · " + Path.GetFileName(path);
            var bytes = new FileInfo(path!).Length;
            MetaText.Text = bytes < 1024 ? $"Markdown · {bytes} B" : $"Markdown · {bytes / 1024.0:0.#} KB";
        }
        else
        {
            Title = reportTitle;
            AutomationProperties.SetName(this, reportTitle);
            TitleText.Text = reportTitle;
            var bytes = System.Text.Encoding.UTF8.GetByteCount(markdown);
            MetaText.Text = bytes < 1024 ? $"Markdown · {bytes} B" : $"Markdown · {bytes / 1024.0:0.#} KB";
        }
        Document.Text = markdown;
    }

    private void CloseClick(object sender, RoutedEventArgs e) => Close();

    private void OpenExternalClick(object sender, RoutedEventArgs e)
    {
        if (path == null) return;
        try
        {
            DeliveryOpen.External(path);
        }
        catch (Exception ex)
        {
            MessageBox.Show(this, $"无法打开文件：{ex.Message}", "打开失败", MessageBoxButton.OK, MessageBoxImage.Warning);
        }
    }
}
