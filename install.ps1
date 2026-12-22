#Requires -Version 5.1
<#
    Flash's installer for Windows (PowerShell):
        irm https://raw.githubusercontent.com/Natuworkguy/Flash/main/install.ps1 | iex
    It installs Flash and every program Flash uses (through winget), then
    checks them all. Like install.sh, it gets the code into a temp folder,
    installs it with pipx and cleans up after itself.
#>

param(
    [switch]$Uninstall,
    # With -Uninstall, also delete your chats, memories and settings.
    [switch]$Purge,
    # The dev branch, where changes land before a release.
    [switch]$Dev,
    # Set up Home Assistant too, for lights and other devices; -NoHomeAssistant doesn't ask.
    [switch]$HomeAssistant,
    [switch]$NoHomeAssistant,
    # Ask nothing: Home Assistant only with -HomeAssistant.
    [switch]$Yes
)

$ErrorActionPreference = "Stop"
try { [Console]::OutputEncoding = [System.Text.Encoding]::UTF8 } catch { }

# --- How it looks -----------------------------------------------------------------
# Steps that settle into a tick (or a "!" and why), the noisy output of each kept in
# a log, shown only if something goes wrong.

$Log = Join-Path ([System.IO.Path]::GetTempPath()) ("flash-install-" + [System.Guid]::NewGuid().ToString("N").Substring(0, 8) + ".log")
$Script:Step = 0
$Script:Steps = 0
$Script:Current = ""
$Script:Notes = @()
$Script:KeepLog = $false
$Script:Column = 38
# While the setup window is open (installer\window), the steps show there and the terminal stays quiet.
$Script:Quiet = $false

function Show-Banner {
    Write-Host ""
    Write-Host "  Flash" -ForegroundColor DarkYellow -NoNewline
    Write-Host "  by XN Software" -ForegroundColor DarkGray
    Write-Host ""
}

function Write-StepLine([string]$Mark, [ConsoleColor]$Colour, [string]$Note) {
    Write-Host ("`r" + (" " * 78) + "`r") -NoNewline
    Write-Host "  $Mark  " -ForegroundColor $Colour -NoNewline
    Write-Host $Script:Current.PadRight($Script:Column) -NoNewline
    if ($Note) { Write-Host $Note -ForegroundColor DarkGray } else { Write-Host "" }
}

function Start-Step([string]$Title) {
    $Script:Step++
    $Script:Current = $Title
    "`n== $Title" | Out-File -FilePath $Log -Append -Encoding utf8
    if ($Script:Quiet) { Set-SetupStep ($Script:Step - 1) "run"; return }
    Write-Host "  .  " -ForegroundColor DarkGray -NoNewline
    Write-Host $Title.PadRight($Script:Column) -NoNewline
    Write-Host ("{0} of {1}" -f $Script:Step, $Script:Steps) -ForegroundColor DarkGray -NoNewline
}

# What a step is on now: under its title in the window, in its note here.
function Set-StepNote([string]$Said, [string]$State = "run") {
    if ($Script:Quiet) { Set-SetupStep ($Script:Step - 1) $State $Said; return }
    if (-not $Script:Fancy) { return }
    Write-Host ("`r" + (" " * 78) + "`r") -NoNewline
    Write-Host "  .  " -ForegroundColor DarkGray -NoNewline
    Write-Host $Script:Current.PadRight($Script:Column) -NoNewline
    Write-Host $Said -ForegroundColor DarkGray -NoNewline
}

function Complete-Step([string]$Said = "") {
    if ($Script:Quiet) { Set-SetupStep ($Script:Step - 1) "ok" $Said; return }
    Write-StepLine ([string][char]0x221A) Green $Said
}

# A "!" and why; $Again $false when it's been said already and needn't be said at the end.
function Warn-Step([string]$Why, [bool]$Again = $true) {
    if ($Again) { $Script:Notes += $Why }
    if ($Script:Quiet) { Set-SetupStep ($Script:Step - 1) "warn" $Why; return }
    Write-StepLine "!" Yellow $Why
}

function Stop-Install([string]$What, [string]$Hint = "") {
    if ($Script:Quiet) { Set-SetupStep ($Script:Step - 1) "fail" $What; Stop-SetupWindow ("$What $Hint").Trim() }
    else { Write-StepLine "x" Red "" }
    Write-Host ""
    Write-Host "  $What" -ForegroundColor Red
    if ($Hint) { Write-Host "  $Hint" }
    if (Test-Path $Log) {
        Write-Host ""
        Write-Host "  The last of what happened:" -ForegroundColor DarkGray
        Get-Content $Log -Tail 12 | ForEach-Object { Write-Host "    $_" -ForegroundColor DarkGray }
        Write-Host ""
        Write-Host "  All of it: $Log" -ForegroundColor DarkGray
    }
    $Script:KeepLog = $true
    # The web launcher invokes this script in the caller's PowerShell session.
    throw $What
}

