using System.ComponentModel;
using System.Windows;

namespace FinEduApp;

/// <summary>First-run password setup and sign-in for the bound admin account.</summary>
public partial class LoginWindow : Window
{
    private readonly Backend service;
    private readonly bool initialized;
    private readonly CancellationToken lifetime;

    internal LoginWindow(Backend service, bool initialized, CancellationToken lifetime)
    {
        InitializeComponent();
        this.service = service;
        this.initialized = initialized;
        this.lifetime = lifetime;
        Title = initialized ? "FinEdu 账户登录" : "设置管理员密码";
        Headline.Text = initialized ? "登录 FinEdu" : "设置管理员密码";
        Hint.Text = initialized
            ? "请输入 admin 密码以继续。"
            : "首次使用：请为已绑定的 admin 账户设置密码（8–128 位）。密码只以加盐哈希保存在本机后端。";
        ConfirmLabel.Visibility = initialized ? Visibility.Collapsed : Visibility.Visible;
        Confirm.Visibility = initialized ? Visibility.Collapsed : Visibility.Visible;
        LoginButton.Content = initialized ? "登录" : "设置并登录";
        Loaded += (_, _) => Password.Focus();
    }

    protected override void OnClosing(CancelEventArgs e)
    {
        if (!IsEnabled) e.Cancel = true;
        else { Password.Clear(); Confirm.Clear(); }
        base.OnClosing(e);
    }

    private async void Submit(object sender, RoutedEventArgs e)
    {
        using var password = Password.SecurePassword;
        using var confirm = Confirm.SecurePassword;
        Password.Clear();
        Confirm.Clear();
        Error.Text = "";
        if (password.Length == 0) { Error.Text = "请输入密码。"; return; }
        if (!initialized && !Backend.SameSecret(password, confirm)) { Error.Text = "两次输入的密码不一致。"; return; }
        IsEnabled = false;
        try
        {
            if (initialized) await service.Login(password, lifetime);
            else await service.Setup(password, lifetime);
        }
        catch (Exception ex)
        {
            Error.Text = ex is ServiceError ? ex.Message : "无法确认登录结果，请检查本地服务。";
            return;
        }
        finally { IsEnabled = true; }
        DialogResult = true;
    }
}
