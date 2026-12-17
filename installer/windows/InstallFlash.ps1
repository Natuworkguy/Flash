<#
    Install Flash: Flash's installer in a native window on Windows. No console, no browser.

    Started by "Install Flash.cmd" (double-click it). The window first says what the installer puts on this PC and
    offers Home Assistant (off unless ticked). Install runs install.ps1 (beside this file, or the one on GitHub) out
    of sight with SETUP_WINDOW_DIR set; install.ps1 writes status.json there as it goes, and this window shows each
    step turning from waiting to done, with a count and a line. At the end, Open starts Flash and Close quits; with
    the box under them ticked (it is, unless unticked), the installer's own files go to the Recycle Bin.

    Drawn in XN's look: paper with a faint grid, a serif heading, ink with clay, and XN's own mark.
#>
param([switch]$Dev)

Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing
[System.Windows.Forms.Application]::EnableVisualStyles()

$Work = Join-Path ([IO.Path]::GetTempPath()) ("flash-setup-" + [Guid]::NewGuid().ToString("N").Substring(0, 8))
New-Item -ItemType Directory -Force $Work | Out-Null
$Script = Join-Path $PSScriptRoot "install.ps1"
if (-not (Test-Path $Script)) { $Script = Join-Path $PSScriptRoot "..\..\install.ps1" }
if (-not (Test-Path $Script)) {
    $Script = Join-Path $Work "install.ps1"
    $branch = if ($Dev) { "dev" } else { "main" }
    $raw = "https://raw.githubusercontent.com/Natuworkguy/Flash/$branch"
    try {
        Invoke-WebRequest -UseBasicParsing "$raw/install.ps1" -OutFile $Script
        New-Item -ItemType Directory -Force (Join-Path $Work "window") | Out-Null
        Invoke-WebRequest -UseBasicParsing "$raw/installer/window/window.ps1" -OutFile (Join-Path $Work "window\window.ps1")
    } catch {
        if (-not (Test-Path $Script)) {
            [System.Windows.Forms.MessageBox]::Show("Couldn't download Flash's installer: $($_.Exception.Message)", "Install Flash") | Out-Null
            exit 1
        }
    }
}

# ---- XN's colours, light or dark as Windows is set ----
$dark = $false
try {
    $theme = Get-ItemProperty "HKCU:\Software\Microsoft\Windows\CurrentVersion\Themes\Personalize" -ErrorAction Stop
    $dark = ($theme.AppsUseLightTheme -eq 0)
} catch { }
function Rgb([string]$Hex) { return [Drawing.ColorTranslator]::FromHtml($Hex) }
if ($dark) {
    $Paper = Rgb "#1B1A17"; $Paper2 = Rgb "#232220"; $Ink = Rgb "#ECE8DF"; $Ink2 = Rgb "#A9A397"
    $Ink3 = Rgb "#8C867A"; $Rule = Rgb "#36342F"; $Clay = Rgb "#DB7B57"; $Grid = Rgb "#211F1C"
} else {
    $Paper = Rgb "#F4F1EA"; $Paper2 = Rgb "#ECE8DE"; $Ink = Rgb "#1E1D1A"; $Ink2 = Rgb "#5E5A52"
    $Ink3 = Rgb "#6C675D"; $Rule = Rgb "#D9D3C6"; $Clay = Rgb "#A4502F"; $Grid = Rgb "#ECE8DE"
}
$Warn = Rgb "#B7791F"
$Bad = Rgb "#B23A2E"

# Newsreader comes as web fonts only, so the heading falls back to Windows' own serif.
$Serif = "Georgia"
$Sans = "Segoe UI"

# ---- the window ----
$W = 820
$H = 600
$Pad = 48
$form = New-Object Windows.Forms.Form
$form.Text = "Install Flash"
$form.ClientSize = New-Object Drawing.Size($W, $H)
$form.StartPosition = "CenterScreen"
$form.FormBorderStyle = "FixedSingle"
$form.MaximizeBox = $false
$form.BackColor = $Paper
$form.ForeColor = $Ink
$form.Font = New-Object Drawing.Font($Sans, 10)
$form.GetType().GetProperty("DoubleBuffered", [Reflection.BindingFlags]"Instance,NonPublic").SetValue($form, $true, $null)

