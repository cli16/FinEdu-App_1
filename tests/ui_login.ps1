# Run in Windows PowerShell after a Release build, with other FinEdu instances closed.
using namespace System.Windows.Automation
param([switch]$UpdatePreviews)

$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes
$repo = Split-Path $PSScriptRoot
$exe = Join-Path $repo 'desktop\bin\Release\net8.0-windows\FinEduApp.exe'
if (Get-Process FinEduApp -ErrorAction SilentlyContinue) { throw 'Close FinEdu before testing.' }
$data = New-Item -ItemType Directory -Path (Join-Path $env:TEMP ("FinEdu-login-" + [guid]::NewGuid()))

function Start-TestApp {
    $info = [Diagnostics.ProcessStartInfo]::new($exe)
    $info.UseShellExecute = $false
    $info.WorkingDirectory = $repo
    $info.EnvironmentVariables['LOCALAPPDATA'] = $data.FullName
    $info.EnvironmentVariables.Remove('FINEDU_DEEPSEEK_KEY')
    [Diagnostics.Process]::Start($info)
}

function Wait-For([scriptblock]$check, $message) {
    $deadline = [DateTime]::UtcNow.AddSeconds(25)
    do {
        if ($app.HasExited) { throw "Unexpected exit: $message" }
        try {
            $result = & $check
            if ($result) { return $result }
        } catch [ElementNotAvailableException] { }
        Start-Sleep -Milliseconds 100
    } while ([DateTime]::UtcNow -lt $deadline)
    throw "Timeout: $message (window: $($app.MainWindowTitle), root: $($root.Current.Name), account: $((Find-Control Account).Current.Name))"
}

function Get-Root {
    $filter = [PropertyCondition]::new([AutomationElement]::ProcessIdProperty, $app.Id)
    $windows = [AutomationElement]::RootElement.FindAll([TreeScope]::Children, $filter)
    if ($windows.Count -eq 1) { return $windows[0] }
}

function Find-Control($id) {
    $condition = [PropertyCondition]::new([AutomationElement]::AutomationIdProperty, $id)
    $root.FindFirst([TreeScope]::Descendants, $condition)
}

function Click($id) {
    (Find-Control $id).GetCurrentPattern([InvokePattern]::Pattern).Invoke()
}

function Sign-In($name, $password) {
    (Find-Control AccountBox).GetCurrentPattern([ValuePattern]::Pattern).SetValue($name)
    (Find-Control Password).GetCurrentPattern([ValuePattern]::Pattern).SetValue($password)
    Click LoginButton
}

function Assert-Modes([string[]]$expected) {
    $filter = [PropertyCondition]::new([AutomationElement]::ControlTypeProperty, [ControlType]::RadioButton)
    $buttons = @($root.FindAll([TreeScope]::Descendants, $filter) | Where-Object {
        $_.Current.BoundingRectangle.Width -gt 0
    })
    if ($buttons.Count -ne $expected.Count) { throw 'Unexpected mode count.' }
    $first = $buttons[0].Current.BoundingRectangle
    for ($i = 0; $i -lt $buttons.Count; $i++) {
        $rect = $buttons[$i].Current.BoundingRectangle
        if ($buttons[$i].Current.Name -ne $expected[$i] -or [math]::Abs($rect.Width - $first.Width) -gt 1 -or
            [math]::Abs($rect.Top - $first.Top) -gt 1) { throw "Unexpected mode layout at $i." }
    }
    return $buttons
}

function Assert-Exit {
    if (!$app.WaitForExit(7000) -or $app.ExitCode -ne 0) { throw 'App did not exit cleanly.' }
    if (Get-CimInstance Win32_Process -Filter "ParentProcessId=$($app.Id) AND Name='python.exe'") {
        throw 'Backend still running.'
    }
}

function Save-Preview($name) {
    if (!$UpdatePreviews) { return }
    if (!('FinEduPreview' -as [type])) {
        Add-Type -AssemblyName System.Drawing
        Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
public class FinEduPreview {
    [DllImport("user32.dll")] public static extern bool PrintWindow(IntPtr window, IntPtr dc, uint flags);
    [DllImport("user32.dll")] public static extern bool GetClientRect(IntPtr window, out System.Drawing.Rectangle rect);
}
'@ -ReferencedAssemblies System.Drawing
    }
    Start-Sleep -Milliseconds 400
    $bounds = [Drawing.Rectangle]::Empty
    if (![FinEduPreview]::GetClientRect($root.Current.NativeWindowHandle, [ref]$bounds)) { throw 'No bounds.' }
    $image = [Drawing.Bitmap]::new($bounds.Width, $bounds.Height)
    $graphics = [Drawing.Graphics]::FromImage($image)
    $dc = $graphics.GetHdc()
    try {
        if (![FinEduPreview]::PrintWindow($root.Current.NativeWindowHandle, $dc, 2)) { throw 'Capture failed.' }
    } finally {
        $graphics.ReleaseHdc($dc)
        $graphics.Dispose()
    }
    try { $image.Save((Join-Path $repo $name), [Drawing.Imaging.ImageFormat]::Png) }
    finally { $image.Dispose() }
}

