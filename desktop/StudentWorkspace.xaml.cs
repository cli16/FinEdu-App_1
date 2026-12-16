using System.Windows;
using System.Windows.Automation;
using System.Windows.Controls;
using System.Windows.Media;
using System.Windows.Shapes;

namespace FinEduApp;

public partial class StudentWorkspace : UserControl
{
    private const string NoteHint = "目标和偏好会随答疑、练习发送给 AI，勿填个人信息。";
    private Backend? service;
    private CancellationToken token;
    private int session, request, pageEnd, selected;
    private StudyRound[] rounds = [];
    private bool editing;
    internal event Action<string>? PreviewChanged;
    internal event Action? Back;

    public StudentWorkspace() => InitializeComponent();

    internal void Connect(Backend? backend, CancellationToken ct)
    {
        session++;
        request++;
        service = backend;
        token = ct;
        pageEnd = selected = 0;
        rounds = [];
        StudyCount.Text = TrendLabel.Text = ReportBody.Text = RoundTime.Text = RoundFeedback.Text = "";
        RoundTitle.Text = "本轮详情";
        ReportTitle.Text = "AI 阶段评价";
        RoundTopics.Text = RoundMistakes.Text = "暂无记录";
        ReportState.Text = "";
        MemoryInput.Clear();
        MemoryStatus.Text = NoteHint;
        editing = false;
        SaveMemory.IsEnabled = MemoryInput.IsEnabled = Older.IsEnabled = Newer.IsEnabled = false;
        FeedbackPanel.Visibility = Visibility.Collapsed;
        EmptyTrend.Visibility = Visibility.Visible;
        Trend.Children.Clear();
        PreviewChanged?.Invoke("每 5 次成绩生成阶段评价");
        if (backend != null) Refresh();
    }

    internal async void Refresh(int end = 0)
    {
        if (service is not { } api) return;
        var id = ++request;
        var ct = token;
        try
        {
            do
            {
                var data = await api.Workspace(end, ct);
                if (id != request || ct.IsCancellationRequested) return;
                if (pageEnd != end || rounds.LastOrDefault()?.Number != data.Rounds.LastOrDefault()?.Number)
                {
                    rounds = data.Rounds;
                    pageEnd = end;
                    if (rounds.Length > 0) SelectRound(rounds[^1]);
                }
                StudyCount.Text = $"共 {data.Total} 次成绩";
                Older.IsEnabled = rounds.FirstOrDefault()?.Number > 1;
                Newer.IsEnabled = rounds.LastOrDefault()?.Number < data.Total;
                EmptyTrend.Visibility = rounds.Length == 0 ? Visibility.Visible : Visibility.Collapsed;
                if (rounds.Length > 0)
                    TrendLabel.Text = $"均分 {rounds.Average(r => r.Score):0.#}   ·   点击分数查看该轮";

                if (!editing && !MemoryInput.IsEnabled)
                {
                    MemoryInput.Text = data.Note;
                    editing = false;
                    MemoryInput.IsEnabled = SaveMemory.IsEnabled = true;
                    MemoryStatus.Text = NoteHint;
                }
                var remaining = 5 - data.Total % 5;
                ReportState.Text = data.Generating ? "新评价生成中…" :
                    (data.Total / 5 * 5 > data.ReportEnd ? "上次未生成新评价。 " : "") + $"再记录 {remaining} 次生成下一份评价";
                if (data.ReportEnd > 0)
                {
                    ReportTitle.Text = $"AI 阶段评价  ·  第 {data.ReportEnd - 4}–{data.ReportEnd} 次";
                    if (ReportBody.Text != data.Report) ReportBody.Text = data.Report;
                }
                else ReportBody.Text = "每 5 次有效成绩，AI 会结合这 5 次的知识点和错题给出复习建议。";
                PreviewChanged?.Invoke(data.ReportEnd > 0 ? data.Report.ReplaceLineEndings(" ")
                    .Replace("**", "").Replace("`", "").TrimStart('#', '*', ' ') :
                    $"已记录 {data.Total} 次 · {ReportState.Text}");
                if (!data.Generating) return;
                await Task.Delay(1500, ct);
            } while (id == request);
        }
        catch (Exception ex) when (id == request && !ct.IsCancellationRequested)
        {
            ReportState.Text = ex is ServiceError ? ex.Message : "暂时无法读取，请重新打开最近状态。";
        }
        catch (Exception) when (id != request || ct.IsCancellationRequested) { }
    }