# Paper with a faint 16 px grid and a firmer line every 64 px, and XN's mark in the corner.
$form.Add_Paint({
    param($sender, $e)
    $g = $e.Graphics
    $fine = New-Object Drawing.Pen($Grid, 1)
    $firm = New-Object Drawing.Pen($Rule, 1)
    for ($x = 0; $x -le $W; $x += 16) { $g.DrawLine($(if ($x % 64 -eq 0) { $firm } else { $fine }), $x, 0, $x, $H) }
    for ($y = 0; $y -le $H; $y += 16) { $g.DrawLine($(if ($y % 64 -eq 0) { $firm } else { $fine }), 0, $y, $W, $y) }
    $fine.Dispose(); $firm.Dispose()
    # XN's logo: its two strokes, from the 2048 square it is drawn on, at 28 px.
    $g.SmoothingMode = "AntiAlias"
    $size = 28.0; $ox = $Pad; $oy = 32
    $k = $size / 2048.0
    $pen = New-Object Drawing.Pen($Ink, [float](106 * $k))
    $pen.StartCap = "Round"; $pen.EndCap = "Round"; $pen.LineJoin = "Round"
    $one = @(@(463.5, 760.5), @(1023.5, 1287.5), @(1023.5, 760.5), @(1585, 1287.5), @(1585, 760.5))
    $two = @(@(463.5, 1287.5), @(1023.5, 760.5))
    foreach ($line in @(, $one) + @(, $two)) {
        $points = [Drawing.PointF[]]@($line | ForEach-Object { New-Object Drawing.PointF(($ox + $_[0] * $k), ($oy + $_[1] * $k)) })
        $g.DrawLines($pen, $points)
    }
    $pen.Dispose()
})

function New-Label([string]$Text, [int]$X, [int]$Y, [int]$Width, [int]$Height, $Font, $Colour) {
    $l = New-Object Windows.Forms.Label
    $l.Text = $Text
    $l.Location = New-Object Drawing.Point($X, $Y)
    $l.Size = New-Object Drawing.Size($Width, $Height)
    $l.Font = $Font
    $l.ForeColor = $Colour
    $l.BackColor = [Drawing.Color]::Transparent
    $l.AutoEllipsis = $true
    return $l
}

$maker = New-Label "XN SOFTWARE" ($Pad + 40) 38 200 18 (New-Object Drawing.Font($Sans, 8, [Drawing.FontStyle]::Bold)) $Ink2
$form.Controls.Add($maker)

$title = New-Label "Install Flash." $Pad 84 ($W - 2 * $Pad - 140) 52 (New-Object Drawing.Font($Serif, 28)) $Ink
$form.Controls.Add($title)

