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

    internal DocumentWindow(string path)
    {
        InitializeComponent();
        this.path = path;
        markdown = File.ReadAllText(path);
        Title = "FinEdu 文档预览";
        AutomationProperties.SetName(this, "FinEdu 文档预览");
        TitleText.Text = "文档预览 · " + Path.GetFileName(path);
        var bytes = new FileInfo(path).Length;
        MetaText.Text = bytes < 1024 ? $"Markdown · {bytes} B" : $"Markdown · {bytes / 1024.0:0.#} KB";
        Document.Text = markdown;
    }

    private void CloseClick(object sender, RoutedEventArgs e) => Close();

    private void OpenExternalClick(object sender, RoutedEventArgs e)
    {
        try
        {
            DeliveryOpen.External(path!);
        }
        catch (Exception ex)
        {
            MessageBox.Show(this, $"无法打开文件：{ex.Message}", "打开失败", MessageBoxButton.OK, MessageBoxImage.Warning);
        }
    }
}
