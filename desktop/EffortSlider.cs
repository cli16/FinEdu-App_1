using System.ComponentModel;
using System.Diagnostics;
using System.Windows;
using System.Windows.Automation;
using System.Windows.Controls;
using System.Windows.Input;
using System.Windows.Media;

namespace FinEduApp;

/// <summary>One selectable reasoning-effort level, ordered low to high.</summary>
public sealed record EffortOption(string Key, string Label);

/// <summary>
/// Original WPF design: the light track, white thumb and interactions are only stylistically
/// inspired by Codex; no other open-source project is referenced or ported (see THIRD_PARTY_NOTICES.md).
/// The flowing bands and landing motion are drawn in WPF.
/// </summary>
public sealed class EffortSlider : Grid
{
    private const double PreferredHeight = 82;
    private const double PreferredWidth = 280;
    private const double TrackTop = 10;
    private const double TrackHeight = 26;
    private const double TrackRadius = TrackHeight / 2;
    private const double KnobCenterY = TrackTop + TrackRadius;
    private const double KnobRadius = 14;
    private const double TicksCenterY = 54;
    private const double NameTop = 66;
    private const double HitBottom = 62;
    private const double LandingMs = 230;

    private static readonly Brush Track = Solid(0xEDF3F5);
    private static readonly Pen TrackEdge = Freeze(new Pen(Solid(0x476475, 30), 1));
    private static readonly Brush Ink = Solid(0x006C63);
    private static readonly Brush Muted = Solid(0x849BA3);
    private static readonly Brush Fill = Freeze(new LinearGradientBrush(new GradientStopCollection
    {
        new(Color.FromRgb(0xA0, 0xED, 0xD3), 0),
        new(Color.FromRgb(0x45, 0xCC, 0xBF), 0.25),
        new(Color.FromRgb(0x50, 0xB4, 0xE5), 0.50),
        new(Color.FromRgb(0x82, 0x8A, 0xEA), 0.75),
        new(Color.FromRgb(0xC1, 0x80, 0xE2), 1)
    }, new Point(0, 0), new Point(1, 0)));
    private static readonly Brush Crest = Solid(0xFFFFFF, 100);
    private static readonly Brush Trough = Solid(0x174DA9, 52);
    private static readonly Pen Thread = Freeze(new Pen(Solid(0xFFFFFF, 175), 1.15));
    private static readonly Brush Shadow = Freeze(new RadialGradientBrush(new GradientStopCollection
    {
        new(Color.FromArgb(70, 17, 54, 77), 0.54),
        new(Color.FromArgb(22, 17, 54, 77), 0.76),
        new(Color.FromArgb(0, 17, 54, 77), 1)
    }));
    private static readonly Pen FocusRing = Freeze(new Pen(Solid(0x007E75, 135), 1.5));
    private static readonly Pen Ripple = Freeze(new Pen(Solid(0x189D9D, 135), 1.5));
    private static readonly Geometry Spark = Freeze(Geometry.Parse(
        "M0,-8 C1.4,-2.4 2.4,-1.4 8,0 C2.4,1.4 1.4,2.4 0,8 C-1.4,2.4 -2.4,1.4 -8,0 C-2.4,-1.4 -1.4,-2.4 0,-8Z"));

    private static SolidColorBrush Solid(int rgb, byte alpha = 255) =>
        Freeze(new SolidColorBrush(Color.FromArgb(alpha, (byte)(rgb >> 16), (byte)(rgb >> 8), (byte)rgb)));

    private static T Freeze<T>(T value) where T : Freezable
    {
        value.Freeze();
        return value;
    }

    private readonly TextBlock _nameBlock = new()
    {
        FontFamily = new FontFamily("Microsoft YaHei UI"),
        FontSize = 11.5,
        FontWeight = FontWeights.SemiBold,
        TextAlignment = TextAlignment.Center,
        VerticalAlignment = VerticalAlignment.Top,
        Margin = new Thickness(0, NameTop, 0, 0),
        IsHitTestVisible = false,
        TextTrimming = TextTrimming.CharacterEllipsis
    };

    private EffortOption[] _options = [];
    private bool _enabled;
    private int _committedIndex;
    private double _display;
    private double? _pressX;
    private bool _dragging;
    private bool _reducedMotion = !SystemParameters.ClientAreaAnimation;
    private bool _loopAttached;
    private double _phase;
    private double _lastFrame;
    private readonly Stopwatch _clock = Stopwatch.StartNew();
    private Motion? _motion;
    private readonly record struct Motion(double From, double To, double Start, double TravelMs);

