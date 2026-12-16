using System.ComponentModel;
using System.Windows;

namespace FinEduApp;

/// <summary>Sign-in and account switching for the typed demo accounts (teacher, student).</summary>
public partial class LoginWindow : Window
{
    private readonly Backend service;
    private readonly CancellationToken lifetime;

    internal LoginWindow(Backend service, string? current, CancellationToken lifetime)
    {
        InitializeComponent();
        this.service = service;
        this.lifetime = lifetime;
        AccountBox.Text = current ?? "";
        Title = "FinEdu 账户登录";
        Headline.Text = "登录 FinEdu";
        Hint.Text = "请输入账户名与密码。demo 账户：teacher / student，密码与账户名相同。";
        Loaded += (_, _) =>
        {
            if (AccountBox.Text.Length == 0) AccountBox.Focus();
            else Password.Focus();
        };
    }

    protected override void OnClosing(CancelEventArgs e)
    {
        if (!IsEnabled) e.Cancel = true;
        else Password.Clear();
        base.OnClosing(e);
    }

    private async void Submit(object sender, RoutedEventArgs e)
    {
        using var password = Password.SecurePassword;
        Password.Clear();
        Error.Text = "";
        var username = AccountBox.Text.Trim();
        if (username.Length == 0) { Error.Text = "请输入账户名。"; return; }
        if (password.Length == 0) { Error.Text = "请输入密码。"; return; }
        IsEnabled = false;
        try { await service.Login(username, password, lifetime); }
        catch (Exception ex)
        {
            Error.Text = ex is ServiceError ? ex.Message : "无法确认登录结果，请检查本地服务。";
            return;
        }
        finally { IsEnabled = true; }
        DialogResult = true;
    }
}