$note = New-Label "Flash and every program it uses, set up and checked. Windows may ask you to allow some of them." `
    $Pad 140 ($W - 2 * $Pad) 44 (New-Object Drawing.Font($Sans, 10.5)) $Ink2
$form.Controls.Add($note)

# How far along: a count on the right, and a clay line under the heading.
$count = New-Label "" ($W - $Pad - 130) 92 130 40 (New-Object Drawing.Font($Serif, 20, [Drawing.FontStyle]::Italic)) $Clay
$count.TextAlign = "MiddleRight"
$form.Controls.Add($count)

$bar = New-Object Windows.Forms.Panel
$bar.BackColor = $Rule
$bar.Location = New-Object Drawing.Point($Pad, 196)
$bar.Size = New-Object Drawing.Size(($W - 2 * $Pad), 2)
$bar.Visible = $false
$fill = New-Object Windows.Forms.Panel
$fill.BackColor = $Clay
$fill.Size = New-Object Drawing.Size(0, 2)
$bar.Controls.Add($fill)
$form.Controls.Add($bar)

# The card that holds the list: what the installer does first, then the steps.
$heading = New-Label "WHAT GOES ON THIS PC" $Pad 214 300 18 (New-Object Drawing.Font($Sans, 8, [Drawing.FontStyle]::Bold)) $Ink3
$form.Controls.Add($heading)
$list = New-Object Windows.Forms.Panel
$list.BackColor = $Paper2
$list.Location = New-Object Drawing.Point($Pad, 238)
$list.Size = New-Object Drawing.Size(($W - 2 * $Pad), 262)
$list.Add_Paint({
    param($sender, $e)
    $pen = New-Object Drawing.Pen($Rule, 1)
    $e.Graphics.DrawRectangle($pen, 0, 0, $sender.Width - 1, $sender.Height - 1)
    $pen.Dispose()
})
$form.Controls.Add($list)

function New-Button([string]$Text, [bool]$Primary) {
    $b = New-Object Windows.Forms.Button
    $b.Text = $Text
    $b.FlatStyle = "Flat"
    $b.Font = New-Object Drawing.Font($Sans, 10, [Drawing.FontStyle]::Bold)
    $b.Size = New-Object Drawing.Size(140, 40)
    $b.Cursor = [Windows.Forms.Cursors]::Hand
    if ($Primary) {
        $b.BackColor = $Ink; $b.ForeColor = $Paper
        $b.FlatAppearance.BorderSize = 0
        $b.FlatAppearance.MouseOverBackColor = $Clay
    } else {
        $b.BackColor = $Paper; $b.ForeColor = $Ink
        $b.FlatAppearance.BorderColor = $Rule
        $b.FlatAppearance.MouseOverBackColor = $Paper2
    }
    return $b
}

# Buttons sit under the card, from the left, with room between them.
$ButtonY = 524
$install = New-Button "Install" $true
$install.Location = New-Object Drawing.Point($Pad, $ButtonY)
$form.Controls.Add($install)
$quit = New-Button "Quit" $false
$quit.Location = New-Object Drawing.Point(($Pad + 156), $ButtonY)
$form.Controls.Add($quit)

$open = New-Button "Open Flash" $true
$open.Location = New-Object Drawing.Point($Pad, $ButtonY)
$open.Visible = $false
$form.Controls.Add($open)
$close = New-Button "Close" $false
$close.Location = New-Object Drawing.Point(($Pad + 156), $ButtonY)
$close.Visible = $false
$form.Controls.Add($close)

# Ticked unless unticked: the installer's own files go to the Recycle Bin when Open or Close is pressed.
$tidy = New-Object Windows.Forms.CheckBox
$tidy.Text = "Delete the installer when I'm done"
$tidy.Checked = $true
$tidy.ForeColor = $Ink2
$tidy.BackColor = [Drawing.Color]::Transparent
$tidy.AutoSize = $true
$tidy.Location = New-Object Drawing.Point(($Pad + 320), ($ButtonY + 10))
$tidy.Visible = $false
$form.Controls.Add($tidy)

# ---- the first page: what goes on this PC, and the Home Assistant choice ----
$Items = @(
    @("Python, pipx and Flash", "Flash in a space of its own"),
    @("Voice mode", "listening, the voices and their speech models"),
    @("Ollama", "for models that run on this PC"),
    @("The programs Flash works with", "Git, ffmpeg, mpv, LibreOffice, Poppler, ImageMagick, llama.cpp"),
    @("A browser for page screenshots", ""),
    @("flash:// links and the Start menu", "")
)
$startRows = @()
for ($i = 0; $i -lt $Items.Count; $i++) {
    $y = 16 + 28 * $i
    $dot = New-Label ([string][char]0x2022) 18 $y 16 22 (New-Object Drawing.Font($Sans, 10)) $Clay
    $name = New-Label $Items[$i][0] 40 $y 260 22 (New-Object Drawing.Font($Sans, 10, [Drawing.FontStyle]::Bold)) $Ink
    $side = New-Label $Items[$i][1] 310 $y ($list.Width - 330) 22 (New-Object Drawing.Font($Sans, 9.5)) $Ink2
    $list.Controls.AddRange(@($dot, $name, $side))
    $startRows += @($dot, $name, $side)
}
$ha = New-Object Windows.Forms.CheckBox
$ha.Text = "Set up Home Assistant too"
$ha.Checked = $false
$ha.Font = New-Object Drawing.Font($Sans, 10, [Drawing.FontStyle]::Bold)
$ha.ForeColor = $Ink
$ha.BackColor = [Drawing.Color]::Transparent
$ha.AutoSize = $true
$ha.Location = New-Object Drawing.Point(18, (16 + 28 * $Items.Count + 14))
$haNote = New-Label ("For your lights and other devices. When none is on your network, it runs on this PC in " +
    "Docker Desktop, which comes with it (about 2 GB).") 38 (16 + 28 * $Items.Count + 40) ($list.Width - 60) 40 `
    (New-Object Drawing.Font($Sans, 9.5)) $Ink2
