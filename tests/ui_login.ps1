# Run in Windows PowerShell after a Release build, with other FinEdu instances closed.
using namespace System.Windows.Automation
param([switch]$UpdatePreviews, [switch]$StudyPreview, [string]$EvidenceDir)

$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes
$repo = Split-Path $PSScriptRoot
$exe = Join-Path $repo 'desktop\bin\Release\net8.0-windows\FinEduApp.exe'
if (Get-Process FinEduApp -ErrorAction SilentlyContinue) { throw 'Close FinEdu before testing.' }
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

function Save-Shot($path) {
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
    try { $image.Save($path, [Drawing.Imaging.ImageFormat]::Png) }
    finally { $image.Dispose() }
}

function Save-Preview($name) {
    if (!$UpdatePreviews -and !($StudyPreview -and $name -match 'FinEdu-(student|workspace)\.png$')) { return }
    Save-Shot (Join-Path $repo $name)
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
    Save-Preview 'FinEdu-workspace.png'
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
        $null = $app.CloseMainWindow()
        $null = $app.WaitForExit(7000)
    }
    $accountFile = Join-Path $data.FullName 'FinEduApp\account.json'
    if (Test-Path -LiteralPath $accountFile) { Remove-Item -LiteralPath $accountFile }
    $studyFile = Join-Path $data.FullName 'FinEduApp\workspaces\student\learning.sqlite3'
    if (Test-Path -LiteralPath $studyFile) { Remove-Item -LiteralPath $studyFile }
    foreach ($dir in 'FinEduApp\workspaces\student','FinEduApp\workspaces') {
        $folder = Join-Path $data.FullName $dir
        if (Test-Path -LiteralPath $folder) { [IO.Directory]::Delete($folder) }
    }
    if (Test-Path -LiteralPath "$data\FinEduApp") { [IO.Directory]::Delete("$data\FinEduApp") }
    [IO.Directory]::Delete($data.FullName)
}