    private void SelectRound(StudyRound row)
    {
        selected = row.Number;
        RoundTitle.Text = $"第 {row.Number} 次  ·  {row.Score:0.##} 分";
        RoundTime.Text = row.Time.LocalDateTime.ToString("yyyy.MM.dd   HH:mm");
        RoundTopics.Text = string.Join("   /   ", row.Topics);
        RoundMistakes.Text = row.Mistakes.Length == 0 ? "本轮没有错题" : string.Join("\n\n", row.Mistakes);
        FeedbackPanel.Visibility = Visibility.Visible;
        FeedbackPanel.IsExpanded = false;
        RoundFeedback.Text = row.Feedback;
        DetailScroll.ScrollToTop();
        DrawChart();
    }

    private void DrawChart()
    {
        Trend.Children.Clear();
        var width = Trend.ActualWidth;
        if (rounds.Length == 0 || width < 100) return;
        var teal = (Brush)FindResource("Teal");
        var muted = (Brush)FindResource("Muted");
        void Place(FrameworkElement child, double left, double top)
        {
            Canvas.SetLeft(child, left);
            Canvas.SetTop(child, top);
            Trend.Children.Add(child);
        }
        foreach (var mark in new[] { 0, 50, 100 })
        {
            var y = 130 - mark;
            Place(new Line { X2 = width - 44, Stroke = (Brush)FindResource("Line") }, 32, y);
            Place(new TextBlock { Text = $"{mark}", Foreground = muted, FontSize = 11 }, 0, y - 8);
        }
        var line = new Polyline { Stroke = teal, StrokeThickness = 2.5, StrokeLineJoin = PenLineJoin.Round };
        Trend.Children.Add(line);
        for (var i = 0; i < rounds.Length; i++)
        {
            var row = rounds[i];
            var x = rounds.Length == 1 ? width / 2 : 54 + i * (width - 82) / (rounds.Length - 1);
            var y = 130 - row.Score;
            line.Points.Add(new Point(x, y));
            var active = selected == row.Number;
            var label = $"第 {row.Number} 次，{row.Score:0.##} 分";
            var dot = new Button { Width = 52, Height = 38, Background = Brushes.Transparent,
                BorderThickness = default, Padding = default, ToolTip = label };
            var group = new StackPanel();
            group.Children.Add(new TextBlock { Text = $"{row.Score:0.##}", FontSize = 12, Foreground = teal,
                FontWeight = active ? FontWeights.Bold : FontWeights.Normal, HorizontalAlignment = HorizontalAlignment.Center });
            group.Children.Add(new Ellipse { Width = 12, Height = 12, Stroke = teal, StrokeThickness = 2.5,
                Fill = active ? teal : Brushes.White });
            dot.Content = group;
            AutomationProperties.SetAutomationId(dot, $"Grade_{row.Number}");
            AutomationProperties.SetName(dot, label);
            dot.Click += (_, _) => SelectRound(row);
            Place(dot, x - 26, y - 27);
            Place(new TextBlock { Text = $"第{row.Number}次", FontSize = 11, Foreground = active ? teal : muted,
                Width = 54, TextAlignment = TextAlignment.Center }, x - 27, 142);
        }
    }

    private void NoteEdited(object sender, TextChangedEventArgs e)
    {
        editing = true;
        MemoryStatus.Text = "尚未保存 · " + NoteHint;
    }

    private async void Save(object sender, RoutedEventArgs e)
    {
        if (service is not { } api) return;
        var version = session;
        SaveMemory.IsEnabled = MemoryInput.IsEnabled = false;
        editing = true;
        try
        {
            var saved = await api.SaveNote(MemoryInput.Text, token);
            if (session != version) return;
            MemoryInput.Text = saved.Note;
            editing = false;
            MemoryStatus.Text = "已保存 · " + NoteHint;
        }
        catch (Exception)
        {
            if (version == session) MemoryStatus.Text = "未能保存，请重试。";
        }
        finally
        {
            if (version == session) SaveMemory.IsEnabled = MemoryInput.IsEnabled = true;
        }
    }

    private void ResizeChart(object sender, SizeChangedEventArgs e) => DrawChart();
    private void ShowOlder(object sender, RoutedEventArgs e) => Refresh(rounds[0].Number - 1);
    private void ShowNewer(object sender, RoutedEventArgs e) => Refresh(rounds[^1].Number + 10);
    private void GoBack(object sender, RoutedEventArgs e) => Back?.Invoke();
}