$list.Controls.AddRange(@($ha, $haNote))
$startRows += @($ha, $haNote)

function Remove-Installer {
    # Only the files this installer came as, and never from a source checkout (its repo has a .git beside them).
    $root = Split-Path (Split-Path $PSScriptRoot -Parent) -Parent
    if (Test-Path (Join-Path $root ".git")) { return }
    Add-Type -AssemblyName Microsoft.VisualBasic
    $files = @("Install Flash.cmd", "InstallFlash.ps1", "install.ps1", "window\window.ps1")
    foreach ($name in $files) {
        $file = Join-Path $PSScriptRoot $name
        if (Test-Path -LiteralPath $file) {
            try {
                [Microsoft.VisualBasic.FileIO.FileSystem]::DeleteFile($file, "OnlyErrorDialogs", "SendToRecycleBin")
            } catch { }
        }
    }
    # The folders it was unzipped into, once nothing else is in them.
    foreach ($folder in @((Join-Path $PSScriptRoot "window"), $PSScriptRoot)) {
        if ((Test-Path -LiteralPath $folder) -and -not (Get-ChildItem -LiteralPath $folder -Force -ErrorAction SilentlyContinue)) {
            try { Remove-Item -LiteralPath $folder -Force } catch { }
        }
    }
}

# ---- the steps, as install.ps1 reports them ----
$rows = @()
$marks = @{ wait = [char]0x25CB; run = [char]0x25D4; ok = [char]0x2713; warn = "!"; ask = [char]0x2022; fail = [char]0x2715 }
$markColour = @{ wait = $Ink3; run = $Clay; ok = $Ink; warn = $Warn; ask = $Clay; fail = $Bad }
$RowHeight = 22

function Show-Status($s) {
    $steps = @($s.steps)
    # Room for every step inside the card, with space between rows.
    if ($steps.Count) { $script:RowHeight = [Math]::Max(20, [Math]::Min(28, [int](($list.Height - 24) / $steps.Count))) }
    while ($script:rows.Count -lt $steps.Count) {
        $mark = New-Label "" 18 0 22 22 (New-Object Drawing.Font("Segoe UI Symbol", 11)) $Ink3
        $name = New-Label "" 44 0 300 22 (New-Object Drawing.Font($Sans, 10)) $Ink
        $side = New-Label "" 350 0 ($list.Width - 368) 22 (New-Object Drawing.Font($Sans, 9.5)) $Ink2
        $side.TextAlign = "TopRight"
        $list.Controls.AddRange(@($mark, $name, $side))
        $script:rows += , @($mark, $name, $side)
    }
    $doneCount = 0.0
    $finished = 0
    for ($i = 0; $i -lt $steps.Count; $i++) {
        $st = [string]$steps[$i].state
        $row = $script:rows[$i]
        $y = 12 + $script:RowHeight * $i
        foreach ($c in $row) { $c.Top = $y }
        $row[0].Text = [string]$marks[$st]
        $row[0].ForeColor = $markColour[$st]
        $row[1].Text = [string]$steps[$i].title
        $row[1].ForeColor = if ($st -eq "wait") { $Ink3 } else { $Ink }
        $style = if ($st -eq "run" -or $st -eq "ask") { [Drawing.FontStyle]::Bold } else { [Drawing.FontStyle]::Regular }
        $row[1].Font = New-Object Drawing.Font($Sans, 10, $style)
        $row[2].Text = [string]$steps[$i].note
        if ($st -eq "ask" -and -not $row[2].Text) { $row[2].Text = "Waiting for you" }
        if ($st -in @("ok", "warn")) { $doneCount++; $finished++ }
        if ($st -eq "run" -or $st -eq "ask") { $doneCount += 0.5 }
    }
    $p = if ($steps.Count) { $doneCount / $steps.Count } else { 0 }
    if ($s.done) { $p = 1; $finished = $steps.Count }
    if ($steps.Count) { $count.Text = "$finished of $($steps.Count)" }
    $fill.Width = [int]($bar.Width * $p)
    if ($s.failed) {
        $title.Text = "Flash didn't finish."
        $note.Text = [string]$s.failed
        $note.ForeColor = $Bad
        $close.Visible = $true
    } elseif ($s.done) {
        $title.Text = "Flash is ready."
        $note.Text = [string]$s.doneNote
        $open.Visible = $true
        $close.Visible = $true
        $tidy.Visible = $true
    }
}

