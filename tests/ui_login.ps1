# Run in Windows PowerShell after a Release build, with other FinEdu instances closed.
using namespace System.Windows.Automation
param([switch]$UpdatePreviews, [switch]$StudyPreview, [string]$EvidenceDir)

$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes
$repo = Split-Path $PSScriptRoot
$exe = Join-Path $repo 'desktop\bin\Release\net8.0-windows\FinEduApp.exe'
# Only a FinEduApp running from THIS checkout's build output conflicts with the test (another reviewer's
# isolated copy under %TEMP% is a separate app instance); a user's regular FinEdu from this bin must be closed.
$repoBin = (Join-Path $repo 'desktop\bin').TrimEnd('\') + '\'
$running = @(Get-Process FinEduApp -ErrorAction SilentlyContinue | Where-Object { $_.Path -and $_.Path.StartsWith($repoBin, [System.StringComparison]::OrdinalIgnoreCase) })
if ($running.Count -gt 0) { throw 'Close FinEdu before testing.' }
$data = New-Item -ItemType Directory -Path (Join-Path $env:TEMP ("FinEdu-login-" + [guid]::NewGuid()))
if ($EvidenceDir) {
    $EvidenceDir = [IO.Path]::GetFullPath($EvidenceDir)
    $null = New-Item -ItemType Directory -Force -Path $EvidenceDir
}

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

function Click-Mouse($id) {
    # A real mouse click. UIA Invoke bypasses hit-testing, so a control that lives inside the
    # window-chrome caption band would pass the smoke test while the user cannot click it.
    if (!('FinEduMouse' -as [type])) {
        Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
public class FinEduMouse {
    [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr hWnd);
    [DllImport("user32.dll")] public static extern bool SetCursorPos(int x, int y);
    [DllImport("user32.dll")] public static extern void mouse_event(uint flags, uint dx, uint dy, uint data, UIntPtr extra);
    [DllImport("user32.dll")] public static extern IntPtr WindowFromPoint(System.Drawing.Point point);
    [DllImport("user32.dll")] public static extern int GetClassName(IntPtr hWnd, System.Text.StringBuilder name, int max);
    [DllImport("user32.dll")] public static extern uint GetWindowThreadProcessId(IntPtr hWnd, out uint processId);
}
'@ -ReferencedAssemblies System.Drawing
    }
    $element = Find-Control $id
    $rect = $element.Current.BoundingRectangle
    $x = [int]($rect.Left + $rect.Width / 2)
    $y = [int]($rect.Top + $rect.Height / 2)
    # Focus the top-level window: WPF children have no native handle of their own.
    [FinEduMouse]::SetForegroundWindow([IntPtr]$root.Current.NativeWindowHandle) | Out-Null
    Start-Sleep -Milliseconds 200
    $window = $root.Current.BoundingRectangle
    for ($attempt = 0; $attempt -lt 3; $attempt++) {
        # Leave the control first: a tooltip that opened while the pointer rested on it would
        # swallow the click.
        [FinEduMouse]::SetCursorPos([int]($window.Left + 400), [int]($window.Top + 20)) | Out-Null
        Start-Sleep -Milliseconds 250
        [FinEduMouse]::SetCursorPos($x, $y) | Out-Null
        Start-Sleep -Milliseconds 80
        # Never click blind: the point must still belong to this app's window.
        $owner = [uint32]0
        $under = [FinEduMouse]::WindowFromPoint((New-Object System.Drawing.Point($x, $y)))
        [FinEduMouse]::GetWindowThreadProcessId($under, [ref]$owner) | Out-Null
        if ($owner -ne $app.Id) { throw "The click point is not over the FinEdu window (pid $owner)." }
        $class = New-Object System.Text.StringBuilder 256
        [FinEduMouse]::GetClassName($under, $class, 256) | Out-Null
        if ($class.ToString() -like '*ToolWindow*') { Start-Sleep -Milliseconds 400; continue }
        [FinEduMouse]::mouse_event(0x0002, 0, 0, 0, [UIntPtr]::Zero)
        Start-Sleep -Milliseconds 80
        [FinEduMouse]::mouse_event(0x0004, 0, 0, 0, [UIntPtr]::Zero)
        return
    }
    throw "A tooltip covered the click target: $id"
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

function Assert-Sidebar([bool]$collapsed) {
    $handle = Find-Control SidebarToggle
    $expectedName = if ($collapsed) { '展开侧栏' } else { '收起侧栏' }
    $expectedWidth = if ($collapsed) { 76 } else { 258 }
    $null = Wait-For {
        $r = $handle.Current.BoundingRectangle
        $window = $root.Current.BoundingRectangle
        $scale = $r.Height / 104
        $handle.Current.Name -eq $expectedName -and
            [math]::Abs($r.Left - $window.Left - $expectedWidth * $scale) -le 2 -and
            [math]::Abs($r.Top + $r.Height/2 - $window.Top - $window.Height/2) -le 2
    } "sidebar width and vertical center: $expectedName"
    if ($collapsed) {
        foreach ($id in 'NewTaskButton','Account','Settings') {
            $rect = (Find-Control $id).Current.BoundingRectangle
            if ($rect.Width -le 0 -or [math]::Abs($rect.Width - $rect.Height) -gt 1) {
                throw "Not a square sidebar button: $id"
            }
        }
    }
}

function Assert-Exit {
    if (!$app.WaitForExit(7000) -or $app.ExitCode -ne 0) { throw 'App did not exit cleanly.' }
    if (Get-CimInstance Win32_Process -Filter "ParentProcessId=$($app.Id) AND Name='python.exe'") {
        throw 'Backend still running.'
    }
}

function Save-Shot($path, $target = $null) {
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
    $window = if ($target) { $target.Current.NativeWindowHandle } else { $root.Current.NativeWindowHandle }
    $bounds = [Drawing.Rectangle]::Empty
    if (![FinEduPreview]::GetClientRect($window, [ref]$bounds)) { throw 'No bounds.' }
    $image = [Drawing.Bitmap]::new($bounds.Width, $bounds.Height)
    $graphics = [Drawing.Graphics]::FromImage($image)
    $dc = $graphics.GetHdc()
    try {
        if (![FinEduPreview]::PrintWindow($window, $dc, 2)) { throw 'Capture failed.' }
    } finally {
        $graphics.ReleaseHdc($dc)
        $graphics.Dispose()
    }
    try { $image.Save($path, [Drawing.Imaging.ImageFormat]::Png) }
    finally { $image.Dispose() }
}

function Save-Preview($name) {
    if (!$UpdatePreviews -and !($StudyPreview -and $name -match 'FinEdu-(student|workspace|coach|archive)\.png$')) { return }
    $target = Join-Path $repo $name
    $null = New-Item -ItemType Directory -Force -Path (Split-Path -Parent $target)
    Save-Shot $target
}

function Save-Evidence($name) {
    if (!$EvidenceDir) { return }
    Start-Sleep -Milliseconds 150
    Save-Shot (Join-Path $EvidenceDir $name)
}

function Is-Shown($id) {
    $control = Find-Control $id
    if (!$control) { return $false }
    $rect = $control.Current.BoundingRectangle
    return ($rect.Width -gt 0 -and $rect.Height -gt 0 -and !$control.Current.IsOffscreen)
}

function Find-VisibleText($name) {
    $condition = [AndCondition]::new(
        [PropertyCondition]::new([AutomationElement]::ControlTypeProperty, [ControlType]::Text),
        [PropertyCondition]::new([AutomationElement]::NameProperty, $name))
    foreach ($element in $root.FindAll([TreeScope]::Descendants, $condition)) {
        $rect = $element.Current.BoundingRectangle
        if ($rect.Width -gt 0 -and $rect.Height -gt 0 -and !$element.Current.IsOffscreen) { return $element }
    }
}

function Find-VisibleByName($name) {
    $condition = [PropertyCondition]::new([AutomationElement]::NameProperty, $name)
    foreach ($element in $root.FindAll([TreeScope]::Descendants, $condition)) {
        $rect = $element.Current.BoundingRectangle
        if ($rect.Width -gt 0 -and $rect.Height -gt 0 -and !$element.Current.IsOffscreen) { return $element }
    }
}

function Assert-VisibleTextLike($pattern, $message) {
    $condition = [PropertyCondition]::new([AutomationElement]::ControlTypeProperty, [ControlType]::Text)
    $deadline = [DateTime]::UtcNow.AddSeconds(10)
    do {
        $found = $false
        foreach ($element in $root.FindAll([TreeScope]::Descendants, $condition)) {
            $rect = $element.Current.BoundingRectangle
            if ($rect.Width -gt 0 -and !$element.Current.IsOffscreen -and $element.Current.Name -like $pattern) { $found = $true; break }
        }
        if ($found) { return }
        Start-Sleep -Milliseconds 100
    } while ([DateTime]::UtcNow -lt $deadline)
    throw $message
}

function Get-AppWindows {
    # The archive and report preview are in-window views now; this is only used to prove that no
    # separate Window (学习档案 / 周报 · …) is ever created while they are open.
    $filter = [AndCondition]::new(
        [PropertyCondition]::new([AutomationElement]::ProcessIdProperty, $app.Id),
        [PropertyCondition]::new([AutomationElement]::ControlTypeProperty, [ControlType]::Window))
    return @([AutomationElement]::RootElement.FindAll([TreeScope]::Descendants, $filter))
}

# MarkdownView (UserControl → FlowDocumentScrollViewer) is exposed to UIA as ONE Custom element whose
# Name is the whole raw markdown document; regular TextBlocks are Text elements. Archive/report bodies
# are MarkdownView, so the window text helpers below scan EVERY descendant's Name (pass the main window)
# and keep only elements that are actually laid out on screen (a collapsed page has zero-size / offscreen elements).
function Find-WindowText($window, [string]$name) {
    try {
        foreach ($element in $window.FindAll([TreeScope]::Descendants, [Condition]::TrueCondition)) {
            if ($element.Current.Name -ne $name) { continue }
            $rect = $element.Current.BoundingRectangle
            if ($rect.Width -gt 0 -and $rect.Height -gt 0 -and !$element.Current.IsOffscreen) { return $element }
        }
    } catch [ElementNotAvailableException] { }
}

function Assert-WindowTextLike($window, [string]$pattern, [string]$message) {
    $deadline = [DateTime]::UtcNow.AddSeconds(12)
    do {
        $found = $false
        try {
            foreach ($element in $window.FindAll([TreeScope]::Descendants, [Condition]::TrueCondition)) {
                $name = $element.Current.Name
                if (!$name -or $name -notlike $pattern) { continue }
                $rect = $element.Current.BoundingRectangle
                if ($rect.Width -gt 0 -and $rect.Height -gt 0 -and !$element.Current.IsOffscreen) { $found = $true; break }
            }
        } catch [ElementNotAvailableException] { }
        if ($found) { return }
        Start-Sleep -Milliseconds 100
    } while ([DateTime]::UtcNow -lt $deadline)
    throw $message
}

function Assert-WindowTextEquals($window, [string]$name, [string]$message) {
    $deadline = [DateTime]::UtcNow.AddSeconds(12)
    do {
        $found = $false
        try {
            foreach ($element in $window.FindAll([TreeScope]::Descendants, [Condition]::TrueCondition)) {
                if ($element.Current.Name -ne $name) { continue }
                $rect = $element.Current.BoundingRectangle
                if ($rect.Width -gt 0 -and $rect.Height -gt 0 -and !$element.Current.IsOffscreen) { $found = $true; break }
            }
        } catch [ElementNotAvailableException] { }
        if ($found) { return }
        Start-Sleep -Milliseconds 100
    } while ([DateTime]::UtcNow -lt $deadline)
    throw $message
}

function Assert-WindowTextAbsent($window, [string]$pattern, [string]$message) {
    try {
        foreach ($element in $window.FindAll([TreeScope]::Descendants, [Condition]::TrueCondition)) {
            $name = $element.Current.Name
            if (!$name -or $name -notlike $pattern) { continue }
            $rect = $element.Current.BoundingRectangle
            if ($rect.Width -gt 0 -and $rect.Height -gt 0 -and !$element.Current.IsOffscreen) { throw $message }
        }
    } catch [ElementNotAvailableException] { }
}

function Get-ComboSelection($id) {
    $combo = Find-Control $id
    $selected = $combo.GetCurrentPattern([SelectionPattern]::Pattern).Current.GetSelection()
    if ($selected.Count -ne 1) { return $null }
    return $selected[0].Current.Name
}

function Select-Combo($id, $itemName) {
    $combo = Find-Control $id
    $expand = $combo.GetCurrentPattern([ExpandCollapsePattern]::Pattern)
    $expand.Expand()
    $itemCondition = [AndCondition]::new(
        [PropertyCondition]::new([AutomationElement]::ControlTypeProperty, [ControlType]::ListItem),
        [PropertyCondition]::new([AutomationElement]::NameProperty, $itemName))
    $item = $null
    $deadline = [DateTime]::UtcNow.AddSeconds(6)
    while (!$item -and [DateTime]::UtcNow -lt $deadline) {
        $item = $combo.FindFirst([TreeScope]::Descendants, $itemCondition)
        if (!$item) {
            foreach ($window in [AutomationElement]::RootElement.FindAll([TreeScope]::Children,
                [PropertyCondition]::new([AutomationElement]::ProcessIdProperty, $app.Id))) {
                $candidate = $window.FindFirst([TreeScope]::Descendants, $itemCondition)
                if ($candidate) { $item = $candidate; break }
            }
        }
        if (!$item) { Start-Sleep -Milliseconds 100 }
    }
    if (!$item) { throw "Missing combo item: $itemName" }
    try { $item.GetCurrentPattern([SelectionItemPattern]::Pattern).Select() }
    finally { try { if ($expand.Current.ExpandCollapseState -eq [ExpandCollapseState]::Expanded) { $expand.Collapse() } } catch { } }
    $null = Wait-For { (Get-ComboSelection $id) -eq $itemName } "combo selection: $itemName"
}

function Assert-ReportDocx([string]$path) {
    if (!(Test-Path -LiteralPath $path)) { throw "Exported report docx missing: $path" }
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    $zip = [IO.Compression.ZipFile]::OpenRead($path)
    try {
        $names = @($zip.Entries | ForEach-Object { $_.FullName })
        if ($names -notcontains 'word/document.xml') { throw 'Exported report docx has no word/document.xml.' }
        $texts = @{}
        foreach ($name in $names) {
            if ($name -like 'word/document.xml' -or $name -like 'word/header*.xml' -or $name -like 'word/footer*.xml') {
                $reader = [IO.StreamReader]::new($zip.GetEntry($name).Open(), [Text.Encoding]::UTF8)
                try { $texts[$name] = $reader.ReadToEnd() } finally { $reader.Dispose() }
            }
        }
    } finally { $zip.Dispose() }
    $doc = $texts['word/document.xml']
    $all = ($texts.Values -join "`n")
    foreach ($needle in '2026-W51 学习周报','完成率','正确率','薄弱点','错题回顾','下周建议') {
        if ($doc -notlike "*$needle*") { throw "Exported report docx is missing text: $needle" }
    }
    if ($doc -notlike '*<w:tbl>*' -and $doc -notlike '*<w:tbl *') { throw 'Exported report docx has no table.' }
    if ($doc -notlike '*<m:oMath*') { throw 'Exported report docx has no OMML formula.' }
    foreach ($forbidden in '练习卷','姓名','班级','日期') {
        if ($all -like "*$forbidden*") { throw "Exported report docx still contains worksheet wording: $forbidden" }
    }
    return @{ Entries = $names; Length = (Get-Item -LiteralPath $path).Length }
}

try {
    $app = Start-TestApp
    $root = Wait-For { $w = Get-Root; if ($w.Current.Name) { $w } } 'standalone login'
    if ($root.Current.Name -ne 'FinEdu 账户登录' -or (Find-Control Prompt)) { throw 'Main window visible before login.' }
    $null = Wait-For { (Find-Control LoginButton).Current.IsEnabled } 'local backend'
    Save-Preview 'images\FinEdu-login.png'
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
    Save-Preview 'images\FinEdu-preview.png'
    Assert-Sidebar $false
    $win = $root.GetCurrentPattern([WindowPattern]::Pattern)
    $win.SetWindowVisualState([WindowVisualState]::Maximized)
    $null = Wait-For { $win.Current.WindowVisualState -eq [WindowVisualState]::Maximized } 'maximize'
    $null = Wait-For {
        $rect = (Find-Control SidebarToggle).Current.BoundingRectangle
        $bounds = $root.Current.BoundingRectangle
        [math]::Abs($rect.Top + $rect.Height/2 - $bounds.Top - $bounds.Height/2) -le 2
    } 'centered when maximized'
    $win.SetWindowVisualState([WindowVisualState]::Normal)
    Assert-Sidebar $false
    $toggle = Find-Control SidebarToggle
    $frame = $root.Current.BoundingRectangle
    $toggle.GetCurrentPattern([InvokePattern]::Pattern).Invoke()
    $samples = foreach ($i in 1..12) {
        $moving = $toggle.Current.BoundingRectangle
        if ([math]::Abs($moving.Top + $moving.Height/2 - $frame.Top - $frame.Height/2) -gt 2) {
            throw 'Sidebar handle moved vertically.'
        }
        [math]::Round($moving.Left - $frame.Left)
        Start-Sleep -Milliseconds 10
    }
    Write-Output "Centered sidebar handle x samples: $samples"
    Assert-Sidebar $true
    Save-Preview 'desktop\obj\sidebar-compact.png'
    $size = $root.Current.BoundingRectangle
    $transform = $root.GetCurrentPattern([TransformPattern]::Pattern)
    $transform.Resize($size.Width, $size.Height - 100)
    Assert-Sidebar $true
    Click SidebarToggle
    Start-Sleep -Milliseconds 65
    Click SidebarToggle
    Assert-Sidebar $true
    Click SidebarToggle
    Assert-Sidebar $false
    $transform.Resize($size.Width, $size.Height)
    Assert-Sidebar $false
    $teacherModes = Assert-Modes @('知识答疑','备课设计','练习生成','作业点评')
    if (!(Is-Shown WorkflowButton)) { throw 'Tutor delegation missing.' }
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
    $studentModes = Assert-Modes @('知识答疑','练习生成','作业点评','学习教练')
    if (!$studentModes[0].GetCurrentPattern([SelectionItemPattern]::Pattern).Current.IsSelected -or
        (Find-Control Prompt).GetCurrentPattern([ValuePattern]::Pattern).Current.Value) { throw 'Lesson draft still active.' }
    Save-Preview 'images\FinEdu-student.png'

    # Learning coach: fifth mode, student only — welcome, example chips and archive entry.
    $studentModes[3].GetCurrentPattern([SelectionItemPattern]::Pattern).Select()
    $null = Wait-For {
        (Is-Shown CoachWelcomeTitle) -and
        (Is-Shown StudyArchiveButton) -and
        (Find-Control Hint).Current.Name -eq '和教练说你的学习目标，或粘贴你的作答…' -and
        (Find-VisibleText '今天想怎么学？') -and
        (Find-VisibleText '告诉教练你的学习目标，或从下面的示例开始') -and
        (Find-VisibleByName '开始目标诊断')
    } 'coach mode'
    if (!(Find-VisibleText '七步学习闭环：目标诊断 → 周计划 → 每日学习 → 主动回忆 → 批改归档 → 间隔复习 → 周复盘')) {
        throw 'Coach welcome subtitle missing.'
    }
    if ((Find-Control EmptyText).Current.Name -ne '告诉教练你的学习目标，或从下面的示例开始') { throw 'Unexpected coach empty text.' }
    foreach ($label in '开始目标诊断','生成周计划','今日学习卡','主动回忆','帮我批改','周复盘') {
        if (!(Find-VisibleByName $label)) { throw "Missing coach example: $label" }
    }
    if ((Find-Control Run).Current.Name -ne '发送问题') { throw 'Coach composer is not a conversation composer.' }
    $chip = Find-VisibleByName '开始目标诊断'
    $chip.GetCurrentPattern([InvokePattern]::Pattern).Invoke()
    $null = Wait-For { (Find-Control Prompt).GetCurrentPattern([ValuePattern]::Pattern).Current.Value -like '【目标诊断】*' } 'coach example fills prompt'
    (Find-Control Prompt).GetCurrentPattern([ValuePattern]::Pattern).SetValue('')
    $null = Wait-For { (Find-Control Hint).Current.Name -eq '和教练说你的学习目标，或粘贴你的作答…' } 'coach hint restored'

    Click-Mouse WorkflowButton
    $null = Wait-For { (Is-Shown AutoDelegate) -and (Find-Control WorkflowCost).Current.Name -like '*1 次请求*' } 'workflow defaults off'
    (Find-Control AutoDelegate).GetCurrentPattern([TogglePattern]::Pattern).Toggle()
    $null = Wait-For { (Find-Control WorkflowCost).Current.Name -like '*8 个子代理*最多 10 次请求' } 'workflow request count'
    Save-Evidence '17-workflow.png'
    Click WorkflowClose
    $null = Wait-For { !(Is-Shown AutoDelegate) -and (Find-Control WorkflowButton).Current.Name -like '*10 次请求' } 'collapsed cost warning'

    # Back to the tutor conversation before opening the workspace (this session has no fixture yet).
    $studentModes[0].GetCurrentPattern([SelectionItemPattern]::Pattern).Select()
    $null = Wait-For {
        (Find-VisibleText '今天想弄懂什么？') -and
        (Find-VisibleText '直接提问，或从下面的例子开始') -and
        (Find-Control WorkflowButton).Current.Name -eq '子代理' -and !(Is-Shown AutoDelegate) -and
        !(Is-Shown StudyArchiveButton) -and
        (Find-VisibleByName '单利和复利有什么区别？')
    } 'tutor mode restored after coach'
    $studentModes[3].GetCurrentPattern([SelectionItemPattern]::Pattern).Select()
    $null = Wait-For { (Find-Control WorkflowButton).Current.Name -eq '子代理' -and !(Is-Shown AutoDelegate) } 'workflow reset on mode change'
    $studentModes[0].GetCurrentPattern([SelectionItemPattern]::Pattern).Select()

    Click StudyButton
    $null = Wait-For { (Find-Control StudyCount).Current.Name -eq '共 0 次成绩' } 'empty student workspace'
    $null = Wait-For {
        (Find-Control MemoryCount).Current.Name -eq '共 0 条 · 偏好 0 · 薄弱点 0 · 目标 0 · 笔记 0' -and
        (Find-Control MemoryStatus).Current.Name -eq '尚未记录' -and
        (Is-Shown MemoryEmpty) -and (Is-Shown MemoryHint)
    } 'empty study memory list'
    if ((Find-Control MemoryList).Current.Name -ne '学习记忆列表') { throw 'Memory list is not reachable.' }
    if ((Find-Control MemoryHint).Current.Name -ne '学习记忆由 AI 在答疑与练习中自动记录；可删除不想保留的条目，勿填写个人信息。') {
        throw 'Unexpected memory hint text.'
    }
    if ((Find-Control MemoryEmpty).Current.Name -ne '还没有学习记忆；在答疑或练习中，AI 会把值得记住的偏好、目标与薄弱点自动记在这里。') {
        throw 'Unexpected empty memory text.'
    }
    # Memory is decided and recorded by the model: the workspace must not offer any manual add controls.
    foreach ($id in 'MemoryInput','MemorySubject','MemoryKind','SaveMemory','SubjectHint','InputHint') {
        if (Find-Control $id) { throw "Manual memory control still present: $id" }
    }
    Save-Evidence '01-memory-empty.png'
    Click BackToTasks
    $studentModes[1].GetCurrentPattern([SelectionItemPattern]::Pattern).Select()
    $null = Wait-For { (Find-Control Question).Current.Name -eq '想练习哪些知识点？' } 'student quiz mode'
    Click Account
    $null = Wait-For { Find-Control Password } 'switch back'
    Sign-In teacher teacher
    $null = Wait-For { (Find-Control Account).Current.Name -eq '已登录：teacher' } 'teacher restored'
    if ((Find-Control StudyButton).Current.BoundingRectangle.Width -gt 0) { throw 'Student workspace visible to teacher.' }
    $teacherModes = Assert-Modes @('知识答疑','备课设计','练习生成','作业点评')
    if (!$teacherModes[2].GetCurrentPattern([SelectionItemPattern]::Pattern).Current.IsSelected) {
        throw 'Quiz selection lost when restoring lesson mode.'
    }
    $null = $app.CloseMainWindow()
    Assert-Exit

    # Use a synthetic, isolated fixture only. No network calls or user credentials.
    Push-Location $repo
    try {
        & .\.venv\Scripts\python.exe -m tests.study_fixture $data.FullName
        if ($LASTEXITCODE) { throw 'Could not prepare student fixture.' }
    } finally { Pop-Location }
    $app = Start-TestApp
    $root = Wait-For { $w = Get-Root; if ($w.Current.Name -eq 'FinEdu 账户登录') { $w } } 'student relaunch'
    $null = Wait-For { (Find-Control LoginButton).Current.IsEnabled } 'student backend'
    Sign-In student student
    $root = Wait-For { $w = Get-Root; if ($w.Current.Name -and $w.Current.Name -ne 'FinEdu 账户登录') { $w } } 'student main'
    $null = Wait-For { (Find-Control StudyPreview).Current.Name -like '*分配律*' } 'persistent report preview'
    # Learning coach in the seeded workspace: welcome, example chips, archive entry and preview.
    $studentModes = Assert-Modes @('知识答疑','练习生成','作业点评','学习教练')
    $navTopBefore = $studentModes[0].Current.BoundingRectangle.Top
    $studentModes[3].GetCurrentPattern([SelectionItemPattern]::Pattern).Select()
    $null = Wait-For {
        (Is-Shown CoachWelcomeTitle) -and
        (Is-Shown StudyArchiveButton) -and
        (Find-Control Hint).Current.Name -eq '和教练说你的学习目标，或粘贴你的作答…' -and
        (Find-VisibleText '今天想怎么学？') -and
        (Find-VisibleText '告诉教练你的学习目标，或从下面的示例开始') -and
        (Find-VisibleByName '开始目标诊断')
    } 'coach mode with seeded archive'
    if (!(Find-VisibleText '七步学习闭环：目标诊断 → 周计划 → 每日学习 → 主动回忆 → 批改归档 → 间隔复习 → 周复盘')) { throw 'Coach welcome subtitle missing.' }
    if ((Find-Control EmptyText).Current.Name -ne '告诉教练你的学习目标，或从下面的示例开始') { throw 'Unexpected coach empty text.' }
    foreach ($label in '开始目标诊断','生成周计划','今日学习卡','主动回忆','帮我批改','周复盘') {
        if (!(Find-VisibleByName $label)) { throw "Missing coach example: $label" }
    }
    if ((Find-Control Run).Current.Name -ne '发送问题') { throw 'Coach composer is not a conversation composer.' }
    # The archive entry must not resize the header row: appearing may not move the mode bar.
    if ([math]::Abs($studentModes[0].Current.BoundingRectangle.Top - $navTopBefore) -gt 1) {
        throw 'The mode bar moved when the coach mode appeared.'
    }
    Save-Preview 'images\FinEdu-coach.png'
    Save-Evidence '05-coach-welcome.png'

    # Learning archive is now an in-window view: default reports tab, six tabs, in-place report preview, Word export.
    if (@(Get-AppWindows | Where-Object { $_.Current.Name -eq '学习档案' -or $_.Current.Name -like '周报 · *' }).Count -gt 0) {
        throw 'Archive or report window exists before opening the archive view.'
    }
    Click-Mouse StudyArchiveButton
    $null = Wait-For {
        (Is-Shown ArchiveTab_reports) -and
        (Is-Shown ArchiveReportView_2026-W51) -and
        (Is-Shown StudyArchiveClose) -and
        (Is-Shown StudyArchiveRefresh) -and
        !(Is-Shown StudyArchiveButton) -and
        @(Get-AppWindows | Where-Object { $_.Current.Name -eq '学习档案' -or $_.Current.Name -like '周报 · *' }).Count -eq 0
    } 'embedded study archive'
    if ((Find-Control StudyArchiveClose).Current.Name -ne '返回学习教练') { throw 'Archive close button is not 返回学习教练.' }
    if ((Get-Root).Current.Name -eq '学习档案') { throw 'The main window was replaced by an archive window.' }
    if (!(Find-WindowText $root '2026-W51 学习周报')) { throw 'Archive report row title missing.' }
    Assert-WindowTextAbsent $root '*基线分*' 'Profile rendered on the default reports tab.'
    Save-Preview 'images\FinEdu-archive.png'
    Save-Evidence '06-archive-reports-default.png'

    Click ArchiveTab_skill
    Assert-WindowTextLike $root '*学习闭环教练*' 'Skill body missing.'
    Assert-WindowTextLike $root '*批改 Rubric*' 'Skill body rubric missing.'
    Assert-WindowTextLike $root '*文件更新规则*' 'Skill body update rules missing.'
    Start-Sleep -Milliseconds 250
    Save-Evidence '07-archive-skill.png'

    Click ArchiveTab_profile
    Assert-WindowTextLike $root '*提高初二数学成绩*' 'Profile markdown missing.'
    Assert-WindowTextLike $root '*基线分：62 分*' 'Profile baseline missing.'
    Start-Sleep -Milliseconds 250
    Save-Evidence '08-archive-profile.png'

    Click ArchiveTab_plan
    Assert-WindowTextLike $root '*2026-W51 周计划*' 'Plan markdown missing.'
    Assert-WindowTextLike $root '*分配律专项练习*' 'Plan task missing.'
    Start-Sleep -Milliseconds 250
    Save-Evidence '09-archive-plan.png'

    Click ArchiveTab_progress
    Assert-WindowTextEquals $root '本周 2026-W51  ·  连续学习 4 天  ·  本周任务 2 项（已完成 1 项）' 'Progress summary mismatch.'
    Assert-WindowTextLike $root '*分配律专项练习*' 'Progress task missing.'
    Assert-WindowTextLike $root '*一元一次方程错题重做*' 'Progress doing task missing.'
    Assert-WindowTextLike $root '*已完成*' 'Progress done status missing.'
    Assert-WindowTextLike $root '*进行中*' 'Progress doing status missing.'
    Assert-WindowTextLike $root '*80 分*' 'Progress score missing.'
    Assert-WindowTextLike $root '*62%*' 'Mastery 62% missing.'
    Assert-WindowTextLike $root '*78%*' 'Mastery 78% missing.'
    Start-Sleep -Milliseconds 250
    Save-Evidence '10-archive-progress.png'

    Click ArchiveTab_mistakes
    Assert-WindowTextLike $root '*解不等式：2(x − 3) > 4*' 'Mistake question missing.'
    Assert-WindowTextLike $root '*错题 001*' 'Mistake id missing.'
    Assert-WindowTextLike $root '*错因：计算失误*' 'Mistake error type missing.'
    Assert-WindowTextLike $root '*我的作答：*x > 3.5*' 'Mistake my answer missing.'
    Assert-WindowTextLike $root '*正确答案：x > 5*' 'Mistake correct answer missing.'
    Assert-WindowTextLike $root '*第 2 阶段*下次复习 2026-12-20*' 'Mistake review plan missing.'
    Start-Sleep -Milliseconds 250
    Save-Evidence '11-archive-mistakes.png'

    Click ArchiveTab_reports
    Assert-WindowTextLike $root '*2026-W51 学习周报*' 'Report row missing.'
    Assert-WindowTextLike $root '*reports/2026-W51.md*' 'Report path hint missing.'
    Save-Evidence '12-archive-reports.png'

    # In-place report preview inside the main window (no 周报 window, no DocumentWindow).
    Click ArchiveReportView_2026-W51
    $null = Wait-For {
        (Is-Shown ArchiveReportPreview) -and
        (Is-Shown ArchiveReportBack) -and
        (Find-Control ArchiveReportTitle).Current.Name -eq '周报 · 2026-W51' -and
        (Find-Control ArchiveReportBody).Current.Name -like '*完成率 50%*' -and
        (Find-Control ArchiveReportBody).Current.Name -like '*下周建议*' -and
        (Find-WindowText $root '周报 · 2026-W51') -and
        !(Is-Shown ArchiveReportView_2026-W51) -and
        @(Get-AppWindows | Where-Object { $_.Current.Name -like '周报 · *' }).Count -eq 0
    } 'embedded report preview'
    if ((Find-Control ArchiveReportBody).Current.Name -notlike '*2026-W51 学习周报*') { throw 'Report preview body is not the weekly report markdown.' }
    Save-Evidence '13-report-view.png'

    Click ArchiveReportBack
    $null = Wait-For {
        (Is-Shown ArchiveReportView_2026-W51) -and
        (Is-Shown ArchiveReportExport_2026-W51) -and
        !(Is-Shown ArchiveReportPreview) -and
        !(Find-WindowText $root '周报 · 2026-W51') -and
        (Is-Shown ArchiveTab_reports)
    } 'report list restored from preview'
    Assert-WindowTextAbsent $root '*完成率 50%*' 'Report preview still visible after returning to the list.'
    Assert-WindowTextAbsent $root '*下周建议*' 'Report suggestions still visible after returning to the list.'

    # Switching tabs or refreshing from an open preview hides the preview and never leaves it behind.
    Click ArchiveReportView_2026-W51
    $null = Wait-For { (Is-Shown ArchiveReportPreview) -and (Find-WindowText $root '周报 · 2026-W51') } 'report preview reopened'
    Click ArchiveTab_profile
    Assert-WindowTextLike $root '*基线分：62 分*' 'Profile missing after switching tabs from the report preview.'
    if (Is-Shown ArchiveReportPreview) { throw 'Report preview still visible after switching tabs.' }
    Assert-WindowTextAbsent $root '*完成率 50%*' 'Report preview still visible after switching tabs.'
    Click ArchiveTab_reports
    $null = Wait-For { (Is-Shown ArchiveReportView_2026-W51) -and !(Is-Shown ArchiveReportPreview) -and (Find-Control StudyArchiveRefresh).Current.IsEnabled } 'reports tab after preview'
    Click ArchiveReportView_2026-W51
    $null = Wait-For { (Is-Shown ArchiveReportPreview) -and (Find-Control StudyArchiveRefresh).Current.IsEnabled } 'report preview before refresh'
    Click StudyArchiveRefresh
    $null = Wait-For {
        try {
            (Is-Shown ArchiveReportView_2026-W51) -and
            (Is-Shown ArchiveReportExport_2026-W51) -and
            !(Is-Shown ArchiveReportPreview) -and
            (Find-Control StudyArchiveRefresh).Current.IsEnabled
        } catch [ElementNotAvailableException] { $false }
    } 'refresh from report preview restores the list'
    if (Find-WindowText $root '周报 · 2026-W51') { throw 'Report preview title still visible after refresh.' }

    Click ArchiveReportExport_2026-W51
    $null = Wait-For {
        try { (Find-Control ArchiveStatus).Current.Name -eq '已导出 Word：reports/2026-W51.docx' } catch [ElementNotAvailableException] { $false }
    } 'report Word export'
    $docx = Join-Path $data.FullName 'FinEduApp\workspaces\student\study-coach\reports\2026-W51.docx'
    $reportCheck = Assert-ReportDocx $docx
    Write-Output "Exported report docx: $($reportCheck.Length) bytes, $($reportCheck.Entries.Count) zip entries."
    Start-Sleep -Milliseconds 250
    Save-Evidence '14-archive-exported.png'

    Click StudyArchiveRefresh
    Start-Sleep -Milliseconds 250
    $null = Wait-For {
        try {
            $refreshed = Find-Control ArchiveReportExport_2026-W51
            $refreshed -and $refreshed.Current.IsEnabled -and $refreshed.Current.BoundingRectangle.Width -gt 0 -and
                (Find-Control StudyArchiveRefresh).Current.IsEnabled
        } catch [ElementNotAvailableException] { $false }
    } 'archive refresh'
    if (!(Find-WindowText $root '2026-W51 学习周报')) { throw 'Report row missing after refresh.' }
    Save-Evidence '15-archive-refreshed.png'

    # Closing the archive from an open preview returns to the coach and leaves no preview state behind.
    Click ArchiveReportView_2026-W51
    $null = Wait-For { (Is-Shown ArchiveReportPreview) -and (Find-WindowText $root '周报 · 2026-W51') } 'report preview before closing archive'
    Click StudyArchiveClose
    $null = Wait-For {
        try {
            (Is-Shown CoachWelcomeTitle) -and
            (Is-Shown StudyArchiveButton) -and
            (Find-VisibleText '今天想怎么学？') -and
            !(Is-Shown ArchiveTab_reports) -and
            !(Is-Shown ArchiveReportPreview) -and
            !(Is-Shown ArchiveReportView_2026-W51)
        } catch [ElementNotAvailableException] { $false }
    } 'return to coach from archive'
    if (@(Get-AppWindows | Where-Object { $_.Current.Name -eq '学习档案' -or $_.Current.Name -like '周报 · *' }).Count -gt 0) { throw 'Archive or report window still open after returning to the coach.' }
    Save-Evidence '16-archive-returned.png'

    # Reopening the archive always re-reads and starts again on the report list, never the old preview.
    Click-Mouse StudyArchiveButton
    $null = Wait-For {
        try {
            (Is-Shown ArchiveReportView_2026-W51) -and
            (Is-Shown ArchiveTab_reports) -and
            !(Is-Shown ArchiveReportPreview) -and
            !(Is-Shown StudyArchiveButton)
        } catch [ElementNotAvailableException] { $false }
    } 'archive reopened on report list'
    if (Find-WindowText $root '周报 · 2026-W51') { throw 'Stale report preview restored after reopening the archive.' }
    Click StudyArchiveClose
    $null = Wait-For { (Is-Shown CoachWelcomeTitle) -and (Is-Shown StudyArchiveButton) -and !(Is-Shown ArchiveTab_reports) } 'archive closed again'

    # Leaving coach mode hides the archive entry and restores the tutor conversation.
    $studentModes[0].GetCurrentPattern([SelectionItemPattern]::Pattern).Select()
    $null = Wait-For {
        (Find-VisibleText '今天想弄懂什么？') -and
        (Find-VisibleText '直接提问，或从下面的例子开始') -and
        !(Is-Shown StudyArchiveButton) -and
        (Find-VisibleByName '单利和复利有什么区别？')
    } 'back to tutor mode'

    Click StudyButton
    $null = Wait-For { (Find-Control RoundTitle).Current.Name -eq '第 8 次  ·  92 分' } 'latest score'
    $null = Wait-For {
        (Find-Control MemoryCount).Current.Name -eq '共 2 条 · 偏好 1 · 薄弱点 1 · 目标 0 · 笔记 0' -and
        (Find-Control MemoryStatus).Current.Name -eq '已自动记录' -and
        (Is-Shown MemoryHint) -and
        (Find-VisibleText '在「分配律」相关题目上存在薄弱点，需要针对练习。') -and
        (Find-VisibleText '先给提示，再给完整步骤。')
    } 'persistent study memories'
    if (Is-Shown MemoryEmpty) { throw 'Empty memory hint visible with saved memories.' }
    if ((Find-Control MemoryHint).Current.Name -ne '学习记忆由 AI 在答疑与练习中自动记录；可删除不想保留的条目，勿填写个人信息。') {
        throw 'Unexpected memory hint text.'
    }
    foreach ($id in 'MemoryInput','MemorySubject','MemoryKind','SaveMemory','SubjectHint','InputHint') {
        if (Find-Control $id) { throw "Manual memory control still present: $id" }
    }
    if (!(Find-VisibleText '薄弱点') -or !(Find-VisibleText '分配律') -or !(Find-VisibleText '#错题')) {
        throw 'Weakness badge, subject or tags missing.'
    }
    if (!(Find-VisibleText '偏好') -or !(Find-VisibleText '学习方法') -or !(Find-VisibleText '#习惯')) {
        throw 'Preference badge, subject or tags missing.'
    }
    Assert-VisibleTextLike '依据：作业点评第 4 轮（70 分）*漏乘*' 'Weakness evidence not visible.'
    Assert-VisibleTextLike '依据：用户原话*' 'Model-memory evidence not visible.'
    Assert-VisibleTextLike '*模型记忆*' 'Model-memory source not visible.'
    Assert-VisibleTextLike '*作业点评*' 'Review source not visible.'
    if (!(Find-Control 'MemoryDelete_mem_fixture01')) { throw 'Missing delete button for fixture memory.' }
    if (!(Find-VisibleByName '删除记忆：在「分配律」相关题目上存在薄弱点…')) { throw 'Unexpected fixture delete button name.' }
    if (!(Find-Control 'MemoryDelete_mem_fixture02')) { throw 'Missing delete button for preference memory.' }
    if (!(Find-VisibleByName '删除记忆：先给提示，再给完整步骤。')) { throw 'Unexpected preference delete button name.' }
    Click Grade_4
    $null = Wait-For { (Find-Control RoundMistakes).Current.Name -like '*漏乘*' } 'per-round mistake'
    if ((Find-Control ReportTitle).Current.Name -notlike '*1–5*') { throw 'Unexpected AI report range.' }
    Save-Preview 'images\FinEdu-workspace.png'
    Save-Evidence '02-memory-restarted.png'
    Click 'MemoryDelete_mem_fixture01'
    $null = Wait-For {
        (Find-Control MemoryStatus).Current.Name -eq '已删除'
    } 'deleted study memory'
    $null = Wait-For {
        (Find-Control MemoryCount).Current.Name -eq '共 1 条 · 偏好 1 · 薄弱点 0 · 目标 0 · 笔记 0' -and
        !(Find-Control 'MemoryDelete_mem_fixture01') -and
        !(Find-VisibleText '在「分配律」相关题目上存在薄弱点，需要针对练习。') -and
        (Find-VisibleText '先给提示，再给完整步骤。') -and
        (Is-Shown MemoryHint)
    } 'memory list after delete'
    if ((Find-Control MemoryCount).Current.Name -notlike '共 1 条 · 偏好 1 · 薄弱点 0 · 目标 0 · 笔记 0') { throw 'Unexpected memory count after delete.' }
    if ((Find-VisibleText '薄弱点') -or (Find-VisibleText '分配律') -or (Find-VisibleText '#错题')) { throw 'Deleted weakness details still visible.' }
    if (Is-Shown MemoryEmpty) { throw 'Empty hint visible with one memory left.' }
    if (!(Find-Control 'MemoryDelete_mem_fixture02')) { throw 'Preference delete button disappeared after delete.' }
    Save-Evidence '03-memory-deleted.png'
    $null = $app.CloseMainWindow()
    Assert-Exit

    # Relaunch after the delete: the remaining model-written memory must still be there.
    $app = Start-TestApp
    $root = Wait-For { $w = Get-Root; if ($w.Current.Name -eq 'FinEdu 账户登录') { $w } } 'third launch'
    $null = Wait-For { (Find-Control LoginButton).Current.IsEnabled } 'student backend after delete'
    Sign-In student student
    $root = Wait-For { $w = Get-Root; if ($w.Current.Name -and $w.Current.Name -ne 'FinEdu 账户登录') { $w } } 'student main after delete'
    $null = Wait-For { (Find-Control StudyPreview).Current.Name -like '*分配律*' } 'persistent report preview after delete'
    Click StudyButton
    $null = Wait-For {
        (Find-Control RoundTitle).Current.Name -eq '第 8 次  ·  92 分' -and
        (Find-Control StudyCount).Current.Name -eq '共 8 次成绩'
    } 'latest score after delete'
    $null = Wait-For {
        (Find-Control MemoryCount).Current.Name -eq '共 1 条 · 偏好 1 · 薄弱点 0 · 目标 0 · 笔记 0' -and
        (Find-VisibleText '先给提示，再给完整步骤。') -and
        !(Find-Control 'MemoryDelete_mem_fixture01') -and
        (Is-Shown MemoryHint)
    } 'deleted memory stays deleted after restart'
    if (Is-Shown MemoryEmpty) { throw 'Empty hint visible after restart with one memory.' }
    if ((Find-VisibleText '在「分配律」相关题目上存在薄弱点，需要针对练习。') -or (Find-VisibleText '分配律') -or (Find-VisibleText '薄弱点') -or (Find-VisibleText '#错题')) {
        throw 'Deleted weakness came back after restart.'
    }
    if ((Find-Control MemoryStatus).Current.Name -ne '已自动记录') { throw 'Unexpected memory status after restart.' }
    if (!(Find-Control 'MemoryDelete_mem_fixture02')) { throw 'Preference delete button missing after restart.' }
    Save-Evidence '04-memory-persisted.png'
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
        # A modal owned window (学习档案 / 周报预览) blocks CloseMainWindow; never leave an orphan app behind.
        try { $null = $app.CloseMainWindow() } catch { }
        if (!$app.WaitForExit(7000)) {
            try { $app.Kill() } catch { }
            $null = $app.WaitForExit(3000)
        }
    }
    $accountFile = Join-Path $data.FullName 'FinEduApp\account.json'
    if (Test-Path -LiteralPath $accountFile) { Remove-Item -LiteralPath $accountFile }
    $studyFile = Join-Path $data.FullName 'FinEduApp\workspaces\student\learning.sqlite3'
    if (Test-Path -LiteralPath $studyFile) { Remove-Item -LiteralPath $studyFile }
    foreach ($dir in 'FinEduApp\workspaces\student','FinEduApp\workspaces') {
        $folder = Join-Path $data.FullName $dir
        if (Test-Path -LiteralPath $folder) { [IO.Directory]::Delete($folder, $true) }
    }
    if (Test-Path -LiteralPath "$data\FinEduApp") { [IO.Directory]::Delete("$data\FinEduApp", $true) }
    [IO.Directory]::Delete($data.FullName, $true)
}
