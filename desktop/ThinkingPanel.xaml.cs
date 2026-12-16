using System.Windows;
using System.Windows.Automation;
using System.Windows.Controls;
using System.Windows.Input;
using System.Windows.Media;
using System.Windows.Threading;

namespace FinEduApp;

/// <summary>
/// The collapsible thinking chain of one answer. The header toggles the body, which is a bounded
/// scroll area because a reasoning model can return far more text than fits on screen. An empty
/// text collapses the whole control, so callers can bind it straight to an optional reasoning
/// string without extra visibility logic.
/// </summary>
public partial class ThinkingPanel : UserControl
{
    public static readonly DependencyProperty TextProperty = DependencyProperty.Register(
        nameof(Text), typeof(string), typeof(ThinkingPanel), new PropertyMetadata("", OnTextChanged));

    public static readonly DependencyProperty IsExpandedProperty = DependencyProperty.Register(
        nameof(IsExpanded), typeof(bool), typeof(ThinkingPanel),
        new PropertyMetadata(false, OnExpandedChanged));

    public string Text
    {
        get => (string)GetValue(TextProperty);
        set => SetValue(TextProperty, value);
    }

    public bool IsExpanded
    {
        get => (bool)GetValue(IsExpandedProperty);
        set => SetValue(IsExpandedProperty, value);
    }

    public ThinkingPanel()
    {
        InitializeComponent();
        UpdateVisual();
    }

    private static void OnTextChanged(DependencyObject d, DependencyPropertyChangedEventArgs e)
    {
        var panel = (ThinkingPanel)d;
        // A different thinking chain always starts collapsed, however the previous one was left;
        // an identical text (the usual re-render on every poll) keeps the current state.
        panel.SetCurrentValue(IsExpandedProperty, false);
        panel.UpdateVisual();
    }

    private static void OnExpandedChanged(DependencyObject d, DependencyPropertyChangedEventArgs e)
    {
        if (d is ThinkingPanel panel) panel.UpdateVisual();
    }

    private void OnToggle(object sender, RoutedEventArgs e)
    {
        if (Visibility != Visibility.Visible) return;
        SetCurrentValue(IsExpandedProperty, !IsExpanded);
    }

    private void UpdateVisual()
    {
        var text = (Text ?? "").Trim();
        var hasText = text.Length > 0;
        var expanded = hasText && IsExpanded;

        BodyText.Text = text;
        Body.Visibility = expanded ? Visibility.Visible : Visibility.Collapsed;
        Visibility = hasText ? Visibility.Visible : Visibility.Collapsed;
        Chevron.Text = expanded ? "\uE70E" : "\uE70D";
        State.Text = expanded ? "收起" : "展开";
        Toggle.IsEnabled = hasText;
        ToolTip = expanded ? "点击收起思考过程" : "点击展开思考过程";
        AutomationProperties.SetAutomationId(this, "ThinkingPanel");
        AutomationProperties.SetName(Toggle, hasText
            ? $"思考过程，共 {text.Length} 字，{(expanded ? "已展开" : "已收起")}"
            : "思考过程");
        AutomationProperties.SetHelpText(Toggle, expanded ? "点击收起思考过程" : "点击展开思考过程");
        AutomationProperties.SetName(Scroller, "思考内容");
        if (expanded) Dispatcher.BeginInvoke(new Action(() => Scroller.ScrollToHome()), DispatcherPriority.Background);
    }

    private void ForwardWheel(object sender, MouseWheelEventArgs e)
    {
        // Keep the wheel useful inside a short body: only consume it while the body itself scrolls.
        var scrollable = Scroller.ScrollableHeight > 0;
        if (scrollable && (e.Delta > 0 ? Scroller.VerticalOffset > 0 : Scroller.VerticalOffset < Scroller.ScrollableHeight))
            return;
        e.Handled = true;
        var forwarded = new MouseWheelEventArgs(e.MouseDevice, e.Timestamp, e.Delta)
        {
            RoutedEvent = UIElement.MouseWheelEvent,
            Source = this,
        };
        if (VisualTreeHelper.GetParent(this) is UIElement parent)
            parent.RaiseEvent(forwarded);
    }
}