# ---- Install: the script, out of sight ----
$proc = $null
$last = ""
$timer = New-Object Windows.Forms.Timer
$timer.Interval = 250
$timer.Add_Tick({
    $file = Join-Path $Work "status.json"
    if (Test-Path $file) {
        try {
            $text = [IO.File]::ReadAllText($file)
            if ($text -ne $script:last) { $script:last = $text; Show-Status ($text | ConvertFrom-Json) }
        } catch { }
    }
    if ($script:proc -and $script:proc.HasExited -and -not $close.Visible) {
        $timer.Stop()
        if ($script:proc.ExitCode -ne 0) {
            $why = (Get-Content (Join-Path $Work "errors.log") -ErrorAction SilentlyContinue | Select-Object -Last 1)
            Show-Status ([pscustomobject]@{ steps = @(); failed = "The installer stopped. $why" })
        }
    }
})

$install.Add_Click({
    foreach ($c in $script:startRows) { $list.Controls.Remove($c) }
    $install.Visible = $false
    $quit.Visible = $false
    $title.Text = "Setting up Flash."
    $note.Text = "This takes a while the first time. You can keep working while it runs."
    $heading.Text = "THE STEPS"
    $bar.Visible = $true
    $env:SETUP_WINDOW_DIR = $Work
    $psArgs = @("-NoProfile", "-ExecutionPolicy", "Bypass", "-File", "`"$Script`"")
    if ($Dev) { $psArgs += "-Dev" }
    if ($ha.Checked) { $psArgs += "-HomeAssistant" } else { $psArgs += "-NoHomeAssistant" }
    $script:proc = Start-Process -FilePath "powershell.exe" -ArgumentList $psArgs -WindowStyle Hidden -PassThru `
        -RedirectStandardOutput (Join-Path $Work "install.log") -RedirectStandardError (Join-Path $Work "errors.log")
    $timer.Start()
})
$quit.Add_Click({ $form.Close() })

$open.Add_Click({
    $file = Join-Path $Work "open.json"
    if (Test-Path $file) {
        $cmd = @((Get-Content $file -Raw | ConvertFrom-Json).cmd)
        if ($cmd.Count) { Start-Process -FilePath $cmd[0] -ArgumentList ($cmd | Select-Object -Skip 1) -WindowStyle Hidden }
    }
    if ($tidy.Visible -and $tidy.Checked) { Remove-Installer }
    $form.Close()
})
$close.Add_Click({
    if ($tidy.Visible -and $tidy.Checked) { Remove-Installer }
    $form.Close()
})
$form.Add_FormClosing({
    param($sender, $e)
    if ($script:proc -and -not $script:proc.HasExited) {
        $answer = [System.Windows.Forms.MessageBox]::Show(
            "Flash is still being installed. Stopping now leaves it half set up.`n`nStop anyway?",
            "Install Flash", "YesNo", "Warning")
        if ($answer -ne "Yes") { $e.Cancel = $true; return }
        try { $script:proc.Kill() } catch { }
    }
})
[void]$form.ShowDialog()