    public EffortSlider()
    {
        Focusable = true;
        Background = Brushes.Transparent;
        FocusVisualStyle = null;
        SnapsToDevicePixels = false;
        UseLayoutRounding = false;
        AutomationProperties.SetAutomationId(_nameBlock, "EffortName");
        AutomationProperties.SetLiveSetting(_nameBlock, AutomationLiveSetting.Polite);
        Children.Add(_nameBlock);
        AutomationProperties.SetAutomationId(this, "EffortSlider");
        AutomationProperties.SetHelpText(this, "拖动或点击滑块调节思考等级，方向键微调，Esc 返回模型菜单");
        SyncLabelToSelection();
        Loaded += OnLoaded;
        Unloaded += OnUnloaded;
        IsVisibleChanged += (_, _) => RefreshMotion();
        IsKeyboardFocusWithinChanged += (_, _) => InvalidateVisual();
    }

    protected override Size MeasureOverride(Size constraint)
    {
        base.MeasureOverride(constraint);
        return new Size(Math.Min(PreferredWidth, constraint.Width), PreferredHeight);
    }

    public event Action<string>? EffortChosen;

    /// <summary>Refresh from the menu without interrupting a preview or replaying a commit.</summary>
    public void SetState(IReadOnlyList<EffortOption> options, string currentEffort, bool enabled = true)
    {
        var list = options?.Where(option => option is not null).ToArray() ?? [];
        bool active = enabled && list.Length >= 2;
        bool reset = !active || !_enabled || !_options.SequenceEqual(list);
        _options = list;
        _enabled = active;
        Cursor = active ? Cursors.Hand : Cursors.Arrow;
        _committedIndex = active ? Math.Max(0, Array.FindIndex(list, o => o.Key == currentEffort)) : 0;
        if (reset)
        {
            ResetInteraction();
        }
        else if (_pressX is null && _motion?.To != _committedIndex)
        {
            if (_motion is not null) StartMotion(_committedIndex);
            else _display = _committedIndex;
        }
        SyncLabelToSelection();
        RefreshMotion();
    }

    private int Nearest(double value) => Math.Clamp((int)Math.Floor(value + 0.5), 0, _options.Length - 1);

    private void SyncLabelToSelection()
    {
        string label = "无档位";
        if (_enabled || _options.Length == 1)
        {
            var option = _options[_dragging ? Nearest(_display) : _committedIndex];
            label = !string.IsNullOrWhiteSpace(option.Label) ? option.Label
                : option.Key == "none" ? "关闭" : option.Key;
        }
        _nameBlock.Foreground = _enabled ? Ink : Muted;
        if (_nameBlock.Text == label) return;
        _nameBlock.Text = label;
        AutomationProperties.SetName(this, $"思考等级：{label}");
    }

    // Keep the gradient anchored to the whole track. Each level reveals a different
    // color, and changing direction simply moves the clipping edge back over it.
    protected override void OnRender(DrawingContext dc)
    {
        base.OnRender(dc);
        double width = ActualWidth;
        if (width <= 1) return;
        var track = new Rect(0, TrackTop, width, TrackHeight);
        dc.DrawRoundedRectangle(Track, TrackEdge, track, TrackRadius, TrackRadius);
        if (!_enabled) return;

        double x = Position(_display / (_options.Length - 1));
        double strength = DisplayStrength();
        double landing = _motion is { } motion
            ? Math.Clamp((_clock.Elapsed.TotalMilliseconds - motion.Start - motion.TravelMs) / LandingMs, 0, 1)
            : 1;
        if (strength > 0 && _display > 0)
        {
            dc.PushClip(new RectangleGeometry(track, TrackRadius, TrackRadius));
            dc.PushClip(new RectangleGeometry(new Rect(0, TrackTop, x, TrackHeight)));
            dc.DrawRectangle(Fill, null, track);
            double amplitude = 2.3 + 3.7 * strength + (_dragging ? 1.3 : 0);
            DrawWave(dc, x, -3, amplitude, 128, _phase, Crest, null);
            DrawWave(dc, x, 3, amplitude, 104, _phase * 1.32 + 2, Trough, null);
            DrawWave(dc, x, 0, amplitude * 0.85, 152, _phase * 0.82 + 1, null, Thread);
            dc.Pop();
            dc.Pop();
        }

        for (int i = 0; i < _options.Length; i++)
        {
            double tickX = Position((double)i / (_options.Length - 1));
            double weight = Math.Max(0, 1 - Math.Abs(_display - i));
            dc.DrawEllipse(Muted, null, new Point(tickX, TicksCenterY), 1.65, 1.65);
            if (weight <= 0) continue;
            double half = 1.65 + 5.35 * weight;
            dc.PushOpacity(weight);
            dc.DrawRoundedRectangle(Ink, null, new Rect(tickX - half, TicksCenterY - 2, half * 2, 4), 2, 2);
            dc.Pop();
        }
        DrawKnob(dc, x, strength, landing);
    }

