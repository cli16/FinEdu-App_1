using System.ComponentModel;
using System.Windows;

namespace FinEduApp;

/// <summary>Account sign-in and account switching.</summary>
public partial class LoginWindow : Window
{
    private readonly Backend service;
    private readonly CancellationToken lifetime;
    private bool retryStartup;
    internal Status? SignedInStatus { get; private set; }
    internal bool LogoutRequested { get; private set; }

    internal LoginWindow(Backend service, CancellationToken lifetime, MainWindow? owner = null, string? current = null)
    {
        InitializeComponent();
        this.service = service;
        this.lifetime = lifetime;
        AccountBox.Text = current ?? "";
        if (owner == null)
        {
            var meta = AppMeta.Load();
            Brand.Text = meta.Name;
            Description.Text = meta.Description;
            LoginButton.IsEnabled = false;
        }
        else
        {
            Owner = owner;
            ShowInTaskbar = false;
            WindowStartupLocation = WindowStartupLocation.CenterOwner;
            if (current != null)
            {
                Headline.Text = "切换账户";
                LogoutButton.Visibility = Visibility.Visible;
            }
        }
        var area = SystemParameters.WorkArea;
        if (owner != null || area.Width < Width || area.Height < Height)
        {
            BrandPanel.Visibility = Visibility.Collapsed;
            Width = Math.Min(420, area.Width);
            Height = Math.Min(Height, area.Height);
        }
        Loaded += async (_, _) =>
        {
            if (AccountBox.Text.Length == 0) AccountBox.Focus();
            else Password.Focus();
            if (Owner == null) await StartServiceAsync();
        };
    }

    private async Task StartServiceAsync()
    {
        Error.Text = "";
        LoginButton.IsEnabled = false;
        LoginButton.Content = "正在连接本地服务…";
        try
        {
            var auth = await service.StartAsync(lifetime);
            if (auth.LoadError) throw new ServiceError("账户数据不可用，请检查本地账户文件。");
            retryStartup = false;
            LoginButton.Content = "登录";
        }
        catch (Exception ex)
        {
            if (lifetime.IsCancellationRequested) return;
            OfferRetry(ex is ServiceError ? ex.Message : "本地服务启动失败，请检查依赖后重试。");
        }
        LoginButton.IsEnabled = true;
    }

    private void OfferRetry(string message)
    {
        service.Stop();
        Password.Clear();
        Error.Text = message;
        retryStartup = true;
        LoginButton.Content = "重新连接";
    }

    protected override void OnClosing(CancelEventArgs e)
    {
        if (!IsEnabled) e.Cancel = true;
        else Password.Clear();
        base.OnClosing(e);
    }

    private void Logout(object sender, RoutedEventArgs e)
    {
        LogoutRequested = true;
        DialogResult = false;
    }

    private async void Submit(object sender, RoutedEventArgs e)
    {
        if (retryStartup)
        {
            await StartServiceAsync();
            return;
        }
        Error.Text = "";
        var username = AccountBox.Text.Trim();
        if (username.Length == 0) { Error.Text = "请输入账户名。"; AccountBox.Focus(); return; }
        using var password = Password.SecurePassword;
        if (password.Length == 0) { Error.Text = "请输入密码。"; Password.Focus(); return; }
        Password.Clear();
        IsEnabled = false;
        LoginButton.Content = "正在登录…";
        try
        {
            await service.Login(username, password, lifetime);
            if (Owner == null) SignedInStatus = await service.Status(lifetime);
        }
        catch (Exception ex)
        {
            if (Owner == null && (ex is not ServiceError || service.Username != null))
                OfferRetry("无法确认登录结果，请重新连接本地服务。");
            else
                Error.Text = ex is ServiceError ? ex.Message : "无法确认登录结果，请检查本地服务。";
            return;
        }
        finally
        {
            IsEnabled = true;
            if (!retryStartup) LoginButton.Content = "登录";
            if (Error.Text.Length > 0) Password.Focus();
        }
        DialogResult = true;
    }
}
