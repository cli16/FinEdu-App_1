using System.Windows;
using System.Windows.Controls;

namespace FinEduApp;

/// <summary>Read-only key status page: the key itself only comes from FINEDU_DEEPSEEK_KEY and the account-bound DPAPI secret.</summary>
public partial class KeySettings : UserControl
{
    private readonly Backend service;
    private readonly CancellationToken lifetime;
    internal Status Current { get; private set; }
    internal event Action<Status>? StatusChanged;

    internal KeySettings(Backend service, Status status, CancellationToken lifetime)
    {
        InitializeComponent();
        this.service = service;
        this.lifetime = lifetime;
        Current = status;
        RenderState();
    }

    private void RenderState(string? prefix = null)
    {
        var status = Current;
        var state = status.LoadError ? "本地密钥无法解密：请检查环境变量 FINEDU_DEEPSEEK_KEY，重新登录或重启应用后重试。"
            : status.Configured
                ? (status.Stored ? "已设置密钥，并已按当前账户加密保存。" : "已设置密钥，但加密保存失败，仅本次运行有效。")
                : "尚未设置密钥：请设置环境变量 FINEDU_DEEPSEEK_KEY 后重新登录。";
        State.Text = prefix == null ? state : $"{prefix}{state}";
        AccountInfo.Text = $"当前账户：{service.Username ?? "未登录"}";
        Error.Text = "";
    }

    private async void ReloadState(object sender, RoutedEventArgs e)
    {
        IsEnabled = false;
        try { Current = await service.Status(lifetime); }
        catch (Exception ex)
        {
            Error.Text = ex is ServiceError ? ex.Message : "无法确认设置结果，请检查本地服务。";
            return;
        }
        finally { IsEnabled = true; }
        RenderState();
        StatusChanged?.Invoke(Current);
    }
}