    // The first API level may already be an active effort, and "none" may be absent.
    private double DisplayStrength()
    {
        if (_options[0].Key == "none") return _display / (_options.Length - 1);
        double At(int index) => _options[index].Key == "none" ? 0 : (index + 1.0) / _options.Length;
        int left = (int)Math.Floor(_display);
        int right = (int)Math.Ceiling(_display);
        return At(left) + (At(right) - At(left)) * (_display - left);
    }

    // Each half-cycle is a cubic with horizontal tangents at the two extrema.
    private static void DrawWave(DrawingContext dc, double end, double offset, double amplitude,
        double period, double phase, Brush? fill, Pen? stroke)
    {
        double x = (phase / Math.Tau % 1 - 1) * period;
        double y = KnobCenterY + offset;
        double step = period / 2;
        var path = new StreamGeometry();
        using (var ctx = path.Open())
        {
            ctx.BeginFigure(new Point(x, y + amplitude), fill != null, fill != null);
            while (x < end)
            {
                ctx.BezierTo(new Point(x + step * 0.38, y + amplitude),
                    new Point(x + step * 0.62, y - amplitude), new Point(x + step, y - amplitude), true, true);
                x += step;
                amplitude = -amplitude;
            }
            if (fill != null)
            {
                double edge = offset < 0 ? TrackTop : TrackTop + TrackHeight;
                ctx.LineTo(new Point(x, edge), false, false);
                ctx.LineTo(new Point(-period, edge), false, false);
            }
        }
        path.Freeze();
        dc.DrawGeometry(fill, stroke, path);
    }

    private void DrawKnob(DrawingContext dc, double x, double progress, double landing)
    {
        var center = new Point(x, KnobCenterY);
        double bounce = Math.Sin(landing * Math.Tau) * (1 - landing);
        double radius = KnobRadius + (_dragging ? 1.5 : 1.6 * bounce);
        if (landing is > 0 and < 1)
        {
            double ripple = radius + 1 + 8 * landing;
            dc.PushOpacity(1 - landing);
            dc.DrawEllipse(null, Ripple, center, ripple, ripple);
            dc.Pop();
        }
        dc.DrawEllipse(Shadow, null, new Point(x, KnobCenterY + 2), radius + 7, radius + 7);
        if (IsKeyboardFocused || _dragging)
            dc.DrawEllipse(null, FocusRing, center, radius + 2, radius + 2);
        dc.DrawEllipse(Brushes.White, TrackEdge, center, radius, radius);

        // Rotate the glint with the thumb, not the clock: it reverses on a back-drag.
        double scale = 0.56 + 0.52 * progress + bounce * 0.16;
        var transform = Matrix.Identity;
        transform.Scale(scale, scale);
        transform.Rotate(24 * Math.Sin(_display * Math.PI));
        transform.Translate(x, KnobCenterY);
        dc.PushTransform(new MatrixTransform(transform));
        dc.DrawGeometry(progress > 0 ? Ink : Muted, null, Spark);
        dc.Pop();
    }

    private double Position(double progress) =>
        ActualWidth / 2 + (progress - 0.5) * Math.Max(0, ActualWidth - KnobRadius * 2);

    private double RawFromX(double x)
    {
        double span = ActualWidth - KnobRadius * 2;
        return span <= 0 ? _display : Math.Clamp((x - KnobRadius) / span, 0, 1) * (_options.Length - 1);
    }

    private bool CanAnimate => _enabled && IsLoaded && IsVisible && !_reducedMotion;

    private void StartMotion(int target)
    {
        // Retarget from the last rendered position, even during a previous landing.
        double distance = Math.Abs(target - _display) / (_options.Length - 1);
        double travel = distance < 0.001 ? 0 : 105 + 180 * Math.Sqrt(distance);
        _motion = new Motion(_display, target, _clock.Elapsed.TotalMilliseconds, travel);
    }

    private void RefreshMotion()
    {
        if (!IsVisible || !IsLoaded) ResetInteraction();
        if (!CanAnimate)
        {
            _motion = null;
            if (!_dragging) _display = _committedIndex;
            _phase = 0;
        }
        bool animate = CanAnimate && (_motion != null || (_display > 0 && DisplayStrength() > 0));
        if (animate != _loopAttached)
        {
            _loopAttached = animate;
            _lastFrame = _clock.Elapsed.TotalMilliseconds;
            if (animate) CompositionTarget.Rendering += OnRendering;
            else CompositionTarget.Rendering -= OnRendering;
        }
        InvalidateVisual();
    }

