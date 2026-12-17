using System.Windows;
using System.Windows.Controls;

namespace FinEduApp;

public partial class WorkflowSidebar : UserControl
{
    private WorkflowStep[] steps = [];
    internal event Action? Changed;
    internal event RoutedEventHandler? StopRequested;
    internal bool Auto => AutoDelegate.IsChecked == true;

    public WorkflowSidebar()
    {
        InitializeComponent();
        UpdateCost();
    }

    internal void SetConversation(bool enabled)
    {
        AutoDelegate.IsChecked = enabled;
        Scroll.ScrollToTop();
    }

    internal void ShowRun(WorkflowStep[]? snapshot, bool active)
    {
        snapshot ??= [];
        if (!steps.SequenceEqual(snapshot))
        {
            steps = snapshot;
            WorkflowSteps.ItemsSource = steps;
        }
        Execution.Visibility = steps.Length > 0 ? Visibility.Visible : Visibility.Collapsed;
        var executing = active && steps.Length > 0;
        WorkflowProgress.Text = (executing ? "本轮" : "最近一次") +
            $"  {steps.Count(s => s.State == "completed")} / {steps.Length}";
        WorkflowStop.Visibility = executing ? Visibility.Visible : Visibility.Collapsed;
        if (!active && steps is [{ State: "completed" }]) WorkflowProgress.Text = "主对话直接回答 · 未委派";
        Setup.Visibility = executing ? Visibility.Collapsed : Visibility.Visible;
    }

    private void UpdateCost()
    {
        WorkflowCost.Text = Auto ? "每轮最多委派 8 个子代理\n含决策和汇总，最多 10 次请求" : "仅主对话 · 每轮 1 次请求";
        Changed?.Invoke();
    }

    private void SelectionChanged(object sender, RoutedEventArgs e) => UpdateCost();
    private void CloseClick(object sender, RoutedEventArgs e) => Visibility = Visibility.Collapsed;
    private void StopClick(object sender, RoutedEventArgs e) => StopRequested?.Invoke(this, e);
}