# Runs a command with its output in the log; true when it worked.
function Invoke-Quietly([scriptblock]$Command) {
    # A tool's progress on stderr (git's, pip's) is not a failure: only its exit code says.
    $ErrorActionPreference = "Continue"
    $global:LASTEXITCODE = 0
    try {
        & $Command 2>&1 | ForEach-Object { "$_" } | Out-File -FilePath $Log -Append -Encoding utf8
        return ($LASTEXITCODE -eq 0)
    } catch {
        $_.ToString() | Out-File -FilePath $Log -Append -Encoding utf8
        return $false
    }
}

# Fancy: a real console, where the live lines and the bar can be drawn; plain lines anywhere else (a log, CI).
$Script:Fancy = $false
try { $Script:Fancy = (-not [Console]::IsOutputRedirected) -and (-not $env:NO_COLOR) -and ([Console]::WindowWidth -gt 30) } catch { }
$Script:Installed = 0

# What pip, or uv under pipx, is up to, as a line of its own; $null for its noise.
function Format-PipLine([string]$Line) {
    $l = $Line.TrimEnd()
    if ($l -match '^DEBUG Selecting: (\S+)==(\S+)') { return "found $($Matches[1]) $($Matches[2])" }
    if ($l -match '^DEBUG Adding transitive dependency for ([^=]+)==[^:]*: (.+)$') {
        $needs = ($Matches[2] -replace '\{[^}]*\}', '') -replace '\*$', ''
        return "$($Matches[1]) needs $needs"
    }
    if ($l -match '^(DEBUG|pipx >|warning:)' -or $l -match '\.metadata') { return $null }
    if ($l -match '^creating virtual environment') { return 'making Flash a space of its own' }
    if ($l -match '^installing (\S+) from spec') { return "installing $($Matches[1])" }
    if ($l -match '^\s*Installing build dependencies: started') { return 'getting what it takes to build Flash' }
    if ($l -match '^\s*Preparing metadata.*started') { return 'reading what Flash needs' }
    if ($l -match '^Collecting (\S+)') { return "looking at $($Matches[1])" }
    if ($l -match '^\s*Downloading (\S+?\.(whl|tar\.gz|zip))\s*(.*)$') {
        $part = $Matches[1] -split '-'
        return ("downloading {0} {1} {2}" -f $part[0], $part[1], $Matches[3]).Trim()
    }
    if ($l -match '^\s*Using cached (\S+\.whl)') { $part = $Matches[1] -split '-'; return "have $($part[0]) $($part[1]) already" }
    if ($l -match '^\s*Building wheel for (\S+)' -and $l -notmatch 'finished') { return "building $($Matches[1])" }
    if ($l -match '^Installing collected packages: (.+)$') { return "installing $(($Matches[1] -split ',').Count) packages" }
    if ($l -match '^Successfully installed (.+)$') { return "installed $(($Matches[1] -split ' ').Count) packages" }
    if ($l -match '^(Resolved|Prepared|Installed) \d+ packages') { return $l.Substring(0, 1).ToLower() + $l.Substring(1) }
    if ($l -match '^\s*Building (\S+) @') { return "building $($Matches[1])" }
    if ($l -match '^\s*Built (\S+) @') { return "built $($Matches[1])" }
    if ($l -match '^Downloading (\S+) \((.+)\)') { return "downloading $($Matches[1]) ($($Matches[2]))" }
    if ($l -match '^ Downloaded (\S+)') { return "downloaded $($Matches[1])" }
    if ($l -match '^ \+ (\S+)==(\S+)') { return "added $($Matches[1]) $($Matches[2])" }
    return $null
}

# What winget is up to, as a line of its own; $null for its noise (its progress bars).
function Format-WingetLine([string]$Line) {
    $l = ($Line -replace '[^\x20-\x7E]', '').Trim()
    if ($l -match '^Found (.+?) \[') { return "found $($Matches[1])" }
    if ($l -match '^Downloading (\S+)') { return "downloading $(Split-Path -Leaf $Matches[1])" }
    if ($l -match '^Starting package install') { return "installing" }
    if ($l -match '^Successfully installed') { return "installed" }
    if ($l -match '^Successfully verified') { return "checked the download" }
    return $null
}

# Rows of dim lines under the step's own line, drawn in place; the cursor goes back to the end of the step's line.
function Show-Live([int]$Top, [int]$Col, [string[]]$Lines, [int]$Rows, [string]$Mark) {
    $width = [Math]::Max(20, [Console]::WindowWidth - 1)
    for ($i = 0; $i -lt $Rows; $i++) {
        [Console]::SetCursorPosition(0, $Top + 1 + $i)
        $text = if ($i -lt $Lines.Count) { "     " + $Lines[$i] } else { "" }
        if ($text.Length -gt $width) { $text = $text.Substring(0, $width) }
        Write-Host $text.PadRight($width) -ForegroundColor DarkGray -NoNewline
    }
    if ($Mark) {
        [Console]::SetCursorPosition(2, $Top)
        Write-Host $Mark -ForegroundColor DarkYellow -NoNewline
    }
    [Console]::SetCursorPosition($Col, $Top)
}