    private void OnRendering(object? sender, EventArgs e)
    {
        if (!_loopAttached) return;
        double now = _clock.Elapsed.TotalMilliseconds;
        double elapsed = now - _lastFrame;
        // Ambient flow needs fewer updates than a moving thumb.
        if (!_dragging && _motion is null && elapsed < 30) return;
        _lastFrame = now;
        if (_motion is { } motion)
        {
            double age = now - motion.Start;
            double t = motion.TravelMs == 0 ? 1 : Math.Min(1, age / motion.TravelMs);
            double ease = 1 - (1 - t) * (1 - t) * (1 - t);
            _display = motion.From + (motion.To - motion.From) * ease;
            if (age >= motion.TravelMs + LandingMs)
            {
                _display = motion.To;
                _motion = null;
                RefreshMotion();
            }
        }
        double speed = 1.1 + 1.8 * DisplayStrength() + (_dragging ? 2 : 0);
        _phase += Math.Min(elapsed, 50) * speed / 1000;
        InvalidateVisual();
    }

    private void OnLoaded(object sender, RoutedEventArgs e)
    {
        _reducedMotion = !SystemParameters.ClientAreaAnimation;
        SystemParameters.StaticPropertyChanged += OnSystemParametersChanged;
        RefreshMotion();
    }

    private void OnUnloaded(object sender, RoutedEventArgs e)
    {
        SystemParameters.StaticPropertyChanged -= OnSystemParametersChanged;
        RefreshMotion();
    }

    private void OnSystemParametersChanged(object? sender, PropertyChangedEventArgs e)
    {
        if (e.PropertyName != nameof(SystemParameters.ClientAreaAnimation)) return;
        _reducedMotion = !SystemParameters.ClientAreaAnimation;
        RefreshMotion();
    }

    protected override void OnMouseLeftButtonDown(MouseButtonEventArgs e)
    {
        base.OnMouseLeftButtonDown(e);
        var point = e.GetPosition(this);
        if (!_enabled || point.X < 0 || point.X > ActualWidth || point.Y < 0 || point.Y > HitBottom) return;
        Focus();
        // Do not teleport to the pointer on press. Only a real drag takes over the thumb.
        if (CaptureMouse()) _pressX = point.X;
        e.Handled = true;
    }

    protected override void OnMouseMove(MouseEventArgs e)
    {
        base.OnMouseMove(e);
        if (_pressX is null) return;
        double x = e.GetPosition(this).X;
        if (e.LeftButton == MouseButtonState.Pressed) PreviewDrag(x);
        else Commit(Nearest(RawFromX(x)));
        e.Handled = true;
    }

    private void PreviewDrag(double x)
    {
        if (_pressX is not double start ||
            (!_dragging && Math.Abs(x - start) < SystemParameters.MinimumHorizontalDragDistance)) return;
        _dragging = true;
        _motion = null;
        _display = RawFromX(x);
        SyncLabelToSelection();
        RefreshMotion();
    }

    protected override void OnMouseLeftButtonUp(MouseButtonEventArgs e)
    {
        base.OnMouseLeftButtonUp(e);
        if (_pressX is null) return;
        Commit(Nearest(RawFromX(e.GetPosition(this).X)));
        e.Handled = true;
    }

    protected override void OnLostMouseCapture(MouseEventArgs e)
    {
        base.OnLostMouseCapture(e);
        if (_pressX is null) return;
        ResetInteraction();
        RefreshMotion();
    }

    private void ReleasePointer()
    {
        _pressX = null;
        _dragging = false;
        if (IsMouseCaptured) ReleaseMouseCapture();
    }

    private void ResetInteraction()
    {
        ReleasePointer();
        _motion = null;
        _display = _committedIndex;
        SyncLabelToSelection();
    }

    protected override void OnPreviewKeyDown(KeyEventArgs e)
    {
        base.OnPreviewKeyDown(e);
        if (e.Handled || !_enabled) return;
        int current = _dragging ? Nearest(_display) : _committedIndex;
        int last = _options.Length - 1;
        int? target = e.Key switch
        {
            Key.Left or Key.Down or Key.PageDown => Math.Max(0, current - 1),
            Key.Right or Key.Up or Key.PageUp => Math.Min(last, current + 1),
            Key.Home => 0,
            Key.End => last,
            _ => null // Esc belongs to the parent menu.
        };
        if (target is null) return;
        e.Handled = true;
        Commit(target.Value);
    }

    private void Commit(int target)
    {
        bool animate = _dragging || target != _committedIndex;
        ReleasePointer();
        _committedIndex = target;
        if (animate) StartMotion(target);
        SyncLabelToSelection();
        RefreshMotion();
        EffortChosen?.Invoke(_options[target].Key);
    }
}
