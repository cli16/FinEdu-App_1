using System.Windows;
using System.Windows.Automation;
using System.Windows.Controls;

namespace FinEduApp;

internal static class StudyReviewDialog
{
    // Closing or pressing Escape never grants approval.
    internal static bool? Ask(Window owner, string title, string note, string text, string accept, string decline)
    {
        var panel = new DockPanel { Margin = new Thickness(22) };
        var dialog = new Window
        {
            Owner = owner, Title = title, WindowStartupLocation = WindowStartupLocation.CenterOwner,
            Width = Math.Min(620, owner.ActualWidth), Height = Math.Min(540, owner.ActualHeight),
            MinWidth = 350, MinHeight = 260, ShowInTaskbar = false, Content = panel,
            FontFamily = owner.FontFamily, FontSize = 14
        };
        var intro = new TextBlock { Text = note, TextWrapping = TextWrapping.Wrap, Margin = new Thickness(0, 0, 0, 14) };
        DockPanel.SetDock(intro, Dock.Top);
        panel.Children.Add(intro);
        var actions = new StackPanel { Orientation = Orientation.Horizontal, HorizontalAlignment = HorizontalAlignment.Right };
        DockPanel.SetDock(actions, Dock.Bottom);
        panel.Children.Add(actions);
        bool? choice = null;
        void Add(string label, bool value)
        {
            var button = new Button { Content = label, Margin = new Thickness(10, 14, 0, 0) };
            AutomationProperties.SetAutomationId(button, value ? "StudyAccept" : "StudyDecline");
            if (value) button.Style = (Style)owner.FindResource("Primary");
            button.Click += (_, _) => { choice = value; dialog.Close(); };
            actions.Children.Add(button);
        }
        Add(decline, false);
        Add(accept, true);
        panel.Children.Add(new TextBox
        {
            Text = text, IsReadOnly = true, TextWrapping = TextWrapping.Wrap,
            VerticalScrollBarVisibility = ScrollBarVisibility.Auto, Padding = new Thickness(12)
        });
        dialog.PreviewKeyDown += (_, e) => { if (e.Key == System.Windows.Input.Key.Escape) dialog.Close(); };
        dialog.ShowDialog();
        return choice;
    }
}