try {
    $app = Start-TestApp
    $root = Wait-For { $w = Get-Root; if ($w.Current.Name) { $w } } 'standalone login'
    if ($root.Current.Name -ne 'FinEdu 账户登录' -or (Find-Control Prompt)) { throw 'Main window visible before login.' }
    $null = Wait-For { (Find-Control LoginButton).Current.IsEnabled } 'local backend'
    Save-Preview 'FinEdu-login.png'
    Sign-In teacher wrong
    $null = Wait-For { (Find-Control Error).Current.Name -eq '账号或密码不正确。' } 'bad password'
    if ((Get-Root).Current.Name -ne 'FinEdu 账户登录') { throw 'Invalid login changed windows.' }
    Sign-In teacher teacher
    $root = Wait-For {
        $window = Get-Root
        if ($window -and $window.Current.Name -and $window.Current.Name -ne 'FinEdu 账户登录') { $window }
    } 'main window'
    $null = Wait-For { (Find-Control Account).Current.Name -eq '已登录：teacher' } 'teacher session'
    if (!(Find-Control Prompt) -or (Find-Control Password) -or (Find-Control KeyState).Current.Name -notlike '尚未配置*') {
        throw 'Expected only the signed-in, no-key workspace.'
    }
    Save-Preview 'FinEdu-preview.png'
    $teacherModes = Assert-Modes @('知识答疑','备课设计','练习生成','作业点评')
    $teacherModes[1].GetCurrentPattern([SelectionItemPattern]::Pattern).Select()
    $null = Wait-For { (Find-Control Question).Current.Name -eq '这节课要教什么？' } 'lesson mode'
    Click Example
    Click Account
    $null = Wait-For { Find-Control CancelButton } 'account dialog'
    Click CancelButton
    $null = Wait-For { (Find-Control Account).Current.IsEnabled -and !(Find-Control CancelButton) } 'cancel switch'
    if ((Find-Control Account).Current.Name -ne '已登录：teacher') { throw 'Canceled switch changed session.' }
    Click Account
    $null = Wait-For { Find-Control Password } 'switch login'
    Sign-In student student
    $null = Wait-For { (Find-Control Account).Current.Name -eq '已登录：student' } 'student session'
    $studentModes = Assert-Modes @('知识答疑','练习生成','作业点评')
    if (!$studentModes[0].GetCurrentPattern([SelectionItemPattern]::Pattern).Current.IsSelected -or
        (Find-Control Prompt).GetCurrentPattern([ValuePattern]::Pattern).Current.Value) { throw 'Lesson draft still active.' }
    Save-Preview 'FinEdu-student.png'
    $studentModes[1].GetCurrentPattern([SelectionItemPattern]::Pattern).Select()
    $null = Wait-For { (Find-Control Question).Current.Name -eq '想练习哪些知识点？' } 'student quiz mode'
    Click Account
    $null = Wait-For { Find-Control Password } 'switch back'
    Sign-In teacher teacher
    $null = Wait-For { (Find-Control Account).Current.Name -eq '已登录：teacher' } 'teacher restored'
    $teacherModes = Assert-Modes @('知识答疑','备课设计','练习生成','作业点评')
    if (!$teacherModes[2].GetCurrentPattern([SelectionItemPattern]::Pattern).Current.IsSelected) {
        throw 'Quiz selection lost when restoring lesson mode.'
    }
    $null = $app.CloseMainWindow()
    Assert-Exit

    $app = Start-TestApp
    $root = Wait-For { $w = Get-Root; if ($w.Current.Name -eq 'FinEdu 账户登录') { $w } } 'relaunch'
    $null = Wait-For { Find-Control CancelButton } 'startup cancel'
    Click CancelButton
    Assert-Exit

    # Only replace the temporary fixture. An unreadable account file must not open the workspace.
    $accountFile = Join-Path $data.FullName 'FinEduApp\account.json'
    [IO.File]::WriteAllText($accountFile, '{bad')
    $app = Start-TestApp
    $root = Wait-For { $w = Get-Root; if ($w.Current.Name -eq 'FinEdu 账户登录') { $w } } 'close login'
    $null = Wait-For { (Find-Control LoginButton).Current.Name -eq '重新连接' } 'retry after account load error'
    if ((Find-Control Error).Current.Name -notlike '账户数据不可用*' -or (Find-Control Prompt)) {
        throw 'Unexpected account error state.'
    }
    Remove-Item -LiteralPath $accountFile
    Click LoginButton
    $null = Wait-For { (Find-Control LoginButton).Current.Name -eq '登录' -and (Find-Control LoginButton).Current.IsEnabled } 'reconnected'
    $null = $app.CloseMainWindow()
    Assert-Exit
    'Login UI smoke passed.'
} finally {
    if ($app -and !$app.HasExited) {
        $null = $app.CloseMainWindow()
        $null = $app.WaitForExit(7000)
    }
    $accountFile = Join-Path $data.FullName 'FinEduApp\account.json'
    if (Test-Path -LiteralPath $accountFile) { Remove-Item -LiteralPath $accountFile }
    if (Test-Path -LiteralPath "$data\FinEduApp") { [IO.Directory]::Delete("$data\FinEduApp") }
    [IO.Directory]::Delete($data.FullName)
}
