using System.Windows;
using System.Windows.Controls;

namespace FinEduApp;

public partial class WorkflowSidebar : UserControl
{
    private sealed record StepRow(string Title, string Status, string State, string Task, string Result, string Dependency);
    private StepRow[] rows = [];
    internal event RoutedEventHandler? StopRequested;

    public WorkflowSidebar() => InitializeComponent();

    internal void Open()
    {
        Visibility = Visibility.Visible;
        Scroll.ScrollToTop();
    }

    internal void ShowRun(WorkflowStep[]? snapshot, bool active)
    {
        var steps = snapshot ?? [];
        if (steps.Length == 0) Visibility = Visibility.Collapsed;
        var next = steps.Select((step, index) =>
        {
            bool child = index > 0 && index < steps.Length - 1;
            var title = child ? $"#{index}  {step.Title}" : step.Title;
            var deps = step.DependsOn ?? [];
            var pending = deps.Where(n => n > 0 && n < steps.Length && steps[n].State != "completed").ToArray();
            bool waiting = step.State == "queued" && pending.Length > 0;
            var dependency = deps.Length == 0 ? "" : (waiting ? "等待 " : "依赖 ") +
                string.Join("、", (waiting ? pending : deps).Select(n => $"#{n}"));
            var status = child && step.State == "queued" && !waiting ? "排队中" : step.Status;
            return new StepRow(title, status, step.State, step.Task, step.Result, dependency);
        }).ToArray();
        if (!rows.SequenceEqual(next))
        {
            rows = next;
            WorkflowSteps.ItemsSource = rows;
        }
        RunHeader.Visibility = Execution.Visibility = steps.Length > 0 ? Visibility.Visible : Visibility.Collapsed;
        var executing = active && steps.Length > 0;
        var running = steps.Count(s => s.State == "running");
        WorkflowProgress.Text = (running > 1 ? $"{running} 个并行中" : executing ? "本轮" : "最近一次") +
            $"  {steps.Count(s => s.State == "completed")} / {steps.Length}";
        WorkflowStop.Visibility = executing ? Visibility.Visible : Visibility.Collapsed;
        if (!active && steps is [{ State: "completed" }]) WorkflowProgress.Text = "主对话直接回答 · 未委派";
    }

    private void CloseClick(object sender, RoutedEventArgs e) => Visibility = Visibility.Collapsed;
    private void StopClick(object sender, RoutedEventArgs e) => StopRequested?.Invoke(this, e);
}