# Like Invoke-Quietly, but what the command is doing shows live: under the step here, and under its title in the
# window. $Format reads one line of its output and gives what to show, or $null.
function Invoke-Watching([scriptblock]$Command, [int]$Rows = 5, [string]$Format = "Format-PipLine") {
    if (-not $Script:Fancy -and -not $Script:Quiet) { return (Invoke-Quietly $Command) }
    $ErrorActionPreference = "Continue"
    $global:LASTEXITCODE = 0
    $live = $Script:Fancy -and -not $Script:Quiet
    if ($live) {
        $col = [Console]::CursorLeft
        for ($i = 0; $i -lt $Rows; $i++) { [Console]::WriteLine() }
        $top = [Console]::CursorTop - $Rows
    }
    $shown = New-Object System.Collections.Generic.List[string]
    $frames = @('|', '/', '-', '\')
    $n = 0
    $ok = $true
    $told = [DateTime]::MinValue
    try {
        & $Command 2>&1 | ForEach-Object {
            $line = "$_"
            $line | Out-File -FilePath $Log -Append -Encoding utf8
            if ($line -match '^Installed (\d+) packages') { $Script:Installed += [int]$Matches[1] }
            elseif ($line -match '^Successfully installed (.+)$') { $Script:Installed += ($Matches[1] -split ' ').Count }
            $said = & $Format $line
            $n++
            if ($said -and -not $live -and ([DateTime]::Now - $told).TotalSeconds -ge 1) {
                Set-SetupStep ($Script:Step - 1) "run" $said
                $told = [DateTime]::Now
            } elseif ($said -and $live) {
                $shown.Add($said)
                while ($shown.Count -gt $Rows) { $shown.RemoveAt(0) }
                Show-Live $top $col $shown.ToArray() $Rows ($frames[$n % 4])
            } elseif ($live -and $n % 6 -eq 0) {
                Show-Live $top $col $shown.ToArray() $Rows ($frames[$n % 4])
            }
        }
        $ok = ($LASTEXITCODE -eq 0)
    } catch {
        $_.ToString() | Out-File -FilePath $Log -Append -Encoding utf8
        $ok = $false
    }
    if ($live) { Show-Live $top $col @() $Rows "" }
    return $ok
}

# The screenshot browser's download, as a bar: Playwright says which browser and how big; how much has come is
# the size of its file so far, in a temp folder of the installer's own.
function Invoke-BrowserDownload([string]$Python) {
    if (-not $Script:Fancy -or $Script:Quiet) { return (Invoke-Quietly { & $Python -m playwright install chromium }) }
    $tmp = Join-Path $TempDir "browser"
    New-Item -ItemType Directory -Force -Path $tmp | Out-Null
    $out = Join-Path $TempDir "browser-out.log"
    $err = Join-Path $TempDir "browser-err.log"
    $was = @($env:TEMP, $env:TMP)
    $env:TEMP = $tmp
    $env:TMP = $tmp
    try {
        $proc = Start-Process -FilePath $Python -ArgumentList @('-m', 'playwright', 'install', 'chromium') -NoNewWindow -PassThru `
            -RedirectStandardOutput $out -RedirectStandardError $err
        $null = $proc.Handle  # so its exit code is kept
    } catch {
        $_.ToString() | Out-File -FilePath $Log -Append -Encoding utf8
        return $false
    } finally {
        $env:TEMP = $was[0]
        $env:TMP = $was[1]
    }
    $col = [Console]::CursorLeft
    [Console]::WriteLine(); [Console]::WriteLine()
    $top = [Console]::CursorTop - 2
    $frames = @('|', '/', '-', '\')
    $n = 0
    $full = [char]0x2588
    $empty = [char]0x2591
    while (-not $proc.HasExited) {
        $said = if (Test-Path $out) { Get-Content $out -Raw -ErrorAction SilentlyContinue } else { "" }
        $title = ""; $total = 0.0
        foreach ($m in [regex]::Matches("$said", 'Downloading (.+?) \(playwright')) { $title = $m.Groups[1].Value; $total = 0.0 }
        foreach ($m in [regex]::Matches("$said", '% of ([\d.]+) MiB')) { $total = [double]$m.Groups[1].Value }
        $lines = @()
        if ($title) {
            $file = Get-ChildItem -Path $tmp -File -ErrorAction SilentlyContinue | Sort-Object LastWriteTime -Descending | Select-Object -First 1
            $got = if ($file) { $file.Length / 1MB } else { 0 }
            if ($total -gt 0) {
                $got = [Math]::Min($got, $total)
                $cells = [Math]::Max(8, [Math]::Min(32, [Console]::WindowWidth - 40))
                $k = [int][Math]::Round($got / $total * $cells)
                $bar = ([string]$full * $k) + ([string]$empty * ($cells - $k))
                $lines = @($title, $(if ($got -ge $total) { "$bar  unpacking" } else { "{0}  {1,3}%  {2:N1} of {3:N1} MB" -f $bar, [int]($got / $total * 100), $got, $total }))
            } else {
                $lines = @($title, ("{0:N1} MB" -f $got))
            }
        } else {
            $lines = @("finding the browser")
        }
        $n++
        Show-Live $top $col $lines 2 ($frames[$n % 4])
        Start-Sleep -Milliseconds 150
    }
    $proc.WaitForExit()
    foreach ($f in @($out, $err)) { if (Test-Path $f) { Get-Content $f | Out-File -FilePath $Log -Append -Encoding utf8 } }
    Show-Live $top $col @() 2 ""
    return ($proc.ExitCode -eq 0)
}

function Invoke-FlashScheme {
    param(
        [string]$FlashExe,
        [string]$Flag,
        [string]$SkipMessage
    )

    try {
        & $FlashExe $Flag
        if ($LASTEXITCODE -ne 0) {
            Write-Host $SkipMessage
        }
    } catch {
        Write-Host $SkipMessage
    }
}

function Uninstall-Flash {
    Show-Banner
    Write-Host "  Uninstalling Flash..."
    # flash uninstall turns off its login tasks, removes the flash://
    # handler and shortcut, then the package.
    if (Get-Command flash -ErrorAction SilentlyContinue) {
        $flashArgs = @("uninstall", "--yes")
        if ($Purge) { $flashArgs += "--purge" }
        try {
            & flash @flashArgs
            if ($LASTEXITCODE -eq 0) { return }
        } catch { }
    }
    if (Get-Command flash -ErrorAction SilentlyContinue) {
        Write-Host "  Removing the flash:// URL handler..."
        Invoke-FlashScheme -FlashExe "flash" -Flag "--unregister-url-scheme" `
            -SkipMessage "  Could not remove the flash:// URL handler."
        Write-Host "  Removing the Start menu shortcut..."
        try { & flash --shortcut remove } catch {
            Write-Host "  Could not remove the Start menu shortcut."
        }
    }
    if (Get-Command pipx -ErrorAction SilentlyContinue) {
        Write-Host "  Uninstalling flash via pipx..."
        try {
            pipx uninstall flash
        } catch {
            Write-Host "  flash is not installed via pipx."
        }
    } else {
        Write-Host "  pipx is not installed. Cannot uninstall flash via pipx."
    }
    if ($Purge) {
        Remove-Item -Recurse -Force (Join-Path $HOME ".flash") `
            -ErrorAction SilentlyContinue
    }
}

if ($Uninstall) {
    Uninstall-Flash
    return
}

# One line of anything, trimmed: for a step whose output is already plain words.
function Format-PlainLine([string]$Line) {
    $l = ($Line -split "`r")[-1].Trim()
    if ($l) { return $l }
    return $null
}

# The PATH as Windows now has it, so a program winget just installed is found in this session.
function Update-Path {
    $machine = [Environment]::GetEnvironmentVariable("Path", "Machine")
    $user = [Environment]::GetEnvironmentVariable("Path", "User")
    $env:PATH = (@($machine, $user) | Where-Object { $_ }) -join ";"
}

# A program winget brings, by its winget id, unless it's here already. True when it's here after.
$Script:AlreadyHere = -1978335135  # winget's "already installed"
function Install-Winget([string]$Id) {
    $ok = Invoke-Watching { winget install --id $Id -e --silent --accept-source-agreements --accept-package-agreements } 3 "Format-WingetLine"
    if (-not $ok -and $LASTEXITCODE -eq $Script:AlreadyHere) { $ok = $true }
    Update-Path
    return $ok
}

# Every program Flash reaches for: the command it runs, and the winget id it comes as.
$Programs = @(
    @{ Cmd = "git"; Id = "Git.Git" },
    @{ Cmd = "ffmpeg"; Id = "Gyan.FFmpeg" },
    @{ Cmd = "mpv"; Id = "shinchiro.mpv" },
    @{ Cmd = "yt-dlp"; Id = "yt-dlp.yt-dlp" },
    @{ Cmd = "pdftotext"; Id = "oschwartz10612.Poppler" },
    @{ Cmd = "magick"; Id = "ImageMagick.ImageMagick" },
    @{ Cmd = "soffice"; Id = "TheDocumentFoundation.LibreOffice" },
    @{ Cmd = "llama-server"; Id = "ggml.llamacpp" }
)

function Test-Program([string]$Cmd) {
    if (Get-Command $Cmd -ErrorAction SilentlyContinue) { return $true }
    if ($Cmd -eq "soffice") {
        foreach ($place in @("$env:ProgramFiles\LibreOffice\program\soffice.exe", "${env:ProgramFiles(x86)}\LibreOffice\program\soffice.exe")) {
            if (Test-Path $place) { return $true }
        }
    }
    return $false
}

# A Python 3.10 or newer, as the path of its python.exe; $null when there's none.
function Find-Python {
    foreach ($attempt in @("py|-3", "python", "python3")) {
        $words = $attempt -split '\|'
        $exe = $words[0]
        $rest = @($words | Select-Object -Skip 1)
        if (-not (Get-Command $exe -ErrorAction SilentlyContinue)) { continue }
        try {
            $said = (& $exe @rest -c "import sys; print(sys.executable if sys.version_info >= (3, 10) else '')" 2>$null | Out-String).Trim()
            if ($said -and (Test-Path $said)) { return $said }
        } catch { }
    }
    foreach ($place in @(Get-ChildItem "$env:LOCALAPPDATA\Programs\Python\Python3*\python.exe" -ErrorAction SilentlyContinue)) {
        return $place.FullName
    }
    return $null
}

function Join-Commas([string[]]$Items) { return ($Items -join ", ") }

if ($Uninstall) {
    Uninstall-Flash
    return
}

$RepoUrl = "https://github.com/Natuworkguy/Flash"
$TempDir = Join-Path ([System.IO.Path]::GetTempPath()) ("flash-install-" + [System.Guid]::NewGuid().ToString("N"))
$RepoDir = Join-Path $TempDir "flash"

$PushedRepo = $false
New-Item -ItemType Directory -Path $TempDir -Force | Out-Null

try {
    Show-Banner
    Write-Host "  This installs Flash and every program it uses, then checks them all." -ForegroundColor DarkGray
    $Branch = if ($Dev) { "dev" } else { "main" }
    if ($Dev) {
        Write-Host "  The dev version" -ForegroundColor Yellow -NoNewline
        Write-Host ": changes land here before a release." -ForegroundColor DarkGray
    }
    Write-Host ""

    # Home Assistant is only ever set up when it's chosen: here, with -HomeAssistant, or with the box in the
    # installer app.
    $WantHA = [bool]$HomeAssistant
    if (-not $HomeAssistant -and -not $NoHomeAssistant -and -not $Yes -and -not $env:SETUP_WINDOW_DIR) {
        $canAsk = $false
        try { $canAsk = [Environment]::UserInteractive -and -not [Console]::IsInputRedirected } catch { }
        if ($canAsk) {
            $answer = Read-Host "  Set up Home Assistant too, for your lights and other devices? [y/N]"
            $WantHA = ($answer -match '^\s*y')
            Write-Host ""
        }
    }

    $Script:Titles = @("Programs Flash uses", "Getting Flash", "Python and pipx", "Installing Flash", "Voice mode",
        "Ollama, for models on this computer", "A browser for page screenshots", "Speech models")
    if ($WantHA) { $Script:Titles += "Home Assistant" }
    $Script:Titles += @("flash:// links and the Start menu", "Checking everything")
    $Script:Steps = $Script:Titles.Count

    # The installer app's window shows the steps, when it says where. Its helpers come from beside this script
    # (the installer app), or once Flash's code is here.
    $Kit = $null
    if ($env:SETUP_WINDOW_DIR -and $PSScriptRoot) {
        foreach ($place in @((Join-Path $PSScriptRoot "window\window.ps1"), (Join-Path $PSScriptRoot "installer\window\window.ps1"))) {
            if (Test-Path $place) { $Kit = $place; break }
        }
    }
    if ($Kit) {
        . $Kit
        if (Open-SetupWindow "Flash" "#A4502F" "" $Script:Titles) { $Script:Quiet = $true }
    }

    # --- 1. The programs Flash uses -------------------------------------------------
    Start-Step "Programs Flash uses"
    $hereBefore = @($Programs | Where-Object { Test-Program $_.Cmd }).Count
    $Python = Find-Python
    if (-not (Get-Command winget -ErrorAction SilentlyContinue)) {
        if (-not $Python -or -not (Test-Program "git")) {
            Stop-Install "Flash needs Python and git, and winget isn't here to install them." `
                "Install App Installer from the Microsoft Store (it brings winget), or Python and git yourself, then run this again."
        }
        $missing = @($Programs | Where-Object { -not (Test-Program $_.Cmd) } | ForEach-Object { $_.Cmd })
        if ($missing.Count) { Warn-Step "No winget to install $(Join-Commas $missing); Flash works without them, minus what they do." }
        else { Complete-Step "all $hereBefore already here" }
    } else {
        Set-StepNote "Windows may ask you to allow some of these"
        if (-not $Python) {
            Set-StepNote "installing Python"
            Install-Winget "Python.Python.3.12" | Out-Null
            $Python = Find-Python
        }
        foreach ($p in $Programs) {
            if (Test-Program $p.Cmd) { continue }
            Set-StepNote "installing $($p.Cmd)"
            Install-Winget $p.Id | Out-Null
        }
        $absent = @($Programs | Where-Object { -not (Test-Program $_.Cmd) } | ForEach-Object { $_.Cmd })
        $hereNow = $Programs.Count - $absent.Count
        $added = $hereNow - $hereBefore
        if ($absent.Count) {
            Warn-Step "$added installed; these wouldn't install: $(Join-Commas $absent). Flash works without them, minus what they do."
        } elseif ($added -gt 0) {
            Complete-Step "$added installed, $hereBefore already here"
        } else {
            Complete-Step "all $hereBefore already here"
        }
    }
    $Script:ProgramsAbsent = @($Programs | Where-Object { -not (Test-Program $_.Cmd) } | ForEach-Object { $_.Cmd })

    # --- 2. Flash's code ------------------------------------------------------------
    Start-Step "Getting Flash"
    $Commit = ""
    $gotIt = $false
    if (Get-Command git -ErrorAction SilentlyContinue) {
        $gotIt = Invoke-Quietly { git clone --depth 1 --branch $Branch $RepoUrl $RepoDir }
        if ($gotIt) { $Commit = (git -C $RepoDir rev-parse HEAD 2>$null | Out-String).Trim() }
    }
    if (-not $gotIt) {
        # No git: the same code as a download.
        Remove-Item -Recurse -Force $RepoDir -ErrorAction SilentlyContinue
        $zip = Join-Path $TempDir "flash.zip"
        try {
            Invoke-WebRequest -UseBasicParsing "$RepoUrl/archive/refs/heads/$Branch.zip" -OutFile $zip
            Expand-Archive -Path $zip -DestinationPath $TempDir -Force
            Move-Item (Join-Path $TempDir "Flash-$Branch") $RepoDir
        } catch {
            $_.ToString() | Out-File -FilePath $Log -Append -Encoding utf8
            Stop-Install "Couldn't download Flash." "Check your internet connection and try again."
        }
    }
    if (-not (Test-Path (Join-Path $RepoDir "pyproject.toml"))) { Stop-Install "Flash's download is missing after getting it." }
    Push-Location $RepoDir
    $PushedRepo = $true
    $saidBranch = "the $Branch version"
    Complete-Step $saidBranch
    $Kit = Join-Path $RepoDir "installer\window\window.ps1"
    if ($env:SETUP_WINDOW_DIR -and -not $Script:Quiet -and (Test-Path $Kit)) {
        . $Kit
        if (Open-SetupWindow "Flash" "#A4502F" "" $Script:Titles) {
            $Script:Quiet = $true
            if ($Script:ProgramsAbsent.Count) { Set-SetupStep 0 "warn" "Not installed: $(Join-Commas $Script:ProgramsAbsent)" }
            else { Set-SetupStep 0 "ok" "" }
            Set-SetupStep 1 "ok" $saidBranch
        }
    }

    # --- 3. Python and pipx ---------------------------------------------------------
    Start-Step "Python and pipx"
    if (-not $Python) { $Python = Find-Python }
    if (-not $Python) {
        Stop-Install "Python 3.10 or newer isn't installed, and it couldn't be installed." `
            "Install it from https://www.python.org/downloads/ (tick 'Add to PATH'), then run this again."
    }
    if (Get-Command pipx -ErrorAction SilentlyContinue) {
        $PipxCmd = { & pipx @args }
    } else {
        # pipx keeps Flash in a space of its own, away from the system's Python.
        if (-not (Invoke-Quietly { & $Python -m pip install --user pipx })) {
            Stop-Install "Couldn't install pipx." "See https://pipx.pypa.io/latest/how-to/install-pipx.html, then run this again."
        }
        # pipx was just installed into the user's Python scripts dir, which may
        # not be on PATH in this session yet: `python -m pipx` until it is.
        $PipxCmd = { & $Python -m pipx @args }
    }
    Invoke-Quietly { & $PipxCmd ensurepath --force } | Out-Null
    $PythonVersion = ((& $Python --version 2>&1) | Out-String).Trim()
    Complete-Step $PythonVersion

    # --- 4. Flash itself ------------------------------------------------------------
    Start-Step "Installing Flash"
    # Install (or reinstall, if already present) flash from this repo
    $Script:Installed = 0
    if (-not (Invoke-Watching { & $PipxCmd install --verbose --force --python $Python $RepoDir })) {
        Stop-Install "Couldn't install Flash." "The details are below."
    }
    $PipxBinDir = & $PipxCmd environment --value PIPX_BIN_DIR 2>$null
    if (-not $PipxBinDir) { $PipxBinDir = Join-Path $env:USERPROFILE ".local\bin" }
    $PipxVenvs = & $PipxCmd environment --value PIPX_LOCAL_VENVS 2>$null
    $VenvPython = Join-Path $PipxVenvs "flash\Scripts\python.exe"
    $FlashExe = Join-Path $PipxBinDir "flash.exe"
    if (-not (Test-Path $FlashExe)) { $FlashExe = "flash" }
    $FlashVersion = try { ((& $FlashExe --version) | Out-String).Trim() } catch { "Flash" }
    if (-not $FlashVersion) { $FlashVersion = "Flash" }
    # Which branch and commit this is, so `flash --update` keeps to the same branch.
    try {
        $FlashHome = Join-Path $HOME ".flash"
        New-Item -ItemType Directory -Force -Path $FlashHome | Out-Null
        @{ branch = $Branch; commit = $Commit } | ConvertTo-Json -Compress |
            Set-Content -Path (Join-Path $FlashHome "install.json") -Encoding UTF8
    } catch { }
    $FlashPackages = $Script:Installed
    Complete-Step $(if ($FlashPackages) { "$FlashVersion, $FlashPackages packages" } else { $FlashVersion })

    # --- 5. Voice -------------------------------------------------------------------
    # A failure here leaves the rest of Flash working, so it never stops the install.
    # `inject` leaves a package that is already in the venv at whatever version it
    # was, so the forced reinstall behind it is what actually moves one. `runpip`
    # hands its arguments straight to pip, so the subcommand is `install`, not
    # `pip install`. Then the voices and listening that sound and hear best, each
    # on its own, so one that won't build here never keeps the others out.
    Start-Step "Voice mode"
    $NeededVoicePackages = @("sounddevice", "vosk", "piper-tts")
    $voiceOk = (Invoke-Watching { & $PipxCmd inject --verbose flash @NeededVoicePackages }) -and
        (Invoke-Watching { & $PipxCmd runpip flash install --upgrade --force-reinstall @NeededVoicePackages })
    $voiceNames = @{ "kokoro-onnx" = "Kokoro voices"; "ptts" = "Phonon voices"; "moonshine-voice" = "Moonshine listening" }
    $voiceMissed = @()
    foreach ($pkg in @("kokoro-onnx", "ptts", "moonshine-voice")) {
        Set-StepNote "adding $pkg"
        if (-not (Invoke-Watching { & $PipxCmd inject --verbose flash $pkg })) { $voiceMissed += $voiceNames[$pkg] }
    }
    if (-not $voiceOk) {
        Warn-Step "Voice mode stays off until its packages install (run: flash --update)."
    } elseif ($voiceMissed.Count) {
        Warn-Step "Ready, without $(Join-Commas $voiceMissed) (they wouldn't install here)."
    } else {
        Complete-Step "listening and speaking, every voice"
    }

    # --- 6. Ollama ------------------------------------------------------------------
    # Install Ollama only when it is missing. Reinstalling over an existing
    # install wipes the models and data already on the machine, so an existing
    # ollama on PATH is always left exactly as it is. Flash can also use a remote
    # Ollama server or hosted models, so a missing one never stops the install.
    Start-Step "Ollama, for models on this computer"
    if (Get-Command ollama -ErrorAction SilentlyContinue) {
        Complete-Step "already here"
    } elseif ((Get-Command winget -ErrorAction SilentlyContinue) -and (Install-Winget "Ollama.Ollama")) {
        Complete-Step "installed"
    } else {
        Warn-Step "Not installed: get it from https://ollama.com/download, or use hosted models."
    }

    # --- 7. The browser for screenshots ---------------------------------------------
    Start-Step "A browser for page screenshots"
    if ((Test-Path $VenvPython) -and (Invoke-BrowserDownload $VenvPython)) {
        Complete-Step
    } else {
        Warn-Step "Screenshots stay off until it downloads (run: flash --update)."
    }

    # --- 8. Speech models -----------------------------------------------------------
    # Downloaded now, so voice mode is ready the first time it's turned on.
    Start-Step "Speech models"
    if ($voiceOk -and (Invoke-Watching { & $FlashExe setup models } 1 "Format-PlainLine")) {
        Complete-Step "ready to listen and speak"
    } else {
        Warn-Step "They download the first time you use voice mode."
    }

    # --- 9. Home Assistant, when chosen ---------------------------------------------
    $HaNote = ""
    if ($WantHA) {
        Start-Step "Home Assistant"
        Set-StepNote "looking for one on this network"
        # One already running, here or on the network, is used as it is.
        $haFound = Invoke-Quietly { "" | & $FlashExe setup home-assistant --no-account }
        $haWhy = ""
        if (-not $haFound) {
            # None: it runs here, in Docker.
            if (-not (Get-Command docker -ErrorAction SilentlyContinue) -and (Get-Command winget -ErrorAction SilentlyContinue)) {
                Set-StepNote "installing Docker"
                Install-Winget "Docker.DockerDesktop" | Out-Null
            }
            if (-not (Get-Command docker -ErrorAction SilentlyContinue)) {
                $haWhy = "Docker didn't install, so Home Assistant didn't either. Install Docker Desktop, then run: flash setup home-assistant"
            } else {
                if (-not (Invoke-Quietly { docker info })) {
                    # Docker's app asks to accept its terms the first time; that's yours to do.
                    $app = Join-Path $env:ProgramFiles "Docker\Docker\Docker Desktop.exe"
                    if (Test-Path $app) { try { Start-Process -FilePath $app } catch { } }
                    Set-StepNote "Open Docker Desktop and accept its terms to go on" "ask"
                    $until = (Get-Date).AddMinutes(15)
                    while ((Get-Date) -lt $until -and -not (Invoke-Quietly { docker info })) { Start-Sleep -Seconds 5 }
                    Set-StepNote "starting Home Assistant"
                }
                if (-not (Invoke-Quietly { docker info })) {
                    $haWhy = "Docker isn't running yet (a new install may need Windows restarted). Start it, then run: flash setup home-assistant"
                } else {
                    Set-StepNote "downloading Home Assistant (about 1.5 GB)"
                    $haFound = Invoke-Watching { "" | & $FlashExe setup home-assistant --here --no-account } 3 "Format-PlainLine"
                    if (-not $haFound) { $haWhy = "Home Assistant didn't start. Run flash setup home-assistant to see why." }
                }
            }
        }
        if (-not $haFound) {
            Warn-Step $haWhy
        } elseif (-not $Script:Quiet -and -not $Yes -and [Environment]::UserInteractive) {
            # Its account, here and now: made, or signed in to.
            Write-StepLine ([string][char]0x221A) Green "running"
            Write-Host ""
            & $FlashExe setup home-assistant
            if ($LASTEXITCODE -ne 0) { $Script:Notes += "Home Assistant isn't connected yet: run flash setup home-assistant." }
            Write-Host ""
        } else {
            $HaNote = "Finish Home Assistant in Flash: Settings, Connectors, Smart home, Set up for me."
            Complete-Step "running; connect it in Flash's settings"
        }
    }

    # --- 10. Links and the Start menu -----------------------------------------------
    # The flash:// URL handler, and a Start menu shortcut, "Flash": Flash as an app
    # of its own, started out of sight if it is not running. Neither ever fails
    # the install.
    Start-Step "flash:// links and the Start menu"
    $linksOk = (Invoke-Quietly { & $FlashExe --register-url-scheme })
    $linksOk = (Invoke-Quietly { & $FlashExe --shortcut }) -and $linksOk
    if ($linksOk) { Complete-Step } else { Warn-Step "Not all set up; Flash works without them." }

    # --- 11. Everything, checked ----------------------------------------------------
    Start-Step "Checking everything"
    $absent = @($Programs | Where-Object { -not (Test-Program $_.Cmd) } | ForEach-Object { $_.Cmd })
    $sameAsBefore = ($absent.Count -gt 0) -and ((Join-Commas $absent) -eq (Join-Commas $Script:ProgramsAbsent))
    if (-not (Invoke-Quietly { & $FlashExe --version })) { $absent += "flash" }
    if ($voiceOk -and (Test-Path $VenvPython) -and -not (Invoke-Quietly { & $VenvPython -c "import vosk, piper, sounddevice" })) {
        $absent += "voice packages"
    }
    if (-not $absent.Count) {
        Complete-Step "everything is here"
    } elseif ($sameAsBefore -and $absent.Count -eq $Script:ProgramsAbsent.Count) {
        # Said once at the end, when it's only what the programs step said already.
        Warn-Step "Still missing: $(Join-Commas $absent)." $false
    } else {
        Warn-Step "Still missing: $(Join-Commas $absent). Run flash doctor for what each does."
    }

    # --- Done -----------------------------------------------------------------------
    $DoneNote = "Type flash in a new terminal, or open Flash from the Start menu."
    if ($HaNote) { $DoneNote = "$DoneNote $HaNote" }
    if ($Script:Quiet) {
        Complete-SetupWindow $DoneNote @($FlashExe, "--web")
        Write-Host "  $([char]0x221A)  " -ForegroundColor Green -NoNewline
        Write-Host "$FlashVersion is installed." -NoNewline
        Write-Host "  Start it with: flash" -ForegroundColor DarkGray
        if ($Script:Notes.Count -gt 0) { $Script:KeepLog = $true }
        Write-Host ""
    } else {
        Write-Host ""
        Write-Host "  $FlashVersion is ready." -ForegroundColor Green
        Write-Host ""
        Write-Host "    flash          " -ForegroundColor DarkYellow -NoNewline; Write-Host "in a terminal" -ForegroundColor DarkGray
        Write-Host "    flash --web    " -ForegroundColor DarkYellow -NoNewline; Write-Host "in your browser, or Flash in the Start menu" -ForegroundColor DarkGray
        Write-Host "    /voice on      " -ForegroundColor DarkYellow -NoNewline; Write-Host "inside Flash, to talk to it" -ForegroundColor DarkGray
        if ($HaNote) { Write-Host ""; Write-Host "  $HaNote" }

        $PathEntries = $env:PATH -split ";"
        if ($PathEntries -notcontains $PipxBinDir) {
            Write-Host ""
            Write-Host "  Open a new terminal first" -ForegroundColor Yellow -NoNewline
            Write-Host ", or run this to use it in this one:"
            Write-Host "      `$env:PATH = `"$PipxBinDir;`$env:PATH`""
        }
        if ($Script:Notes.Count -gt 0) {
            Write-Host ""
            Write-Host "  Worth knowing:" -ForegroundColor DarkGray
            foreach ($note in $Script:Notes) { Write-Host "  - $note" }
            Write-Host "  Details: $Log" -ForegroundColor DarkGray
            $Script:KeepLog = $true
        }
        Write-Host ""
    }
} finally {
    if ($PushedRepo) { Pop-Location }
    Remove-Item -Recurse -Force $TempDir -ErrorAction SilentlyContinue
    if (-not $Script:KeepLog) { Remove-Item -Force $Log -ErrorAction SilentlyContinue }
}
