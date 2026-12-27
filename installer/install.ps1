# Hermes Game Dev-Kit Plugins Installer (Windows)
# Supports:
#   1) One-liner: irm https://raw.githubusercontent.com/Parkyongseok1120/Game-Dev-Kit-Plugins-for-Hermes-Agent/main/install.ps1 | iex
#   2) Local git clone: powershell -ExecutionPolicy Bypass -File install.ps1 [-Plugins calculator,dev-kit] [-Quiet]
#   3) Offline SFX EXE: HermesPluginsSetup.exe (bundles install.ps1 + payload.zip)
param(
    [string]$HermesHome = "",
    [string]$HermesExe = "",
    [string[]]$Plugins = @(),
    [string]$AdminId = "",
    [ValidateSet("", "yes", "no")][string]$Checkpoints = "",
    [ValidateSet("", "yes", "no")][string]$LockSkills = "",   # dev-kit 스킬 잠금. 비우면 지금 상태 유지
    [ValidateSet("", "yes", "no")][string]$Restart = "",
    [ValidateSet("", "yes", "no")][string]$BuildIndex = "",
    [string]$Repo = "",
    [string]$Ref = "",
    [ValidateSet("", "ko", "en")][string]$Lang = "",
    [switch]$NoIntro,
    [switch]$Quiet
)

$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"
[Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12

$DefaultRepo = "Parkyongseok1120/Game-Dev-Kit-Plugins-for-Hermes-Agent"
if (-not $Repo) { $Repo = if ($env:HERMES_PLUGINS_REPO) { $env:HERMES_PLUGINS_REPO } else { $DefaultRepo } }
if (-not $Ref)  { $Ref  = if ($env:HERMES_PLUGINS_REF)  { $env:HERMES_PLUGINS_REF }  else { "main" } }
if (-not $Plugins.Count -and $env:HERMES_PLUGINS_SELECT) {
    $Plugins = @($env:HERMES_PLUGINS_SELECT -split "[,\s]+" | Where-Object { $_ })
}

$PluginMeta = [ordered]@{
    "dev-kit" = @{
        Version = "v0.5.0"
        Accent  = "#8B5CFF"
        Title   = @("개발 도우미", "Dev helper")
        Desc    = @("코드가 잘린 채 덮어써지거나 게임 에셋이 깨지는 걸 막고, 긴 빌드 에러를 핵심만 추려 줘요.", "Blocks truncated code and broken game assets, and sums up build errors.")
        Tip     = @("/dev handoff 라고 치면 하던 작업을 다음 대화로 넘겨요.", "Type /dev handoff to carry your current work into the next chat.")
    }
    "unreal-autoindex" = @{
        Version = "v2.2"
        Accent  = "#5FE3F0"
        Title   = @("언리얼 자동 인식", "Unreal auto-detect")
        Desc    = @("대화에서 언리얼 프로젝트를 알아채고 엔진 소스까지 검색해서 답해요. 언리얼 4/5용.", "Spots Unreal projects in chat and searches the engine source. UE 4 and 5.")
        Tip     = @("'내 프로젝트에서 데미지 처리하는 곳 찾아줘'처럼 물어보세요.", "Try asking 'Find where my project handles damage'.")
    }
    "fresh-facts" = @{
        Version = "v1.1"
        Accent  = "#F2661A"
        Title   = @("최신 정보 확인", "Fresh facts")
        Desc    = @("오늘 날짜를 알려 주고, 바뀌었을 만한 내용은 웹에서 먼저 찾아보게 해요.", "Gives today's date and checks the web first for things that change.")
        Tip     = @("따로 할 건 없어요. 대화할 때마다 알아서 동작해요.", "Nothing to do. It works on its own in every chat.")
    }
    "calculator" = @{
        Version = "v1.0"
        Accent  = "#FF4B9E"
        Title   = @("공학용 계산기", "Scientific calculator")
        Desc    = @("암산 대신 계산기로 정확하게 풀어요. 삼각함수, 로그, 복소수, 통계. 인터넷 없이 돼요.", "Exact math instead of guesses: trig, logs, complex numbers. Works offline.")
        Tip     = @("'sin 37도 곱하기 1200 계산해줘'처럼 물어보세요.", "Try asking 'What is sin 37 degrees times 1200?'.")
    }
}
$AllPluginNames = @($PluginMeta.Keys)

# 언어: -Lang ko|en > 환경 변수 HERMES_PLUGINS_LANG > Windows 표시 언어 (한국어가 아니면 영어)
if (-not $Lang -and $env:HERMES_PLUGINS_LANG -in @("ko", "en")) { $Lang = $env:HERMES_PLUGINS_LANG }
if (-not $Lang) { $Lang = if ([Globalization.CultureInfo]::CurrentUICulture.TwoLetterISOLanguageName -eq "ko") { "ko" } else { "en" } }
$script:Lang = $Lang
function Tx([string]$ko, [string]$en) { if ($script:Lang -eq "en") { $en } else { $ko } }
function Pick($pair) { if ($script:Lang -eq "en") { $pair[1] } else { $pair[0] } }

$KitVersion = "v0.5.0"   # 묶음 전체 버전 = 릴리즈 태그. 플러그인별 버전은 $PluginMeta

$DevKitSkills = [ordered]@{
    "bug-verdict"  = @("SKILL.md", "scripts\verdict_facts.py")
    "code-review"  = @("SKILL.md", "scripts\review_facts.py")
    "dev-plan"     = @("SKILL.md", "scripts\dev_kit.py", "scripts\verify_plan_quotes.py")
    "plan-preview" = @("SKILL.md")
}
$SoulMarker = "JUDGE WORK BY EVIDENCE, NOT BY REPORTS."
$UnrealSettingsFile = "settings.json"
$UnrealAdminKey = "admin_discord_ids"
$KeepFiles = @{ "unreal-autoindex" = @($UnrealSettingsFile) }

# Locate Hermes & script source mode
if (-not $HermesHome) {
    $HermesHome = if ($env:HERMES_HOME) { $env:HERMES_HOME } else { Join-Path $env:LOCALAPPDATA "hermes" }
}
$CfgPath = Join-Path $HermesHome "config.yaml"
$HermesBin = if ($HermesExe) { $HermesExe } else { Join-Path $HermesHome "bin\hermes.exe" }
$ScriptDir = if ($PSCommandPath) { Split-Path -Parent $PSCommandPath } elseif ($MyInvocation.MyCommand.Path) { Split-Path -Parent $MyInvocation.MyCommand.Path } else { "" }

$SourceMode = "GITHUB ($Ref)"
if ($ScriptDir -and (Test-Path (Join-Path $ScriptDir "payload.zip"))) {
    $SourceMode = "OFFLINE SFX"
} elseif ($ScriptDir -and ((Test-Path (Join-Path $ScriptDir "plugins")) -or (Test-Path (Join-Path (Split-Path -Parent $ScriptDir) "plugins")))) {
    $SourceMode = "LOCAL REPO"
}

function Test-HasExistingUnrealAdmin([string]$homeDir) {
    foreach ($rel in @("plugins\unreal-autoindex\$UnrealSettingsFile", "plugin-data\unreal-autoindex\$UnrealSettingsFile")) {
        $sp = Join-Path $homeDir $rel
        if (Test-Path $sp) {
            try {
                $obj = Get-Content $sp -Raw -Encoding UTF8 | ConvertFrom-Json
                if ($obj -and ($obj.PSObject.Properties.Name -contains $UnrealAdminKey) -and @($obj.$UnrealAdminKey).Count -gt 0) {
                    return $true
                }
            } catch { }
        }
    }
    return $false
}

function Test-CheckpointsAlreadyEnabled([string]$cfgFile) {
    if (-not (Test-Path $cfgFile)) { return $false }
    try {
        $raw = Get-Content $cfgFile -Raw -Encoding UTF8
        return [bool]($raw -match "(?m)^checkpoints:\s*\r?\n\s+enabled:\s*true\b")
    } catch { return $false }
}

function Get-LockedSkills([string]$homeDir) {
    # Hermes가 잠근 스킬 이름 (hermes curator lock). 기록이 없거나 못 읽으면 빈 목록
    $f = Join-Path $homeDir "skills\.usage.json"
    if (-not (Test-Path $f)) { return }
    try {
        $o = [IO.File]::ReadAllText($f) | ConvertFrom-Json
        foreach ($p in $o.PSObject.Properties) { if ($p.Value.locked -eq $true) { $p.Name } }
    } catch { }
}

# Shared installation engine (runs synchronously in CLI mode or inside a background Runspace in WPF mode)
$InstallEngine = {
    param($Opts, $OnProgress, $OnLog)

    $ErrorActionPreference = "Stop"
    $ProgressPreference = "SilentlyContinue"
    [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12

    $hermesHome = $Opts.HermesHome
    $hermes     = $Opts.HermesExe
    $cfg        = Join-Path $hermesHome "config.yaml"
    $selected   = @($Opts.Selected)
    $adminId    = [string]$Opts.AdminId
    $enableCp   = [bool]$Opts.EnableCheckpoints
    $lockSkills = [string]$Opts.LockSkills
    $lockedNow  = @($Opts.LockedSkills)
    $buildIdx   = [bool]$Opts.BuildIndex
    $restartGw  = [bool]$Opts.Restart
    $repo       = [string]$Opts.Repo
    $ref        = [string]$Opts.Ref
    $scriptDir  = [string]$Opts.ScriptDir
    $skillsMap  = $Opts.DevKitSkills
    $keepFiles  = $Opts.KeepFiles
    $soulMarker = [string]$Opts.SoulMarker
    $ueFile     = [string]$Opts.UnrealSettingsFile
    $ueKey      = [string]$Opts.UnrealAdminKey

    # 화면·로그 문구를 고른 언어로
    $lang = [string]$Opts.Lang
    function Tx([string]$ko, [string]$en) { if ($lang -eq "en") { $en } else { $ko } }

    function Emit-Log([string]$line) { if ($OnLog) { & $OnLog $line } }
    function Emit-Step([int]$pct, [string]$label) { if ($OnProgress) { & $OnProgress $pct $label } }
    function Run-Hermes {
        # Hermes 출력은 UTF-8이다. 그냥 실행하면 PowerShell이 Windows 기본값(한국어는 cp949)으로 읽어 로그가 깨지고,
        # 아래의 출력 검사도 실패한다. 그래서 이 프로세스의 출력만 UTF-8로 읽는다 (콘솔 설정은 건드리지 않는다).
        $psi = New-Object System.Diagnostics.ProcessStartInfo $hermes
        $psi.Arguments = (@($args) | ForEach-Object { if ("$_" -match '\s') { '"' + $_ + '"' } else { "$_" } }) -join " "
        $psi.UseShellExecute = $false
        $psi.RedirectStandardOutput = $true
        $psi.RedirectStandardError  = $true
        $psi.StandardOutputEncoding = [System.Text.Encoding]::UTF8
        $psi.StandardErrorEncoding  = [System.Text.Encoding]::UTF8
        # another home than the default one: hermes has to act on that one too
        if ($hermesHome.TrimEnd("\/") -ne (Join-Path $env:LOCALAPPDATA "hermes")) { $psi.EnvironmentVariables["HERMES_HOME"] = $hermesHome }
        $p = [System.Diagnostics.Process]::Start($psi)
        $so = $p.StandardOutput.ReadToEndAsync()
        $se = $p.StandardError.ReadToEndAsync()
        $p.WaitForExit()
        # 재시작된 게이트웨이가 출력 통로를 물고 있어도 여기서 멈추지 않게 5초까지만 기다린다
        $parts = @(foreach ($task in @($so, $se)) { if ($task.Wait(5000)) { $task.Result.Trim() } })
        return [pscustomobject]@{ Code = $p.ExitCode; Out = (($parts | Where-Object { $_ }) -join "`n") }
    }

    $result = [ordered]@{
        Ok       = $false
        Warnings = @()
        Backup   = ""
        Summary  = ""
        Error    = ""
        UeNote   = ""
        GwNote   = ""
        IndexBuild = $false
    }

    try {
        if (-not (Test-Path $cfg)) { throw (Tx "Hermes 설정 파일을 찾지 못했습니다: $cfg`nHermes를 먼저 설치하고 한 번 실행한 뒤 다시 시도하세요." "Hermes config file not found: $cfg`nInstall Hermes, run it once, then try again.") }
        if (-not (Test-Path $hermes)) { throw (Tx "hermes.exe를 찾지 못했습니다: $hermes" "hermes.exe not found: $hermes") }
        if (-not $selected.Count) { throw (Tx "선택된 플러그인이 없습니다." "No plugins selected.") }

        Emit-Step 10 (Tx "설치 소스 확인 중..." "Checking the install files...")
        Emit-Log ("TARGET  " + $hermesHome)
        Emit-Log ("SELECT  " + ($selected -join ", "))

        $ts = Get-Date -Format "yyyyMMdd-HHmmss"
        $tmp = Join-Path $env:TEMP "hermes-plugins-$ts-$PID"
        $srcPluginsRoot = ""
        $srcSkillsRoot  = ""
        $needCleanupTmp = $false

        $localPayload = if ($scriptDir) { Join-Path $scriptDir "payload.zip" } else { "" }
        $localRepoPlugins = ""
        if ($scriptDir) {
            if (Test-Path (Join-Path $scriptDir "plugins")) {
                $localRepoPlugins = Join-Path $scriptDir "plugins"
                $srcSkillsRoot    = Join-Path $scriptDir "skills"
            } elseif (Test-Path (Join-Path (Split-Path -Parent $scriptDir) "plugins")) {
                $parentDir        = Split-Path -Parent $scriptDir
                $localRepoPlugins = Join-Path $parentDir "plugins"
                $srcSkillsRoot    = Join-Path $parentDir "skills"
            }
        }

        if ($localPayload -and (Test-Path $localPayload)) {
            Emit-Log (Tx "SOURCE  오프라인 패키지 (payload.zip)" "SOURCE  Offline package (payload.zip)")
            Expand-Archive -Path $localPayload -DestinationPath $tmp -Force
            $srcPluginsRoot = $tmp
            $srcSkillsRoot  = Join-Path $tmp "skills"
            $needCleanupTmp = $true
        } elseif ($localRepoPlugins) {
            Emit-Log ((Tx "SOURCE  로컬 저장소 (" "SOURCE  Local repository (") + $localRepoPlugins + ")")
            $srcPluginsRoot = $localRepoPlugins
        } else {
            $archiveUrl = if ($ref -match "^v\d") {
                "https://github.com/$repo/archive/refs/tags/$ref.zip"
            } else {
                "https://github.com/$repo/archive/refs/heads/$ref.zip"
            }
            New-Item -ItemType Directory -Force -Path $tmp | Out-Null
            $zipFile = Join-Path $tmp "repo.zip"
            Emit-Step 18 (Tx "GitHub 저장소 다운로드 중..." "Downloading from GitHub...")
            Emit-Log ("FETCH   " + $archiveUrl)
            Invoke-WebRequest -Uri $archiveUrl -OutFile $zipFile -UseBasicParsing
            Expand-Archive -Path $zipFile -DestinationPath $tmp -Force
            $topDir = Get-ChildItem $tmp -Directory | Select-Object -First 1
            if (-not $topDir -or -not (Test-Path (Join-Path $topDir.FullName "plugins"))) {
                throw (Tx "다운로드한 저장소에 plugins 폴더가 없습니다 ($archiveUrl)." "The downloaded repository has no plugins folder ($archiveUrl).")
            }
            $srcPluginsRoot = Join-Path $topDir.FullName "plugins"
            $srcSkillsRoot  = Join-Path $topDir.FullName "skills"
            $needCleanupTmp = $true
        }

        # Backup
        Emit-Step 28 (Tx "기존 설정 및 플러그인 백업 중..." "Backing up current settings and plugins...")
        $backup = Join-Path $hermesHome "backups\plugin-installer-$ts"
        New-Item -ItemType Directory -Force -Path $backup | Out-Null
        Copy-Item $cfg $backup
        $result.Backup = $backup
        Emit-Log ("BACKUP  " + $backup)

        try {
            $idx = 0
            foreach ($n in $selected) {
                $idx++
                $pct = 32 + [int](($idx / [Math]::Max(1, $selected.Count)) * 28)
                Emit-Step $pct ((Tx "플러그인 복사 중: " "Copying plugin: ") + $n)
                $src = Join-Path $srcPluginsRoot $n
                $dst = Join-Path $hermesHome "plugins\$n"
                if (-not (Test-Path (Join-Path $src "plugin.yaml"))) { throw (Tx "설치 소스에 $n 플러그인이 없습니다: $src" "Plugin $n is missing from the install files: $src") }

                $keepDir = Join-Path $env:TEMP "hermes-keep-$ts-$n"
                if (Test-Path $dst) {
                    New-Item -ItemType Directory -Force -Path (Join-Path $backup "plugins") | Out-Null
                    Copy-Item $dst (Join-Path $backup "plugins\$n") -Recurse
                    foreach ($k in @($keepFiles[$n])) {
                        if ($k -and (Test-Path (Join-Path $dst $k))) {
                            New-Item -ItemType Directory -Force -Path $keepDir | Out-Null
                            Copy-Item (Join-Path $dst $k) (Join-Path $keepDir $k) -Force
                        }
                    }
                    Remove-Item $dst -Recurse -Force
                }
                Copy-Item $src $dst -Recurse
                Get-ChildItem $dst -Recurse -Directory -Filter "__pycache__" -ErrorAction SilentlyContinue | Remove-Item -Recurse -Force -ErrorAction SilentlyContinue
                if (Test-Path $keepDir) {
                    foreach ($k in @($keepFiles[$n])) {
                        if ($k -and (Test-Path (Join-Path $keepDir $k))) {
                            Copy-Item (Join-Path $keepDir $k) (Join-Path $dst $k) -Force
                        }
                    }
                    Remove-Item $keepDir -Recurse -Force -ErrorAction SilentlyContinue
                }
                Emit-Log ("COPY    plugins/" + $n)
                if ($n -in @("dev-kit", "fresh-facts", "unreal-autoindex")) {  # plugins speak the language chosen here (their own setting still wins)
                    [System.IO.File]::WriteAllText((Join-Path $dst "installed_lang"), $(if ($lang -eq "en") { "en" } else { "ko" }))
                }
                if ($n -eq "calculator") {         # the calculator prefers this shared copy, so an old one would stay in use
                    $shared = Join-Path $hermesHome "toolkit\hcalc.py"
                    if (Test-Path $shared) {
                        New-Item -ItemType Directory -Force -Path (Join-Path $backup "toolkit") | Out-Null
                        Copy-Item $shared (Join-Path $backup "toolkit\hcalc.py")
                        Copy-Item (Join-Path $dst "hcalc.py") $shared -Force
                        Emit-Log "COPY    toolkit/hcalc.py"
                    }
                }
            }

            if ($selected -contains "dev-kit") {
                Emit-Step 64 (Tx "dev-kit 스킬 및 SOUL.md 규칙 반영 중..." "Adding dev-kit skills and the SOUL.md rule...")
                foreach ($s in $skillsMap.Keys) {
                    foreach ($rel in $skillsMap[$s]) {
                        $src = Join-Path $srcSkillsRoot "$s\$rel"
                        if ($rel -eq "SKILL.md" -and $lang -eq "en") {       # the English document, installed under the usual name
                            $english = Join-Path $srcSkillsRoot "$s\SKILL.en.md"
                            if (Test-Path $english) { $src = $english }
                        }
                        if (-not (Test-Path $src)) { throw (Tx "설치 소스에 스킬 $s 의 $rel 이 없습니다." "$rel of skill $s is missing from the install files.") }
                        $dst = Join-Path $hermesHome "skills\$s\$rel"
                        if (Test-Path $dst) {
                            $b = Join-Path $backup "skills\$s\$rel"
                            New-Item -ItemType Directory -Force -Path (Split-Path -Parent $b) | Out-Null
                            Copy-Item $dst $b
                        }
                        New-Item -ItemType Directory -Force -Path (Split-Path -Parent $dst) | Out-Null
                        Copy-Item $src $dst -Force
                    }
                    Emit-Log ("SKILL   skills/" + $s)
                }

                $soul = Join-Path $hermesHome "SOUL.md"
                $utf8 = New-Object System.Text.UTF8Encoding($false)
                $soulAddFile = Join-Path $srcSkillsRoot "bug-verdict\SOUL-addition.md"
                if ((Test-Path $soul) -and (Test-Path $soulAddFile)) {
                    $text = [System.IO.File]::ReadAllText($soul, $utf8)
                    $add = [System.IO.File]::ReadAllText($soulAddFile, $utf8).Trim()
                    if (-not $add.StartsWith($soulMarker)) { throw (Tx "SOUL.md 규칙 파일이 손상됐습니다." "The SOUL.md rule file is damaged.") }
                    if ($text.Contains($add)) {
                        Emit-Log (Tx "SOUL    판정 규칙 이미 존재 (유지)" "SOUL    Review rule already present (kept)")
                    } elseif ($text.Contains($soulMarker)) {
                        Copy-Item $soul (Join-Path $backup "SOUL.md")
                        $pattern = [regex]::Escape($soulMarker) + "[^\r\n]*"
                        $new = (New-Object regex $pattern).Replace($text, $add.Replace('$', '$$$$'), 1)
                        [System.IO.File]::WriteAllText($soul, $new, $utf8)
                        Emit-Log (Tx "SOUL    판정 규칙을 새 내용으로 갱신" "SOUL    Review rule updated to the new wording")
                    } else {
                        Copy-Item $soul (Join-Path $backup "SOUL.md")
                        $nl = if ($text.Contains("`r`n")) { "`r`n" } else { "`n" }
                        $new = $text.TrimEnd() + $nl + $nl + $add
                        if ($text.EndsWith("`n")) { $new = $new + $nl }
                        [System.IO.File]::WriteAllText($soul, $new, $utf8)
                        Emit-Log (Tx "SOUL    판정 규칙 추가 완료" "SOUL    Review rule added")
                    }
                }
            }
        } finally {
            if ($needCleanupTmp -and (Test-Path $tmp)) {
                Remove-Item $tmp -Recurse -Force -ErrorAction SilentlyContinue
            }
        }

        # Unreal admin ID (check BOTH plugins\ and plugin-data\)
        if ($selected -contains "unreal-autoindex") {
            $pluginSettingsPath = Join-Path $hermesHome "plugins\unreal-autoindex\$ueFile"
            $dataSettingsPath   = Join-Path $hermesHome "plugin-data\unreal-autoindex\$ueFile"
            $hasExistingAdmin = $false
            foreach ($sp in @($pluginSettingsPath, $dataSettingsPath)) {
                if (Test-Path $sp) {
                    try {
                        $obj = Get-Content $sp -Raw -Encoding UTF8 | ConvertFrom-Json
                        if ($obj -and ($obj.PSObject.Properties.Name -contains $ueKey) -and @($obj.$ueKey).Count -gt 0) {
                            $hasExistingAdmin = $true
                            break
                        }
                    } catch { }
                }
            }
            if ($adminId.Trim()) {
                $ids = @($adminId -split "[,\s]+" | Where-Object { $_ -match "^\d{5,25}$" })
                $list = ($ids | ForEach-Object { '"' + $_ + '"' }) -join ", "
                $settings = $null
                if (Test-Path $pluginSettingsPath) {
                    try { $settings = Get-Content $pluginSettingsPath -Raw -Encoding UTF8 | ConvertFrom-Json } catch { $settings = $null }
                }
                if ($settings) {
                    $settings | Add-Member -NotePropertyName $ueKey -NotePropertyValue ([object[]]$ids) -Force
                    $json = ($settings | ConvertTo-Json -Depth 5) + "`n"
                } else {
                    $json = "{`n  `"$ueKey`": [$list],`n  `"project_roots`": []`n}`n"
                }
                [System.IO.File]::WriteAllText($pluginSettingsPath, $json, (New-Object System.Text.UTF8Encoding($false)))
                Emit-Log (Tx "ADMIN   Discord 관리자 ID $($ids.Count)개 저장" "ADMIN   Saved $($ids.Count) Discord admin ID(s)")
            } elseif ($hasExistingAdmin) {
                Emit-Log (Tx "ADMIN   unreal-autoindex 기존 관리자 ID 설정 유지" "ADMIN   Existing unreal-autoindex admin IDs kept")
            } else {
                Emit-Log (Tx "ADMIN   Discord 관리자 ID 미지정 (PC 앱/CLI 전용)" "ADMIN   No Discord admin ID (desktop app and CLI only)")
            }
        }

        # Enable plugins via Hermes CLI
        Emit-Step 74 (Tx "Hermes 플러그인 활성화 중..." "Enabling plugins in Hermes...")
        $failed = @()
        foreach ($n in $selected) {
            $en = Run-Hermes plugins enable $n
            $enabled = Select-String -Path $cfg -Pattern ("^\s+-\s+['""]?" + [regex]::Escape($n) + "['""]?\s*$") -Quiet
            if ($enabled) {
                Emit-Log ("ENABLE  " + $n + " [OK]")
            } else {
                $failed += $n
                Emit-Log ("ENABLE  " + $n + " [FAIL] " + $en.Out)
            }
        }
        if ($failed.Count) {
            throw ((Tx "플러그인 파일은 복사했지만 활성화하지 못했습니다: " "Plugin files were copied, but these could not be enabled: ") + ($failed -join ", "))
        }

        # Optional: enable Hermes native checkpoints
        if ($enableCp) {
            Emit-Step 80 (Tx "Hermes 내장 Checkpoints 설정 중..." "Turning on Hermes checkpoints...")
            $cpRes = Run-Hermes config set checkpoints.enabled true
            if ($cpRes.Code -eq 0) {
                Emit-Log (Tx "CONFIG  checkpoints.enabled = true (/rollback, /undo 활성)" "CONFIG  checkpoints.enabled = true (/rollback and /undo available)")
            } else {
                $result.Warnings += (Tx "checkpoints.enabled 자동 설정 실패: $($cpRes.Out)" "Could not set checkpoints.enabled: $($cpRes.Out)")
                Emit-Log ((Tx "WARN    checkpoints 설정 실패: " "WARN    Could not set checkpoints: ") + $cpRes.Out)
            }
        }

        # Optional: lock (or unlock) the dev-kit skills with Hermes's own skill lock. Reinstalling still works: the
        # lock stops the agent, not this installer.
        if ($lockSkills -and ($selected -contains "dev-kit")) {
            $want = ($lockSkills -eq "yes")
            $todo = @($skillsMap.Keys | Where-Object { ($lockedNow -contains $_) -ne $want })
            if ($todo.Count) {
                Emit-Step 83 $(if ($want) { Tx "dev-kit 스킬 잠그는 중..." "Locking the dev-kit skills..." } else { Tx "dev-kit 스킬 잠금 푸는 중..." "Unlocking the dev-kit skills..." })
            }
            $lockFailed = @()
            foreach ($s in $todo) {
                $lk = Run-Hermes curator $(if ($want) { "lock" } else { "unlock" }) $s
                if ($lk.Code -eq 0) { Emit-Log ($(if ($want) { "LOCK    skills/" } else { "UNLOCK  skills/" }) + $s) }
                else { $lockFailed += $s; Emit-Log ("WARN    skills/" + $s + ": " + $lk.Out) }
            }
            if ($lockFailed.Count) {
                $names = $lockFailed -join ", "
                $result.Warnings += $(if ($want) { Tx "스킬을 잠그지 못했습니다: $names (Hermes가 오래된 버전이면 업데이트 후 다시 설치해 주세요)" "Could not lock these skills: $names (if Hermes is old, update it and install again)" } else { Tx "스킬 잠금을 풀지 못했습니다: $names" "Could not unlock these skills: $names" })
            } elseif (-not $todo.Count -and $want) {
                Emit-Log (Tx "LOCK    dev-kit 스킬이 이미 잠겨 있음" "LOCK    dev-kit skills are already locked")
            }
        }

        # Unreal MCP setup
        if ($selected -contains "unreal-autoindex") {
            Emit-Step 86 (Tx "언리얼 검색 서버(unreal-rag) 확인 중..." "Checking the Unreal search server (unreal-rag)...")
            $ue = Run-Hermes unreal setup
            if ($lang -eq "en" -and $ue.Code -eq 0) {
                Emit-Log "UNREAL  unreal-rag search server is configured"
            } elseif ($ue.Out) {
                foreach ($l in ($ue.Out -split "\r?\n")) { if ($l.Trim()) { Emit-Log ("UNREAL  " + $l.Trim()) } }
            }
            if ($ue.Code -ne 0) {
                $result.Warnings += (Tx "언리얼 검색 설정 실패 (다른 플러그인은 정상 설치됨)" "Unreal search setup failed (the other plugins are installed)")
                $result.UeNote = (Tx "나중에 'hermes unreal setup'으로 다시 시도할 수 있습니다." "You can retry later with 'hermes unreal setup'.")
            } elseif ($buildIdx -and ($ue.Out -match "인덱스 없음")) {
                Emit-Step 91 (Tx "언리얼 엔진 인덱스 백그라운드 빌드 시작 중..." "Starting the Unreal index build...")
                $b = Run-Hermes unreal build
                if ($lang -eq "en" -and $b.Code -eq 0) { Emit-Log "BUILD   Index build started in the background" } elseif ($b.Out) { Emit-Log ("BUILD   " + $b.Out) }
                $result.IndexBuild = $true
                $result.UeNote = (Tx "백그라운드 인덱스 빌드를 시작했습니다 (상태: hermes unreal status)." "Index build started in the background (status: hermes unreal status).")
            } else {
                $result.UeNote = (Tx "언리얼 검색 설정 정상" "Unreal search is configured")
            }
        }

        # Optional gateway restart
        if ($restartGw) {
            Emit-Step 95 (Tx "Hermes Gateway 재시작 중..." "Restarting the Hermes gateway...")
            $gw = Run-Hermes gateway restart
            if ($gw.Out) {
                foreach ($l in ($gw.Out -split "\r?\n")) { if ($l.Trim()) { Emit-Log ("GATEWAY " + $l.Trim()) } }
            }
            if ($gw.Code -eq 0) {
                $result.GwNote = (Tx "Gateway 재시작 완료 (플러그인 즉시 적용)" "Gateway restarted (plugins are active)")
            } else {
                $result.Warnings += (Tx "Gateway 자동 재시작 실패 — Hermes를 직접 다시 켜 주세요." "The gateway did not restart. Please restart Hermes yourself.")
                $result.GwNote = (Tx "Gateway 수동 재시작 필요" "Manual gateway restart needed")
            }
        } else {
            $result.GwNote = (Tx "다음에 Hermes를 다시 켜면 플러그인이 적용됩니다." "Plugins become active the next time Hermes starts.")
        }

        Emit-Step 100 (Tx "설치 완료" "Installed")
        $result.Ok = $true
        $result.Summary = ($selected -join ", ")
    } catch {
        $result.Ok = $false
        $result.Error = $_.Exception.Message
        Emit-Log ("ERROR   " + $_.Exception.Message)
    }

    return $result
}

# Detect GUI availability (WPF requires interactive + STA)
$IsInteractive = (-not $Quiet) -and ([Environment]::UserInteractive)
$UseWpf = $false
if ($IsInteractive -and -not $Plugins.Count -and ([Threading.Thread]::CurrentThread.ApartmentState -eq [Threading.ApartmentState]::STA)) {
    try {
        Add-Type -AssemblyName PresentationFramework
        Add-Type -AssemblyName PresentationCore
        Add-Type -AssemblyName WindowsBase
        $UseWpf = $true
    } catch {
        $UseWpf = $false
    }
}

# ---------------- Non-WPF / CLI / Quiet execution path ----------------
if (-not $UseWpf) {
    $Selected = @()
    if ($Plugins.Count) {
        foreach ($item in $Plugins) {
            foreach ($tok in ($item -split "[,\s]+")) {
                $t = $tok.Trim()
                if (-not $t) { continue }
                if ($t -eq "all") { $Selected = @($AllPluginNames); break }
                if (-not $PluginMeta.Contains($t)) {
                    Write-Error (Tx "알 수 없는 플러그인 이름: $t (가능: $($AllPluginNames -join ', '))" "Unknown plugin name: $t (available: $($AllPluginNames -join ', '))")
                    exit 1
                }
                if ($Selected -notcontains $t) { $Selected += $t }
            }
        }
    } else {
        $Selected = @($AllPluginNames)
    }

    $opts = [ordered]@{
        HermesHome         = $HermesHome
        HermesExe          = $HermesBin
        Selected           = $Selected
        AdminId            = $AdminId
        EnableCheckpoints  = ($Checkpoints -eq "yes")
        LockSkills         = $LockSkills
        LockedSkills       = @(Get-LockedSkills $HermesHome)
        BuildIndex         = ($BuildIndex -eq "yes")
        Restart            = ($Restart -eq "yes")
        Repo               = $Repo
        Ref                = $Ref
        ScriptDir          = $ScriptDir
        DevKitSkills       = $DevKitSkills
        KeepFiles          = $KeepFiles
        SoulMarker         = $SoulMarker
        UnrealSettingsFile = $UnrealSettingsFile
        UnrealAdminKey     = $UnrealAdminKey
        Lang               = $script:Lang
    }
    $res = & $InstallEngine $opts $null { param($line) Write-Host $line }
    if (-not $res.Ok) {
        Write-Host ((Tx "설치 실패: " "Install failed: ") + $res.Error) -ForegroundColor Red
        exit 1
    }
    Write-Host ((Tx "설치 완료 (" "Installed (") + $res.Summary + (Tx ") · 백업: " ") · Backup: ") + $res.Backup) -ForegroundColor Green
    exit 0
}

# ---------------- WPF 설치 화면 ----------------
$HasExistingAdmin = Test-HasExistingUnrealAdmin $HermesHome
$HermesFound      = (Test-Path $CfgPath) -and (Test-Path $HermesBin)
$CpAlreadyOn      = Test-CheckpointsAlreadyEnabled $CfgPath
$LockedAtStart    = @(Get-LockedSkills $HermesHome)
$KitSkillsHere    = @($DevKitSkills.Keys | Where-Object { Test-Path (Join-Path $HermesHome "skills\$_\SKILL.md") })
$KitLocked        = $KitSkillsHere.Count -gt 0 -and -not @($KitSkillsHere | Where-Object { $LockedAtStart -notcontains $_ }).Count
$UiMs             = @{ Page = 260; HeadDraw = 420; HeadStagger = 45 }

function Get-InstalledVersion([string]$name) {
    # 설치돼 있지 않으면 "", 버전을 못 읽으면 "?"
    $y = Join-Path $HermesHome "plugins\$name\plugin.yaml"
    if (-not (Test-Path $y)) { return "" }
    try {
        $m = [regex]::Match([IO.File]::ReadAllText($y), '(?m)^version:\s*["'']?([^"''\s#]+)')
        if ($m.Success) { return $m.Groups[1].Value }
    } catch { }
    return "?"
}

function Get-ActiveChats {
    # 게이트웨이가 켜져 있고 지금 답변 중인 대화 수 (모르면 0)
    try {
        $st = Get-Content (Join-Path $HermesHome "gateway_state.json") -Raw -Encoding UTF8 | ConvertFrom-Json
        if ($st.pid -and (Get-Process -Id $st.pid -ErrorAction SilentlyContinue)) { return [int]$st.active_agents }
    } catch { }
    return 0
}

# <typo-glyphs> tools\make-typo.ps1이 만든 리틱체 문구 윤곽선. 직접 고치지 않는다.
$TypoGlyphs = @{
    'Game' = @{ W = 431.2; G = @(
        @(672, 'F1M53.9,84.3L58.2,84.3 61.2,84.2 63.9,83.9 66.3,83.6 68.6,83.2 70.7,82.7 72.8,82.2 74.7,81.5 76.5,80.7 78.3,79.9 79.9,79 81.5,78 83,76.9 84.4,75.7 85.7,74.4 86.9,73.1 88.1,71.7 89.2,70.1 90.2,68.5 91.1,66.8 91.9,65.1 92.6,63.2 93.3,61.2 93.8,59.2 94.3,57 94.7,54.6 95,52.2 95.2,49.4 95.4,46.4 95.4,44.8 55.9,44.8 55.9,37.2 103.9,37.2 103.9,42 103.9,47.2 103.7,50.8 103.4,54 103.1,56.9 102.6,59.7 102,62.3 101.3,64.7 100.5,67 99.7,69.2 98.7,71.3 97.6,73.3 96.4,75.2 95.1,77 93.7,78.7 92.2,80.3 90.6,81.8 88.9,83.2 87.1,84.5 85.2,85.7 83.2,86.8 81.1,87.7 78.9,88.6 76.6,89.4 74.2,90.1 71.6,90.7 68.8,91.2 65.9,91.5 62.7,91.8 59.1,91.9 53.9,92 48.7,91.9 45.1,91.8 41.9,91.5 39,91.2 36.2,90.7 33.6,90.1 31.2,89.4 28.9,88.6 26.7,87.7 24.6,86.8 22.6,85.7 20.7,84.5 18.9,83.2 17.2,81.8 15.6,80.3 14.1,78.7 12.7,77 11.4,75.2 10.2,73.3 9.1,71.3 8.2,69.2 7.3,67 6.5,64.7 5.8,62.3 5.2,59.7 4.7,56.9 4.4,54 4.1,50.8 4,47.2 3.9,42 4,36.8 4.1,33.2 4.4,30 4.7,27.1 5.2,24.3 5.8,21.7 6.5,19.3 7.3,17 8.2,14.8 9.1,12.7 10.2,10.7 11.4,8.8 12.7,7 14.1,5.3 15.6,3.7 17.2,2.2 18.9,0.8 20.7,-0.5 22.6,-1.7 24.6,-2.8 26.7,-3.8 28.9,-4.6 31.2,-5.4 33.6,-6.1 36.2,-6.7 39,-7.2 41.9,-7.5 45.1,-7.8 48.7,-8 53.9,-8 59.1,-8 62.7,-7.8 65.9,-7.5 68.8,-7.2 71.6,-6.7 74.2,-6.1 76.6,-5.4 78.9,-4.6 81.1,-3.8 83.2,-2.8 85.2,-1.7 87.1,-0.5 88.9,0.8 90.6,2.2 92.2,3.7 93.7,5.3 95.1,7 96.4,8.8 97.6,10.7 98.7,12.7 99.7,14.8 100.5,17 101.3,19.3 102,21.7 102.1,22 93,22 92.6,20.8 91.9,18.9 91.1,17.1 90.2,15.5 89.2,13.9 88.1,12.3 86.9,10.9 85.7,9.6 84.4,8.3 83,7.1 81.5,6 79.9,5 78.3,4.1 76.5,3.2 74.7,2.5 72.8,1.8 70.7,1.2 68.6,0.8 66.3,0.4 63.9,0 61.2,-0.2 58.2,-0.3 53.9,-0.4 49.6,-0.3 46.6,-0.2 43.9,0 41.5,0.4 39.2,0.8 37.1,1.2 35.1,1.8 33.1,2.5 31.3,3.2 29.6,4.1 27.9,5 26.3,6 24.8,7.1 23.4,8.3 22.1,9.6 20.9,10.9 19.7,12.3 18.6,13.9 17.7,15.5 16.8,17.1 15.9,18.9 15.2,20.8 14.5,22.8 14,24.8 13.5,27 13.1,29.3 12.8,31.8 12.6,34.5 12.5,37.2 12.5,37.2 12.4,37.6 12.4,42 12.4,46.4 12.6,49.4 12.8,52.2 13.1,54.6 13.5,57 14,59.2 14.5,61.2 15.2,63.2 15.9,65.1 16.8,66.8 17.7,68.5 18.6,70.1 19.7,71.7 20.9,73.1 22.1,74.4 23.4,75.7 24.8,76.9 26.3,78 27.9,79 29.6,79.9 31.3,80.7 33.1,81.5 35.1,82.2 37.1,82.7 39.2,83.2 41.5,83.6 43.9,83.9 46.6,84.2 49.6,84.3z'),
        @(500, 'F1M123.9,38L114.1,38 114.3,37.5 115.1,35.7 116,34.1 116.9,32.5 118,31 119.2,29.6 120.5,28.2 121.9,27 123.4,25.8 125,24.7 126.7,23.6 128.5,22.6 130.4,21.7 132.4,20.9 134.5,20.2 136.7,19.5 139,18.9 141.4,18.4 144,18 146.8,17.6 149.7,17.4 152.9,17.2 156.5,17 161.7,17 166.9,17 170.5,17.2 173.7,17.4 176.6,17.6 179.4,18 182,18.4 184.4,18.9 186.7,19.5 188.9,20.2 191,20.9 193,21.7 194.9,22.6 196.7,23.6 198.4,24.7 200,25.8 201.5,27 202.9,28.2 204.2,29.6 205.4,31 206.5,32.5 207.5,34.1 208.3,35.7 209.1,37.5 209.8,39.3 210.4,41.2 210.9,43.3 211.2,45.5 211.4,47 211.7,47 211.7,92 203.2,92 203.2,85.3 202.9,85.5 201.5,86.2 200,86.9 198.4,87.6 196.7,88.2 194.9,88.7 193,89.2 191,89.7 188.9,90.1 186.7,90.5 184.4,90.9 182,91.2 179.4,91.4 176.6,91.6 173.7,91.8 170.5,91.9 166.9,92 161.7,92 156.5,92 152.9,91.9 149.7,91.8 146.8,91.6 144,91.4 141.4,91.2 139,90.9 136.7,90.5 134.5,90.1 132.4,89.7 130.4,89.2 128.5,88.7 126.7,88.2 125,87.6 123.4,86.9 121.9,86.2 120.5,85.5 119.2,84.7 118,83.9 116.9,83 116,82.1 115.1,81.1 114.3,80.1 113.6,79.1 113,77.9 112.5,76.7 112.2,75.5 111.9,74.1 111.8,72.5 111.7,70.2 111.8,68 111.9,66.4 112.2,65 112.5,63.7 113,62.6 113.6,61.4 114.3,60.4 115.1,59.4 116,58.4 116.9,57.5 118,56.6 119.2,55.8 120.5,55 121.9,54.3 123.4,53.6 125,52.9 126.7,52.3 128.5,51.8 130.4,51.2 132.4,50.8 134.5,50.3 136.7,50 139,49.6 141.4,49.3 144,49.1 146.8,48.9 149.7,48.7 152.9,48.6 156.5,48.5 161.7,48.5 166.9,48.5 170.5,48.6 173.7,48.7 176.6,48.9 179.4,49.1 182,49.3 184.4,49.6 186.7,50 188.9,50.3 191,50.8 193,51.2 194.9,51.8 196.7,52.3 198.4,52.9 200,53.6 201.5,54.3 202.9,55 203.2,55.2 203.2,47.1 202.8,47.1 202.5,45.6 202.1,43.9 201.6,42.4 201.1,40.9 200.4,39.6 199.7,38.2 198.9,37 198,35.8 197,34.7 195.9,33.6 194.7,32.6 193.5,31.6 192.2,30.7 190.8,29.9 189.3,29.1 187.7,28.4 186.1,27.8 184.3,27.2 182.5,26.7 180.6,26.2 178.5,25.8 176.4,25.4 174.1,25.1 171.7,24.9 169,24.8 166,24.7 161.7,24.6 157.4,24.7 154.4,24.8 151.7,24.9 149.3,25.1 147,25.4 144.9,25.8 142.9,26.2 140.9,26.7 139.1,27.2 137.4,27.8 135.7,28.4 134.1,29.1 132.6,29.9 131.2,30.7 129.9,31.6 128.7,32.6 127.5,33.6 126.4,34.7 125.5,35.8 124.6,37z M203.2,71.7L203.2,70.2 203.2,68.8 203,67.8 202.8,66.9 202.5,66 202.1,65.3 201.6,64.5 201.1,63.8 200.4,63.2 199.7,62.6 198.9,62 198,61.4 197,60.9 195.9,60.4 194.7,59.9 193.5,59.4 192.2,59 190.8,58.6 189.3,58.3 187.7,57.9 186.1,57.6 184.3,57.3 182.5,57.1 180.6,56.9 178.5,56.7 176.4,56.5 174.1,56.4 171.7,56.3 169,56.2 166,56.2 161.7,56.1 157.4,56.2 154.4,56.2 151.7,56.3 149.3,56.4 147,56.5 144.9,56.7 142.9,56.9 140.9,57.1 139.1,57.3 137.4,57.6 135.7,57.9 134.1,58.3 132.6,58.6 131.2,59 129.9,59.4 128.7,59.9 127.5,60.4 126.4,60.9 125.5,61.4 124.6,62 123.7,62.6 123,63.2 122.3,63.8 121.8,64.5 121.3,65.3 120.9,66 120.6,66.9 120.4,67.8 120.2,68.8 120.2,70.2 120.2,71.7 120.4,72.7 120.6,73.6 120.9,74.5 121.3,75.2 121.8,76 122.3,76.6 123,77.3 123.7,77.9 124.6,78.5 125.5,79.1 126.4,79.6 127.5,80.1 128.7,80.6 129.9,81 131.2,81.5 132.6,81.9 134.1,82.2 135.7,82.6 137.4,82.9 139.1,83.1 140.9,83.4 142.9,83.6 144.9,83.8 147,84 149.3,84.1 151.7,84.2 154.4,84.3 157.4,84.3 161.7,84.3 166,84.3 169,84.3 171.7,84.2 174.1,84.1 176.4,84 178.5,83.8 180.6,83.6 182.5,83.4 184.3,83.1 186.1,82.9 187.7,82.6 189.3,82.2 190.8,81.9 192.2,81.5 193.5,81 194.7,80.6 195.9,80.1 197,79.6 198,79.1 198.9,78.5 199.7,77.9 200.4,77.3 201.1,76.6 201.6,76 202.1,75.2 202.5,74.5 202.8,73.6 203,72.7z'),
        @(594, 'F1M219.5,92L219.5,17 228,17 228,23.2 228.6,22.6 229.6,21.7 230.7,20.9 231.9,20.2 233.1,19.5 234.3,18.9 235.6,18.4 237,18 238.5,17.6 240.1,17.4 241.9,17.2 243.8,17 246.6,17 249.4,17 251.4,17.2 253.1,17.4 254.7,17.6 256.2,18 257.6,18.4 258.9,18.9 260.2,19.5 261.4,20.2 262.5,20.9 263.6,21.7 264.7,22.6 265.6,23.6 266.5,24.7 267.4,25.8 268.2,27 269,28.2 269.5,29.3 270,28.2 270.8,27 271.6,25.8 272.5,24.7 273.4,23.6 274.4,22.6 275.4,21.7 276.5,20.9 277.6,20.2 278.8,19.5 280.1,18.9 281.4,18.4 282.8,18 284.3,17.6 285.9,17.4 287.6,17.2 289.6,17 292.4,17 295.2,17 297.2,17.2 298.9,17.4 300.5,17.6 302,18 303.4,18.4 304.7,18.9 306,19.5 307.2,20.2 308.3,20.9 309.4,21.7 310.4,22.6 311.4,23.6 312.3,24.7 313.2,25.8 314,27 314.7,28.2 315.4,29.6 316.1,31 316.7,32.5 317.2,34.1 317.7,35.7 318.1,37.5 318.5,39.3 318.8,41.2 319,43.3 319.2,45.5 319.4,47.9 319.5,50.6 319.5,54.4 319.5,54.4 319.5,92 311,92 311,54.5 311,51.4 310.9,49.2 310.8,47.3 310.7,45.6 310.5,43.9 310.3,42.4 310,40.9 309.8,39.6 309.4,38.2 309.1,37 308.6,35.8 308.2,34.7 307.7,33.6 307.2,32.6 306.6,31.6 306.1,30.7 305.4,29.9 304.8,29.1 304.1,28.4 303.3,27.8 302.5,27.2 301.7,26.7 300.8,26.2 299.9,25.8 299,25.4 297.9,25.1 296.9,24.9 295.7,24.8 294.3,24.7 292.4,24.6 290.5,24.7 289.1,24.8 287.9,24.9 286.8,25.1 285.8,25.4 284.8,25.8 283.9,26.2 283.1,26.7 282.2,27.2 281.5,27.8 280.7,28.4 280,29.1 279.3,29.9 278.7,30.7 278.1,31.6 277.6,32.6 277,33.6 276.6,34.7 276.1,35.8 275.7,37 275.3,38.2 275,39.6 274.7,40.9 274.5,42.4 274.2,43.9 274.1,45.6 273.9,47.3 273.8,49.2 273.8,51.4 273.8,54.5 273.8,92 265.3,92 265.3,54.5 265.2,51.4 265.2,49.2 265.1,47.3 264.9,45.6 264.8,43.9 264.5,42.4 264.3,40.9 264,39.6 263.7,38.2 263.3,37 262.9,35.8 262.5,34.7 262,33.6 261.5,32.6 260.9,31.6 260.3,30.7 259.7,29.9 259,29.1 258.3,28.4 257.6,27.8 256.8,27.2 256,26.7 255.1,26.2 254.2,25.8 253.2,25.4 252.2,25.1 251.1,24.9 249.9,24.8 248.6,24.7 246.6,24.6 244.7,24.7 243.4,24.8 242.2,24.9 241.1,25.1 240,25.4 239.1,25.8 238.2,26.2 237.3,26.7 236.5,27.2 235.7,27.8 235,28.4 234.3,29.1 233.6,29.9 233,30.7 232.4,31.6 231.8,32.6 231.3,33.6 230.8,34.7 230.4,35.8 230,37 229.6,38.2 229.3,39.6 229,40.9 228.7,42.4 228.5,43.9 228.3,45.6 228.2,47.3 228.1,49.2 228,51.4 228,54.5 228,92z'),
        @(475, 'F1M377.3,84.3L381.6,84.3 384.6,84.2 387.3,84.1 389.7,83.8 392,83.6 394.1,83.2 396.2,82.8 398.1,82.3 399.9,81.8 401.7,81.2 403.3,80.6 404.9,79.9 406.4,79.1 407.8,78.3 409.1,77.4 410.3,76.4 411.5,75.4 412.6,74.3 413.6,73.2 414.5,72 415.1,71 424.9,71 424.7,71.5 423.9,73.3 423.1,74.9 422.1,76.5 421,78 419.8,79.4 418.5,80.8 417.1,82 415.6,83.2 414,84.3 412.3,85.4 410.5,86.4 408.6,87.2 406.6,88.1 404.5,88.8 402.3,89.5 400,90.1 397.6,90.6 395,91 392.2,91.4 389.3,91.6 386.1,91.8 382.5,92 377.3,92 372.1,92 368.5,91.8 365.3,91.6 362.4,91.4 359.6,91 357,90.6 354.6,90.1 352.3,89.5 350.1,88.8 348,88.1 346,87.2 344.1,86.4 342.3,85.4 340.6,84.3 339,83.2 337.5,82 336.1,80.8 334.8,79.4 333.6,78 332.5,76.5 331.6,74.9 330.7,73.3 329.9,71.5 329.2,69.7 328.6,67.8 328.1,65.7 327.8,63.5 327.5,61.1 327.4,58.4 327.3,56.1 327.3,56.1 327.3,54.5 327.4,50.6 327.5,47.9 327.8,45.5 328.1,43.3 328.6,41.2 329.2,39.3 329.9,37.5 330.7,35.7 331.6,34.1 332.5,32.5 333.6,31 334.8,29.6 336.1,28.2 337.5,27 339,25.8 340.6,24.7 342.3,23.6 344.1,22.6 346,21.7 348,20.9 350.1,20.2 352.3,19.5 354.6,18.9 357,18.4 359.6,18 362.4,17.6 365.3,17.4 368.5,17.2 372.1,17 377.3,17 382.5,17 386.1,17.2 389.3,17.4 392.2,17.6 395,18 397.6,18.4 400,18.9 402.3,19.5 404.5,20.2 406.6,20.9 408.6,21.7 410.5,22.6 412.3,23.6 414,24.7 415.6,25.8 417.1,27 418.5,28.2 419.8,29.6 421,31 422.1,32.5 423.1,34.1 423.9,35.7 424.7,37.5 425.4,39.3 426,41.2 426.5,43.3 426.8,45.5 427.1,47.9 427.3,50.6 427.3,54.5 427.3,56.1 335.8,56.1 335.8,57.6 336,59.7 336.2,61.7 336.5,63.4 336.9,65 337.4,66.6 337.9,68.1 338.6,69.4 339.3,70.8 340.2,72 341.1,73.2 342,74.3 343.1,75.4 344.3,76.4 345.5,77.4 346.8,78.3 348.2,79.1 349.7,79.9 351.3,80.6 353,81.2 354.7,81.8 356.5,82.3 358.5,82.8 360.5,83.2 362.6,83.6 364.9,83.8 367.3,84.1 370,84.2 373,84.3z M336.1,48.4L418.5,48.4 418.4,47.3 418.1,45.6 417.7,43.9 417.2,42.4 416.7,40.9 416,39.6 415.3,38.2 414.5,37 413.6,35.8 412.6,34.7 411.5,33.6 410.3,32.6 409.1,31.6 407.8,30.7 406.4,29.9 404.9,29.1 403.3,28.4 401.7,27.8 399.9,27.2 398.1,26.7 396.2,26.2 394.1,25.8 392,25.4 389.7,25.1 387.3,24.9 384.6,24.8 381.6,24.7 377.3,24.6 373,24.7 370,24.8 367.3,24.9 364.9,25.1 362.6,25.4 360.5,25.8 358.5,26.2 356.5,26.7 354.7,27.2 353,27.8 351.3,28.4 349.7,29.1 348.2,29.9 346.8,30.7 345.5,31.6 344.3,32.6 343.1,33.6 342,34.7 341.1,35.8 340.2,37 339.3,38.2 338.6,39.6 337.9,40.9 337.4,42.4 336.9,43.9 336.5,45.6 336.2,47.3z')
    ) }
    'Dev-Kit' = @{ W = 621.7; G = @(
        @(365, 'F1M3.9,92L3.9,-8 54,-8 54,-8 59.1,-8 62.7,-7.8 65.9,-7.5 68.8,-7.2 71.6,-6.7 74.2,-6.1 76.6,-5.4 78.9,-4.6 81.1,-3.8 83.2,-2.8 85.2,-1.7 87.1,-0.5 88.9,0.8 90.6,2.2 92.2,3.7 93.7,5.3 95.1,7 96.4,8.8 97.6,10.7 98.7,12.7 99.7,14.8 100.5,17 101.3,19.3 102,21.7 102.6,24.3 103.1,27.1 103.4,30 103.7,33.2 103.9,36.8 103.9,42 103.9,47.2 103.7,50.8 103.4,54 103.1,56.9 102.6,59.7 102,62.3 101.3,64.7 100.5,67 99.7,69.2 98.7,71.3 97.6,73.3 96.4,75.2 95.1,77 93.7,78.7 92.2,80.3 90.6,81.8 88.9,83.2 87.1,84.5 85.2,85.7 83.2,86.8 81.1,87.7 78.9,88.6 76.6,89.4 74.2,90.1 71.6,90.7 68.8,91.2 65.9,91.5 62.7,91.8 59.1,91.9 54,92 54,92z M95.4,42L95.4,37.6 95.2,34.5 95,31.8 94.7,29.3 94.3,27 93.8,24.8 93.3,22.8 92.6,20.8 91.9,18.9 91.1,17.1 90.2,15.5 89.2,13.9 88.1,12.3 86.9,10.9 85.7,9.6 84.4,8.3 83,7.1 81.5,6 79.9,5 78.3,4.1 76.5,3.2 74.7,2.5 72.8,1.8 70.7,1.2 68.6,0.8 66.3,0.4 63.9,0 61.2,-0.2 58.2,-0.3 53.9,-0.4 12.4,-0.4 12.4,84.3 53.9,84.3 58.2,84.3 61.2,84.2 63.9,83.9 66.3,83.6 68.6,83.2 70.7,82.7 72.8,82.2 74.7,81.5 76.5,80.7 78.3,79.9 79.9,79 81.5,78 83,76.9 84.4,75.7 85.7,74.4 86.9,73.1 88.1,71.7 89.2,70.1 90.2,68.5 91.1,66.8 91.9,65.1 92.6,63.2 93.3,61.2 93.8,59.2 94.3,57 94.7,54.6 95,52.2 95.2,49.4 95.4,46.4z'),
        @(475, 'F1M161.7,84.3L166,84.3 169,84.2 171.7,84.1 174.1,83.8 176.4,83.6 178.5,83.2 180.6,82.8 182.5,82.3 184.3,81.8 186.1,81.2 187.7,80.6 189.3,79.9 190.8,79.1 192.2,78.3 193.5,77.4 194.7,76.4 195.9,75.4 197,74.3 198,73.2 198.9,72 199.5,71 209.3,71 209.1,71.5 208.3,73.3 207.5,74.9 206.5,76.5 205.4,78 204.2,79.4 202.9,80.8 201.5,82 200,83.2 198.4,84.3 196.7,85.4 194.9,86.4 193,87.2 191,88.1 188.9,88.8 186.7,89.5 184.4,90.1 182,90.6 179.4,91 176.6,91.4 173.7,91.6 170.5,91.8 166.9,92 161.7,92 156.5,92 152.9,91.8 149.7,91.6 146.8,91.4 144,91 141.4,90.6 139,90.1 136.7,89.5 134.5,88.8 132.4,88.1 130.4,87.2 128.5,86.4 126.7,85.4 125,84.3 123.4,83.2 121.9,82 120.5,80.8 119.2,79.4 118,78 116.9,76.5 116,74.9 115.1,73.3 114.3,71.5 113.6,69.7 113,67.8 112.5,65.7 112.2,63.5 111.9,61.1 111.8,58.4 111.7,56.1 111.7,56.1 111.7,54.5 111.8,50.6 111.9,47.9 112.2,45.5 112.5,43.3 113,41.2 113.6,39.3 114.3,37.5 115.1,35.7 116,34.1 116.9,32.5 118,31 119.2,29.6 120.5,28.2 121.9,27 123.4,25.8 125,24.7 126.7,23.6 128.5,22.6 130.4,21.7 132.4,20.9 134.5,20.2 136.7,19.5 139,18.9 141.4,18.4 144,18 146.8,17.6 149.7,17.4 152.9,17.2 156.5,17 161.7,17 166.9,17 170.5,17.2 173.7,17.4 176.6,17.6 179.4,18 182,18.4 184.4,18.9 186.7,19.5 188.9,20.2 191,20.9 193,21.7 194.9,22.6 196.7,23.6 198.4,24.7 200,25.8 201.5,27 202.9,28.2 204.2,29.6 205.4,31 206.5,32.5 207.5,34.1 208.3,35.7 209.1,37.5 209.8,39.3 210.4,41.2 210.9,43.3 211.2,45.5 211.5,47.9 211.7,50.6 211.7,54.5 211.7,56.1 120.2,56.1 120.2,57.6 120.4,59.7 120.6,61.7 120.9,63.4 121.3,65 121.8,66.6 122.3,68.1 123,69.4 123.7,70.8 124.6,72 125.5,73.2 126.4,74.3 127.5,75.4 128.7,76.4 129.9,77.4 131.2,78.3 132.6,79.1 134.1,79.9 135.7,80.6 137.4,81.2 139.1,81.8 140.9,82.3 142.9,82.8 144.9,83.2 147,83.6 149.3,83.8 151.7,84.1 154.4,84.2 157.4,84.3z M120.5,48.4L202.9,48.4 202.8,47.3 202.5,45.6 202.1,43.9 201.6,42.4 201.1,40.9 200.4,39.6 199.7,38.2 198.9,37 198,35.8 197,34.7 195.9,33.6 194.7,32.6 193.5,31.6 192.2,30.7 190.8,29.9 189.3,29.1 187.7,28.4 186.1,27.8 184.3,27.2 182.5,26.7 180.6,26.2 178.5,25.8 176.4,25.4 174.1,25.1 171.7,24.9 169,24.8 166,24.7 161.7,24.6 157.4,24.7 154.4,24.8 151.7,24.9 149.3,25.1 147,25.4 144.9,25.8 142.9,26.2 140.9,26.7 139.1,27.2 137.4,27.8 135.7,28.4 134.1,29.1 132.6,29.9 131.2,30.7 129.9,31.6 128.7,32.6 127.5,33.6 126.4,34.7 125.5,35.8 124.6,37 123.7,38.2 123,39.6 122.3,40.9 121.8,42.4 121.3,43.9 120.9,45.6 120.6,47.3z'),
        @(361, 'F1M264.5,92L219.5,17 229.4,17 269.5,83.7 309.6,17 319.5,17 274.5,92z'),
        @(136, 'F1M327.3,50.8L327.3,43.2 387.3,43.2 387.3,50.8z'),
        @(610, 'F1M395.1,92L395.1,-8 403.6,-8 403.6,40.8 479.4,-8 495.1,-8 411.7,45.6 495.1,92 477.6,92 403.6,50.9 403.6,50.9 403.6,92z'),
        @(167, 'F1M502.9,92L502.9,17 511.4,17 511.4,92z M502.9,4.5L502.9,-4 511.4,-4 511.4,4.5z'),
        @(461, 'F1M541.2,69.6L541.2,24.6 519.2,24.6 519.2,17 541.2,17 541.2,0 549.7,0 549.7,17 599.2,17 599.2,24.6 549.7,24.6 549.7,69.5 549.7,71 549.8,72.1 550,73.1 550.2,73.9 550.5,74.7 550.9,75.5 551.3,76.2 551.8,76.9 552.3,77.6 552.9,78.2 553.2,78.5 553.2,78.5 553.6,78.8 554.3,79.4 555.1,79.9 555.9,80.4 556.8,80.9 557.8,81.3 558.8,81.7 559.9,82.1 561.1,82.5 562.3,82.8 563.6,83.1 564.9,83.3 566.4,83.6 567.8,83.8 569.4,84 571.1,84.1 572.9,84.2 574.8,84.3 577.1,84.3 580.2,84.3 583.4,84.3 585.6,84.3 587.5,84.2 589.3,84.1 591,84 592.6,83.8 594.1,83.6 595.5,83.3 596.8,83.1 598.1,82.8 599.3,82.5 600.5,82.1 601.6,81.7 602.6,81.3 603.6,80.9 604.5,80.4 605.3,79.9 606.1,79.4 606.8,78.8 607.2,78.5 617.8,78.5 617.7,78.6 617.2,79.7 616.6,80.8 615.9,81.8 615.1,82.7 614.3,83.6 613.3,84.4 612.3,85.3 611.2,86 610.1,86.7 608.8,87.4 607.5,88 606.1,88.6 604.6,89.1 603.1,89.6 601.4,90.1 599.7,90.5 597.9,90.8 596,91.1 594,91.4 591.9,91.6 589.6,91.8 587.1,91.9 584.2,92 580.2,92 576.2,92 573.3,91.9 570.8,91.8 568.6,91.6 566.4,91.4 564.4,91.1 562.5,90.8 560.7,90.5 559,90.1 557.3,89.6 555.8,89.1 554.3,88.6 552.9,88 551.6,87.4 550.3,86.7 549.2,86 548.1,85.3 547.1,84.4 546.1,83.6 545.3,82.7 544.5,81.8 543.8,80.8 543.2,79.7 542.7,78.6 542.6,78.5 542.6,78.5 542.2,77.5 541.9,76.2 541.6,74.9 541.4,73.5 541.2,71.8 541.2,69.6z')
    ) }
    'for Hermes Agent' = @{ W = 1550.9; G = @(
        @(459, 'F1M42.4,13L42.4,17 81.9,17 81.9,24.6 42.4,24.6 42.4,92 33.9,92 33.9,24.6 3.9,24.6 3.9,17 33.9,17 33.9,12.9 33.9,12.9 33.9,10.8 34.1,9.3 34.2,8 34.5,6.7 34.8,5.6 35.2,4.6 35.2,4.6 35.2,4.5 35.7,3.5 36.3,2.5 36.9,1.6 37.6,0.7 38.3,-0.2 39.2,-1 40.1,-1.7 41.1,-2.4 42.1,-3.1 43.2,-3.7 44.4,-4.3 45.6,-4.8 47,-5.3 48.4,-5.8 49.8,-6.2 51.4,-6.6 53,-6.9 54.7,-7.2 56.5,-7.5 58.4,-7.7 60.5,-7.8 62.7,-7.9 65.3,-8 68.9,-8 72.5,-8 75.1,-7.9 77.3,-7.8 79.4,-7.7 81.3,-7.5 83.1,-7.2 84.8,-6.9 86.4,-6.6 88,-6.2 89.4,-5.8 90.8,-5.3 92.2,-4.8 93.4,-4.3 94.6,-3.7 95.7,-3.1 96.8,-2.4 97.7,-1.7 98.6,-1 99.5,-0.2 100.2,0.7 100.9,1.6 101.6,2.5 102.1,3.5 102.6,4.5 102.6,4.6 92,4.6 91.4,4.1 90.7,3.6 90,3.2 89.2,2.8 88.4,2.4 87.5,2 86.5,1.7 85.5,1.3 84.5,1 83.3,0.8 82.2,0.5 80.9,0.3 79.6,0.2 78.3,0 76.8,-0.1 75.3,-0.2 73.6,-0.3 71.6,-0.3 68.9,-0.4 66.2,-0.3 64.2,-0.3 62.5,-0.2 61,-0.1 59.5,0 58.2,0.2 56.9,0.3 55.6,0.5 54.5,0.8 53.4,1 52.3,1.3 51.3,1.7 50.3,2 49.5,2.4 48.6,2.8 47.8,3.2 47.1,3.6 46.4,4.1 45.8,4.6 45.8,4.6 45.8,4.6 45.2,5.2 44.7,5.7 44.2,6.3 43.8,6.9 43.4,7.6 43.1,8.3 42.9,9 42.7,9.8 42.5,10.6 42.4,11.6z'),
        @(290, 'F1M210.4,50.6L210.4,54.5 210.4,58.4 210.2,61.1 209.9,63.5 209.6,65.7 209.1,67.8 208.5,69.7 207.8,71.5 207,73.3 206.2,74.9 205.2,76.5 204.1,78 202.9,79.4 201.6,80.8 200.2,82 198.7,83.2 197.1,84.3 195.4,85.4 193.6,86.4 191.7,87.2 189.7,88.1 187.6,88.8 185.4,89.5 183.1,90.1 180.7,90.6 178.1,91 175.3,91.4 172.4,91.6 169.2,91.8 165.6,92 160.4,92 155.2,92 151.6,91.8 148.4,91.6 145.5,91.4 142.7,91 140.1,90.6 137.7,90.1 135.4,89.5 133.2,88.8 131.1,88.1 129.1,87.2 127.2,86.4 125.4,85.4 123.7,84.3 122.1,83.2 120.6,82 119.2,80.8 117.9,79.4 116.7,78 115.6,76.5 114.7,74.9 113.8,73.3 113,71.5 112.3,69.7 111.7,67.8 111.2,65.7 110.9,63.5 110.6,61.1 110.5,58.4 110.4,54.5 110.5,50.6 110.6,47.9 110.9,45.5 111.2,43.3 111.7,41.2 112.3,39.3 113,37.5 113.8,35.7 114.7,34.1 115.6,32.5 116.7,31 117.9,29.6 119.2,28.2 120.6,27 122.1,25.8 123.7,24.7 125.4,23.6 127.2,22.6 129.1,21.7 131.1,20.9 133.2,20.2 135.4,19.5 137.7,18.9 140.1,18.4 142.7,18 145.5,17.6 148.4,17.4 151.6,17.2 155.2,17 160.4,17 165.6,17 169.2,17.2 172.4,17.4 175.3,17.6 178.1,18 180.7,18.4 183.1,18.9 185.4,19.5 187.6,20.2 189.7,20.9 191.7,21.7 193.6,22.6 195.4,23.6 197.1,24.7 198.7,25.8 200.2,27 201.6,28.2 202.9,29.6 204.1,31 205.2,32.5 206.2,34.1 207,35.7 207.8,37.5 208.5,39.3 209.1,41.2 209.6,43.3 209.9,45.5 210.2,47.9z M201.9,54.5L201.9,51.4 201.7,49.2 201.5,47.3 201.2,45.6 200.8,43.9 200.3,42.4 199.8,40.9 199.1,39.6 198.4,38.2 197.6,37 196.7,35.8 195.7,34.7 194.6,33.6 193.4,32.6 192.2,31.6 190.9,30.7 189.5,29.9 188,29.1 186.4,28.4 184.8,27.8 183,27.2 181.2,26.7 179.3,26.2 177.2,25.8 175.1,25.4 172.8,25.1 170.4,24.9 167.7,24.8 164.7,24.7 160.4,24.6 156.1,24.7 153.1,24.8 150.4,24.9 148,25.1 145.7,25.4 143.6,25.8 141.6,26.2 139.6,26.7 137.8,27.2 136.1,27.8 134.4,28.4 132.8,29.1 131.3,29.9 129.9,30.7 128.6,31.6 127.4,32.6 126.2,33.6 125.1,34.7 124.2,35.8 123.3,37 122.4,38.2 121.7,39.6 121,40.9 120.5,42.4 120,43.9 119.6,45.6 119.3,47.3 119.1,49.2 118.9,51.4 118.9,54.5 118.9,57.6 119.1,59.7 119.3,61.7 119.6,63.4 120,65 120.5,66.6 121,68.1 121.7,69.4 122.4,70.8 123.3,72 124.2,73.2 125.1,74.3 126.2,75.4 127.4,76.4 128.6,77.4 129.9,78.3 131.3,79.1 132.8,79.9 134.4,80.6 136.1,81.2 137.8,81.8 139.6,82.3 141.6,82.8 143.6,83.2 145.7,83.6 148,83.8 150.4,84.1 153.1,84.2 156.1,84.3 160.4,84.3 164.7,84.3 167.7,84.2 170.4,84.1 172.8,83.8 175.1,83.6 177.2,83.2 179.3,82.8 181.2,82.3 183,81.8 184.8,81.2 186.4,80.6 188,79.9 189.5,79.1 190.9,78.3 192.2,77.4 193.4,76.4 194.6,75.4 195.7,74.3 196.7,73.2 197.6,72 198.4,70.8 199.1,69.4 199.8,68.1 200.3,66.6 200.8,65 201.2,63.4 201.5,61.7 201.7,59.7 201.9,57.6z'),
        @(319, 'F1M218.2,92L218.2,17 226.7,17 226.7,27.2 226.9,27 228.2,25.8 229.5,24.7 230.9,23.6 232.5,22.6 234.1,21.7 235.8,20.9 237.6,20.2 239.4,19.5 241.4,18.9 243.5,18.4 245.7,18 248,17.6 250.5,17.4 253.2,17.2 256.3,17 260.7,17 265.1,17 268.2,17.2 270.9,17.4 273.4,17.6 275.7,18 277.9,18.4 280,18.9 282,19.5 283.9,20.2 285.6,20.9 287.3,21.7 288.9,22.6 290.5,23.6 291.9,24.7 293.3,25.8 294.5,27 295.7,28.2 296.8,29.6 297.8,31 298.8,32.5 299.6,34.1 300.3,35.7 300.4,35.7 290.4,35.7 289.6,34.7 288.7,33.6 287.8,32.6 286.7,31.6 285.7,30.7 284.5,29.9 283.3,29.1 282,28.4 280.7,27.8 279.2,27.2 277.7,26.7 276.1,26.2 274.5,25.8 272.7,25.4 270.9,25.1 268.9,24.9 266.7,24.8 264.2,24.7 260.7,24.6 257.2,24.7 254.7,24.8 252.5,24.9 250.5,25.1 248.7,25.4 246.9,25.8 245.3,26.2 243.7,26.7 242.2,27.2 240.8,27.8 239.4,28.4 238.1,29.1 236.9,29.9 235.7,30.7 234.7,31.6 233.6,32.6 232.7,33.6 231.8,34.7 231,35.7 231,35.7 231,35.8 230.3,37 229.6,38.2 229,39.6 228.5,40.9 228,42.4 227.6,43.9 227.3,45.6 227,47.3 226.8,49.2 226.7,51.4 226.7,54.5 226.7,92z'),
        @(585, 'F1M348.2,92L348.2,-8 356.7,-8 356.7,37.2 439.7,37.2 439.7,-8 448.2,-8 448.2,92 439.7,92 439.7,44.8 356.7,44.8 356.7,92z'),
        @(475, 'F1M506,84.3L510.3,84.3 513.3,84.2 516,84.1 518.4,83.8 520.7,83.6 522.8,83.2 524.9,82.8 526.8,82.3 528.6,81.8 530.4,81.2 532,80.6 533.6,79.9 535.1,79.1 536.5,78.3 537.8,77.4 539,76.4 540.2,75.4 541.3,74.3 542.3,73.2 543.2,72 543.8,71 553.6,71 553.4,71.5 552.6,73.3 551.8,74.9 550.8,76.5 549.7,78 548.5,79.4 547.2,80.8 545.8,82 544.3,83.2 542.7,84.3 541,85.4 539.2,86.4 537.3,87.2 535.3,88.1 533.2,88.8 531,89.5 528.7,90.1 526.3,90.6 523.7,91 520.9,91.4 518,91.6 514.8,91.8 511.2,92 506,92 500.8,92 497.2,91.8 494,91.6 491.1,91.4 488.3,91 485.7,90.6 483.3,90.1 481,89.5 478.8,88.8 476.7,88.1 474.7,87.2 472.8,86.4 471,85.4 469.3,84.3 467.7,83.2 466.2,82 464.8,80.8 463.5,79.4 462.3,78 461.2,76.5 460.3,74.9 459.4,73.3 458.6,71.5 457.9,69.7 457.3,67.8 456.8,65.7 456.5,63.5 456.2,61.1 456.1,58.4 456,56.1 456,56.1 456,54.5 456.1,50.6 456.2,47.9 456.5,45.5 456.8,43.3 457.3,41.2 457.9,39.3 458.6,37.5 459.4,35.7 460.3,34.1 461.2,32.5 462.3,31 463.5,29.6 464.8,28.2 466.2,27 467.7,25.8 469.3,24.7 471,23.6 472.8,22.6 474.7,21.7 476.7,20.9 478.8,20.2 481,19.5 483.3,18.9 485.7,18.4 488.3,18 491.1,17.6 494,17.4 497.2,17.2 500.8,17 506,17 511.2,17 514.8,17.2 518,17.4 520.9,17.6 523.7,18 526.3,18.4 528.7,18.9 531,19.5 533.2,20.2 535.3,20.9 537.3,21.7 539.2,22.6 541,23.6 542.7,24.7 544.3,25.8 545.8,27 547.2,28.2 548.5,29.6 549.7,31 550.8,32.5 551.8,34.1 552.6,35.7 553.4,37.5 554.1,39.3 554.7,41.2 555.2,43.3 555.5,45.5 555.8,47.9 556,50.6 556,54.5 556,56.1 464.5,56.1 464.5,57.6 464.7,59.7 464.9,61.7 465.2,63.4 465.6,65 466.1,66.6 466.6,68.1 467.3,69.4 468,70.8 468.9,72 469.8,73.2 470.7,74.3 471.8,75.4 473,76.4 474.2,77.4 475.5,78.3 476.9,79.1 478.4,79.9 480,80.6 481.7,81.2 483.4,81.8 485.2,82.3 487.2,82.8 489.2,83.2 491.3,83.6 493.6,83.8 496,84.1 498.7,84.2 501.7,84.3z M464.8,48.4L547.2,48.4 547.1,47.3 546.8,45.6 546.4,43.9 545.9,42.4 545.4,40.9 544.7,39.6 544,38.2 543.2,37 542.3,35.8 541.3,34.7 540.2,33.6 539,32.6 537.8,31.6 536.5,30.7 535.1,29.9 533.6,29.1 532,28.4 530.4,27.8 528.6,27.2 526.8,26.7 524.9,26.2 522.8,25.8 520.7,25.4 518.4,25.1 516,24.9 513.3,24.8 510.3,24.7 506,24.6 501.7,24.7 498.7,24.8 496,24.9 493.6,25.1 491.3,25.4 489.2,25.8 487.2,26.2 485.2,26.7 483.4,27.2 481.7,27.8 480,28.4 478.4,29.1 476.9,29.9 475.5,30.7 474.2,31.6 473,32.6 471.8,33.6 470.7,34.7 469.8,35.8 468.9,37 468,38.2 467.3,39.6 466.6,40.9 466.1,42.4 465.6,43.9 465.2,45.6 464.9,47.3z'),
        @(319, 'F1M563.8,92L563.8,17 572.3,17 572.3,27.2 572.5,27 573.8,25.8 575.1,24.7 576.5,23.6 578.1,22.6 579.7,21.7 581.4,20.9 583.2,20.2 585,19.5 587,18.9 589.1,18.4 591.3,18 593.6,17.6 596.1,17.4 598.8,17.2 601.9,17 606.3,17 610.7,17 613.8,17.2 616.5,17.4 619,17.6 621.3,18 623.5,18.4 625.6,18.9 627.6,19.5 629.5,20.2 631.2,20.9 632.9,21.7 634.5,22.6 636.1,23.6 637.5,24.7 638.9,25.8 640.1,27 641.3,28.2 642.4,29.6 643.4,31 644.4,32.5 645.2,34.1 645.9,35.7 646,35.7 636,35.7 635.2,34.7 634.3,33.6 633.4,32.6 632.3,31.6 631.3,30.7 630.1,29.9 628.9,29.1 627.6,28.4 626.3,27.8 624.8,27.2 623.3,26.7 621.7,26.2 620.1,25.8 618.3,25.4 616.5,25.1 614.5,24.9 612.3,24.8 609.8,24.7 606.3,24.6 602.8,24.7 600.3,24.8 598.1,24.9 596.1,25.1 594.3,25.4 592.5,25.8 590.9,26.2 589.3,26.7 587.8,27.2 586.4,27.8 585,28.4 583.7,29.1 582.5,29.9 581.3,30.7 580.3,31.6 579.2,32.6 578.3,33.6 577.4,34.7 576.6,35.7 576.6,35.7 576.6,35.8 575.9,37 575.2,38.2 574.6,39.6 574.1,40.9 573.6,42.4 573.2,43.9 572.9,45.6 572.6,47.3 572.4,49.2 572.3,51.4 572.3,54.5 572.3,92z'),
        @(594, 'F1M653.8,92L653.8,17 662.3,17 662.3,23.2 662.9,22.6 663.9,21.7 665,20.9 666.2,20.2 667.4,19.5 668.6,18.9 669.9,18.4 671.3,18 672.8,17.6 674.4,17.4 676.2,17.2 678.1,17 680.9,17 683.7,17 685.7,17.2 687.4,17.4 689,17.6 690.5,18 691.9,18.4 693.2,18.9 694.5,19.5 695.7,20.2 696.8,20.9 697.9,21.7 699,22.6 699.9,23.6 700.8,24.7 701.7,25.8 702.5,27 703.3,28.2 703.8,29.3 704.3,28.2 705.1,27 705.9,25.8 706.8,24.7 707.7,23.6 708.7,22.6 709.7,21.7 710.8,20.9 711.9,20.2 713.1,19.5 714.4,18.9 715.7,18.4 717.1,18 718.6,17.6 720.2,17.4 721.9,17.2 723.9,17 726.7,17 729.5,17 731.5,17.2 733.2,17.4 734.8,17.6 736.3,18 737.7,18.4 739,18.9 740.3,19.5 741.5,20.2 742.6,20.9 743.7,21.7 744.7,22.6 745.7,23.6 746.6,24.7 747.5,25.8 748.3,27 749,28.2 749.7,29.6 750.4,31 751,32.5 751.5,34.1 752,35.7 752.4,37.5 752.8,39.3 753.1,41.2 753.3,43.3 753.5,45.5 753.7,47.9 753.8,50.6 753.8,54.4 753.8,54.4 753.8,92 745.3,92 745.3,54.5 745.3,51.4 745.2,49.2 745.1,47.3 745,45.6 744.8,43.9 744.6,42.4 744.3,40.9 744.1,39.6 743.7,38.2 743.4,37 742.9,35.8 742.5,34.7 742,33.6 741.5,32.6 740.9,31.6 740.4,30.7 739.7,29.9 739.1,29.1 738.4,28.4 737.6,27.8 736.8,27.2 736,26.7 735.1,26.2 734.2,25.8 733.3,25.4 732.2,25.1 731.2,24.9 730,24.8 728.6,24.7 726.7,24.6 724.8,24.7 723.4,24.8 722.2,24.9 721.1,25.1 720.1,25.4 719.1,25.8 718.2,26.2 717.4,26.7 716.5,27.2 715.8,27.8 715,28.4 714.3,29.1 713.6,29.9 713,30.7 712.4,31.6 711.9,32.6 711.3,33.6 710.9,34.7 710.4,35.8 710,37 709.6,38.2 709.3,39.6 709,40.9 708.8,42.4 708.5,43.9 708.4,45.6 708.2,47.3 708.1,49.2 708.1,51.4 708.1,54.5 708.1,92 699.6,92 699.6,54.5 699.5,51.4 699.5,49.2 699.4,47.3 699.2,45.6 699.1,43.9 698.8,42.4 698.6,40.9 698.3,39.6 698,38.2 697.6,37 697.2,35.8 696.8,34.7 696.3,33.6 695.8,32.6 695.2,31.6 694.6,30.7 694,29.9 693.3,29.1 692.6,28.4 691.9,27.8 691.1,27.2 690.3,26.7 689.4,26.2 688.5,25.8 687.5,25.4 686.5,25.1 685.4,24.9 684.2,24.8 682.9,24.7 680.9,24.6 679,24.7 677.7,24.8 676.5,24.9 675.4,25.1 674.3,25.4 673.4,25.8 672.5,26.2 671.6,26.7 670.8,27.2 670,27.8 669.3,28.4 668.6,29.1 667.9,29.9 667.3,30.7 666.7,31.6 666.1,32.6 665.6,33.6 665.1,34.7 664.7,35.8 664.3,37 663.9,38.2 663.6,39.6 663.3,40.9 663,42.4 662.8,43.9 662.6,45.6 662.5,47.3 662.4,49.2 662.3,51.4 662.3,54.5 662.3,92z'),
        @(475, 'F1M811.6,84.3L815.9,84.3 818.9,84.2 821.6,84.1 824,83.8 826.3,83.6 828.4,83.2 830.5,82.8 832.4,82.3 834.2,81.8 836,81.2 837.6,80.6 839.2,79.9 840.7,79.1 842.1,78.3 843.4,77.4 844.6,76.4 845.8,75.4 846.9,74.3 847.9,73.2 848.8,72 849.4,71 859.2,71 859,71.5 858.2,73.3 857.4,74.9 856.4,76.5 855.3,78 854.1,79.4 852.8,80.8 851.4,82 849.9,83.2 848.3,84.3 846.6,85.4 844.8,86.4 842.9,87.2 840.9,88.1 838.8,88.8 836.6,89.5 834.3,90.1 831.9,90.6 829.3,91 826.5,91.4 823.6,91.6 820.4,91.8 816.8,92 811.6,92 806.4,92 802.8,91.8 799.6,91.6 796.7,91.4 793.9,91 791.3,90.6 788.9,90.1 786.6,89.5 784.4,88.8 782.3,88.1 780.3,87.2 778.4,86.4 776.6,85.4 774.9,84.3 773.3,83.2 771.8,82 770.4,80.8 769.1,79.4 767.9,78 766.8,76.5 765.9,74.9 765,73.3 764.2,71.5 763.5,69.7 762.9,67.8 762.4,65.7 762.1,63.5 761.8,61.1 761.7,58.4 761.6,56.1 761.6,56.1 761.6,54.5 761.7,50.6 761.8,47.9 762.1,45.5 762.4,43.3 762.9,41.2 763.5,39.3 764.2,37.5 765,35.7 765.9,34.1 766.8,32.5 767.9,31 769.1,29.6 770.4,28.2 771.8,27 773.3,25.8 774.9,24.7 776.6,23.6 778.4,22.6 780.3,21.7 782.3,20.9 784.4,20.2 786.6,19.5 788.9,18.9 791.3,18.4 793.9,18 796.7,17.6 799.6,17.4 802.8,17.2 806.4,17 811.6,17 816.8,17 820.4,17.2 823.6,17.4 826.5,17.6 829.3,18 831.9,18.4 834.3,18.9 836.6,19.5 838.8,20.2 840.9,20.9 842.9,21.7 844.8,22.6 846.6,23.6 848.3,24.7 849.9,25.8 851.4,27 852.8,28.2 854.1,29.6 855.3,31 856.4,32.5 857.4,34.1 858.2,35.7 859,37.5 859.7,39.3 860.3,41.2 860.8,43.3 861.1,45.5 861.4,47.9 861.6,50.6 861.6,54.5 861.6,56.1 770.1,56.1 770.1,57.6 770.3,59.7 770.5,61.7 770.8,63.4 771.2,65 771.7,66.6 772.2,68.1 772.9,69.4 773.6,70.8 774.5,72 775.4,73.2 776.3,74.3 777.4,75.4 778.6,76.4 779.8,77.4 781.1,78.3 782.5,79.1 784,79.9 785.6,80.6 787.3,81.2 789,81.8 790.8,82.3 792.8,82.8 794.8,83.2 796.9,83.6 799.2,83.8 801.6,84.1 804.3,84.2 807.3,84.3z M770.4,48.4L852.8,48.4 852.7,47.3 852.4,45.6 852,43.9 851.5,42.4 851,40.9 850.3,39.6 849.6,38.2 848.8,37 847.9,35.8 846.9,34.7 845.8,33.6 844.6,32.6 843.4,31.6 842.1,30.7 840.7,29.9 839.2,29.1 837.6,28.4 836,27.8 834.2,27.2 832.4,26.7 830.5,26.2 828.4,25.8 826.3,25.4 824,25.1 821.6,24.9 818.9,24.8 815.9,24.7 811.6,24.6 807.3,24.7 804.3,24.8 801.6,24.9 799.2,25.1 796.9,25.4 794.8,25.8 792.8,26.2 790.8,26.7 789,27.2 787.3,27.8 785.6,28.4 784,29.1 782.5,29.9 781.1,30.7 779.8,31.6 778.6,32.6 777.4,33.6 776.3,34.7 775.4,35.8 774.5,37 773.6,38.2 772.9,39.6 772.2,40.9 771.7,42.4 771.2,43.9 770.8,45.6 770.5,47.3z'),
        @(679, 'F1M919.4,50.7L919.4,50.7 924.6,50.7 928.2,50.8 931.4,50.9 934.3,51 937.1,51.2 939.7,51.5 942.1,51.7 944.4,52.1 946.6,52.4 948.7,52.8 950.7,53.3 952.6,53.8 954.4,54.3 956.1,54.9 957.7,55.5 959.2,56.2 960.6,56.9 961.9,57.6 963.1,58.4 964.2,59.2 965.2,60.1 966,61 966.8,61.9 967.5,63 968.1,64 968.6,65.2 968.9,66.4 969.2,67.7 969.4,69.2 969.4,71.3 969.4,73.5 969.2,75 968.9,76.3 968.6,77.5 968.1,78.6 967.5,79.7 966.8,80.7 966,81.7 965.2,82.6 964.2,83.5 963.1,84.3 961.9,85.1 960.6,85.8 959.2,86.5 957.7,87.2 956.1,87.8 954.4,88.4 952.6,88.9 950.7,89.4 948.7,89.8 946.6,90.2 944.4,90.6 942.1,90.9 939.7,91.2 937.1,91.5 934.3,91.6 931.4,91.8 928.2,91.9 924.6,92 919.4,92 914.2,92 910.6,91.9 907.4,91.8 904.5,91.6 901.7,91.5 899.1,91.2 896.7,90.9 894.4,90.6 892.2,90.2 890.1,89.8 888.1,89.4 886.2,88.9 884.4,88.4 882.7,87.8 881.1,87.2 879.6,86.5 878.2,85.8 876.9,85.1 875.7,84.3 874.6,83.5 873.7,82.6 872.8,81.7 872,80.7 871.3,79.7 870.7,78.6 870.2,77.5 869.9,76.3 869.6,75 869.5,73.5 869.4,71.3 869.5,69.2 869.6,67.7 869.7,67.2 878.7,67.2 878.6,67.4 878.3,68.2 878.1,69 877.9,70 877.9,71.3 877.9,72.7 878.1,73.6 878.3,74.5 878.6,75.2 879,75.9 879.5,76.6 880,77.2 880.7,77.8 881.4,78.4 882.3,79 883.2,79.5 884.1,80 885.2,80.4 886.4,80.9 887.6,81.3 888.9,81.7 890.3,82.1 891.8,82.4 893.4,82.7 895.1,83 896.8,83.2 898.6,83.5 900.6,83.7 902.6,83.9 904.7,84 907,84.1 909.4,84.2 912.1,84.3 915.1,84.3 919.4,84.3 923.7,84.3 926.7,84.3 929.4,84.2 931.8,84.1 934.1,84 936.2,83.9 938.3,83.7 940.2,83.5 942,83.2 943.8,83 945.4,82.7 947,82.4 948.5,82.1 949.9,81.7 951.2,81.3 952.4,80.9 953.6,80.4 954.7,80 955.7,79.5 956.6,79 957.4,78.4 958.1,77.8 958.8,77.2 959.3,76.6 959.8,75.9 960.2,75.2 960.5,74.5 960.7,73.6 960.9,72.7 960.9,71.3 960.9,70 960.7,69 960.5,68.2 960.2,67.4 960.1,67.2 959.8,66.7 959.3,66.1 958.8,65.4 958.1,64.8 957.4,64.2 956.6,63.7 955.7,63.2 954.7,62.7 953.6,62.2 952.4,61.8 951.2,61.4 949.9,61 948.5,60.6 947,60.3 945.4,60 943.8,59.7 942,59.4 940.2,59.2 938.3,59 936.2,58.8 934.1,58.7 931.8,58.5 929.4,58.4 926.7,58.4 923.7,58.3 919.4,58.3 919.4,58.3 914.2,58.3 910.6,58.2 907.4,58.1 904.5,58 901.7,57.8 899.1,57.5 896.7,57.3 894.4,56.9 892.2,56.6 890.1,56.2 888.1,55.7 886.2,55.2 884.4,54.7 882.7,54.1 881.1,53.5 879.6,52.8 878.2,52.1 876.9,51.4 875.7,50.6 874.6,49.8 873.7,48.9 872.8,48 872,47 871.3,46 870.7,45 870.2,43.8 869.9,42.6 869.6,41.3 869.5,39.8 869.4,37.7 869.5,35.5 869.6,34 869.9,32.7 870.2,31.5 870.7,30.4 871.3,29.3 872,28.3 872.8,27.3 873.7,26.4 874.6,25.5 875.7,24.7 876.9,23.9 878.2,23.2 879.6,22.5 881.1,21.8 882.7,21.2 884.4,20.6 886.2,20.1 888.1,19.6 890.1,19.2 892.2,18.8 894.4,18.4 896.7,18.1 899.1,17.8 901.7,17.5 904.5,17.3 907.4,17.2 910.6,17.1 914.2,17 919.4,17 924.6,17 928.2,17.1 931.4,17.2 934.3,17.3 937.1,17.5 939.7,17.8 942.1,18.1 944.4,18.4 946.6,18.8 948.7,19.2 950.7,19.6 952.6,20.1 954.4,20.6 956.1,21.2 957.7,21.8 959.2,22.5 960.6,23.2 961.9,23.9 963.1,24.7 964.2,25.5 965.2,26.4 966,27.3 966.8,28.3 967.5,29.3 968.1,30.4 968.6,31.5 968.9,32.7 969.2,34 969.4,35.5 969.4,37.7 969.4,39.8 969.2,41.3 969.1,41.8 960.1,41.8 960.2,41.5 960.5,40.8 960.7,39.9 960.9,39 960.9,37.7 960.9,36.3 960.7,35.4 960.5,34.5 960.2,33.8 959.8,33.1 959.3,32.4 958.8,31.7 958.1,31.1 957.4,30.6 956.6,30 955.7,29.5 954.7,29 953.6,28.5 952.4,28.1 951.2,27.7 949.9,27.3 948.5,26.9 947,26.6 945.4,26.3 943.8,26 942,25.8 940.2,25.5 938.3,25.3 936.2,25.1 934.1,25 931.8,24.9 929.4,24.8 926.7,24.7 923.7,24.7 919.4,24.6 915.1,24.7 912.1,24.7 909.4,24.8 907,24.9 904.7,25 902.6,25.1 900.6,25.3 898.6,25.5 896.8,25.8 895.1,26 893.4,26.3 891.8,26.6 890.3,26.9 888.9,27.3 887.6,27.7 886.4,28.1 885.2,28.5 884.1,29 883.2,29.5 882.3,30 881.4,30.6 880.7,31.1 880,31.7 879.5,32.4 879,33.1 878.6,33.8 878.3,34.5 878.1,35.4 877.9,36.3 877.9,37.7 877.9,39 878.1,39.9 878.3,40.8 878.6,41.5 878.7,41.8 879,42.3 879.5,42.9 880,43.6 880.7,44.2 881.4,44.7 882.3,45.3 883.2,45.8 884.1,46.3 885.2,46.8 886.4,47.2 887.6,47.6 888.9,48 890.3,48.4 891.8,48.7 893.4,49 895.1,49.3 896.8,49.6 898.6,49.8 900.6,50 902.6,50.2 904.7,50.3 907,50.5 909.4,50.5 912.1,50.6 915.1,50.7z'),
        @(363, 'F1M1017.2,92L1062.5,-8 1071.9,-8 1117.2,92 1107.9,92 1095.9,65.6 1038.5,65.6 1026.5,92z M1041.9,58L1092.5,58 1067.2,2.3z'),
        @(569, 'F1M1216.5,98.3L1216.5,80.4 1216.2,80.8 1214.8,82 1213.3,83.2 1211.7,84.3 1210,85.4 1208.2,86.4 1206.3,87.2 1204.3,88.1 1202.2,88.8 1200,89.5 1197.7,90.1 1195.3,90.6 1192.7,91 1189.9,91.4 1187,91.6 1183.8,91.8 1180.2,92 1175,92 1169.8,92 1166.2,91.8 1163,91.6 1160.1,91.4 1157.3,91 1154.7,90.6 1152.3,90.1 1150,89.5 1147.8,88.8 1145.7,88.1 1143.7,87.2 1141.8,86.4 1140,85.4 1138.3,84.3 1136.7,83.2 1135.2,82 1133.8,80.8 1132.5,79.4 1131.3,78 1130.2,76.5 1129.3,74.9 1128.4,73.3 1127.6,71.5 1126.9,69.7 1126.3,67.8 1125.8,65.7 1125.5,63.5 1125.2,61.1 1125.1,58.4 1125,54.5 1125.1,50.6 1125.2,47.9 1125.5,45.5 1125.8,43.3 1126.3,41.2 1126.9,39.3 1127.6,37.5 1128.4,35.7 1129.3,34.1 1130.2,32.5 1131.3,31 1132.5,29.6 1133.8,28.2 1135.2,27 1136.7,25.8 1138.3,24.7 1140,23.6 1141.8,22.6 1143.7,21.7 1145.7,20.9 1147.8,20.2 1150,19.5 1152.3,18.9 1154.7,18.4 1157.3,18 1160.1,17.6 1163,17.4 1166.2,17.2 1169.8,17 1175,17 1180.2,17 1183.8,17.2 1187,17.4 1189.9,17.6 1192.7,18 1195.3,18.4 1197.7,18.9 1200,19.5 1202.2,20.2 1204.3,20.9 1206.3,21.7 1208.2,22.6 1210,23.6 1211.7,24.7 1213.3,25.8 1214.8,27 1216.2,28.2 1216.5,28.6 1216.5,17 1225,17 1225,98.4 1225,98.4 1225,101 1224.8,102.8 1224.5,104.4 1224.2,105.9 1223.7,107.3 1223.1,108.6 1222.4,109.9 1221.6,111 1220.8,112.1 1219.8,113.2 1218.7,114.2 1217.5,115.2 1216.2,116.1 1214.8,117 1213.3,117.8 1211.7,118.5 1210,119.2 1208.2,119.9 1206.3,120.5 1204.3,121 1202.2,121.5 1200,122 1197.7,122.4 1195.3,122.7 1192.7,123 1189.9,123.3 1187,123.5 1183.8,123.6 1180.2,123.7 1175,123.7 1169.8,123.7 1166.2,123.6 1163,123.5 1160.1,123.3 1157.3,123 1154.7,122.7 1152.3,122.4 1150,122 1147.8,121.5 1145.7,121 1143.7,120.5 1141.8,119.9 1140,119.2 1138.3,118.5 1136.7,117.8 1135.2,117 1133.8,116.1 1132.5,115.2 1131.3,114.2 1130.2,113.2 1129.3,112.1 1128.4,111 1127.6,109.9 1126.9,108.6 1126.8,108.5 1137.6,108.5 1137.9,108.7 1138.8,109.4 1139.7,110.1 1140.8,110.7 1142,111.3 1143.2,111.9 1144.5,112.4 1145.9,112.9 1147.4,113.4 1149,113.8 1150.7,114.2 1152.4,114.5 1154.2,114.9 1156.2,115.1 1158.2,115.4 1160.3,115.6 1162.6,115.7 1165,115.9 1167.7,116 1170.7,116 1175,116 1179.3,116 1182.3,116 1185,115.9 1187.4,115.7 1189.7,115.6 1191.8,115.4 1193.9,115.1 1195.8,114.9 1197.6,114.5 1199.4,114.2 1201,113.8 1202.6,113.4 1204.1,112.9 1205.5,112.4 1206.8,111.9 1208,111.3 1209.2,110.7 1210.3,110.1 1211.3,109.4 1212.2,108.7 1213,108 1213.7,107.2 1214.4,106.4 1214.9,105.5 1215.4,104.6 1215.8,103.6 1216.1,102.6 1216.3,101.5 1216.5,100.2z M1216.5,54.5L1216.5,51.4 1216.3,49.2 1216.1,47.3 1215.8,45.6 1215.4,43.9 1214.9,42.4 1214.4,40.9 1213.7,39.6 1213,38.2 1212.2,37 1211.3,35.8 1210.3,34.7 1209.2,33.6 1208,32.6 1206.8,31.6 1205.5,30.7 1204.1,29.9 1202.6,29.1 1201,28.4 1199.4,27.8 1197.6,27.2 1195.8,26.7 1193.9,26.2 1191.8,25.8 1189.7,25.4 1187.4,25.1 1185,24.9 1182.3,24.8 1179.3,24.7 1175,24.6 1170.7,24.7 1167.7,24.8 1165,24.9 1162.6,25.1 1160.3,25.4 1158.2,25.8 1156.2,26.2 1154.2,26.7 1152.4,27.2 1150.7,27.8 1149,28.4 1147.4,29.1 1145.9,29.9 1144.5,30.7 1143.2,31.6 1142,32.6 1140.8,33.6 1139.7,34.7 1138.8,35.8 1137.9,37 1137,38.2 1136.3,39.6 1135.6,40.9 1135.1,42.4 1134.6,43.9 1134.2,45.6 1133.9,47.3 1133.7,49.2 1133.5,51.4 1133.5,54.5 1133.5,57.6 1133.7,59.7 1133.9,61.7 1134.2,63.4 1134.6,65 1135.1,66.6 1135.6,68.1 1136.3,69.4 1137,70.8 1137.9,72 1138.8,73.2 1139.7,74.3 1140.8,75.4 1142,76.4 1143.2,77.4 1144.5,78.3 1145.9,79.1 1147.4,79.9 1149,80.6 1150.7,81.2 1152.4,81.8 1154.2,82.3 1156.2,82.8 1158.2,83.2 1160.3,83.6 1162.6,83.8 1165,84.1 1167.7,84.2 1170.7,84.3 1175,84.3 1179.3,84.3 1182.3,84.2 1185,84.1 1187.4,83.8 1189.7,83.6 1191.8,83.2 1193.9,82.8 1195.8,82.3 1197.6,81.8 1199.4,81.2 1201,80.6 1202.6,79.9 1204.1,79.1 1205.5,78.3 1206.8,77.4 1208,76.4 1209.2,75.4 1210.3,74.3 1211.3,73.2 1212.2,72 1213,70.8 1213.7,69.4 1214.4,68.1 1214.9,66.6 1215.4,65 1215.8,63.4 1216.1,61.7 1216.3,59.7 1216.5,57.6z'),
        @(475, 'F1M1282.8,84.3L1287.1,84.3 1290.1,84.2 1292.8,84.1 1295.2,83.8 1297.5,83.6 1299.6,83.2 1301.7,82.8 1303.6,82.3 1305.4,81.8 1307.2,81.2 1308.8,80.6 1310.4,79.9 1311.9,79.1 1313.3,78.3 1314.6,77.4 1315.8,76.4 1317,75.4 1318.1,74.3 1319.1,73.2 1320,72 1320.6,71 1330.4,71 1330.2,71.5 1329.4,73.3 1328.6,74.9 1327.6,76.5 1326.5,78 1325.3,79.4 1324,80.8 1322.6,82 1321.1,83.2 1319.5,84.3 1317.8,85.4 1316,86.4 1314.1,87.2 1312.1,88.1 1310,88.8 1307.8,89.5 1305.5,90.1 1303.1,90.6 1300.5,91 1297.7,91.4 1294.8,91.6 1291.6,91.8 1288,92 1282.8,92 1277.6,92 1274,91.8 1270.8,91.6 1267.9,91.4 1265.1,91 1262.5,90.6 1260.1,90.1 1257.8,89.5 1255.6,88.8 1253.5,88.1 1251.5,87.2 1249.6,86.4 1247.8,85.4 1246.1,84.3 1244.5,83.2 1243,82 1241.6,80.8 1240.3,79.4 1239.1,78 1238,76.5 1237.1,74.9 1236.2,73.3 1235.4,71.5 1234.7,69.7 1234.1,67.8 1233.6,65.7 1233.3,63.5 1233,61.1 1232.9,58.4 1232.8,56.1 1232.8,56.1 1232.8,54.5 1232.9,50.6 1233,47.9 1233.3,45.5 1233.6,43.3 1234.1,41.2 1234.7,39.3 1235.4,37.5 1236.2,35.7 1237.1,34.1 1238,32.5 1239.1,31 1240.3,29.6 1241.6,28.2 1243,27 1244.5,25.8 1246.1,24.7 1247.8,23.6 1249.6,22.6 1251.5,21.7 1253.5,20.9 1255.6,20.2 1257.8,19.5 1260.1,18.9 1262.5,18.4 1265.1,18 1267.9,17.6 1270.8,17.4 1274,17.2 1277.6,17 1282.8,17 1288,17 1291.6,17.2 1294.8,17.4 1297.7,17.6 1300.5,18 1303.1,18.4 1305.5,18.9 1307.8,19.5 1310,20.2 1312.1,20.9 1314.1,21.7 1316,22.6 1317.8,23.6 1319.5,24.7 1321.1,25.8 1322.6,27 1324,28.2 1325.3,29.6 1326.5,31 1327.6,32.5 1328.6,34.1 1329.4,35.7 1330.2,37.5 1330.9,39.3 1331.5,41.2 1332,43.3 1332.3,45.5 1332.6,47.9 1332.8,50.6 1332.8,54.5 1332.8,56.1 1241.3,56.1 1241.3,57.6 1241.5,59.7 1241.7,61.7 1242,63.4 1242.4,65 1242.9,66.6 1243.4,68.1 1244.1,69.4 1244.8,70.8 1245.7,72 1246.6,73.2 1247.5,74.3 1248.6,75.4 1249.8,76.4 1251,77.4 1252.3,78.3 1253.7,79.1 1255.2,79.9 1256.8,80.6 1258.5,81.2 1260.2,81.8 1262,82.3 1264,82.8 1266,83.2 1268.1,83.6 1270.4,83.8 1272.8,84.1 1275.5,84.2 1278.5,84.3z M1241.6,48.4L1324,48.4 1323.9,47.3 1323.6,45.6 1323.2,43.9 1322.7,42.4 1322.2,40.9 1321.5,39.6 1320.8,38.2 1320,37 1319.1,35.8 1318.1,34.7 1317,33.6 1315.8,32.6 1314.6,31.6 1313.3,30.7 1311.9,29.9 1310.4,29.1 1308.8,28.4 1307.2,27.8 1305.4,27.2 1303.6,26.7 1301.7,26.2 1299.6,25.8 1297.5,25.4 1295.2,25.1 1292.8,24.9 1290.1,24.8 1287.1,24.7 1282.8,24.6 1278.5,24.7 1275.5,24.8 1272.8,24.9 1270.4,25.1 1268.1,25.4 1266,25.8 1264,26.2 1262,26.7 1260.2,27.2 1258.5,27.8 1256.8,28.4 1255.2,29.1 1253.7,29.9 1252.3,30.7 1251,31.6 1249.8,32.6 1248.6,33.6 1247.5,34.7 1246.6,35.8 1245.7,37 1244.8,38.2 1244.1,39.6 1243.4,40.9 1242.9,42.4 1242.4,43.9 1242,45.6 1241.7,47.3z'),
        @(460, 'F1M1340.6,92L1340.6,17 1349.1,17 1349.1,28.6 1349.4,28.2 1350.8,27 1352.3,25.8 1353.9,24.7 1355.6,23.6 1357.4,22.6 1359.3,21.7 1361.3,20.9 1363.4,20.2 1365.6,19.5 1367.9,18.9 1370.3,18.4 1372.9,18 1375.7,17.6 1378.6,17.4 1381.8,17.2 1385.4,17 1390.6,17 1395.8,17 1399.4,17.2 1402.6,17.4 1405.5,17.6 1408.3,18 1410.9,18.4 1413.3,18.9 1415.6,19.5 1417.8,20.2 1419.9,20.9 1421.9,21.7 1423.8,22.6 1425.6,23.6 1427.3,24.7 1428.9,25.8 1430.4,27 1431.8,28.2 1433.1,29.6 1434.3,31 1435.4,32.5 1436.4,34.1 1437.2,35.7 1438,37.5 1438.7,39.3 1439.3,41.2 1439.8,43.3 1440.1,45.5 1440.4,47.9 1440.6,50.6 1440.6,54.4 1440.6,54.4 1440.6,92 1432.1,92 1432.1,54.5 1432.1,51.4 1431.9,49.2 1431.7,47.3 1431.4,45.6 1431,43.9 1430.5,42.4 1430,40.9 1429.3,39.6 1428.6,38.2 1427.8,37 1426.9,35.8 1425.9,34.7 1424.8,33.6 1423.6,32.6 1422.4,31.6 1421.1,30.7 1419.7,29.9 1418.2,29.1 1416.6,28.4 1415,27.8 1413.2,27.2 1411.4,26.7 1409.5,26.2 1407.4,25.8 1405.3,25.4 1403,25.1 1400.6,24.9 1397.9,24.8 1394.9,24.7 1390.6,24.6 1386.3,24.7 1383.3,24.8 1380.6,24.9 1378.2,25.1 1375.9,25.4 1373.8,25.8 1371.8,26.2 1369.8,26.7 1368,27.2 1366.3,27.8 1364.6,28.4 1363,29.1 1361.5,29.9 1360.1,30.7 1358.8,31.6 1357.6,32.6 1356.4,33.6 1355.3,34.7 1354.4,35.8 1353.5,37 1352.6,38.2 1351.9,39.6 1351.2,40.9 1350.7,42.4 1350.2,43.9 1349.8,45.6 1349.5,47.3 1349.3,49.2 1349.1,51.4 1349.1,54.5 1349.1,92z'),
        @(461, 'F1M1470.4,69.6L1470.4,24.6 1448.4,24.6 1448.4,17 1470.4,17 1470.4,0 1478.9,0 1478.9,17 1528.4,17 1528.4,24.6 1478.9,24.6 1478.9,69.5 1478.9,71 1479,72.1 1479.2,73.1 1479.4,73.9 1479.7,74.7 1480.1,75.5 1480.5,76.2 1481,76.9 1481.5,77.6 1482.1,78.2 1482.4,78.5 1482.4,78.5 1482.8,78.8 1483.5,79.4 1484.3,79.9 1485.1,80.4 1486,80.9 1487,81.3 1488,81.7 1489.1,82.1 1490.3,82.5 1491.5,82.8 1492.8,83.1 1494.1,83.3 1495.6,83.6 1497,83.8 1498.6,84 1500.3,84.1 1502.1,84.2 1504,84.3 1506.3,84.3 1509.4,84.3 1512.6,84.3 1514.8,84.3 1516.7,84.2 1518.5,84.1 1520.2,84 1521.8,83.8 1523.3,83.6 1524.7,83.3 1526,83.1 1527.3,82.8 1528.5,82.5 1529.7,82.1 1530.8,81.7 1531.8,81.3 1532.8,80.9 1533.7,80.4 1534.5,79.9 1535.3,79.4 1536,78.8 1536.4,78.5 1547,78.5 1546.9,78.6 1546.4,79.7 1545.8,80.8 1545.1,81.8 1544.3,82.7 1543.5,83.6 1542.5,84.4 1541.5,85.3 1540.4,86 1539.3,86.7 1538,87.4 1536.7,88 1535.3,88.6 1533.8,89.1 1532.3,89.6 1530.6,90.1 1528.9,90.5 1527.1,90.8 1525.2,91.1 1523.2,91.4 1521.1,91.6 1518.8,91.8 1516.3,91.9 1513.4,92 1509.4,92 1505.4,92 1502.5,91.9 1500,91.8 1497.8,91.6 1495.6,91.4 1493.6,91.1 1491.7,90.8 1489.9,90.5 1488.2,90.1 1486.5,89.6 1485,89.1 1483.5,88.6 1482.1,88 1480.8,87.4 1479.5,86.7 1478.4,86 1477.3,85.3 1476.3,84.4 1475.3,83.6 1474.5,82.7 1473.7,81.8 1473,80.8 1472.4,79.7 1471.9,78.6 1471.8,78.5 1471.8,78.5 1471.4,77.5 1471.1,76.2 1470.8,74.9 1470.6,73.5 1470.4,71.8 1470.4,69.6z')
    ) }
    '플러그인 설치' = @{ W = 686.8; G = @(
        @(631, 'F1M3.9,-0.4L3.9,-8 103.9,-8 103.9,-0.4 83.9,-0.4 83.9,31.4 103.9,31.4 103.9,39 3.9,39 3.9,31.4 23.9,31.4 23.9,-0.4z M3.9,67.3L3.9,59.7 103.9,59.7 103.9,79.7 12.4,79.7 12.4,84.3 103.9,84.3 103.9,92 12.4,92 12.4,92 3.9,92 3.9,72 95.4,72 95.4,67.3z M32.4,31.4L75.4,31.4 75.4,-0.4 32.4,-0.4z M3.9,53.2L3.9,45.5 103.9,45.5 103.9,53.2z'),
        @(604, 'F1M111.7,-0.4L111.7,-8 184.7,-8 184.7,45.8 120.2,45.8 120.2,84.3 184.7,84.3 184.7,92 120.2,92 120.2,92 111.7,92 111.7,38.2 176.2,38.2 176.2,-0.4z M203.2,92L203.2,45.8 191.2,45.8 191.2,38.2 203.2,38.2 203.2,-8 211.7,-8 211.7,92z'),
        @(372, 'F1M219.5,-0.4L219.5,-8 319.5,-8 319.5,77.8 311,77.8 311,-0.4z M219.5,92L219.5,84.3 319.5,84.3 319.5,92z'),
        @(276, 'F1M384.6,47.5L355.1,47.5C347.4,47.5 340.9,44.8 335.5,39.3 330,33.9 327.3,27.4 327.3,19.8 327.3,12.1 330,5.6 335.5,0.2 340.9,-5.3 347.4,-8 355.1,-8L384.6,-8C392.2,-8 398.7,-5.3 404.2,0.2 409.6,5.6 412.3,12.1 412.3,19.8 412.3,27.4 409.6,33.9 404.2,39.3 398.7,44.8 392.2,47.5 384.6,47.5z M355.9,39.8L383.7,39.8C389.2,39.8 394,37.8 397.9,34 401.8,30.1 403.8,25.3 403.8,19.8 403.8,14.2 401.8,9.4 397.9,5.5 394,1.6 389.2,-0.4 383.7,-0.4L355.9,-0.4C350.4,-0.4 345.6,1.6 341.7,5.5 337.8,9.4 335.8,14.2 335.8,19.8 335.8,25.3 337.8,30.1 341.7,34 345.6,37.8 350.4,39.8 355.9,39.8z M327.3,92L327.3,54 335.8,54 335.8,84.3 427.3,84.3 427.3,92z M418.8,47.5L418.8,-8 427.3,-8 427.3,47.5z'),
        @(642, 'F1M475.1,61.6L475.1,54 575.1,54 575.1,76.8 483.6,76.8 483.6,84.3 575.1,84.3 575.1,92 483.6,92 483.6,92 475.1,92 475.1,69.2 566.6,69.2 566.6,61.6z M507.4,8.6L507.4,-8 515.9,-8 515.9,8.6 515.9,10.1 516.1,11.5 516.3,12.9 516.7,14.2 517.1,15.6 517.7,16.9 518.3,18.3 519.1,19.6 520,20.9 521,22.2 522.1,23.5 523.3,24.8 524.7,26.1 526.2,27.4 527.8,28.7 529.6,30 531.4,31.2 533.4,32.5 535.6,33.7 537.8,34.9 540.2,36.1 542.7,37.3 545.3,38.5 548.1,39.6 544.9,47.5 542,46.3 539.2,45 536.5,43.8 533.9,42.5 531.4,41.1 529.1,39.8 526.8,38.4 524.7,36.9 522.7,35.5 520.8,34 519,32.4 517.3,30.8 515.8,29.2 514.4,27.6 513.1,25.8 511.9,24.1 511.6,23.6 511.3,24.1 510.2,25.8 508.8,27.6 507.4,29.2 505.9,30.8 504.2,32.4 502.4,34 500.5,35.5 498.5,36.9 496.4,38.4 494.1,39.8 491.8,41.1 489.3,42.5 486.7,43.8 484,45 481.2,46.3 478.3,47.5 475.1,39.6 477.9,38.5 480.5,37.3 483,36.1 485.4,34.9 487.6,33.7 489.8,32.5 491.8,31.2 493.6,30 495.4,28.7 497,27.4 498.5,26.1 499.9,24.8 501.1,23.5 502.2,22.2 503.2,20.9 504.1,19.6 504.9,18.3 505.6,16.9 506.1,15.6 506.6,14.2 506.9,12.9 507.2,11.5 507.3,10.1z M566.6,47.5L566.6,23.6 554.6,23.6 554.6,15.9 566.6,15.9 566.6,-8 575.1,-8 575.1,47.5z'),
        @(502, 'F1M582.9,8.1L582.9,0.5 621.2,0.5 621.2,-8 629.7,-8 629.7,0.5 667.9,0.5 667.9,8.1 629.7,8.1 629.7,45.8 629.7,47.6 629.9,49.4 630.2,51.2 630.6,52.9 631.2,54.6 631.9,56.3 632.7,57.9 633.6,59.6 634.6,61.2 635.9,62.9 637.2,64.5 638.7,66.1 640.3,67.7 642.1,69.3 644,70.9 646.1,72.4 648.3,74 650.6,75.5 653.1,77 655.8,78.5 658.6,79.9 661.6,81.3 664.7,82.8 667.9,84.1 664.7,92 661.2,90.5 657.9,89 654.8,87.5 651.8,85.9 648.9,84.3 646.2,82.7 643.6,81 641.1,79.3 638.7,77.5 636.5,75.7 634.5,73.9 632.6,72 630.8,70.1 629.2,68.1 627.7,66.1 626.3,64 625.4,62.4 624.5,64 623.2,66.1 621.7,68.1 620,70.1 618.2,72 616.3,73.9 614.3,75.7 612.1,77.5 609.7,79.3 607.3,81 604.7,82.7 601.9,84.3 599,85.9 596,87.5 592.9,89 589.6,90.5 586.2,92 582.9,84.1 586.2,82.8 589.3,81.3 592.2,79.9 595,78.5 597.7,77 600.2,75.5 602.5,74 604.7,72.4 606.8,70.9 608.7,69.3 610.5,67.7 612.1,66.1 613.6,64.5 615,62.9 616.2,61.2 617.2,59.6 618.2,57.9 619,56.3 619.6,54.6 620.2,52.9 620.6,51.2 620.9,49.4 621.1,47.6 621.2,45.8 621.2,8.1z M674.4,92L674.4,-8 682.9,-8 682.9,92z')
    ) }
    '설치 중' = @{ W = 363.4; G = @(
        @(643, 'F1M3.9,61.6L3.9,54 103.9,54 103.9,76.8 12.4,76.8 12.4,84.3 103.9,84.3 103.9,92 12.4,92 12.4,92 3.9,92 3.9,69.2 95.4,69.2 95.4,61.6z M36.2,8.6L36.2,-8 44.7,-8 44.7,8.6 44.7,10.1 44.9,11.5 45.1,12.9 45.5,14.2 45.9,15.6 46.5,16.9 47.1,18.3 47.9,19.6 48.8,20.9 49.8,22.2 50.9,23.5 52.1,24.8 53.5,26.1 55,27.4 56.6,28.7 58.4,30 60.2,31.2 62.2,32.5 64.4,33.7 66.6,34.9 69,36.1 71.5,37.3 74.1,38.5 76.9,39.6 73.7,47.5 70.8,46.3 68,45 65.3,43.8 62.7,42.5 60.2,41.1 57.9,39.8 55.6,38.4 53.5,36.9 51.5,35.5 49.6,34 47.8,32.4 46.1,30.8 44.6,29.2 43.2,27.6 41.9,25.8 40.7,24.1 40.4,23.6 40.1,24.1 39,25.8 37.6,27.6 36.2,29.2 34.7,30.8 33,32.4 31.2,34 29.3,35.5 27.3,36.9 25.2,38.4 22.9,39.8 20.6,41.1 18.1,42.5 15.5,43.8 12.8,45 10,46.3 7.1,47.5 3.9,39.6 6.7,38.5 9.3,37.3 11.8,36.1 14.2,34.9 16.4,33.7 18.6,32.5 20.6,31.2 22.4,30 24.2,28.7 25.8,27.4 27.3,26.1 28.7,24.8 29.9,23.5 31,22.2 32,20.9 32.9,19.6 33.7,18.3 34.4,16.9 34.9,15.6 35.4,14.2 35.7,12.9 36,11.5 36.1,10.1z M95.4,47.5L95.4,23.6 83.4,23.6 83.4,15.9 95.4,15.9 95.4,-8 103.9,-8 103.9,47.5z'),
        @(502, 'F1M111.7,8.1L111.7,0.5 150,0.5 150,-8 158.5,-8 158.5,0.5 196.7,0.5 196.7,8.1 158.5,8.1 158.5,45.8 158.5,47.6 158.7,49.4 159,51.2 159.4,52.9 160,54.6 160.7,56.3 161.5,57.9 162.4,59.6 163.4,61.2 164.7,62.9 166,64.5 167.5,66.1 169.1,67.7 170.9,69.3 172.8,70.9 174.9,72.4 177.1,74 179.4,75.5 181.9,77 184.6,78.5 187.4,79.9 190.4,81.3 193.5,82.8 196.7,84.1 193.5,92 190,90.5 186.7,89 183.6,87.5 180.6,85.9 177.7,84.3 175,82.7 172.4,81 169.9,79.3 167.5,77.5 165.3,75.7 163.3,73.9 161.4,72 159.6,70.1 158,68.1 156.5,66.1 155.1,64 154.2,62.4 153.3,64 152,66.1 150.5,68.1 148.8,70.1 147,72 145.1,73.9 143.1,75.7 140.9,77.5 138.5,79.3 136.1,81 133.5,82.7 130.7,84.3 127.8,85.9 124.8,87.5 121.7,89 118.4,90.5 115,92 111.7,84.1 115,82.8 118.1,81.3 121,79.9 123.8,78.5 126.5,77 129,75.5 131.3,74 133.5,72.4 135.6,70.9 137.5,69.3 139.3,67.7 140.9,66.1 142.4,64.5 143.8,62.9 145,61.2 146,59.6 147,57.9 147.8,56.3 148.4,54.6 149,52.9 149.4,51.2 149.7,49.4 149.9,47.6 150,45.8 150,8.1z M203.2,92L203.2,-8 211.7,-8 211.7,92z'),
        @(440, 'F1M343.4,92L275.7,92C271.2,92 267.4,90.4 264.3,87.2 261.1,84.1 259.5,80.3 259.5,75.8 259.5,71.4 261.1,67.6 264.3,64.4 267.4,61.3 271.2,59.7 275.7,59.7L343.4,59.7C347.8,59.7 351.6,61.3 354.8,64.4 357.9,67.6 359.5,71.4 359.5,75.8 359.5,80.3 357.9,84.1 354.8,87.2 351.6,90.4 347.8,92 343.4,92z M259.5,-0.4L259.5,-8 359.5,-8 359.5,-0.4 313.8,-0.4 313.8,10.9 313.8,10.9 314.5,11.2 315.3,11.6 316.4,12 317.7,12.5 319.2,12.9 320.9,13.3 322.8,13.8 324.9,14.2 327.2,14.6 329.6,15 332.2,15.5 335,15.9 338,16.3 341.1,16.7 344.5,17.1 348,17.5 351.6,17.8 355.5,18.2 359.5,18.6 358.8,27 354.7,26.7 350.8,26.3 347.1,25.9 343.5,25.5 340.1,25.1 336.9,24.7 333.8,24.3 330.9,23.9 328.2,23.4 325.6,23 323.2,22.5 321,22.1 318.9,21.6 317,21.1 315.2,20.6 313.6,20 312.1,19.5 310.8,18.9 309.5,18.2 308.3,18.9 306.9,19.5 305.4,20 303.8,20.6 302,21.1 300.1,21.6 298,22.1 295.8,22.5 293.4,23 290.8,23.4 288.1,23.9 285.2,24.3 282.1,24.7 278.9,25.1 275.5,25.5 272,25.9 268.2,26.3 264.3,26.7 260.2,27 259.5,18.6 263.5,18.2 267.4,17.8 271.1,17.5 274.6,17.1 277.9,16.7 281,16.3 284,15.9 286.8,15.5 289.4,15 291.9,14.6 294.1,14.2 296.2,13.8 298.1,13.3 299.8,12.9 301.3,12.5 302.6,12 303.7,11.6 304.6,11.2 305.2,10.9 305.3,10.9 305.3,-0.4z M276.5,84.3L342.5,84.3C344.8,84.3 346.8,83.5 348.5,81.9 350.2,80.2 351,78.2 351,75.8 351,73.5 350.2,71.5 348.5,69.8 346.8,68.1 344.8,67.3 342.5,67.3L276.5,67.3C274.2,67.3 272.2,68.1 270.5,69.8 268.8,71.5 268,73.5 268,75.8 268,78.2 268.8,80.2 270.5,81.9 272.2,83.5 274.2,84.3 276.5,84.3z M259.5,41.2L259.5,33.5 359.5,33.5 359.5,41.2 313.8,41.2 313.8,53.2 305.3,53.2 305.3,41.2z')
    ) }
    '설치 완료' = @{ W = 471.2; G = @(
        @(643, 'F1M3.9,61.6L3.9,54 103.9,54 103.9,76.8 12.4,76.8 12.4,84.3 103.9,84.3 103.9,92 12.4,92 12.4,92 3.9,92 3.9,69.2 95.4,69.2 95.4,61.6z M36.2,8.6L36.2,-8 44.7,-8 44.7,8.6 44.7,10.1 44.9,11.5 45.1,12.9 45.5,14.2 45.9,15.6 46.5,16.9 47.1,18.3 47.9,19.6 48.8,20.9 49.8,22.2 50.9,23.5 52.1,24.8 53.5,26.1 55,27.4 56.6,28.7 58.4,30 60.2,31.2 62.2,32.5 64.4,33.7 66.6,34.9 69,36.1 71.5,37.3 74.1,38.5 76.9,39.6 73.7,47.5 70.8,46.3 68,45 65.3,43.8 62.7,42.5 60.2,41.1 57.9,39.8 55.6,38.4 53.5,36.9 51.5,35.5 49.6,34 47.8,32.4 46.1,30.8 44.6,29.2 43.2,27.6 41.9,25.8 40.7,24.1 40.4,23.6 40.1,24.1 39,25.8 37.6,27.6 36.2,29.2 34.7,30.8 33,32.4 31.2,34 29.3,35.5 27.3,36.9 25.2,38.4 22.9,39.8 20.6,41.1 18.1,42.5 15.5,43.8 12.8,45 10,46.3 7.1,47.5 3.9,39.6 6.7,38.5 9.3,37.3 11.8,36.1 14.2,34.9 16.4,33.7 18.6,32.5 20.6,31.2 22.4,30 24.2,28.7 25.8,27.4 27.3,26.1 28.7,24.8 29.9,23.5 31,22.2 32,20.9 32.9,19.6 33.7,18.3 34.4,16.9 34.9,15.6 35.4,14.2 35.7,12.9 36,11.5 36.1,10.1z M95.4,47.5L95.4,23.6 83.4,23.6 83.4,15.9 95.4,15.9 95.4,-8 103.9,-8 103.9,47.5z'),
        @(502, 'F1M111.7,8.1L111.7,0.5 150,0.5 150,-8 158.5,-8 158.5,0.5 196.7,0.5 196.7,8.1 158.5,8.1 158.5,45.8 158.5,47.6 158.7,49.4 159,51.2 159.4,52.9 160,54.6 160.7,56.3 161.5,57.9 162.4,59.6 163.4,61.2 164.7,62.9 166,64.5 167.5,66.1 169.1,67.7 170.9,69.3 172.8,70.9 174.9,72.4 177.1,74 179.4,75.5 181.9,77 184.6,78.5 187.4,79.9 190.4,81.3 193.5,82.8 196.7,84.1 193.5,92 190,90.5 186.7,89 183.6,87.5 180.6,85.9 177.7,84.3 175,82.7 172.4,81 169.9,79.3 167.5,77.5 165.3,75.7 163.3,73.9 161.4,72 159.6,70.1 158,68.1 156.5,66.1 155.1,64 154.2,62.4 153.3,64 152,66.1 150.5,68.1 148.8,70.1 147,72 145.1,73.9 143.1,75.7 140.9,77.5 138.5,79.3 136.1,81 133.5,82.7 130.7,84.3 127.8,85.9 124.8,87.5 121.7,89 118.4,90.5 115,92 111.7,84.1 115,82.8 118.1,81.3 121,79.9 123.8,78.5 126.5,77 129,75.5 131.3,74 133.5,72.4 135.6,70.9 137.5,69.3 139.3,67.7 140.9,66.1 142.4,64.5 143.8,62.9 145,61.2 146,59.6 147,57.9 147.8,56.3 148.4,54.6 149,52.9 149.4,51.2 149.7,49.4 149.9,47.6 150,45.8 150,8.1z M203.2,92L203.2,-8 211.7,-8 211.7,92z'),
        @(265, 'F1M315,27L277,27C272.2,27 268.1,25.3 264.7,21.9 261.2,18.5 259.5,14.4 259.5,9.5 259.5,4.7 261.2,0.6 264.7,-2.8 268.1,-6.3 272.2,-8 277,-8L315,-8C319.8,-8 323.9,-6.3 327.4,-2.8 330.8,0.6 332.5,4.7 332.5,9.5 332.5,14.4 330.8,18.5 327.4,21.9 323.9,25.3 319.8,27 315,27z M277.9,19.4L314.1,19.4C316.8,19.4 319.2,18.4 321.1,16.5 323,14.6 324,12.2 324,9.5 324,6.8 323,4.4 321.1,2.5 319.2,0.6 316.8,-0.4 314.1,-0.4L277.9,-0.4C275.2,-0.4 272.8,0.6 270.9,2.5 269,4.4 268,6.8 268,9.5 268,12.2 269,14.6 270.9,16.5 272.8,18.4 275.2,19.4 277.9,19.4z M259.5,92L259.5,59.7 268,59.7 268,84.3 359.5,84.3 359.5,92z M259.5,53.2L259.5,45.5 291.8,45.5 291.8,33.5 300.3,33.5 300.3,45.5 332.5,45.5 332.5,53.2z M339,53.2L339,-8 347.5,-8 347.5,18.8 359.5,18.8 359.5,26.4 347.5,26.4 347.5,53.2z'),
        @(714, 'F1M367.3,-0.4L367.3,-8 467.3,-8 467.3,32.7 375.8,32.7 375.8,58.2 467.3,58.2 467.3,65.8 367.3,65.8 367.3,25.1 458.8,25.1 458.8,-0.4z M367.3,92L367.3,84.3 395.1,84.3 395.1,72.3 403.6,72.3 403.6,84.3 431.1,84.3 431.1,72.3 439.6,72.3 439.6,84.3 467.3,84.3 467.3,92z')
    ) }
    '설치 실패' = @{ W = 471.2; G = @(
        @(643, 'F1M3.9,61.6L3.9,54 103.9,54 103.9,76.8 12.4,76.8 12.4,84.3 103.9,84.3 103.9,92 12.4,92 12.4,92 3.9,92 3.9,69.2 95.4,69.2 95.4,61.6z M36.2,8.6L36.2,-8 44.7,-8 44.7,8.6 44.7,10.1 44.9,11.5 45.1,12.9 45.5,14.2 45.9,15.6 46.5,16.9 47.1,18.3 47.9,19.6 48.8,20.9 49.8,22.2 50.9,23.5 52.1,24.8 53.5,26.1 55,27.4 56.6,28.7 58.4,30 60.2,31.2 62.2,32.5 64.4,33.7 66.6,34.9 69,36.1 71.5,37.3 74.1,38.5 76.9,39.6 73.7,47.5 70.8,46.3 68,45 65.3,43.8 62.7,42.5 60.2,41.1 57.9,39.8 55.6,38.4 53.5,36.9 51.5,35.5 49.6,34 47.8,32.4 46.1,30.8 44.6,29.2 43.2,27.6 41.9,25.8 40.7,24.1 40.4,23.6 40.1,24.1 39,25.8 37.6,27.6 36.2,29.2 34.7,30.8 33,32.4 31.2,34 29.3,35.5 27.3,36.9 25.2,38.4 22.9,39.8 20.6,41.1 18.1,42.5 15.5,43.8 12.8,45 10,46.3 7.1,47.5 3.9,39.6 6.7,38.5 9.3,37.3 11.8,36.1 14.2,34.9 16.4,33.7 18.6,32.5 20.6,31.2 22.4,30 24.2,28.7 25.8,27.4 27.3,26.1 28.7,24.8 29.9,23.5 31,22.2 32,20.9 32.9,19.6 33.7,18.3 34.4,16.9 34.9,15.6 35.4,14.2 35.7,12.9 36,11.5 36.1,10.1z M95.4,47.5L95.4,23.6 83.4,23.6 83.4,15.9 95.4,15.9 95.4,-8 103.9,-8 103.9,47.5z'),
        @(502, 'F1M111.7,8.1L111.7,0.5 150,0.5 150,-8 158.5,-8 158.5,0.5 196.7,0.5 196.7,8.1 158.5,8.1 158.5,45.8 158.5,47.6 158.7,49.4 159,51.2 159.4,52.9 160,54.6 160.7,56.3 161.5,57.9 162.4,59.6 163.4,61.2 164.7,62.9 166,64.5 167.5,66.1 169.1,67.7 170.9,69.3 172.8,70.9 174.9,72.4 177.1,74 179.4,75.5 181.9,77 184.6,78.5 187.4,79.9 190.4,81.3 193.5,82.8 196.7,84.1 193.5,92 190,90.5 186.7,89 183.6,87.5 180.6,85.9 177.7,84.3 175,82.7 172.4,81 169.9,79.3 167.5,77.5 165.3,75.7 163.3,73.9 161.4,72 159.6,70.1 158,68.1 156.5,66.1 155.1,64 154.2,62.4 153.3,64 152,66.1 150.5,68.1 148.8,70.1 147,72 145.1,73.9 143.1,75.7 140.9,77.5 138.5,79.3 136.1,81 133.5,82.7 130.7,84.3 127.8,85.9 124.8,87.5 121.7,89 118.4,90.5 115,92 111.7,84.1 115,82.8 118.1,81.3 121,79.9 123.8,78.5 126.5,77 129,75.5 131.3,74 133.5,72.4 135.6,70.9 137.5,69.3 139.3,67.7 140.9,66.1 142.4,64.5 143.8,62.9 145,61.2 146,59.6 147,57.9 147.8,56.3 148.4,54.6 149,52.9 149.4,51.2 149.7,49.4 149.9,47.6 150,45.8 150,8.1z M203.2,92L203.2,-8 211.7,-8 211.7,92z'),
        @(642, 'F1M259.5,61.6L259.5,54 359.5,54 359.5,76.8 268,76.8 268,84.3 359.5,84.3 359.5,92 268,92 268,92 259.5,92 259.5,69.2 351,69.2 351,61.6z M297.8,8.6L297.8,-8 306.3,-8 306.3,8.6 306.3,10 306.5,11.4 306.8,12.7 307.2,14 307.7,15.3 308.3,16.6 309.1,18 310,19.3 311,20.6 312.2,21.9 313.6,23.2 315,24.6 316.7,25.9 318.4,27.2 320.4,28.5 322.5,29.8 324.7,31 327.1,32.3 329.6,33.5 332.3,34.7 335.1,35.9 338.1,37.1 341.2,38.3 344.5,39.4 341.8,47.5 338.3,46.3 335,45.1 331.9,43.8 328.9,42.5 326,41.2 323.2,39.9 320.6,38.5 318.1,37.1 315.8,35.6 313.6,34.1 311.5,32.6 309.5,31 307.7,29.4 306.1,27.8 304.5,26.1 303.2,24.3 302,22.7 300.9,24.3 299.5,26.1 297.9,27.8 296.3,29.4 294.5,31 292.5,32.6 290.4,34.1 288.2,35.6 285.9,37.1 283.4,38.5 280.8,39.9 278,41.2 275.2,42.5 272.1,43.8 269,45.1 265.7,46.3 262.2,47.5 259.5,39.4 262.8,38.3 265.9,37.1 268.9,35.9 271.7,34.7 274.4,33.5 276.9,32.3 279.3,31 281.6,29.8 283.6,28.5 285.6,27.2 287.3,25.9 289,24.6 290.5,23.2 291.8,21.9 293,20.6 294,19.3 294.9,18 295.7,16.6 296.3,15.3 296.8,14 297.2,12.7 297.5,11.4 297.7,10z M351,47.5L351,-8 359.5,-8 359.5,47.5z'),
        @(443, 'F1M367.3,-0.4L367.3,-8 431.8,-8 431.8,-0.4 418.9,-0.4 418.9,84.3 431.8,84.3 431.8,92 367.3,92 367.3,84.3 380.2,84.3 380.2,-0.4z M388.7,84.3L410.4,84.3 410.4,-0.4 388.7,-0.4z M438.3,92L438.3,-8 446.8,-8 446.8,38.2 458.8,38.2 458.8,-8 467.3,-8 467.3,92 458.8,92 458.8,45.8 446.8,45.8 446.8,92z')
    ) }
    '확인 필요' = @{ W = 471.2; G = @(
        @(265, 'F1M59.7,27L21.1,27C18.2,27 15.7,26 13.6,23.9 11.5,21.8 10.5,19.3 10.5,16.4 10.5,13.5 11.5,10.9 13.6,8.8 15.7,6.8 18.2,5.7 21.1,5.7L59.7,5.7C62.6,5.7 65.1,6.8 67.2,8.8 69.3,10.9 70.3,13.5 70.3,16.4 70.3,19.3 69.3,21.8 67.2,23.9 65.1,26 62.6,27 59.7,27z M3.9,67.3L3.9,59.7 103.9,59.7 103.9,92 95.4,92 95.4,67.3z M3.9,53.2L3.9,45.5 36.2,45.5 36.2,33.5 44.7,33.5 44.7,45.5 76.9,45.5 76.9,53.2z M83.4,53.2L83.4,-8 91.9,-8 91.9,18.8 103.9,18.8 103.9,26.4 91.9,26.4 91.9,53.2z M3.9,3.4L3.9,-4.3 36.2,-4.3 36.2,-8 44.7,-8 44.7,-4.3 76.9,-4.3 76.9,3.4z M22,19.4L58.8,19.4C59.7,19.4 60.4,19.1 61,18.5 61.5,17.9 61.8,17.2 61.8,16.3 61.8,15.5 61.5,14.8 61,14.2 60.4,13.6 59.7,13.3 58.8,13.3L22,13.3C21.1,13.3 20.4,13.6 19.9,14.2 19.3,14.8 19,15.5 19,16.3 19,17.2 19.3,17.9 19.9,18.5 20.4,19.1 21.1,19.4 22,19.4z'),
        @(276, 'F1M169,47.5L139.5,47.5C131.8,47.5 125.3,44.8 119.9,39.3 114.4,33.9 111.7,27.4 111.7,19.8 111.7,12.1 114.4,5.6 119.9,0.2 125.3,-5.3 131.8,-8 139.5,-8L169,-8C176.6,-8 183.1,-5.3 188.6,0.2 194,5.6 196.7,12.1 196.7,19.8 196.7,27.4 194,33.9 188.6,39.3 183.1,44.8 176.6,47.5 169,47.5z M140.3,39.8L168.1,39.8C173.6,39.8 178.4,37.8 182.3,34 186.2,30.1 188.2,25.3 188.2,19.8 188.2,14.2 186.2,9.4 182.3,5.5 178.4,1.6 173.6,-0.4 168.1,-0.4L140.3,-0.4C134.8,-0.4 130,1.6 126.1,5.5 122.2,9.4 120.2,14.2 120.2,19.8 120.2,25.3 122.2,30.1 126.1,34 130,37.8 134.8,39.8 140.3,39.8z M111.7,92L111.7,54 120.2,54 120.2,84.3 211.7,84.3 211.7,92z M203.2,47.5L203.2,-8 211.7,-8 211.7,47.5z'),
        @(642, 'F1M259.5,-0.4L259.5,-8 344.5,-8 344.5,-0.4 327.5,-0.4 327.5,39.8 344.5,39.8 344.5,47.5 259.5,47.5 259.5,39.8 276.5,39.8 276.5,-0.4z M259.5,61.6L259.5,54 359.5,54 359.5,76.8 268,76.8 268,84.3 359.5,84.3 359.5,92 268,92 268,92 259.5,92 259.5,69.2 351,69.2 351,61.6z M285,39.8L319,39.8 319,-0.4 285,-0.4z M351,47.5L351,-8 359.5,-8 359.5,47.5z'),
        @(285, 'F1M430.4,65.8L404.2,65.8C394,65.8 385.3,62.2 378.1,55 370.9,47.8 367.3,39.1 367.3,28.9 367.3,18.7 370.9,10 378.1,2.8 385.3,-4.4 394,-8 404.2,-8L430.4,-8C440.6,-8 449.3,-4.4 456.5,2.8 463.7,10 467.3,18.7 467.3,28.9 467.3,39.1 463.7,47.8 456.5,55 449.3,62.2 440.6,65.8 430.4,65.8z M405.1,58.2L429.5,58.2C437.6,58.2 444.6,55.4 450.2,49.6 456,44 458.8,37.1 458.8,29 458.8,20.9 456,13.9 450.2,8.2 444.6,2.5 437.6,-0.4 429.5,-0.4L405.1,-0.4C397,-0.4 390,2.5 384.4,8.2 378.6,13.9 375.8,20.9 375.8,29 375.8,37.1 378.6,44 384.4,49.6 390,55.4 397,58.2 405.1,58.2z M367.3,92L367.3,84.3 395.1,84.3 395.1,72.3 403.6,72.3 403.6,84.3 431.1,84.3 431.1,72.3 439.6,72.3 439.6,84.3 467.3,84.3 467.3,92z')
    ) }
    'Install Plugins' = @{ W = 1090.3; G = @(
        @(218, 'F1M3.9,92L3.9,-8 12.4,-8 12.4,92z'),
        @(460, 'F1M20.2,92L20.2,17 28.7,17 28.7,28.6 29,28.2 30.4,27 31.9,25.8 33.5,24.7 35.2,23.6 37,22.6 38.9,21.7 40.9,20.9 43,20.2 45.2,19.5 47.5,18.9 49.9,18.4 52.5,18 55.3,17.6 58.2,17.4 61.4,17.2 65,17 70.2,17 75.4,17 79,17.2 82.2,17.4 85.1,17.6 87.9,18 90.5,18.4 92.9,18.9 95.2,19.5 97.4,20.2 99.5,20.9 101.5,21.7 103.4,22.6 105.2,23.6 106.9,24.7 108.5,25.8 110,27 111.4,28.2 112.7,29.6 113.9,31 115,32.5 116,34.1 116.8,35.7 117.6,37.5 118.3,39.3 118.9,41.2 119.4,43.3 119.7,45.5 120,47.9 120.2,50.6 120.2,54.4 120.2,54.4 120.2,92 111.7,92 111.7,54.5 111.7,51.4 111.5,49.2 111.3,47.3 111,45.6 110.6,43.9 110.1,42.4 109.6,40.9 108.9,39.6 108.2,38.2 107.4,37 106.5,35.8 105.5,34.7 104.4,33.6 103.2,32.6 102,31.6 100.7,30.7 99.3,29.9 97.8,29.1 96.2,28.4 94.6,27.8 92.8,27.2 91,26.7 89.1,26.2 87,25.8 84.9,25.4 82.6,25.1 80.2,24.9 77.5,24.8 74.5,24.7 70.2,24.6 65.9,24.7 62.9,24.8 60.2,24.9 57.8,25.1 55.5,25.4 53.4,25.8 51.4,26.2 49.4,26.7 47.6,27.2 45.9,27.8 44.2,28.4 42.6,29.1 41.1,29.9 39.7,30.7 38.4,31.6 37.2,32.6 36,33.6 34.9,34.7 34,35.8 33.1,37 32.2,38.2 31.5,39.6 30.8,40.9 30.3,42.4 29.8,43.9 29.4,45.6 29.1,47.3 28.9,49.2 28.7,51.4 28.7,54.5 28.7,92z'),
        @(679, 'F1M178,50.7L178,50.7 183.2,50.7 186.8,50.8 190,50.9 192.9,51 195.7,51.2 198.3,51.5 200.7,51.7 203,52.1 205.2,52.4 207.3,52.8 209.3,53.3 211.2,53.8 213,54.3 214.7,54.9 216.3,55.5 217.8,56.2 219.2,56.9 220.5,57.6 221.7,58.4 222.8,59.2 223.8,60.1 224.6,61 225.4,61.9 226.1,63 226.7,64 227.2,65.2 227.5,66.4 227.8,67.7 228,69.2 228,71.3 228,73.5 227.8,75 227.5,76.3 227.2,77.5 226.7,78.6 226.1,79.7 225.4,80.7 224.6,81.7 223.8,82.6 222.8,83.5 221.7,84.3 220.5,85.1 219.2,85.8 217.8,86.5 216.3,87.2 214.7,87.8 213,88.4 211.2,88.9 209.3,89.4 207.3,89.8 205.2,90.2 203,90.6 200.7,90.9 198.3,91.2 195.7,91.5 192.9,91.6 190,91.8 186.8,91.9 183.2,92 178,92 172.8,92 169.2,91.9 166,91.8 163.1,91.6 160.3,91.5 157.7,91.2 155.3,90.9 153,90.6 150.8,90.2 148.7,89.8 146.7,89.4 144.8,88.9 143,88.4 141.3,87.8 139.7,87.2 138.2,86.5 136.8,85.8 135.5,85.1 134.3,84.3 133.2,83.5 132.3,82.6 131.4,81.7 130.6,80.7 129.9,79.7 129.3,78.6 128.8,77.5 128.5,76.3 128.2,75 128.1,73.5 128,71.3 128.1,69.2 128.2,67.7 128.3,67.2 137.3,67.2 137.2,67.4 136.9,68.2 136.7,69 136.5,70 136.5,71.3 136.5,72.7 136.7,73.6 136.9,74.5 137.2,75.2 137.6,75.9 138.1,76.6 138.6,77.2 139.3,77.8 140,78.4 140.9,79 141.8,79.5 142.7,80 143.8,80.4 145,80.9 146.2,81.3 147.5,81.7 148.9,82.1 150.4,82.4 152,82.7 153.7,83 155.4,83.2 157.2,83.5 159.2,83.7 161.2,83.9 163.3,84 165.6,84.1 168,84.2 170.7,84.3 173.7,84.3 178,84.3 182.3,84.3 185.3,84.3 188,84.2 190.4,84.1 192.7,84 194.8,83.9 196.9,83.7 198.8,83.5 200.6,83.2 202.4,83 204,82.7 205.6,82.4 207.1,82.1 208.5,81.7 209.8,81.3 211,80.9 212.2,80.4 213.3,80 214.3,79.5 215.2,79 216,78.4 216.7,77.8 217.4,77.2 217.9,76.6 218.4,75.9 218.8,75.2 219.1,74.5 219.3,73.6 219.5,72.7 219.5,71.3 219.5,70 219.3,69 219.1,68.2 218.8,67.4 218.7,67.2 218.4,66.7 217.9,66.1 217.4,65.4 216.7,64.8 216,64.2 215.2,63.7 214.3,63.2 213.3,62.7 212.2,62.2 211,61.8 209.8,61.4 208.5,61 207.1,60.6 205.6,60.3 204,60 202.4,59.7 200.6,59.4 198.8,59.2 196.9,59 194.8,58.8 192.7,58.7 190.4,58.5 188,58.4 185.3,58.4 182.3,58.3 178,58.3 178,58.3 172.8,58.3 169.2,58.2 166,58.1 163.1,58 160.3,57.8 157.7,57.5 155.3,57.3 153,56.9 150.8,56.6 148.7,56.2 146.7,55.7 144.8,55.2 143,54.7 141.3,54.1 139.7,53.5 138.2,52.8 136.8,52.1 135.5,51.4 134.3,50.6 133.2,49.8 132.3,48.9 131.4,48 130.6,47 129.9,46 129.3,45 128.8,43.8 128.5,42.6 128.2,41.3 128.1,39.8 128,37.7 128.1,35.5 128.2,34 128.5,32.7 128.8,31.5 129.3,30.4 129.9,29.3 130.6,28.3 131.4,27.3 132.3,26.4 133.2,25.5 134.3,24.7 135.5,23.9 136.8,23.2 138.2,22.5 139.7,21.8 141.3,21.2 143,20.6 144.8,20.1 146.7,19.6 148.7,19.2 150.8,18.8 153,18.4 155.3,18.1 157.7,17.8 160.3,17.5 163.1,17.3 166,17.2 169.2,17.1 172.8,17 178,17 183.2,17 186.8,17.1 190,17.2 192.9,17.3 195.7,17.5 198.3,17.8 200.7,18.1 203,18.4 205.2,18.8 207.3,19.2 209.3,19.6 211.2,20.1 213,20.6 214.7,21.2 216.3,21.8 217.8,22.5 219.2,23.2 220.5,23.9 221.7,24.7 222.8,25.5 223.8,26.4 224.6,27.3 225.4,28.3 226.1,29.3 226.7,30.4 227.2,31.5 227.5,32.7 227.8,34 228,35.5 228,37.7 228,39.8 227.8,41.3 227.7,41.8 218.7,41.8 218.8,41.5 219.1,40.8 219.3,39.9 219.5,39 219.5,37.7 219.5,36.3 219.3,35.4 219.1,34.5 218.8,33.8 218.4,33.1 217.9,32.4 217.4,31.7 216.7,31.1 216,30.6 215.2,30 214.3,29.5 213.3,29 212.2,28.5 211,28.1 209.8,27.7 208.5,27.3 207.1,26.9 205.6,26.6 204,26.3 202.4,26 200.6,25.8 198.8,25.5 196.9,25.3 194.8,25.1 192.7,25 190.4,24.9 188,24.8 185.3,24.7 182.3,24.7 178,24.6 173.7,24.7 170.7,24.7 168,24.8 165.6,24.9 163.3,25 161.2,25.1 159.2,25.3 157.2,25.5 155.4,25.8 153.7,26 152,26.3 150.4,26.6 148.9,26.9 147.5,27.3 146.2,27.7 145,28.1 143.8,28.5 142.7,29 141.8,29.5 140.9,30 140,30.6 139.3,31.1 138.6,31.7 138.1,32.4 137.6,33.1 137.2,33.8 136.9,34.5 136.7,35.4 136.5,36.3 136.5,37.7 136.5,39 136.7,39.9 136.9,40.8 137.2,41.5 137.3,41.8 137.6,42.3 138.1,42.9 138.6,43.6 139.3,44.2 140,44.7 140.9,45.3 141.8,45.8 142.7,46.3 143.8,46.8 145,47.2 146.2,47.6 147.5,48 148.9,48.4 150.4,48.7 152,49 153.7,49.3 155.4,49.6 157.2,49.8 159.2,50 161.2,50.2 163.3,50.3 165.6,50.5 168,50.5 170.7,50.6 173.7,50.7z'),
        @(461, 'F1M257.8,69.6L257.8,24.6 235.8,24.6 235.8,17 257.8,17 257.8,0 266.3,0 266.3,17 315.8,17 315.8,24.6 266.3,24.6 266.3,69.5 266.3,71 266.4,72.1 266.6,73.1 266.8,73.9 267.1,74.7 267.5,75.5 267.9,76.2 268.4,76.9 268.9,77.6 269.5,78.2 269.8,78.5 269.8,78.5 270.2,78.8 270.9,79.4 271.7,79.9 272.5,80.4 273.4,80.9 274.4,81.3 275.4,81.7 276.5,82.1 277.7,82.5 278.9,82.8 280.2,83.1 281.5,83.3 283,83.6 284.4,83.8 286,84 287.7,84.1 289.5,84.2 291.4,84.3 293.7,84.3 296.8,84.3 300,84.3 302.2,84.3 304.1,84.2 305.9,84.1 307.6,84 309.2,83.8 310.7,83.6 312.1,83.3 313.4,83.1 314.7,82.8 315.9,82.5 317.1,82.1 318.2,81.7 319.2,81.3 320.2,80.9 321.1,80.4 321.9,79.9 322.7,79.4 323.4,78.8 323.8,78.5 334.4,78.5 334.3,78.6 333.8,79.7 333.2,80.8 332.5,81.8 331.7,82.7 330.9,83.6 329.9,84.4 328.9,85.3 327.8,86 326.7,86.7 325.4,87.4 324.1,88 322.7,88.6 321.2,89.1 319.7,89.6 318,90.1 316.3,90.5 314.5,90.8 312.6,91.1 310.6,91.4 308.5,91.6 306.2,91.8 303.7,91.9 300.8,92 296.8,92 292.8,92 289.9,91.9 287.4,91.8 285.2,91.6 283,91.4 281,91.1 279.1,90.8 277.3,90.5 275.6,90.1 273.9,89.6 272.4,89.1 270.9,88.6 269.5,88 268.2,87.4 266.9,86.7 265.8,86 264.7,85.3 263.7,84.4 262.7,83.6 261.9,82.7 261.1,81.8 260.4,80.8 259.8,79.7 259.3,78.6 259.2,78.5 259.2,78.5 258.8,77.5 258.5,76.2 258.2,74.9 258,73.5 257.8,71.8 257.8,69.6z'),
        @(500, 'F1M354.4,38L344.6,38 344.8,37.5 345.6,35.7 346.5,34.1 347.4,32.5 348.5,31 349.7,29.6 351,28.2 352.4,27 353.9,25.8 355.5,24.7 357.2,23.6 359,22.6 360.9,21.7 362.9,20.9 365,20.2 367.2,19.5 369.5,18.9 371.9,18.4 374.5,18 377.3,17.6 380.2,17.4 383.4,17.2 387,17 392.2,17 397.4,17 401,17.2 404.2,17.4 407.1,17.6 409.9,18 412.5,18.4 414.9,18.9 417.2,19.5 419.4,20.2 421.5,20.9 423.5,21.7 425.4,22.6 427.2,23.6 428.9,24.7 430.5,25.8 432,27 433.4,28.2 434.7,29.6 435.9,31 437,32.5 438,34.1 438.8,35.7 439.6,37.5 440.3,39.3 440.9,41.2 441.4,43.3 441.7,45.5 441.9,47 442.2,47 442.2,92 433.7,92 433.7,85.3 433.4,85.5 432,86.2 430.5,86.9 428.9,87.6 427.2,88.2 425.4,88.7 423.5,89.2 421.5,89.7 419.4,90.1 417.2,90.5 414.9,90.9 412.5,91.2 409.9,91.4 407.1,91.6 404.2,91.8 401,91.9 397.4,92 392.2,92 387,92 383.4,91.9 380.2,91.8 377.3,91.6 374.5,91.4 371.9,91.2 369.5,90.9 367.2,90.5 365,90.1 362.9,89.7 360.9,89.2 359,88.7 357.2,88.2 355.5,87.6 353.9,86.9 352.4,86.2 351,85.5 349.7,84.7 348.5,83.9 347.4,83 346.5,82.1 345.6,81.1 344.8,80.1 344.1,79.1 343.5,77.9 343,76.7 342.7,75.5 342.4,74.1 342.3,72.5 342.2,70.2 342.3,68 342.4,66.4 342.7,65 343,63.7 343.5,62.6 344.1,61.4 344.8,60.4 345.6,59.4 346.5,58.4 347.4,57.5 348.5,56.6 349.7,55.8 351,55 352.4,54.3 353.9,53.6 355.5,52.9 357.2,52.3 359,51.8 360.9,51.2 362.9,50.8 365,50.3 367.2,50 369.5,49.6 371.9,49.3 374.5,49.1 377.3,48.9 380.2,48.7 383.4,48.6 387,48.5 392.2,48.5 397.4,48.5 401,48.6 404.2,48.7 407.1,48.9 409.9,49.1 412.5,49.3 414.9,49.6 417.2,50 419.4,50.3 421.5,50.8 423.5,51.2 425.4,51.8 427.2,52.3 428.9,52.9 430.5,53.6 432,54.3 433.4,55 433.7,55.2 433.7,47.1 433.3,47.1 433,45.6 432.6,43.9 432.1,42.4 431.6,40.9 430.9,39.6 430.2,38.2 429.4,37 428.5,35.8 427.5,34.7 426.4,33.6 425.2,32.6 424,31.6 422.7,30.7 421.3,29.9 419.8,29.1 418.2,28.4 416.6,27.8 414.8,27.2 413,26.7 411.1,26.2 409,25.8 406.9,25.4 404.6,25.1 402.2,24.9 399.5,24.8 396.5,24.7 392.2,24.6 387.9,24.7 384.9,24.8 382.2,24.9 379.8,25.1 377.5,25.4 375.4,25.8 373.4,26.2 371.4,26.7 369.6,27.2 367.9,27.8 366.2,28.4 364.6,29.1 363.1,29.9 361.7,30.7 360.4,31.6 359.2,32.6 358,33.6 356.9,34.7 356,35.8 355.1,37z M433.7,71.7L433.7,70.2 433.7,68.8 433.5,67.8 433.3,66.9 433,66 432.6,65.3 432.1,64.5 431.6,63.8 430.9,63.2 430.2,62.6 429.4,62 428.5,61.4 427.5,60.9 426.4,60.4 425.2,59.9 424,59.4 422.7,59 421.3,58.6 419.8,58.3 418.2,57.9 416.6,57.6 414.8,57.3 413,57.1 411.1,56.9 409,56.7 406.9,56.5 404.6,56.4 402.2,56.3 399.5,56.2 396.5,56.2 392.2,56.1 387.9,56.2 384.9,56.2 382.2,56.3 379.8,56.4 377.5,56.5 375.4,56.7 373.4,56.9 371.4,57.1 369.6,57.3 367.9,57.6 366.2,57.9 364.6,58.3 363.1,58.6 361.7,59 360.4,59.4 359.2,59.9 358,60.4 356.9,60.9 356,61.4 355.1,62 354.2,62.6 353.5,63.2 352.8,63.8 352.3,64.5 351.8,65.3 351.4,66 351.1,66.9 350.9,67.8 350.7,68.8 350.7,70.2 350.7,71.7 350.9,72.7 351.1,73.6 351.4,74.5 351.8,75.2 352.3,76 352.8,76.6 353.5,77.3 354.2,77.9 355.1,78.5 356,79.1 356.9,79.6 358,80.1 359.2,80.6 360.4,81 361.7,81.5 363.1,81.9 364.6,82.2 366.2,82.6 367.9,82.9 369.6,83.1 371.4,83.4 373.4,83.6 375.4,83.8 377.5,84 379.8,84.1 382.2,84.2 384.9,84.3 387.9,84.3 392.2,84.3 396.5,84.3 399.5,84.3 402.2,84.2 404.6,84.1 406.9,84 409,83.8 411.1,83.6 413,83.4 414.8,83.1 416.6,82.9 418.2,82.6 419.8,82.2 421.3,81.9 422.7,81.5 424,81 425.2,80.6 426.4,80.1 427.5,79.6 428.5,79.1 429.4,78.5 430.2,77.9 430.9,77.3 431.6,76.6 432.1,76 432.6,75.2 433,74.5 433.3,73.6 433.5,72.7z'),
        @(217, 'F1M450,92L450,-8 458.5,-8 458.5,92z'),
        @(217, 'F1M466.3,92L466.3,-8 474.8,-8 474.8,92z'),
        @(376, 'F1M522.6,92L522.6,-8 572.7,-8 572.7,-8 577.8,-8 581.4,-7.9 584.6,-7.8 587.5,-7.6 590.3,-7.3 592.9,-7 595.3,-6.6 597.6,-6.2 599.8,-5.8 601.9,-5.2 603.9,-4.7 605.8,-4 607.6,-3.3 609.3,-2.6 610.9,-1.8 612.4,-1 613.8,-0.1 615.1,0.9 616.3,1.9 617.4,2.9 618.4,4 619.2,5.2 620,6.4 620.7,7.7 621.3,9.1 621.8,10.5 622.1,12.1 622.4,13.8 622.6,15.7 622.6,18.4 622.6,21.1 622.4,23.1 622.1,24.7 621.8,26.3 621.3,27.7 620.7,29.1 620,30.4 619.2,31.6 618.4,32.8 617.4,33.9 616.3,35 615.1,36 613.8,36.9 612.4,37.8 610.9,38.6 609.3,39.4 607.6,40.2 605.8,40.8 603.9,41.5 601.9,42.1 599.8,42.6 597.6,43 595.3,43.5 592.9,43.8 590.3,44.1 587.5,44.4 584.6,44.6 581.4,44.7 577.8,44.8 572.7,44.8 572.7,44.8 531.1,44.8 531.1,92z M614.1,18.4L614.1,16.5 613.9,15.1 613.7,13.9 613.4,12.8 613,11.8 612.5,10.8 612,9.9 611.3,9 610.6,8.2 609.8,7.4 608.9,6.7 607.9,5.9 606.8,5.3 605.6,4.6 604.4,4 603.1,3.5 601.7,3 600.2,2.5 598.6,2 597,1.6 595.2,1.2 593.4,0.9 591.5,0.6 589.4,0.4 587.3,0.1 585,0 582.6,-0.2 579.9,-0.3 576.9,-0.3 572.6,-0.4 531.1,-0.4 531.1,37.2 572.6,37.2 576.9,37.2 579.9,37.1 582.6,37 585,36.9 587.3,36.7 589.4,36.5 591.5,36.2 593.4,35.9 595.2,35.6 597,35.2 598.6,34.8 600.2,34.3 601.7,33.9 603.1,33.3 604.4,32.8 605.6,32.2 606.8,31.5 607.9,30.9 608.9,30.2 609.8,29.4 610.6,28.6 611.3,27.8 612,26.9 612.5,26 613,25 613.4,24 613.7,22.9 613.9,21.7 614.1,20.3z'),
        @(217, 'F1M630.4,92L630.4,-8 638.9,-8 638.9,92z'),
        @(460, 'F1M738.2,92L738.2,80.4 737.9,80.8 736.5,82 735,83.2 733.4,84.3 731.7,85.4 729.9,86.4 728,87.2 726,88.1 723.9,88.8 721.7,89.5 719.4,90.1 717,90.6 714.4,91 711.6,91.4 708.7,91.6 705.5,91.8 701.9,92 696.7,92 691.5,92 687.9,91.8 684.7,91.6 681.8,91.4 679,91 676.4,90.6 674,90.1 671.7,89.5 669.5,88.8 667.4,88.1 665.4,87.2 663.5,86.4 661.7,85.4 660,84.3 658.4,83.2 656.9,82 655.5,80.8 654.2,79.4 653,78 651.9,76.5 651,74.9 650.1,73.3 649.3,71.5 648.6,69.7 648,67.8 647.5,65.7 647.2,63.5 646.9,61.1 646.8,58.4 646.7,54.6 646.7,54.6 646.7,17 655.2,17 655.2,54.5 655.2,57.6 655.4,59.7 655.6,61.7 655.9,63.4 656.3,65 656.8,66.6 657.3,68.1 658,69.4 658.7,70.8 659.6,72 660.5,73.2 661.4,74.3 662.5,75.4 663.7,76.4 664.9,77.4 666.2,78.3 667.6,79.1 669.1,79.9 670.7,80.6 672.4,81.2 674.1,81.8 675.9,82.3 677.9,82.8 679.9,83.2 682,83.6 684.3,83.8 686.7,84.1 689.4,84.2 692.4,84.3 696.7,84.3 701,84.3 704,84.2 706.7,84.1 709.1,83.8 711.4,83.6 713.5,83.2 715.6,82.8 717.5,82.3 719.3,81.8 721.1,81.2 722.7,80.6 724.3,79.9 725.8,79.1 727.2,78.3 728.5,77.4 729.7,76.4 730.9,75.4 732,74.3 733,73.2 733.9,72 734.7,70.8 735.4,69.4 736.1,68.1 736.6,66.6 737.1,65 737.5,63.4 737.8,61.7 738,59.7 738.2,57.6 738.2,54.5 738.2,17 746.7,17 746.7,92z'),
        @(569, 'F1M846,98.3L846,80.4 845.7,80.8 844.3,82 842.8,83.2 841.2,84.3 839.5,85.4 837.7,86.4 835.8,87.2 833.8,88.1 831.7,88.8 829.5,89.5 827.2,90.1 824.8,90.6 822.2,91 819.4,91.4 816.5,91.6 813.3,91.8 809.7,92 804.5,92 799.3,92 795.7,91.8 792.5,91.6 789.6,91.4 786.8,91 784.2,90.6 781.8,90.1 779.5,89.5 777.3,88.8 775.2,88.1 773.2,87.2 771.3,86.4 769.5,85.4 767.8,84.3 766.2,83.2 764.7,82 763.3,80.8 762,79.4 760.8,78 759.7,76.5 758.8,74.9 757.9,73.3 757.1,71.5 756.4,69.7 755.8,67.8 755.3,65.7 755,63.5 754.7,61.1 754.6,58.4 754.5,54.5 754.6,50.6 754.7,47.9 755,45.5 755.3,43.3 755.8,41.2 756.4,39.3 757.1,37.5 757.9,35.7 758.8,34.1 759.7,32.5 760.8,31 762,29.6 763.3,28.2 764.7,27 766.2,25.8 767.8,24.7 769.5,23.6 771.3,22.6 773.2,21.7 775.2,20.9 777.3,20.2 779.5,19.5 781.8,18.9 784.2,18.4 786.8,18 789.6,17.6 792.5,17.4 795.7,17.2 799.3,17 804.5,17 809.7,17 813.3,17.2 816.5,17.4 819.4,17.6 822.2,18 824.8,18.4 827.2,18.9 829.5,19.5 831.7,20.2 833.8,20.9 835.8,21.7 837.7,22.6 839.5,23.6 841.2,24.7 842.8,25.8 844.3,27 845.7,28.2 846,28.6 846,17 854.5,17 854.5,98.4 854.5,98.4 854.5,101 854.3,102.8 854,104.4 853.7,105.9 853.2,107.3 852.6,108.6 851.9,109.9 851.1,111 850.3,112.1 849.3,113.2 848.2,114.2 847,115.2 845.7,116.1 844.3,117 842.8,117.8 841.2,118.5 839.5,119.2 837.7,119.9 835.8,120.5 833.8,121 831.7,121.5 829.5,122 827.2,122.4 824.8,122.7 822.2,123 819.4,123.3 816.5,123.5 813.3,123.6 809.7,123.7 804.5,123.7 799.3,123.7 795.7,123.6 792.5,123.5 789.6,123.3 786.8,123 784.2,122.7 781.8,122.4 779.5,122 777.3,121.5 775.2,121 773.2,120.5 771.3,119.9 769.5,119.2 767.8,118.5 766.2,117.8 764.7,117 763.3,116.1 762,115.2 760.8,114.2 759.7,113.2 758.8,112.1 757.9,111 757.1,109.9 756.4,108.6 756.3,108.5 767.1,108.5 767.4,108.7 768.3,109.4 769.2,110.1 770.3,110.7 771.5,111.3 772.7,111.9 774,112.4 775.4,112.9 776.9,113.4 778.5,113.8 780.2,114.2 781.9,114.5 783.7,114.9 785.7,115.1 787.7,115.4 789.8,115.6 792.1,115.7 794.5,115.9 797.2,116 800.2,116 804.5,116 808.8,116 811.8,116 814.5,115.9 816.9,115.7 819.2,115.6 821.3,115.4 823.4,115.1 825.3,114.9 827.1,114.5 828.9,114.2 830.5,113.8 832.1,113.4 833.6,112.9 835,112.4 836.3,111.9 837.5,111.3 838.7,110.7 839.8,110.1 840.8,109.4 841.7,108.7 842.5,108 843.2,107.2 843.9,106.4 844.4,105.5 844.9,104.6 845.3,103.6 845.6,102.6 845.8,101.5 846,100.2z M846,54.5L846,51.4 845.8,49.2 845.6,47.3 845.3,45.6 844.9,43.9 844.4,42.4 843.9,40.9 843.2,39.6 842.5,38.2 841.7,37 840.8,35.8 839.8,34.7 838.7,33.6 837.5,32.6 836.3,31.6 835,30.7 833.6,29.9 832.1,29.1 830.5,28.4 828.9,27.8 827.1,27.2 825.3,26.7 823.4,26.2 821.3,25.8 819.2,25.4 816.9,25.1 814.5,24.9 811.8,24.8 808.8,24.7 804.5,24.6 800.2,24.7 797.2,24.8 794.5,24.9 792.1,25.1 789.8,25.4 787.7,25.8 785.7,26.2 783.7,26.7 781.9,27.2 780.2,27.8 778.5,28.4 776.9,29.1 775.4,29.9 774,30.7 772.7,31.6 771.5,32.6 770.3,33.6 769.2,34.7 768.3,35.8 767.4,37 766.5,38.2 765.8,39.6 765.1,40.9 764.6,42.4 764.1,43.9 763.7,45.6 763.4,47.3 763.2,49.2 763,51.4 763,54.5 763,57.6 763.2,59.7 763.4,61.7 763.7,63.4 764.1,65 764.6,66.6 765.1,68.1 765.8,69.4 766.5,70.8 767.4,72 768.3,73.2 769.2,74.3 770.3,75.4 771.5,76.4 772.7,77.4 774,78.3 775.4,79.1 776.9,79.9 778.5,80.6 780.2,81.2 781.9,81.8 783.7,82.3 785.7,82.8 787.7,83.2 789.8,83.6 792.1,83.8 794.5,84.1 797.2,84.2 800.2,84.3 804.5,84.3 808.8,84.3 811.8,84.2 814.5,84.1 816.9,83.8 819.2,83.6 821.3,83.2 823.4,82.8 825.3,82.3 827.1,81.8 828.9,81.2 830.5,80.6 832.1,79.9 833.6,79.1 835,78.3 836.3,77.4 837.5,76.4 838.7,75.4 839.8,74.3 840.8,73.2 841.7,72 842.5,70.8 843.2,69.4 843.9,68.1 844.4,66.6 844.9,65 845.3,63.4 845.6,61.7 845.8,59.7 846,57.6z'),
        @(167, 'F1M862.3,92L862.3,17 870.8,17 870.8,92z M862.3,4.5L862.3,-4 870.8,-4 870.8,4.5z'),
        @(460, 'F1M878.6,92L878.6,17 887.1,17 887.1,28.6 887.4,28.2 888.8,27 890.3,25.8 891.9,24.7 893.6,23.6 895.4,22.6 897.3,21.7 899.3,20.9 901.4,20.2 903.6,19.5 905.9,18.9 908.3,18.4 910.9,18 913.7,17.6 916.6,17.4 919.8,17.2 923.4,17 928.6,17 933.8,17 937.4,17.2 940.6,17.4 943.5,17.6 946.3,18 948.9,18.4 951.3,18.9 953.6,19.5 955.8,20.2 957.9,20.9 959.9,21.7 961.8,22.6 963.6,23.6 965.3,24.7 966.9,25.8 968.4,27 969.8,28.2 971.1,29.6 972.3,31 973.4,32.5 974.4,34.1 975.2,35.7 976,37.5 976.7,39.3 977.3,41.2 977.8,43.3 978.1,45.5 978.4,47.9 978.6,50.6 978.6,54.4 978.6,54.4 978.6,92 970.1,92 970.1,54.5 970.1,51.4 969.9,49.2 969.7,47.3 969.4,45.6 969,43.9 968.5,42.4 968,40.9 967.3,39.6 966.6,38.2 965.8,37 964.9,35.8 963.9,34.7 962.8,33.6 961.6,32.6 960.4,31.6 959.1,30.7 957.7,29.9 956.2,29.1 954.6,28.4 953,27.8 951.2,27.2 949.4,26.7 947.5,26.2 945.4,25.8 943.3,25.4 941,25.1 938.6,24.9 935.9,24.8 932.9,24.7 928.6,24.6 924.3,24.7 921.3,24.8 918.6,24.9 916.2,25.1 913.9,25.4 911.8,25.8 909.8,26.2 907.8,26.7 906,27.2 904.3,27.8 902.6,28.4 901,29.1 899.5,29.9 898.1,30.7 896.8,31.6 895.6,32.6 894.4,33.6 893.3,34.7 892.4,35.8 891.5,37 890.6,38.2 889.9,39.6 889.2,40.9 888.7,42.4 888.2,43.9 887.8,45.6 887.5,47.3 887.3,49.2 887.1,51.4 887.1,54.5 887.1,92z'),
        @(679, 'F1M1036.4,50.7L1036.4,50.7 1041.6,50.7 1045.2,50.8 1048.4,50.9 1051.3,51 1054.1,51.2 1056.7,51.5 1059.1,51.7 1061.4,52.1 1063.6,52.4 1065.7,52.8 1067.7,53.3 1069.6,53.8 1071.4,54.3 1073.1,54.9 1074.7,55.5 1076.2,56.2 1077.6,56.9 1078.9,57.6 1080.1,58.4 1081.2,59.2 1082.2,60.1 1083,61 1083.8,61.9 1084.5,63 1085.1,64 1085.6,65.2 1085.9,66.4 1086.2,67.7 1086.4,69.2 1086.4,71.3 1086.4,73.5 1086.2,75 1085.9,76.3 1085.6,77.5 1085.1,78.6 1084.5,79.7 1083.8,80.7 1083,81.7 1082.2,82.6 1081.2,83.5 1080.1,84.3 1078.9,85.1 1077.6,85.8 1076.2,86.5 1074.7,87.2 1073.1,87.8 1071.4,88.4 1069.6,88.9 1067.7,89.4 1065.7,89.8 1063.6,90.2 1061.4,90.6 1059.1,90.9 1056.7,91.2 1054.1,91.5 1051.3,91.6 1048.4,91.8 1045.2,91.9 1041.6,92 1036.4,92 1031.2,92 1027.6,91.9 1024.4,91.8 1021.5,91.6 1018.7,91.5 1016.1,91.2 1013.7,90.9 1011.4,90.6 1009.2,90.2 1007.1,89.8 1005.1,89.4 1003.2,88.9 1001.4,88.4 999.7,87.8 998.1,87.2 996.6,86.5 995.2,85.8 993.9,85.1 992.7,84.3 991.6,83.5 990.7,82.6 989.8,81.7 989,80.7 988.3,79.7 987.7,78.6 987.2,77.5 986.9,76.3 986.6,75 986.5,73.5 986.4,71.3 986.5,69.2 986.6,67.7 986.7,67.2 995.7,67.2 995.6,67.4 995.3,68.2 995.1,69 994.9,70 994.9,71.3 994.9,72.7 995.1,73.6 995.3,74.5 995.6,75.2 996,75.9 996.5,76.6 997,77.2 997.7,77.8 998.4,78.4 999.3,79 1000.2,79.5 1001.1,80 1002.2,80.4 1003.4,80.9 1004.6,81.3 1005.9,81.7 1007.3,82.1 1008.8,82.4 1010.4,82.7 1012.1,83 1013.8,83.2 1015.6,83.5 1017.6,83.7 1019.6,83.9 1021.7,84 1024,84.1 1026.4,84.2 1029.1,84.3 1032.1,84.3 1036.4,84.3 1040.7,84.3 1043.7,84.3 1046.4,84.2 1048.8,84.1 1051.1,84 1053.2,83.9 1055.3,83.7 1057.2,83.5 1059,83.2 1060.8,83 1062.4,82.7 1064,82.4 1065.5,82.1 1066.9,81.7 1068.2,81.3 1069.4,80.9 1070.6,80.4 1071.7,80 1072.7,79.5 1073.6,79 1074.4,78.4 1075.1,77.8 1075.8,77.2 1076.3,76.6 1076.8,75.9 1077.2,75.2 1077.5,74.5 1077.7,73.6 1077.9,72.7 1077.9,71.3 1077.9,70 1077.7,69 1077.5,68.2 1077.2,67.4 1077.1,67.2 1076.8,66.7 1076.3,66.1 1075.8,65.4 1075.1,64.8 1074.4,64.2 1073.6,63.7 1072.7,63.2 1071.7,62.7 1070.6,62.2 1069.4,61.8 1068.2,61.4 1066.9,61 1065.5,60.6 1064,60.3 1062.4,60 1060.8,59.7 1059,59.4 1057.2,59.2 1055.3,59 1053.2,58.8 1051.1,58.7 1048.8,58.5 1046.4,58.4 1043.7,58.4 1040.7,58.3 1036.4,58.3 1036.4,58.3 1031.2,58.3 1027.6,58.2 1024.4,58.1 1021.5,58 1018.7,57.8 1016.1,57.5 1013.7,57.3 1011.4,56.9 1009.2,56.6 1007.1,56.2 1005.1,55.7 1003.2,55.2 1001.4,54.7 999.7,54.1 998.1,53.5 996.6,52.8 995.2,52.1 993.9,51.4 992.7,50.6 991.6,49.8 990.7,48.9 989.8,48 989,47 988.3,46 987.7,45 987.2,43.8 986.9,42.6 986.6,41.3 986.5,39.8 986.4,37.7 986.5,35.5 986.6,34 986.9,32.7 987.2,31.5 987.7,30.4 988.3,29.3 989,28.3 989.8,27.3 990.7,26.4 991.6,25.5 992.7,24.7 993.9,23.9 995.2,23.2 996.6,22.5 998.1,21.8 999.7,21.2 1001.4,20.6 1003.2,20.1 1005.1,19.6 1007.1,19.2 1009.2,18.8 1011.4,18.4 1013.7,18.1 1016.1,17.8 1018.7,17.5 1021.5,17.3 1024.4,17.2 1027.6,17.1 1031.2,17 1036.4,17 1041.6,17 1045.2,17.1 1048.4,17.2 1051.3,17.3 1054.1,17.5 1056.7,17.8 1059.1,18.1 1061.4,18.4 1063.6,18.8 1065.7,19.2 1067.7,19.6 1069.6,20.1 1071.4,20.6 1073.1,21.2 1074.7,21.8 1076.2,22.5 1077.6,23.2 1078.9,23.9 1080.1,24.7 1081.2,25.5 1082.2,26.4 1083,27.3 1083.8,28.3 1084.5,29.3 1085.1,30.4 1085.6,31.5 1085.9,32.7 1086.2,34 1086.4,35.5 1086.4,37.7 1086.4,39.8 1086.2,41.3 1086.1,41.8 1077.1,41.8 1077.2,41.5 1077.5,40.8 1077.7,39.9 1077.9,39 1077.9,37.7 1077.9,36.3 1077.7,35.4 1077.5,34.5 1077.2,33.8 1076.8,33.1 1076.3,32.4 1075.8,31.7 1075.1,31.1 1074.4,30.6 1073.6,30 1072.7,29.5 1071.7,29 1070.6,28.5 1069.4,28.1 1068.2,27.7 1066.9,27.3 1065.5,26.9 1064,26.6 1062.4,26.3 1060.8,26 1059,25.8 1057.2,25.5 1055.3,25.3 1053.2,25.1 1051.1,25 1048.8,24.9 1046.4,24.8 1043.7,24.7 1040.7,24.7 1036.4,24.6 1032.1,24.7 1029.1,24.7 1026.4,24.8 1024,24.9 1021.7,25 1019.6,25.1 1017.6,25.3 1015.6,25.5 1013.8,25.8 1012.1,26 1010.4,26.3 1008.8,26.6 1007.3,26.9 1005.9,27.3 1004.6,27.7 1003.4,28.1 1002.2,28.5 1001.1,29 1000.2,29.5 999.3,30 998.4,30.6 997.7,31.1 997,31.7 996.5,32.4 996,33.1 995.6,33.8 995.3,34.5 995.1,35.4 994.9,36.3 994.9,37.7 994.9,39 995.1,39.9 995.3,40.8 995.6,41.5 995.7,41.8 996,42.3 996.5,42.9 997,43.6 997.7,44.2 998.4,44.7 999.3,45.3 1000.2,45.8 1001.1,46.3 1002.2,46.8 1003.4,47.2 1004.6,47.6 1005.9,48 1007.3,48.4 1008.8,48.7 1010.4,49 1012.1,49.3 1013.8,49.6 1015.6,49.8 1017.6,50 1019.6,50.2 1021.7,50.3 1024,50.5 1026.4,50.5 1029.1,50.6 1032.1,50.7z')
    ) }
    'Installing' = @{ W = 710.6; G = @(
        @(218, 'F1M3.9,92L3.9,-8 12.4,-8 12.4,92z'),
        @(460, 'F1M20.2,92L20.2,17 28.7,17 28.7,28.6 29,28.2 30.4,27 31.9,25.8 33.5,24.7 35.2,23.6 37,22.6 38.9,21.7 40.9,20.9 43,20.2 45.2,19.5 47.5,18.9 49.9,18.4 52.5,18 55.3,17.6 58.2,17.4 61.4,17.2 65,17 70.2,17 75.4,17 79,17.2 82.2,17.4 85.1,17.6 87.9,18 90.5,18.4 92.9,18.9 95.2,19.5 97.4,20.2 99.5,20.9 101.5,21.7 103.4,22.6 105.2,23.6 106.9,24.7 108.5,25.8 110,27 111.4,28.2 112.7,29.6 113.9,31 115,32.5 116,34.1 116.8,35.7 117.6,37.5 118.3,39.3 118.9,41.2 119.4,43.3 119.7,45.5 120,47.9 120.2,50.6 120.2,54.4 120.2,54.4 120.2,92 111.7,92 111.7,54.5 111.7,51.4 111.5,49.2 111.3,47.3 111,45.6 110.6,43.9 110.1,42.4 109.6,40.9 108.9,39.6 108.2,38.2 107.4,37 106.5,35.8 105.5,34.7 104.4,33.6 103.2,32.6 102,31.6 100.7,30.7 99.3,29.9 97.8,29.1 96.2,28.4 94.6,27.8 92.8,27.2 91,26.7 89.1,26.2 87,25.8 84.9,25.4 82.6,25.1 80.2,24.9 77.5,24.8 74.5,24.7 70.2,24.6 65.9,24.7 62.9,24.8 60.2,24.9 57.8,25.1 55.5,25.4 53.4,25.8 51.4,26.2 49.4,26.7 47.6,27.2 45.9,27.8 44.2,28.4 42.6,29.1 41.1,29.9 39.7,30.7 38.4,31.6 37.2,32.6 36,33.6 34.9,34.7 34,35.8 33.1,37 32.2,38.2 31.5,39.6 30.8,40.9 30.3,42.4 29.8,43.9 29.4,45.6 29.1,47.3 28.9,49.2 28.7,51.4 28.7,54.5 28.7,92z'),
        @(679, 'F1M178,50.7L178,50.7 183.2,50.7 186.8,50.8 190,50.9 192.9,51 195.7,51.2 198.3,51.5 200.7,51.7 203,52.1 205.2,52.4 207.3,52.8 209.3,53.3 211.2,53.8 213,54.3 214.7,54.9 216.3,55.5 217.8,56.2 219.2,56.9 220.5,57.6 221.7,58.4 222.8,59.2 223.8,60.1 224.6,61 225.4,61.9 226.1,63 226.7,64 227.2,65.2 227.5,66.4 227.8,67.7 228,69.2 228,71.3 228,73.5 227.8,75 227.5,76.3 227.2,77.5 226.7,78.6 226.1,79.7 225.4,80.7 224.6,81.7 223.8,82.6 222.8,83.5 221.7,84.3 220.5,85.1 219.2,85.8 217.8,86.5 216.3,87.2 214.7,87.8 213,88.4 211.2,88.9 209.3,89.4 207.3,89.8 205.2,90.2 203,90.6 200.7,90.9 198.3,91.2 195.7,91.5 192.9,91.6 190,91.8 186.8,91.9 183.2,92 178,92 172.8,92 169.2,91.9 166,91.8 163.1,91.6 160.3,91.5 157.7,91.2 155.3,90.9 153,90.6 150.8,90.2 148.7,89.8 146.7,89.4 144.8,88.9 143,88.4 141.3,87.8 139.7,87.2 138.2,86.5 136.8,85.8 135.5,85.1 134.3,84.3 133.2,83.5 132.3,82.6 131.4,81.7 130.6,80.7 129.9,79.7 129.3,78.6 128.8,77.5 128.5,76.3 128.2,75 128.1,73.5 128,71.3 128.1,69.2 128.2,67.7 128.3,67.2 137.3,67.2 137.2,67.4 136.9,68.2 136.7,69 136.5,70 136.5,71.3 136.5,72.7 136.7,73.6 136.9,74.5 137.2,75.2 137.6,75.9 138.1,76.6 138.6,77.2 139.3,77.8 140,78.4 140.9,79 141.8,79.5 142.7,80 143.8,80.4 145,80.9 146.2,81.3 147.5,81.7 148.9,82.1 150.4,82.4 152,82.7 153.7,83 155.4,83.2 157.2,83.5 159.2,83.7 161.2,83.9 163.3,84 165.6,84.1 168,84.2 170.7,84.3 173.7,84.3 178,84.3 182.3,84.3 185.3,84.3 188,84.2 190.4,84.1 192.7,84 194.8,83.9 196.9,83.7 198.8,83.5 200.6,83.2 202.4,83 204,82.7 205.6,82.4 207.1,82.1 208.5,81.7 209.8,81.3 211,80.9 212.2,80.4 213.3,80 214.3,79.5 215.2,79 216,78.4 216.7,77.8 217.4,77.2 217.9,76.6 218.4,75.9 218.8,75.2 219.1,74.5 219.3,73.6 219.5,72.7 219.5,71.3 219.5,70 219.3,69 219.1,68.2 218.8,67.4 218.7,67.2 218.4,66.7 217.9,66.1 217.4,65.4 216.7,64.8 216,64.2 215.2,63.7 214.3,63.2 213.3,62.7 212.2,62.2 211,61.8 209.8,61.4 208.5,61 207.1,60.6 205.6,60.3 204,60 202.4,59.7 200.6,59.4 198.8,59.2 196.9,59 194.8,58.8 192.7,58.7 190.4,58.5 188,58.4 185.3,58.4 182.3,58.3 178,58.3 178,58.3 172.8,58.3 169.2,58.2 166,58.1 163.1,58 160.3,57.8 157.7,57.5 155.3,57.3 153,56.9 150.8,56.6 148.7,56.2 146.7,55.7 144.8,55.2 143,54.7 141.3,54.1 139.7,53.5 138.2,52.8 136.8,52.1 135.5,51.4 134.3,50.6 133.2,49.8 132.3,48.9 131.4,48 130.6,47 129.9,46 129.3,45 128.8,43.8 128.5,42.6 128.2,41.3 128.1,39.8 128,37.7 128.1,35.5 128.2,34 128.5,32.7 128.8,31.5 129.3,30.4 129.9,29.3 130.6,28.3 131.4,27.3 132.3,26.4 133.2,25.5 134.3,24.7 135.5,23.9 136.8,23.2 138.2,22.5 139.7,21.8 141.3,21.2 143,20.6 144.8,20.1 146.7,19.6 148.7,19.2 150.8,18.8 153,18.4 155.3,18.1 157.7,17.8 160.3,17.5 163.1,17.3 166,17.2 169.2,17.1 172.8,17 178,17 183.2,17 186.8,17.1 190,17.2 192.9,17.3 195.7,17.5 198.3,17.8 200.7,18.1 203,18.4 205.2,18.8 207.3,19.2 209.3,19.6 211.2,20.1 213,20.6 214.7,21.2 216.3,21.8 217.8,22.5 219.2,23.2 220.5,23.9 221.7,24.7 222.8,25.5 223.8,26.4 224.6,27.3 225.4,28.3 226.1,29.3 226.7,30.4 227.2,31.5 227.5,32.7 227.8,34 228,35.5 228,37.7 228,39.8 227.8,41.3 227.7,41.8 218.7,41.8 218.8,41.5 219.1,40.8 219.3,39.9 219.5,39 219.5,37.7 219.5,36.3 219.3,35.4 219.1,34.5 218.8,33.8 218.4,33.1 217.9,32.4 217.4,31.7 216.7,31.1 216,30.6 215.2,30 214.3,29.5 213.3,29 212.2,28.5 211,28.1 209.8,27.7 208.5,27.3 207.1,26.9 205.6,26.6 204,26.3 202.4,26 200.6,25.8 198.8,25.5 196.9,25.3 194.8,25.1 192.7,25 190.4,24.9 188,24.8 185.3,24.7 182.3,24.7 178,24.6 173.7,24.7 170.7,24.7 168,24.8 165.6,24.9 163.3,25 161.2,25.1 159.2,25.3 157.2,25.5 155.4,25.8 153.7,26 152,26.3 150.4,26.6 148.9,26.9 147.5,27.3 146.2,27.7 145,28.1 143.8,28.5 142.7,29 141.8,29.5 140.9,30 140,30.6 139.3,31.1 138.6,31.7 138.1,32.4 137.6,33.1 137.2,33.8 136.9,34.5 136.7,35.4 136.5,36.3 136.5,37.7 136.5,39 136.7,39.9 136.9,40.8 137.2,41.5 137.3,41.8 137.6,42.3 138.1,42.9 138.6,43.6 139.3,44.2 140,44.7 140.9,45.3 141.8,45.8 142.7,46.3 143.8,46.8 145,47.2 146.2,47.6 147.5,48 148.9,48.4 150.4,48.7 152,49 153.7,49.3 155.4,49.6 157.2,49.8 159.2,50 161.2,50.2 163.3,50.3 165.6,50.5 168,50.5 170.7,50.6 173.7,50.7z'),
        @(461, 'F1M257.8,69.6L257.8,24.6 235.8,24.6 235.8,17 257.8,17 257.8,0 266.3,0 266.3,17 315.8,17 315.8,24.6 266.3,24.6 266.3,69.5 266.3,71 266.4,72.1 266.6,73.1 266.8,73.9 267.1,74.7 267.5,75.5 267.9,76.2 268.4,76.9 268.9,77.6 269.5,78.2 269.8,78.5 269.8,78.5 270.2,78.8 270.9,79.4 271.7,79.9 272.5,80.4 273.4,80.9 274.4,81.3 275.4,81.7 276.5,82.1 277.7,82.5 278.9,82.8 280.2,83.1 281.5,83.3 283,83.6 284.4,83.8 286,84 287.7,84.1 289.5,84.2 291.4,84.3 293.7,84.3 296.8,84.3 300,84.3 302.2,84.3 304.1,84.2 305.9,84.1 307.6,84 309.2,83.8 310.7,83.6 312.1,83.3 313.4,83.1 314.7,82.8 315.9,82.5 317.1,82.1 318.2,81.7 319.2,81.3 320.2,80.9 321.1,80.4 321.9,79.9 322.7,79.4 323.4,78.8 323.8,78.5 334.4,78.5 334.3,78.6 333.8,79.7 333.2,80.8 332.5,81.8 331.7,82.7 330.9,83.6 329.9,84.4 328.9,85.3 327.8,86 326.7,86.7 325.4,87.4 324.1,88 322.7,88.6 321.2,89.1 319.7,89.6 318,90.1 316.3,90.5 314.5,90.8 312.6,91.1 310.6,91.4 308.5,91.6 306.2,91.8 303.7,91.9 300.8,92 296.8,92 292.8,92 289.9,91.9 287.4,91.8 285.2,91.6 283,91.4 281,91.1 279.1,90.8 277.3,90.5 275.6,90.1 273.9,89.6 272.4,89.1 270.9,88.6 269.5,88 268.2,87.4 266.9,86.7 265.8,86 264.7,85.3 263.7,84.4 262.7,83.6 261.9,82.7 261.1,81.8 260.4,80.8 259.8,79.7 259.3,78.6 259.2,78.5 259.2,78.5 258.8,77.5 258.5,76.2 258.2,74.9 258,73.5 257.8,71.8 257.8,69.6z'),
        @(500, 'F1M354.4,38L344.6,38 344.8,37.5 345.6,35.7 346.5,34.1 347.4,32.5 348.5,31 349.7,29.6 351,28.2 352.4,27 353.9,25.8 355.5,24.7 357.2,23.6 359,22.6 360.9,21.7 362.9,20.9 365,20.2 367.2,19.5 369.5,18.9 371.9,18.4 374.5,18 377.3,17.6 380.2,17.4 383.4,17.2 387,17 392.2,17 397.4,17 401,17.2 404.2,17.4 407.1,17.6 409.9,18 412.5,18.4 414.9,18.9 417.2,19.5 419.4,20.2 421.5,20.9 423.5,21.7 425.4,22.6 427.2,23.6 428.9,24.7 430.5,25.8 432,27 433.4,28.2 434.7,29.6 435.9,31 437,32.5 438,34.1 438.8,35.7 439.6,37.5 440.3,39.3 440.9,41.2 441.4,43.3 441.7,45.5 441.9,47 442.2,47 442.2,92 433.7,92 433.7,85.3 433.4,85.5 432,86.2 430.5,86.9 428.9,87.6 427.2,88.2 425.4,88.7 423.5,89.2 421.5,89.7 419.4,90.1 417.2,90.5 414.9,90.9 412.5,91.2 409.9,91.4 407.1,91.6 404.2,91.8 401,91.9 397.4,92 392.2,92 387,92 383.4,91.9 380.2,91.8 377.3,91.6 374.5,91.4 371.9,91.2 369.5,90.9 367.2,90.5 365,90.1 362.9,89.7 360.9,89.2 359,88.7 357.2,88.2 355.5,87.6 353.9,86.9 352.4,86.2 351,85.5 349.7,84.7 348.5,83.9 347.4,83 346.5,82.1 345.6,81.1 344.8,80.1 344.1,79.1 343.5,77.9 343,76.7 342.7,75.5 342.4,74.1 342.3,72.5 342.2,70.2 342.3,68 342.4,66.4 342.7,65 343,63.7 343.5,62.6 344.1,61.4 344.8,60.4 345.6,59.4 346.5,58.4 347.4,57.5 348.5,56.6 349.7,55.8 351,55 352.4,54.3 353.9,53.6 355.5,52.9 357.2,52.3 359,51.8 360.9,51.2 362.9,50.8 365,50.3 367.2,50 369.5,49.6 371.9,49.3 374.5,49.1 377.3,48.9 380.2,48.7 383.4,48.6 387,48.5 392.2,48.5 397.4,48.5 401,48.6 404.2,48.7 407.1,48.9 409.9,49.1 412.5,49.3 414.9,49.6 417.2,50 419.4,50.3 421.5,50.8 423.5,51.2 425.4,51.8 427.2,52.3 428.9,52.9 430.5,53.6 432,54.3 433.4,55 433.7,55.2 433.7,47.1 433.3,47.1 433,45.6 432.6,43.9 432.1,42.4 431.6,40.9 430.9,39.6 430.2,38.2 429.4,37 428.5,35.8 427.5,34.7 426.4,33.6 425.2,32.6 424,31.6 422.7,30.7 421.3,29.9 419.8,29.1 418.2,28.4 416.6,27.8 414.8,27.2 413,26.7 411.1,26.2 409,25.8 406.9,25.4 404.6,25.1 402.2,24.9 399.5,24.8 396.5,24.7 392.2,24.6 387.9,24.7 384.9,24.8 382.2,24.9 379.8,25.1 377.5,25.4 375.4,25.8 373.4,26.2 371.4,26.7 369.6,27.2 367.9,27.8 366.2,28.4 364.6,29.1 363.1,29.9 361.7,30.7 360.4,31.6 359.2,32.6 358,33.6 356.9,34.7 356,35.8 355.1,37z M433.7,71.7L433.7,70.2 433.7,68.8 433.5,67.8 433.3,66.9 433,66 432.6,65.3 432.1,64.5 431.6,63.8 430.9,63.2 430.2,62.6 429.4,62 428.5,61.4 427.5,60.9 426.4,60.4 425.2,59.9 424,59.4 422.7,59 421.3,58.6 419.8,58.3 418.2,57.9 416.6,57.6 414.8,57.3 413,57.1 411.1,56.9 409,56.7 406.9,56.5 404.6,56.4 402.2,56.3 399.5,56.2 396.5,56.2 392.2,56.1 387.9,56.2 384.9,56.2 382.2,56.3 379.8,56.4 377.5,56.5 375.4,56.7 373.4,56.9 371.4,57.1 369.6,57.3 367.9,57.6 366.2,57.9 364.6,58.3 363.1,58.6 361.7,59 360.4,59.4 359.2,59.9 358,60.4 356.9,60.9 356,61.4 355.1,62 354.2,62.6 353.5,63.2 352.8,63.8 352.3,64.5 351.8,65.3 351.4,66 351.1,66.9 350.9,67.8 350.7,68.8 350.7,70.2 350.7,71.7 350.9,72.7 351.1,73.6 351.4,74.5 351.8,75.2 352.3,76 352.8,76.6 353.5,77.3 354.2,77.9 355.1,78.5 356,79.1 356.9,79.6 358,80.1 359.2,80.6 360.4,81 361.7,81.5 363.1,81.9 364.6,82.2 366.2,82.6 367.9,82.9 369.6,83.1 371.4,83.4 373.4,83.6 375.4,83.8 377.5,84 379.8,84.1 382.2,84.2 384.9,84.3 387.9,84.3 392.2,84.3 396.5,84.3 399.5,84.3 402.2,84.2 404.6,84.1 406.9,84 409,83.8 411.1,83.6 413,83.4 414.8,83.1 416.6,82.9 418.2,82.6 419.8,82.2 421.3,81.9 422.7,81.5 424,81 425.2,80.6 426.4,80.1 427.5,79.6 428.5,79.1 429.4,78.5 430.2,77.9 430.9,77.3 431.6,76.6 432.1,76 432.6,75.2 433,74.5 433.3,73.6 433.5,72.7z'),
        @(217, 'F1M450,92L450,-8 458.5,-8 458.5,92z'),
        @(217, 'F1M466.3,92L466.3,-8 474.8,-8 474.8,92z'),
        @(167, 'F1M482.6,92L482.6,17 491.1,17 491.1,92z M482.6,4.5L482.6,-4 491.1,-4 491.1,4.5z'),
        @(460, 'F1M498.9,92L498.9,17 507.4,17 507.4,28.6 507.7,28.2 509.1,27 510.6,25.8 512.2,24.7 513.9,23.6 515.7,22.6 517.6,21.7 519.6,20.9 521.7,20.2 523.9,19.5 526.2,18.9 528.6,18.4 531.2,18 534,17.6 536.9,17.4 540.1,17.2 543.7,17 548.9,17 554.1,17 557.7,17.2 560.9,17.4 563.8,17.6 566.6,18 569.2,18.4 571.6,18.9 573.9,19.5 576.1,20.2 578.2,20.9 580.2,21.7 582.1,22.6 583.9,23.6 585.6,24.7 587.2,25.8 588.7,27 590.1,28.2 591.4,29.6 592.6,31 593.7,32.5 594.7,34.1 595.5,35.7 596.3,37.5 597,39.3 597.6,41.2 598.1,43.3 598.4,45.5 598.7,47.9 598.9,50.6 598.9,54.4 598.9,54.4 598.9,92 590.4,92 590.4,54.5 590.4,51.4 590.2,49.2 590,47.3 589.7,45.6 589.3,43.9 588.8,42.4 588.3,40.9 587.6,39.6 586.9,38.2 586.1,37 585.2,35.8 584.2,34.7 583.1,33.6 581.9,32.6 580.7,31.6 579.4,30.7 578,29.9 576.5,29.1 574.9,28.4 573.3,27.8 571.5,27.2 569.7,26.7 567.8,26.2 565.7,25.8 563.6,25.4 561.3,25.1 558.9,24.9 556.2,24.8 553.2,24.7 548.9,24.6 544.6,24.7 541.6,24.8 538.9,24.9 536.5,25.1 534.2,25.4 532.1,25.8 530.1,26.2 528.1,26.7 526.3,27.2 524.6,27.8 522.9,28.4 521.3,29.1 519.8,29.9 518.4,30.7 517.1,31.6 515.9,32.6 514.7,33.6 513.6,34.7 512.7,35.8 511.8,37 510.9,38.2 510.2,39.6 509.5,40.9 509,42.4 508.5,43.9 508.1,45.6 507.8,47.3 507.6,49.2 507.4,51.4 507.4,54.5 507.4,92z'),
        @(569, 'F1M698.2,98.3L698.2,80.4 697.9,80.8 696.5,82 695,83.2 693.4,84.3 691.7,85.4 689.9,86.4 688,87.2 686,88.1 683.9,88.8 681.7,89.5 679.4,90.1 677,90.6 674.4,91 671.6,91.4 668.7,91.6 665.5,91.8 661.9,92 656.7,92 651.5,92 647.9,91.8 644.7,91.6 641.8,91.4 639,91 636.4,90.6 634,90.1 631.7,89.5 629.5,88.8 627.4,88.1 625.4,87.2 623.5,86.4 621.7,85.4 620,84.3 618.4,83.2 616.9,82 615.5,80.8 614.2,79.4 613,78 611.9,76.5 611,74.9 610.1,73.3 609.3,71.5 608.6,69.7 608,67.8 607.5,65.7 607.2,63.5 606.9,61.1 606.8,58.4 606.7,54.5 606.8,50.6 606.9,47.9 607.2,45.5 607.5,43.3 608,41.2 608.6,39.3 609.3,37.5 610.1,35.7 611,34.1 611.9,32.5 613,31 614.2,29.6 615.5,28.2 616.9,27 618.4,25.8 620,24.7 621.7,23.6 623.5,22.6 625.4,21.7 627.4,20.9 629.5,20.2 631.7,19.5 634,18.9 636.4,18.4 639,18 641.8,17.6 644.7,17.4 647.9,17.2 651.5,17 656.7,17 661.9,17 665.5,17.2 668.7,17.4 671.6,17.6 674.4,18 677,18.4 679.4,18.9 681.7,19.5 683.9,20.2 686,20.9 688,21.7 689.9,22.6 691.7,23.6 693.4,24.7 695,25.8 696.5,27 697.9,28.2 698.2,28.6 698.2,17 706.7,17 706.7,98.4 706.7,98.4 706.7,101 706.5,102.8 706.2,104.4 705.9,105.9 705.4,107.3 704.8,108.6 704.1,109.9 703.3,111 702.5,112.1 701.5,113.2 700.4,114.2 699.2,115.2 697.9,116.1 696.5,117 695,117.8 693.4,118.5 691.7,119.2 689.9,119.9 688,120.5 686,121 683.9,121.5 681.7,122 679.4,122.4 677,122.7 674.4,123 671.6,123.3 668.7,123.5 665.5,123.6 661.9,123.7 656.7,123.7 651.5,123.7 647.9,123.6 644.7,123.5 641.8,123.3 639,123 636.4,122.7 634,122.4 631.7,122 629.5,121.5 627.4,121 625.4,120.5 623.5,119.9 621.7,119.2 620,118.5 618.4,117.8 616.9,117 615.5,116.1 614.2,115.2 613,114.2 611.9,113.2 611,112.1 610.1,111 609.3,109.9 608.6,108.6 608.5,108.5 619.3,108.5 619.6,108.7 620.5,109.4 621.4,110.1 622.5,110.7 623.7,111.3 624.9,111.9 626.2,112.4 627.6,112.9 629.1,113.4 630.7,113.8 632.4,114.2 634.1,114.5 635.9,114.9 637.9,115.1 639.9,115.4 642,115.6 644.3,115.7 646.7,115.9 649.4,116 652.4,116 656.7,116 661,116 664,116 666.7,115.9 669.1,115.7 671.4,115.6 673.5,115.4 675.6,115.1 677.5,114.9 679.3,114.5 681.1,114.2 682.7,113.8 684.3,113.4 685.8,112.9 687.2,112.4 688.5,111.9 689.7,111.3 690.9,110.7 692,110.1 693,109.4 693.9,108.7 694.7,108 695.4,107.2 696.1,106.4 696.6,105.5 697.1,104.6 697.5,103.6 697.8,102.6 698,101.5 698.2,100.2z M698.2,54.5L698.2,51.4 698,49.2 697.8,47.3 697.5,45.6 697.1,43.9 696.6,42.4 696.1,40.9 695.4,39.6 694.7,38.2 693.9,37 693,35.8 692,34.7 690.9,33.6 689.7,32.6 688.5,31.6 687.2,30.7 685.8,29.9 684.3,29.1 682.7,28.4 681.1,27.8 679.3,27.2 677.5,26.7 675.6,26.2 673.5,25.8 671.4,25.4 669.1,25.1 666.7,24.9 664,24.8 661,24.7 656.7,24.6 652.4,24.7 649.4,24.8 646.7,24.9 644.3,25.1 642,25.4 639.9,25.8 637.9,26.2 635.9,26.7 634.1,27.2 632.4,27.8 630.7,28.4 629.1,29.1 627.6,29.9 626.2,30.7 624.9,31.6 623.7,32.6 622.5,33.6 621.4,34.7 620.5,35.8 619.6,37 618.7,38.2 618,39.6 617.3,40.9 616.8,42.4 616.3,43.9 615.9,45.6 615.6,47.3 615.4,49.2 615.2,51.4 615.2,54.5 615.2,57.6 615.4,59.7 615.6,61.7 615.9,63.4 616.3,65 616.8,66.6 617.3,68.1 618,69.4 618.7,70.8 619.6,72 620.5,73.2 621.4,74.3 622.5,75.4 623.7,76.4 624.9,77.4 626.2,78.3 627.6,79.1 629.1,79.9 630.7,80.6 632.4,81.2 634.1,81.8 635.9,82.3 637.9,82.8 639.9,83.2 642,83.6 644.3,83.8 646.7,84.1 649.4,84.2 652.4,84.3 656.7,84.3 661,84.3 664,84.2 666.7,84.1 669.1,83.8 671.4,83.6 673.5,83.2 675.6,82.8 677.5,82.3 679.3,81.8 681.1,81.2 682.7,80.6 684.3,79.9 685.8,79.1 687.2,78.3 688.5,77.4 689.7,76.4 690.9,75.4 692,74.3 693,73.2 693.9,72 694.7,70.8 695.4,69.4 696.1,68.1 696.6,66.6 697.1,65 697.5,63.4 697.8,61.7 698,59.7 698.2,57.6z')
    ) }
    'Installed' = @{ W = 694.3; G = @(
        @(218, 'F1M3.9,92L3.9,-8 12.4,-8 12.4,92z'),
        @(460, 'F1M20.2,92L20.2,17 28.7,17 28.7,28.6 29,28.2 30.4,27 31.9,25.8 33.5,24.7 35.2,23.6 37,22.6 38.9,21.7 40.9,20.9 43,20.2 45.2,19.5 47.5,18.9 49.9,18.4 52.5,18 55.3,17.6 58.2,17.4 61.4,17.2 65,17 70.2,17 75.4,17 79,17.2 82.2,17.4 85.1,17.6 87.9,18 90.5,18.4 92.9,18.9 95.2,19.5 97.4,20.2 99.5,20.9 101.5,21.7 103.4,22.6 105.2,23.6 106.9,24.7 108.5,25.8 110,27 111.4,28.2 112.7,29.6 113.9,31 115,32.5 116,34.1 116.8,35.7 117.6,37.5 118.3,39.3 118.9,41.2 119.4,43.3 119.7,45.5 120,47.9 120.2,50.6 120.2,54.4 120.2,54.4 120.2,92 111.7,92 111.7,54.5 111.7,51.4 111.5,49.2 111.3,47.3 111,45.6 110.6,43.9 110.1,42.4 109.6,40.9 108.9,39.6 108.2,38.2 107.4,37 106.5,35.8 105.5,34.7 104.4,33.6 103.2,32.6 102,31.6 100.7,30.7 99.3,29.9 97.8,29.1 96.2,28.4 94.6,27.8 92.8,27.2 91,26.7 89.1,26.2 87,25.8 84.9,25.4 82.6,25.1 80.2,24.9 77.5,24.8 74.5,24.7 70.2,24.6 65.9,24.7 62.9,24.8 60.2,24.9 57.8,25.1 55.5,25.4 53.4,25.8 51.4,26.2 49.4,26.7 47.6,27.2 45.9,27.8 44.2,28.4 42.6,29.1 41.1,29.9 39.7,30.7 38.4,31.6 37.2,32.6 36,33.6 34.9,34.7 34,35.8 33.1,37 32.2,38.2 31.5,39.6 30.8,40.9 30.3,42.4 29.8,43.9 29.4,45.6 29.1,47.3 28.9,49.2 28.7,51.4 28.7,54.5 28.7,92z'),
        @(679, 'F1M178,50.7L178,50.7 183.2,50.7 186.8,50.8 190,50.9 192.9,51 195.7,51.2 198.3,51.5 200.7,51.7 203,52.1 205.2,52.4 207.3,52.8 209.3,53.3 211.2,53.8 213,54.3 214.7,54.9 216.3,55.5 217.8,56.2 219.2,56.9 220.5,57.6 221.7,58.4 222.8,59.2 223.8,60.1 224.6,61 225.4,61.9 226.1,63 226.7,64 227.2,65.2 227.5,66.4 227.8,67.7 228,69.2 228,71.3 228,73.5 227.8,75 227.5,76.3 227.2,77.5 226.7,78.6 226.1,79.7 225.4,80.7 224.6,81.7 223.8,82.6 222.8,83.5 221.7,84.3 220.5,85.1 219.2,85.8 217.8,86.5 216.3,87.2 214.7,87.8 213,88.4 211.2,88.9 209.3,89.4 207.3,89.8 205.2,90.2 203,90.6 200.7,90.9 198.3,91.2 195.7,91.5 192.9,91.6 190,91.8 186.8,91.9 183.2,92 178,92 172.8,92 169.2,91.9 166,91.8 163.1,91.6 160.3,91.5 157.7,91.2 155.3,90.9 153,90.6 150.8,90.2 148.7,89.8 146.7,89.4 144.8,88.9 143,88.4 141.3,87.8 139.7,87.2 138.2,86.5 136.8,85.8 135.5,85.1 134.3,84.3 133.2,83.5 132.3,82.6 131.4,81.7 130.6,80.7 129.9,79.7 129.3,78.6 128.8,77.5 128.5,76.3 128.2,75 128.1,73.5 128,71.3 128.1,69.2 128.2,67.7 128.3,67.2 137.3,67.2 137.2,67.4 136.9,68.2 136.7,69 136.5,70 136.5,71.3 136.5,72.7 136.7,73.6 136.9,74.5 137.2,75.2 137.6,75.9 138.1,76.6 138.6,77.2 139.3,77.8 140,78.4 140.9,79 141.8,79.5 142.7,80 143.8,80.4 145,80.9 146.2,81.3 147.5,81.7 148.9,82.1 150.4,82.4 152,82.7 153.7,83 155.4,83.2 157.2,83.5 159.2,83.7 161.2,83.9 163.3,84 165.6,84.1 168,84.2 170.7,84.3 173.7,84.3 178,84.3 182.3,84.3 185.3,84.3 188,84.2 190.4,84.1 192.7,84 194.8,83.9 196.9,83.7 198.8,83.5 200.6,83.2 202.4,83 204,82.7 205.6,82.4 207.1,82.1 208.5,81.7 209.8,81.3 211,80.9 212.2,80.4 213.3,80 214.3,79.5 215.2,79 216,78.4 216.7,77.8 217.4,77.2 217.9,76.6 218.4,75.9 218.8,75.2 219.1,74.5 219.3,73.6 219.5,72.7 219.5,71.3 219.5,70 219.3,69 219.1,68.2 218.8,67.4 218.7,67.2 218.4,66.7 217.9,66.1 217.4,65.4 216.7,64.8 216,64.2 215.2,63.7 214.3,63.2 213.3,62.7 212.2,62.2 211,61.8 209.8,61.4 208.5,61 207.1,60.6 205.6,60.3 204,60 202.4,59.7 200.6,59.4 198.8,59.2 196.9,59 194.8,58.8 192.7,58.7 190.4,58.5 188,58.4 185.3,58.4 182.3,58.3 178,58.3 178,58.3 172.8,58.3 169.2,58.2 166,58.1 163.1,58 160.3,57.8 157.7,57.5 155.3,57.3 153,56.9 150.8,56.6 148.7,56.2 146.7,55.7 144.8,55.2 143,54.7 141.3,54.1 139.7,53.5 138.2,52.8 136.8,52.1 135.5,51.4 134.3,50.6 133.2,49.8 132.3,48.9 131.4,48 130.6,47 129.9,46 129.3,45 128.8,43.8 128.5,42.6 128.2,41.3 128.1,39.8 128,37.7 128.1,35.5 128.2,34 128.5,32.7 128.8,31.5 129.3,30.4 129.9,29.3 130.6,28.3 131.4,27.3 132.3,26.4 133.2,25.5 134.3,24.7 135.5,23.9 136.8,23.2 138.2,22.5 139.7,21.8 141.3,21.2 143,20.6 144.8,20.1 146.7,19.6 148.7,19.2 150.8,18.8 153,18.4 155.3,18.1 157.7,17.8 160.3,17.5 163.1,17.3 166,17.2 169.2,17.1 172.8,17 178,17 183.2,17 186.8,17.1 190,17.2 192.9,17.3 195.7,17.5 198.3,17.8 200.7,18.1 203,18.4 205.2,18.8 207.3,19.2 209.3,19.6 211.2,20.1 213,20.6 214.7,21.2 216.3,21.8 217.8,22.5 219.2,23.2 220.5,23.9 221.7,24.7 222.8,25.5 223.8,26.4 224.6,27.3 225.4,28.3 226.1,29.3 226.7,30.4 227.2,31.5 227.5,32.7 227.8,34 228,35.5 228,37.7 228,39.8 227.8,41.3 227.7,41.8 218.7,41.8 218.8,41.5 219.1,40.8 219.3,39.9 219.5,39 219.5,37.7 219.5,36.3 219.3,35.4 219.1,34.5 218.8,33.8 218.4,33.1 217.9,32.4 217.4,31.7 216.7,31.1 216,30.6 215.2,30 214.3,29.5 213.3,29 212.2,28.5 211,28.1 209.8,27.7 208.5,27.3 207.1,26.9 205.6,26.6 204,26.3 202.4,26 200.6,25.8 198.8,25.5 196.9,25.3 194.8,25.1 192.7,25 190.4,24.9 188,24.8 185.3,24.7 182.3,24.7 178,24.6 173.7,24.7 170.7,24.7 168,24.8 165.6,24.9 163.3,25 161.2,25.1 159.2,25.3 157.2,25.5 155.4,25.8 153.7,26 152,26.3 150.4,26.6 148.9,26.9 147.5,27.3 146.2,27.7 145,28.1 143.8,28.5 142.7,29 141.8,29.5 140.9,30 140,30.6 139.3,31.1 138.6,31.7 138.1,32.4 137.6,33.1 137.2,33.8 136.9,34.5 136.7,35.4 136.5,36.3 136.5,37.7 136.5,39 136.7,39.9 136.9,40.8 137.2,41.5 137.3,41.8 137.6,42.3 138.1,42.9 138.6,43.6 139.3,44.2 140,44.7 140.9,45.3 141.8,45.8 142.7,46.3 143.8,46.8 145,47.2 146.2,47.6 147.5,48 148.9,48.4 150.4,48.7 152,49 153.7,49.3 155.4,49.6 157.2,49.8 159.2,50 161.2,50.2 163.3,50.3 165.6,50.5 168,50.5 170.7,50.6 173.7,50.7z'),
        @(461, 'F1M257.8,69.6L257.8,24.6 235.8,24.6 235.8,17 257.8,17 257.8,0 266.3,0 266.3,17 315.8,17 315.8,24.6 266.3,24.6 266.3,69.5 266.3,71 266.4,72.1 266.6,73.1 266.8,73.9 267.1,74.7 267.5,75.5 267.9,76.2 268.4,76.9 268.9,77.6 269.5,78.2 269.8,78.5 269.8,78.5 270.2,78.8 270.9,79.4 271.7,79.9 272.5,80.4 273.4,80.9 274.4,81.3 275.4,81.7 276.5,82.1 277.7,82.5 278.9,82.8 280.2,83.1 281.5,83.3 283,83.6 284.4,83.8 286,84 287.7,84.1 289.5,84.2 291.4,84.3 293.7,84.3 296.8,84.3 300,84.3 302.2,84.3 304.1,84.2 305.9,84.1 307.6,84 309.2,83.8 310.7,83.6 312.1,83.3 313.4,83.1 314.7,82.8 315.9,82.5 317.1,82.1 318.2,81.7 319.2,81.3 320.2,80.9 321.1,80.4 321.9,79.9 322.7,79.4 323.4,78.8 323.8,78.5 334.4,78.5 334.3,78.6 333.8,79.7 333.2,80.8 332.5,81.8 331.7,82.7 330.9,83.6 329.9,84.4 328.9,85.3 327.8,86 326.7,86.7 325.4,87.4 324.1,88 322.7,88.6 321.2,89.1 319.7,89.6 318,90.1 316.3,90.5 314.5,90.8 312.6,91.1 310.6,91.4 308.5,91.6 306.2,91.8 303.7,91.9 300.8,92 296.8,92 292.8,92 289.9,91.9 287.4,91.8 285.2,91.6 283,91.4 281,91.1 279.1,90.8 277.3,90.5 275.6,90.1 273.9,89.6 272.4,89.1 270.9,88.6 269.5,88 268.2,87.4 266.9,86.7 265.8,86 264.7,85.3 263.7,84.4 262.7,83.6 261.9,82.7 261.1,81.8 260.4,80.8 259.8,79.7 259.3,78.6 259.2,78.5 259.2,78.5 258.8,77.5 258.5,76.2 258.2,74.9 258,73.5 257.8,71.8 257.8,69.6z'),
        @(500, 'F1M354.4,38L344.6,38 344.8,37.5 345.6,35.7 346.5,34.1 347.4,32.5 348.5,31 349.7,29.6 351,28.2 352.4,27 353.9,25.8 355.5,24.7 357.2,23.6 359,22.6 360.9,21.7 362.9,20.9 365,20.2 367.2,19.5 369.5,18.9 371.9,18.4 374.5,18 377.3,17.6 380.2,17.4 383.4,17.2 387,17 392.2,17 397.4,17 401,17.2 404.2,17.4 407.1,17.6 409.9,18 412.5,18.4 414.9,18.9 417.2,19.5 419.4,20.2 421.5,20.9 423.5,21.7 425.4,22.6 427.2,23.6 428.9,24.7 430.5,25.8 432,27 433.4,28.2 434.7,29.6 435.9,31 437,32.5 438,34.1 438.8,35.7 439.6,37.5 440.3,39.3 440.9,41.2 441.4,43.3 441.7,45.5 441.9,47 442.2,47 442.2,92 433.7,92 433.7,85.3 433.4,85.5 432,86.2 430.5,86.9 428.9,87.6 427.2,88.2 425.4,88.7 423.5,89.2 421.5,89.7 419.4,90.1 417.2,90.5 414.9,90.9 412.5,91.2 409.9,91.4 407.1,91.6 404.2,91.8 401,91.9 397.4,92 392.2,92 387,92 383.4,91.9 380.2,91.8 377.3,91.6 374.5,91.4 371.9,91.2 369.5,90.9 367.2,90.5 365,90.1 362.9,89.7 360.9,89.2 359,88.7 357.2,88.2 355.5,87.6 353.9,86.9 352.4,86.2 351,85.5 349.7,84.7 348.5,83.9 347.4,83 346.5,82.1 345.6,81.1 344.8,80.1 344.1,79.1 343.5,77.9 343,76.7 342.7,75.5 342.4,74.1 342.3,72.5 342.2,70.2 342.3,68 342.4,66.4 342.7,65 343,63.7 343.5,62.6 344.1,61.4 344.8,60.4 345.6,59.4 346.5,58.4 347.4,57.5 348.5,56.6 349.7,55.8 351,55 352.4,54.3 353.9,53.6 355.5,52.9 357.2,52.3 359,51.8 360.9,51.2 362.9,50.8 365,50.3 367.2,50 369.5,49.6 371.9,49.3 374.5,49.1 377.3,48.9 380.2,48.7 383.4,48.6 387,48.5 392.2,48.5 397.4,48.5 401,48.6 404.2,48.7 407.1,48.9 409.9,49.1 412.5,49.3 414.9,49.6 417.2,50 419.4,50.3 421.5,50.8 423.5,51.2 425.4,51.8 427.2,52.3 428.9,52.9 430.5,53.6 432,54.3 433.4,55 433.7,55.2 433.7,47.1 433.3,47.1 433,45.6 432.6,43.9 432.1,42.4 431.6,40.9 430.9,39.6 430.2,38.2 429.4,37 428.5,35.8 427.5,34.7 426.4,33.6 425.2,32.6 424,31.6 422.7,30.7 421.3,29.9 419.8,29.1 418.2,28.4 416.6,27.8 414.8,27.2 413,26.7 411.1,26.2 409,25.8 406.9,25.4 404.6,25.1 402.2,24.9 399.5,24.8 396.5,24.7 392.2,24.6 387.9,24.7 384.9,24.8 382.2,24.9 379.8,25.1 377.5,25.4 375.4,25.8 373.4,26.2 371.4,26.7 369.6,27.2 367.9,27.8 366.2,28.4 364.6,29.1 363.1,29.9 361.7,30.7 360.4,31.6 359.2,32.6 358,33.6 356.9,34.7 356,35.8 355.1,37z M433.7,71.7L433.7,70.2 433.7,68.8 433.5,67.8 433.3,66.9 433,66 432.6,65.3 432.1,64.5 431.6,63.8 430.9,63.2 430.2,62.6 429.4,62 428.5,61.4 427.5,60.9 426.4,60.4 425.2,59.9 424,59.4 422.7,59 421.3,58.6 419.8,58.3 418.2,57.9 416.6,57.6 414.8,57.3 413,57.1 411.1,56.9 409,56.7 406.9,56.5 404.6,56.4 402.2,56.3 399.5,56.2 396.5,56.2 392.2,56.1 387.9,56.2 384.9,56.2 382.2,56.3 379.8,56.4 377.5,56.5 375.4,56.7 373.4,56.9 371.4,57.1 369.6,57.3 367.9,57.6 366.2,57.9 364.6,58.3 363.1,58.6 361.7,59 360.4,59.4 359.2,59.9 358,60.4 356.9,60.9 356,61.4 355.1,62 354.2,62.6 353.5,63.2 352.8,63.8 352.3,64.5 351.8,65.3 351.4,66 351.1,66.9 350.9,67.8 350.7,68.8 350.7,70.2 350.7,71.7 350.9,72.7 351.1,73.6 351.4,74.5 351.8,75.2 352.3,76 352.8,76.6 353.5,77.3 354.2,77.9 355.1,78.5 356,79.1 356.9,79.6 358,80.1 359.2,80.6 360.4,81 361.7,81.5 363.1,81.9 364.6,82.2 366.2,82.6 367.9,82.9 369.6,83.1 371.4,83.4 373.4,83.6 375.4,83.8 377.5,84 379.8,84.1 382.2,84.2 384.9,84.3 387.9,84.3 392.2,84.3 396.5,84.3 399.5,84.3 402.2,84.2 404.6,84.1 406.9,84 409,83.8 411.1,83.6 413,83.4 414.8,83.1 416.6,82.9 418.2,82.6 419.8,82.2 421.3,81.9 422.7,81.5 424,81 425.2,80.6 426.4,80.1 427.5,79.6 428.5,79.1 429.4,78.5 430.2,77.9 430.9,77.3 431.6,76.6 432.1,76 432.6,75.2 433,74.5 433.3,73.6 433.5,72.7z'),
        @(217, 'F1M450,92L450,-8 458.5,-8 458.5,92z'),
        @(217, 'F1M466.3,92L466.3,-8 474.8,-8 474.8,92z'),
        @(475, 'F1M532.6,84.3L536.9,84.3 539.9,84.2 542.6,84.1 545,83.8 547.3,83.6 549.4,83.2 551.5,82.8 553.4,82.3 555.2,81.8 557,81.2 558.6,80.6 560.2,79.9 561.7,79.1 563.1,78.3 564.4,77.4 565.6,76.4 566.8,75.4 567.9,74.3 568.9,73.2 569.8,72 570.4,71 580.2,71 580,71.5 579.2,73.3 578.4,74.9 577.4,76.5 576.3,78 575.1,79.4 573.8,80.8 572.4,82 570.9,83.2 569.3,84.3 567.6,85.4 565.8,86.4 563.9,87.2 561.9,88.1 559.8,88.8 557.6,89.5 555.3,90.1 552.9,90.6 550.3,91 547.5,91.4 544.6,91.6 541.4,91.8 537.8,92 532.6,92 527.4,92 523.8,91.8 520.6,91.6 517.7,91.4 514.9,91 512.3,90.6 509.9,90.1 507.6,89.5 505.4,88.8 503.3,88.1 501.3,87.2 499.4,86.4 497.6,85.4 495.9,84.3 494.3,83.2 492.8,82 491.4,80.8 490.1,79.4 488.9,78 487.8,76.5 486.9,74.9 486,73.3 485.2,71.5 484.5,69.7 483.9,67.8 483.4,65.7 483.1,63.5 482.8,61.1 482.7,58.4 482.6,56.1 482.6,56.1 482.6,54.5 482.7,50.6 482.8,47.9 483.1,45.5 483.4,43.3 483.9,41.2 484.5,39.3 485.2,37.5 486,35.7 486.9,34.1 487.8,32.5 488.9,31 490.1,29.6 491.4,28.2 492.8,27 494.3,25.8 495.9,24.7 497.6,23.6 499.4,22.6 501.3,21.7 503.3,20.9 505.4,20.2 507.6,19.5 509.9,18.9 512.3,18.4 514.9,18 517.7,17.6 520.6,17.4 523.8,17.2 527.4,17 532.6,17 537.8,17 541.4,17.2 544.6,17.4 547.5,17.6 550.3,18 552.9,18.4 555.3,18.9 557.6,19.5 559.8,20.2 561.9,20.9 563.9,21.7 565.8,22.6 567.6,23.6 569.3,24.7 570.9,25.8 572.4,27 573.8,28.2 575.1,29.6 576.3,31 577.4,32.5 578.4,34.1 579.2,35.7 580,37.5 580.7,39.3 581.3,41.2 581.8,43.3 582.1,45.5 582.4,47.9 582.6,50.6 582.6,54.5 582.6,56.1 491.1,56.1 491.1,57.6 491.3,59.7 491.5,61.7 491.8,63.4 492.2,65 492.7,66.6 493.2,68.1 493.9,69.4 494.6,70.8 495.5,72 496.4,73.2 497.3,74.3 498.4,75.4 499.6,76.4 500.8,77.4 502.1,78.3 503.5,79.1 505,79.9 506.6,80.6 508.3,81.2 510,81.8 511.8,82.3 513.8,82.8 515.8,83.2 517.9,83.6 520.2,83.8 522.6,84.1 525.3,84.2 528.3,84.3z M491.4,48.4L573.8,48.4 573.7,47.3 573.4,45.6 573,43.9 572.5,42.4 572,40.9 571.3,39.6 570.6,38.2 569.8,37 568.9,35.8 567.9,34.7 566.8,33.6 565.6,32.6 564.4,31.6 563.1,30.7 561.7,29.9 560.2,29.1 558.6,28.4 557,27.8 555.2,27.2 553.4,26.7 551.5,26.2 549.4,25.8 547.3,25.4 545,25.1 542.6,24.9 539.9,24.8 536.9,24.7 532.6,24.6 528.3,24.7 525.3,24.8 522.6,24.9 520.2,25.1 517.9,25.4 515.8,25.8 513.8,26.2 511.8,26.7 510,27.2 508.3,27.8 506.6,28.4 505,29.1 503.5,29.9 502.1,30.7 500.8,31.6 499.6,32.6 498.4,33.6 497.3,34.7 496.4,35.8 495.5,37 494.6,38.2 493.9,39.6 493.2,40.9 492.7,42.4 492.2,43.9 491.8,45.6 491.5,47.3z'),
        @(399, 'F1M681.9,92L681.9,80.4 681.6,80.8 680.2,82 678.7,83.2 677.1,84.3 675.4,85.4 673.6,86.4 671.7,87.2 669.7,88.1 667.6,88.8 665.4,89.5 663.1,90.1 660.7,90.6 658.1,91 655.3,91.4 652.4,91.6 649.2,91.8 645.6,92 640.4,92 635.2,92 631.6,91.8 628.4,91.6 625.5,91.4 622.7,91 620.1,90.6 617.7,90.1 615.4,89.5 613.2,88.8 611.1,88.1 609.1,87.2 607.2,86.4 605.4,85.4 603.7,84.3 602.1,83.2 600.6,82 599.2,80.8 597.9,79.4 596.7,78 595.6,76.5 594.7,74.9 593.8,73.3 593,71.5 592.3,69.7 591.7,67.8 591.2,65.7 590.9,63.5 590.6,61.1 590.5,58.4 590.4,54.5 590.5,50.6 590.6,47.9 590.9,45.5 591.2,43.3 591.7,41.2 592.3,39.3 593,37.5 593.8,35.7 594.7,34.1 595.6,32.5 596.7,31 597.9,29.6 599.2,28.2 600.6,27 602.1,25.8 603.7,24.7 605.4,23.6 607.2,22.6 609.1,21.7 611.1,20.9 613.2,20.2 615.4,19.5 617.7,18.9 620.1,18.4 622.7,18 625.5,17.6 628.4,17.4 631.6,17.2 635.2,17 640.4,17 645.6,17 649.2,17.2 652.4,17.4 655.3,17.6 658.1,18 660.7,18.4 663.1,18.9 665.4,19.5 667.6,20.2 669.7,20.9 671.7,21.7 673.6,22.6 675.4,23.6 677.1,24.7 678.7,25.8 680.2,27 681.6,28.2 681.9,28.6 681.9,-8 690.4,-8 690.4,92z M681.9,54.5L681.9,51.4 681.7,49.2 681.5,47.3 681.2,45.6 680.8,43.9 680.3,42.4 679.8,40.9 679.1,39.6 678.4,38.2 677.6,37 676.7,35.8 675.7,34.7 674.6,33.6 673.4,32.6 672.2,31.6 670.9,30.7 669.5,29.9 668,29.1 666.4,28.4 664.8,27.8 663,27.2 661.2,26.7 659.3,26.2 657.2,25.8 655.1,25.4 652.8,25.1 650.4,24.9 647.7,24.8 644.7,24.7 640.4,24.6 636.1,24.7 633.1,24.8 630.4,24.9 628,25.1 625.7,25.4 623.6,25.8 621.6,26.2 619.6,26.7 617.8,27.2 616.1,27.8 614.4,28.4 612.8,29.1 611.3,29.9 609.9,30.7 608.6,31.6 607.4,32.6 606.2,33.6 605.1,34.7 604.2,35.8 603.3,37 602.4,38.2 601.7,39.6 601,40.9 600.5,42.4 600,43.9 599.6,45.6 599.3,47.3 599.1,49.2 598.9,51.4 598.9,54.5 598.9,57.6 599.1,59.7 599.3,61.7 599.6,63.4 600,65 600.5,66.6 601,68.1 601.7,69.4 602.4,70.8 603.3,72 604.2,73.2 605.1,74.3 606.2,75.4 607.4,76.4 608.6,77.4 609.9,78.3 611.3,79.1 612.8,79.9 614.4,80.6 616.1,81.2 617.8,81.8 619.6,82.3 621.6,82.8 623.6,83.2 625.7,83.6 628,83.8 630.4,84.1 633.1,84.2 636.1,84.3 640.4,84.3 644.7,84.3 647.7,84.2 650.4,84.1 652.8,83.8 655.1,83.6 657.2,83.2 659.3,82.8 661.2,82.3 663,81.8 664.8,81.2 666.4,80.6 668,79.9 669.5,79.1 670.9,78.3 672.2,77.4 673.4,76.4 674.6,75.4 675.7,74.3 676.7,73.2 677.6,72 678.4,70.8 679.1,69.4 679.8,68.1 680.3,66.6 680.8,65 681.2,63.4 681.5,61.7 681.7,59.7 681.9,57.6z')
    ) }
    'Install Failed' = @{ W = 982.5; G = @(
        @(218, 'F1M3.9,92L3.9,-8 12.4,-8 12.4,92z'),
        @(460, 'F1M20.2,92L20.2,17 28.7,17 28.7,28.6 29,28.2 30.4,27 31.9,25.8 33.5,24.7 35.2,23.6 37,22.6 38.9,21.7 40.9,20.9 43,20.2 45.2,19.5 47.5,18.9 49.9,18.4 52.5,18 55.3,17.6 58.2,17.4 61.4,17.2 65,17 70.2,17 75.4,17 79,17.2 82.2,17.4 85.1,17.6 87.9,18 90.5,18.4 92.9,18.9 95.2,19.5 97.4,20.2 99.5,20.9 101.5,21.7 103.4,22.6 105.2,23.6 106.9,24.7 108.5,25.8 110,27 111.4,28.2 112.7,29.6 113.9,31 115,32.5 116,34.1 116.8,35.7 117.6,37.5 118.3,39.3 118.9,41.2 119.4,43.3 119.7,45.5 120,47.9 120.2,50.6 120.2,54.4 120.2,54.4 120.2,92 111.7,92 111.7,54.5 111.7,51.4 111.5,49.2 111.3,47.3 111,45.6 110.6,43.9 110.1,42.4 109.6,40.9 108.9,39.6 108.2,38.2 107.4,37 106.5,35.8 105.5,34.7 104.4,33.6 103.2,32.6 102,31.6 100.7,30.7 99.3,29.9 97.8,29.1 96.2,28.4 94.6,27.8 92.8,27.2 91,26.7 89.1,26.2 87,25.8 84.9,25.4 82.6,25.1 80.2,24.9 77.5,24.8 74.5,24.7 70.2,24.6 65.9,24.7 62.9,24.8 60.2,24.9 57.8,25.1 55.5,25.4 53.4,25.8 51.4,26.2 49.4,26.7 47.6,27.2 45.9,27.8 44.2,28.4 42.6,29.1 41.1,29.9 39.7,30.7 38.4,31.6 37.2,32.6 36,33.6 34.9,34.7 34,35.8 33.1,37 32.2,38.2 31.5,39.6 30.8,40.9 30.3,42.4 29.8,43.9 29.4,45.6 29.1,47.3 28.9,49.2 28.7,51.4 28.7,54.5 28.7,92z'),
        @(679, 'F1M178,50.7L178,50.7 183.2,50.7 186.8,50.8 190,50.9 192.9,51 195.7,51.2 198.3,51.5 200.7,51.7 203,52.1 205.2,52.4 207.3,52.8 209.3,53.3 211.2,53.8 213,54.3 214.7,54.9 216.3,55.5 217.8,56.2 219.2,56.9 220.5,57.6 221.7,58.4 222.8,59.2 223.8,60.1 224.6,61 225.4,61.9 226.1,63 226.7,64 227.2,65.2 227.5,66.4 227.8,67.7 228,69.2 228,71.3 228,73.5 227.8,75 227.5,76.3 227.2,77.5 226.7,78.6 226.1,79.7 225.4,80.7 224.6,81.7 223.8,82.6 222.8,83.5 221.7,84.3 220.5,85.1 219.2,85.8 217.8,86.5 216.3,87.2 214.7,87.8 213,88.4 211.2,88.9 209.3,89.4 207.3,89.8 205.2,90.2 203,90.6 200.7,90.9 198.3,91.2 195.7,91.5 192.9,91.6 190,91.8 186.8,91.9 183.2,92 178,92 172.8,92 169.2,91.9 166,91.8 163.1,91.6 160.3,91.5 157.7,91.2 155.3,90.9 153,90.6 150.8,90.2 148.7,89.8 146.7,89.4 144.8,88.9 143,88.4 141.3,87.8 139.7,87.2 138.2,86.5 136.8,85.8 135.5,85.1 134.3,84.3 133.2,83.5 132.3,82.6 131.4,81.7 130.6,80.7 129.9,79.7 129.3,78.6 128.8,77.5 128.5,76.3 128.2,75 128.1,73.5 128,71.3 128.1,69.2 128.2,67.7 128.3,67.2 137.3,67.2 137.2,67.4 136.9,68.2 136.7,69 136.5,70 136.5,71.3 136.5,72.7 136.7,73.6 136.9,74.5 137.2,75.2 137.6,75.9 138.1,76.6 138.6,77.2 139.3,77.8 140,78.4 140.9,79 141.8,79.5 142.7,80 143.8,80.4 145,80.9 146.2,81.3 147.5,81.7 148.9,82.1 150.4,82.4 152,82.7 153.7,83 155.4,83.2 157.2,83.5 159.2,83.7 161.2,83.9 163.3,84 165.6,84.1 168,84.2 170.7,84.3 173.7,84.3 178,84.3 182.3,84.3 185.3,84.3 188,84.2 190.4,84.1 192.7,84 194.8,83.9 196.9,83.7 198.8,83.5 200.6,83.2 202.4,83 204,82.7 205.6,82.4 207.1,82.1 208.5,81.7 209.8,81.3 211,80.9 212.2,80.4 213.3,80 214.3,79.5 215.2,79 216,78.4 216.7,77.8 217.4,77.2 217.9,76.6 218.4,75.9 218.8,75.2 219.1,74.5 219.3,73.6 219.5,72.7 219.5,71.3 219.5,70 219.3,69 219.1,68.2 218.8,67.4 218.7,67.2 218.4,66.7 217.9,66.1 217.4,65.4 216.7,64.8 216,64.2 215.2,63.7 214.3,63.2 213.3,62.7 212.2,62.2 211,61.8 209.8,61.4 208.5,61 207.1,60.6 205.6,60.3 204,60 202.4,59.7 200.6,59.4 198.8,59.2 196.9,59 194.8,58.8 192.7,58.7 190.4,58.5 188,58.4 185.3,58.4 182.3,58.3 178,58.3 178,58.3 172.8,58.3 169.2,58.2 166,58.1 163.1,58 160.3,57.8 157.7,57.5 155.3,57.3 153,56.9 150.8,56.6 148.7,56.2 146.7,55.7 144.8,55.2 143,54.7 141.3,54.1 139.7,53.5 138.2,52.8 136.8,52.1 135.5,51.4 134.3,50.6 133.2,49.8 132.3,48.9 131.4,48 130.6,47 129.9,46 129.3,45 128.8,43.8 128.5,42.6 128.2,41.3 128.1,39.8 128,37.7 128.1,35.5 128.2,34 128.5,32.7 128.8,31.5 129.3,30.4 129.9,29.3 130.6,28.3 131.4,27.3 132.3,26.4 133.2,25.5 134.3,24.7 135.5,23.9 136.8,23.2 138.2,22.5 139.7,21.8 141.3,21.2 143,20.6 144.8,20.1 146.7,19.6 148.7,19.2 150.8,18.8 153,18.4 155.3,18.1 157.7,17.8 160.3,17.5 163.1,17.3 166,17.2 169.2,17.1 172.8,17 178,17 183.2,17 186.8,17.1 190,17.2 192.9,17.3 195.7,17.5 198.3,17.8 200.7,18.1 203,18.4 205.2,18.8 207.3,19.2 209.3,19.6 211.2,20.1 213,20.6 214.7,21.2 216.3,21.8 217.8,22.5 219.2,23.2 220.5,23.9 221.7,24.7 222.8,25.5 223.8,26.4 224.6,27.3 225.4,28.3 226.1,29.3 226.7,30.4 227.2,31.5 227.5,32.7 227.8,34 228,35.5 228,37.7 228,39.8 227.8,41.3 227.7,41.8 218.7,41.8 218.8,41.5 219.1,40.8 219.3,39.9 219.5,39 219.5,37.7 219.5,36.3 219.3,35.4 219.1,34.5 218.8,33.8 218.4,33.1 217.9,32.4 217.4,31.7 216.7,31.1 216,30.6 215.2,30 214.3,29.5 213.3,29 212.2,28.5 211,28.1 209.8,27.7 208.5,27.3 207.1,26.9 205.6,26.6 204,26.3 202.4,26 200.6,25.8 198.8,25.5 196.9,25.3 194.8,25.1 192.7,25 190.4,24.9 188,24.8 185.3,24.7 182.3,24.7 178,24.6 173.7,24.7 170.7,24.7 168,24.8 165.6,24.9 163.3,25 161.2,25.1 159.2,25.3 157.2,25.5 155.4,25.8 153.7,26 152,26.3 150.4,26.6 148.9,26.9 147.5,27.3 146.2,27.7 145,28.1 143.8,28.5 142.7,29 141.8,29.5 140.9,30 140,30.6 139.3,31.1 138.6,31.7 138.1,32.4 137.6,33.1 137.2,33.8 136.9,34.5 136.7,35.4 136.5,36.3 136.5,37.7 136.5,39 136.7,39.9 136.9,40.8 137.2,41.5 137.3,41.8 137.6,42.3 138.1,42.9 138.6,43.6 139.3,44.2 140,44.7 140.9,45.3 141.8,45.8 142.7,46.3 143.8,46.8 145,47.2 146.2,47.6 147.5,48 148.9,48.4 150.4,48.7 152,49 153.7,49.3 155.4,49.6 157.2,49.8 159.2,50 161.2,50.2 163.3,50.3 165.6,50.5 168,50.5 170.7,50.6 173.7,50.7z'),
        @(461, 'F1M257.8,69.6L257.8,24.6 235.8,24.6 235.8,17 257.8,17 257.8,0 266.3,0 266.3,17 315.8,17 315.8,24.6 266.3,24.6 266.3,69.5 266.3,71 266.4,72.1 266.6,73.1 266.8,73.9 267.1,74.7 267.5,75.5 267.9,76.2 268.4,76.9 268.9,77.6 269.5,78.2 269.8,78.5 269.8,78.5 270.2,78.8 270.9,79.4 271.7,79.9 272.5,80.4 273.4,80.9 274.4,81.3 275.4,81.7 276.5,82.1 277.7,82.5 278.9,82.8 280.2,83.1 281.5,83.3 283,83.6 284.4,83.8 286,84 287.7,84.1 289.5,84.2 291.4,84.3 293.7,84.3 296.8,84.3 300,84.3 302.2,84.3 304.1,84.2 305.9,84.1 307.6,84 309.2,83.8 310.7,83.6 312.1,83.3 313.4,83.1 314.7,82.8 315.9,82.5 317.1,82.1 318.2,81.7 319.2,81.3 320.2,80.9 321.1,80.4 321.9,79.9 322.7,79.4 323.4,78.8 323.8,78.5 334.4,78.5 334.3,78.6 333.8,79.7 333.2,80.8 332.5,81.8 331.7,82.7 330.9,83.6 329.9,84.4 328.9,85.3 327.8,86 326.7,86.7 325.4,87.4 324.1,88 322.7,88.6 321.2,89.1 319.7,89.6 318,90.1 316.3,90.5 314.5,90.8 312.6,91.1 310.6,91.4 308.5,91.6 306.2,91.8 303.7,91.9 300.8,92 296.8,92 292.8,92 289.9,91.9 287.4,91.8 285.2,91.6 283,91.4 281,91.1 279.1,90.8 277.3,90.5 275.6,90.1 273.9,89.6 272.4,89.1 270.9,88.6 269.5,88 268.2,87.4 266.9,86.7 265.8,86 264.7,85.3 263.7,84.4 262.7,83.6 261.9,82.7 261.1,81.8 260.4,80.8 259.8,79.7 259.3,78.6 259.2,78.5 259.2,78.5 258.8,77.5 258.5,76.2 258.2,74.9 258,73.5 257.8,71.8 257.8,69.6z'),
        @(500, 'F1M354.4,38L344.6,38 344.8,37.5 345.6,35.7 346.5,34.1 347.4,32.5 348.5,31 349.7,29.6 351,28.2 352.4,27 353.9,25.8 355.5,24.7 357.2,23.6 359,22.6 360.9,21.7 362.9,20.9 365,20.2 367.2,19.5 369.5,18.9 371.9,18.4 374.5,18 377.3,17.6 380.2,17.4 383.4,17.2 387,17 392.2,17 397.4,17 401,17.2 404.2,17.4 407.1,17.6 409.9,18 412.5,18.4 414.9,18.9 417.2,19.5 419.4,20.2 421.5,20.9 423.5,21.7 425.4,22.6 427.2,23.6 428.9,24.7 430.5,25.8 432,27 433.4,28.2 434.7,29.6 435.9,31 437,32.5 438,34.1 438.8,35.7 439.6,37.5 440.3,39.3 440.9,41.2 441.4,43.3 441.7,45.5 441.9,47 442.2,47 442.2,92 433.7,92 433.7,85.3 433.4,85.5 432,86.2 430.5,86.9 428.9,87.6 427.2,88.2 425.4,88.7 423.5,89.2 421.5,89.7 419.4,90.1 417.2,90.5 414.9,90.9 412.5,91.2 409.9,91.4 407.1,91.6 404.2,91.8 401,91.9 397.4,92 392.2,92 387,92 383.4,91.9 380.2,91.8 377.3,91.6 374.5,91.4 371.9,91.2 369.5,90.9 367.2,90.5 365,90.1 362.9,89.7 360.9,89.2 359,88.7 357.2,88.2 355.5,87.6 353.9,86.9 352.4,86.2 351,85.5 349.7,84.7 348.5,83.9 347.4,83 346.5,82.1 345.6,81.1 344.8,80.1 344.1,79.1 343.5,77.9 343,76.7 342.7,75.5 342.4,74.1 342.3,72.5 342.2,70.2 342.3,68 342.4,66.4 342.7,65 343,63.7 343.5,62.6 344.1,61.4 344.8,60.4 345.6,59.4 346.5,58.4 347.4,57.5 348.5,56.6 349.7,55.8 351,55 352.4,54.3 353.9,53.6 355.5,52.9 357.2,52.3 359,51.8 360.9,51.2 362.9,50.8 365,50.3 367.2,50 369.5,49.6 371.9,49.3 374.5,49.1 377.3,48.9 380.2,48.7 383.4,48.6 387,48.5 392.2,48.5 397.4,48.5 401,48.6 404.2,48.7 407.1,48.9 409.9,49.1 412.5,49.3 414.9,49.6 417.2,50 419.4,50.3 421.5,50.8 423.5,51.2 425.4,51.8 427.2,52.3 428.9,52.9 430.5,53.6 432,54.3 433.4,55 433.7,55.2 433.7,47.1 433.3,47.1 433,45.6 432.6,43.9 432.1,42.4 431.6,40.9 430.9,39.6 430.2,38.2 429.4,37 428.5,35.8 427.5,34.7 426.4,33.6 425.2,32.6 424,31.6 422.7,30.7 421.3,29.9 419.8,29.1 418.2,28.4 416.6,27.8 414.8,27.2 413,26.7 411.1,26.2 409,25.8 406.9,25.4 404.6,25.1 402.2,24.9 399.5,24.8 396.5,24.7 392.2,24.6 387.9,24.7 384.9,24.8 382.2,24.9 379.8,25.1 377.5,25.4 375.4,25.8 373.4,26.2 371.4,26.7 369.6,27.2 367.9,27.8 366.2,28.4 364.6,29.1 363.1,29.9 361.7,30.7 360.4,31.6 359.2,32.6 358,33.6 356.9,34.7 356,35.8 355.1,37z M433.7,71.7L433.7,70.2 433.7,68.8 433.5,67.8 433.3,66.9 433,66 432.6,65.3 432.1,64.5 431.6,63.8 430.9,63.2 430.2,62.6 429.4,62 428.5,61.4 427.5,60.9 426.4,60.4 425.2,59.9 424,59.4 422.7,59 421.3,58.6 419.8,58.3 418.2,57.9 416.6,57.6 414.8,57.3 413,57.1 411.1,56.9 409,56.7 406.9,56.5 404.6,56.4 402.2,56.3 399.5,56.2 396.5,56.2 392.2,56.1 387.9,56.2 384.9,56.2 382.2,56.3 379.8,56.4 377.5,56.5 375.4,56.7 373.4,56.9 371.4,57.1 369.6,57.3 367.9,57.6 366.2,57.9 364.6,58.3 363.1,58.6 361.7,59 360.4,59.4 359.2,59.9 358,60.4 356.9,60.9 356,61.4 355.1,62 354.2,62.6 353.5,63.2 352.8,63.8 352.3,64.5 351.8,65.3 351.4,66 351.1,66.9 350.9,67.8 350.7,68.8 350.7,70.2 350.7,71.7 350.9,72.7 351.1,73.6 351.4,74.5 351.8,75.2 352.3,76 352.8,76.6 353.5,77.3 354.2,77.9 355.1,78.5 356,79.1 356.9,79.6 358,80.1 359.2,80.6 360.4,81 361.7,81.5 363.1,81.9 364.6,82.2 366.2,82.6 367.9,82.9 369.6,83.1 371.4,83.4 373.4,83.6 375.4,83.8 377.5,84 379.8,84.1 382.2,84.2 384.9,84.3 387.9,84.3 392.2,84.3 396.5,84.3 399.5,84.3 402.2,84.2 404.6,84.1 406.9,84 409,83.8 411.1,83.6 413,83.4 414.8,83.1 416.6,82.9 418.2,82.6 419.8,82.2 421.3,81.9 422.7,81.5 424,81 425.2,80.6 426.4,80.1 427.5,79.6 428.5,79.1 429.4,78.5 430.2,77.9 430.9,77.3 431.6,76.6 432.1,76 432.6,75.2 433,74.5 433.3,73.6 433.5,72.7z'),
        @(217, 'F1M450,92L450,-8 458.5,-8 458.5,92z'),
        @(217, 'F1M466.3,92L466.3,-8 474.8,-8 474.8,92z'),
        @(583, 'F1M522.6,92L522.6,-8 622.6,-8 622.6,-0.4 531.1,-0.4 531.1,37.2 622.6,37.2 622.6,44.8 531.1,44.8 531.1,92z'),
        @(500, 'F1M642.6,38L632.8,38 633,37.5 633.8,35.7 634.7,34.1 635.6,32.5 636.7,31 637.9,29.6 639.2,28.2 640.6,27 642.1,25.8 643.7,24.7 645.4,23.6 647.2,22.6 649.1,21.7 651.1,20.9 653.2,20.2 655.4,19.5 657.7,18.9 660.1,18.4 662.7,18 665.5,17.6 668.4,17.4 671.6,17.2 675.2,17 680.4,17 685.6,17 689.2,17.2 692.4,17.4 695.3,17.6 698.1,18 700.7,18.4 703.1,18.9 705.4,19.5 707.6,20.2 709.7,20.9 711.7,21.7 713.6,22.6 715.4,23.6 717.1,24.7 718.7,25.8 720.2,27 721.6,28.2 722.9,29.6 724.1,31 725.2,32.5 726.2,34.1 727,35.7 727.8,37.5 728.5,39.3 729.1,41.2 729.6,43.3 729.9,45.5 730.1,47 730.4,47 730.4,92 721.9,92 721.9,85.3 721.6,85.5 720.2,86.2 718.7,86.9 717.1,87.6 715.4,88.2 713.6,88.7 711.7,89.2 709.7,89.7 707.6,90.1 705.4,90.5 703.1,90.9 700.7,91.2 698.1,91.4 695.3,91.6 692.4,91.8 689.2,91.9 685.6,92 680.4,92 675.2,92 671.6,91.9 668.4,91.8 665.5,91.6 662.7,91.4 660.1,91.2 657.7,90.9 655.4,90.5 653.2,90.1 651.1,89.7 649.1,89.2 647.2,88.7 645.4,88.2 643.7,87.6 642.1,86.9 640.6,86.2 639.2,85.5 637.9,84.7 636.7,83.9 635.6,83 634.7,82.1 633.8,81.1 633,80.1 632.3,79.1 631.7,77.9 631.2,76.7 630.9,75.5 630.6,74.1 630.5,72.5 630.4,70.2 630.5,68 630.6,66.4 630.9,65 631.2,63.7 631.7,62.6 632.3,61.4 633,60.4 633.8,59.4 634.7,58.4 635.6,57.5 636.7,56.6 637.9,55.8 639.2,55 640.6,54.3 642.1,53.6 643.7,52.9 645.4,52.3 647.2,51.8 649.1,51.2 651.1,50.8 653.2,50.3 655.4,50 657.7,49.6 660.1,49.3 662.7,49.1 665.5,48.9 668.4,48.7 671.6,48.6 675.2,48.5 680.4,48.5 685.6,48.5 689.2,48.6 692.4,48.7 695.3,48.9 698.1,49.1 700.7,49.3 703.1,49.6 705.4,50 707.6,50.3 709.7,50.8 711.7,51.2 713.6,51.8 715.4,52.3 717.1,52.9 718.7,53.6 720.2,54.3 721.6,55 721.9,55.2 721.9,47.1 721.5,47.1 721.2,45.6 720.8,43.9 720.3,42.4 719.8,40.9 719.1,39.6 718.4,38.2 717.6,37 716.7,35.8 715.7,34.7 714.6,33.6 713.4,32.6 712.2,31.6 710.9,30.7 709.5,29.9 708,29.1 706.4,28.4 704.8,27.8 703,27.2 701.2,26.7 699.3,26.2 697.2,25.8 695.1,25.4 692.8,25.1 690.4,24.9 687.7,24.8 684.7,24.7 680.4,24.6 676.1,24.7 673.1,24.8 670.4,24.9 668,25.1 665.7,25.4 663.6,25.8 661.6,26.2 659.6,26.7 657.8,27.2 656.1,27.8 654.4,28.4 652.8,29.1 651.3,29.9 649.9,30.7 648.6,31.6 647.4,32.6 646.2,33.6 645.1,34.7 644.2,35.8 643.3,37z M721.9,71.7L721.9,70.2 721.9,68.8 721.7,67.8 721.5,66.9 721.2,66 720.8,65.3 720.3,64.5 719.8,63.8 719.1,63.2 718.4,62.6 717.6,62 716.7,61.4 715.7,60.9 714.6,60.4 713.4,59.9 712.2,59.4 710.9,59 709.5,58.6 708,58.3 706.4,57.9 704.8,57.6 703,57.3 701.2,57.1 699.3,56.9 697.2,56.7 695.1,56.5 692.8,56.4 690.4,56.3 687.7,56.2 684.7,56.2 680.4,56.1 676.1,56.2 673.1,56.2 670.4,56.3 668,56.4 665.7,56.5 663.6,56.7 661.6,56.9 659.6,57.1 657.8,57.3 656.1,57.6 654.4,57.9 652.8,58.3 651.3,58.6 649.9,59 648.6,59.4 647.4,59.9 646.2,60.4 645.1,60.9 644.2,61.4 643.3,62 642.4,62.6 641.7,63.2 641,63.8 640.5,64.5 640,65.3 639.6,66 639.3,66.9 639.1,67.8 638.9,68.8 638.9,70.2 638.9,71.7 639.1,72.7 639.3,73.6 639.6,74.5 640,75.2 640.5,76 641,76.6 641.7,77.3 642.4,77.9 643.3,78.5 644.2,79.1 645.1,79.6 646.2,80.1 647.4,80.6 648.6,81 649.9,81.5 651.3,81.9 652.8,82.2 654.4,82.6 656.1,82.9 657.8,83.1 659.6,83.4 661.6,83.6 663.6,83.8 665.7,84 668,84.1 670.4,84.2 673.1,84.3 676.1,84.3 680.4,84.3 684.7,84.3 687.7,84.3 690.4,84.2 692.8,84.1 695.1,84 697.2,83.8 699.3,83.6 701.2,83.4 703,83.1 704.8,82.9 706.4,82.6 708,82.2 709.5,81.9 710.9,81.5 712.2,81 713.4,80.6 714.6,80.1 715.7,79.6 716.7,79.1 717.6,78.5 718.4,77.9 719.1,77.3 719.8,76.6 720.3,76 720.8,75.2 721.2,74.5 721.5,73.6 721.7,72.7z'),
        @(167, 'F1M738.2,92L738.2,17 746.7,17 746.7,92z M738.2,4.5L738.2,-4 746.7,-4 746.7,4.5z'),
        @(217, 'F1M754.5,92L754.5,-8 763,-8 763,92z'),
        @(475, 'F1M820.8,84.3L825.1,84.3 828.1,84.2 830.8,84.1 833.2,83.8 835.5,83.6 837.6,83.2 839.7,82.8 841.6,82.3 843.4,81.8 845.2,81.2 846.8,80.6 848.4,79.9 849.9,79.1 851.3,78.3 852.6,77.4 853.8,76.4 855,75.4 856.1,74.3 857.1,73.2 858,72 858.6,71 868.4,71 868.2,71.5 867.4,73.3 866.6,74.9 865.6,76.5 864.5,78 863.3,79.4 862,80.8 860.6,82 859.1,83.2 857.5,84.3 855.8,85.4 854,86.4 852.1,87.2 850.1,88.1 848,88.8 845.8,89.5 843.5,90.1 841.1,90.6 838.5,91 835.7,91.4 832.8,91.6 829.6,91.8 826,92 820.8,92 815.6,92 812,91.8 808.8,91.6 805.9,91.4 803.1,91 800.5,90.6 798.1,90.1 795.8,89.5 793.6,88.8 791.5,88.1 789.5,87.2 787.6,86.4 785.8,85.4 784.1,84.3 782.5,83.2 781,82 779.6,80.8 778.3,79.4 777.1,78 776,76.5 775.1,74.9 774.2,73.3 773.4,71.5 772.7,69.7 772.1,67.8 771.6,65.7 771.3,63.5 771,61.1 770.9,58.4 770.8,56.1 770.8,56.1 770.8,54.5 770.9,50.6 771,47.9 771.3,45.5 771.6,43.3 772.1,41.2 772.7,39.3 773.4,37.5 774.2,35.7 775.1,34.1 776,32.5 777.1,31 778.3,29.6 779.6,28.2 781,27 782.5,25.8 784.1,24.7 785.8,23.6 787.6,22.6 789.5,21.7 791.5,20.9 793.6,20.2 795.8,19.5 798.1,18.9 800.5,18.4 803.1,18 805.9,17.6 808.8,17.4 812,17.2 815.6,17 820.8,17 826,17 829.6,17.2 832.8,17.4 835.7,17.6 838.5,18 841.1,18.4 843.5,18.9 845.8,19.5 848,20.2 850.1,20.9 852.1,21.7 854,22.6 855.8,23.6 857.5,24.7 859.1,25.8 860.6,27 862,28.2 863.3,29.6 864.5,31 865.6,32.5 866.6,34.1 867.4,35.7 868.2,37.5 868.9,39.3 869.5,41.2 870,43.3 870.3,45.5 870.6,47.9 870.8,50.6 870.8,54.5 870.8,56.1 779.3,56.1 779.3,57.6 779.5,59.7 779.7,61.7 780,63.4 780.4,65 780.9,66.6 781.4,68.1 782.1,69.4 782.8,70.8 783.7,72 784.6,73.2 785.5,74.3 786.6,75.4 787.8,76.4 789,77.4 790.3,78.3 791.7,79.1 793.2,79.9 794.8,80.6 796.5,81.2 798.2,81.8 800,82.3 802,82.8 804,83.2 806.1,83.6 808.4,83.8 810.8,84.1 813.5,84.2 816.5,84.3z M779.6,48.4L862,48.4 861.9,47.3 861.6,45.6 861.2,43.9 860.7,42.4 860.2,40.9 859.5,39.6 858.8,38.2 858,37 857.1,35.8 856.1,34.7 855,33.6 853.8,32.6 852.6,31.6 851.3,30.7 849.9,29.9 848.4,29.1 846.8,28.4 845.2,27.8 843.4,27.2 841.6,26.7 839.7,26.2 837.6,25.8 835.5,25.4 833.2,25.1 830.8,24.9 828.1,24.8 825.1,24.7 820.8,24.6 816.5,24.7 813.5,24.8 810.8,24.9 808.4,25.1 806.1,25.4 804,25.8 802,26.2 800,26.7 798.2,27.2 796.5,27.8 794.8,28.4 793.2,29.1 791.7,29.9 790.3,30.7 789,31.6 787.8,32.6 786.6,33.6 785.5,34.7 784.6,35.8 783.7,37 782.8,38.2 782.1,39.6 781.4,40.9 780.9,42.4 780.4,43.9 780,45.6 779.7,47.3z'),
        @(399, 'F1M970.1,92L970.1,80.4 969.8,80.8 968.4,82 966.9,83.2 965.3,84.3 963.6,85.4 961.8,86.4 959.9,87.2 957.9,88.1 955.8,88.8 953.6,89.5 951.3,90.1 948.9,90.6 946.3,91 943.5,91.4 940.6,91.6 937.4,91.8 933.8,92 928.6,92 923.4,92 919.8,91.8 916.6,91.6 913.7,91.4 910.9,91 908.3,90.6 905.9,90.1 903.6,89.5 901.4,88.8 899.3,88.1 897.3,87.2 895.4,86.4 893.6,85.4 891.9,84.3 890.3,83.2 888.8,82 887.4,80.8 886.1,79.4 884.9,78 883.8,76.5 882.9,74.9 882,73.3 881.2,71.5 880.5,69.7 879.9,67.8 879.4,65.7 879.1,63.5 878.8,61.1 878.7,58.4 878.6,54.5 878.7,50.6 878.8,47.9 879.1,45.5 879.4,43.3 879.9,41.2 880.5,39.3 881.2,37.5 882,35.7 882.9,34.1 883.8,32.5 884.9,31 886.1,29.6 887.4,28.2 888.8,27 890.3,25.8 891.9,24.7 893.6,23.6 895.4,22.6 897.3,21.7 899.3,20.9 901.4,20.2 903.6,19.5 905.9,18.9 908.3,18.4 910.9,18 913.7,17.6 916.6,17.4 919.8,17.2 923.4,17 928.6,17 933.8,17 937.4,17.2 940.6,17.4 943.5,17.6 946.3,18 948.9,18.4 951.3,18.9 953.6,19.5 955.8,20.2 957.9,20.9 959.9,21.7 961.8,22.6 963.6,23.6 965.3,24.7 966.9,25.8 968.4,27 969.8,28.2 970.1,28.6 970.1,-8 978.6,-8 978.6,92z M970.1,54.5L970.1,51.4 969.9,49.2 969.7,47.3 969.4,45.6 969,43.9 968.5,42.4 968,40.9 967.3,39.6 966.6,38.2 965.8,37 964.9,35.8 963.9,34.7 962.8,33.6 961.6,32.6 960.4,31.6 959.1,30.7 957.7,29.9 956.2,29.1 954.6,28.4 953,27.8 951.2,27.2 949.4,26.7 947.5,26.2 945.4,25.8 943.3,25.4 941,25.1 938.6,24.9 935.9,24.8 932.9,24.7 928.6,24.6 924.3,24.7 921.3,24.8 918.6,24.9 916.2,25.1 913.9,25.4 911.8,25.8 909.8,26.2 907.8,26.7 906,27.2 904.3,27.8 902.6,28.4 901,29.1 899.5,29.9 898.1,30.7 896.8,31.6 895.6,32.6 894.4,33.6 893.3,34.7 892.4,35.8 891.5,37 890.6,38.2 889.9,39.6 889.2,40.9 888.7,42.4 888.2,43.9 887.8,45.6 887.5,47.3 887.3,49.2 887.1,51.4 887.1,54.5 887.1,57.6 887.3,59.7 887.5,61.7 887.8,63.4 888.2,65 888.7,66.6 889.2,68.1 889.9,69.4 890.6,70.8 891.5,72 892.4,73.2 893.3,74.3 894.4,75.4 895.6,76.4 896.8,77.4 898.1,78.3 899.5,79.1 901,79.9 902.6,80.6 904.3,81.2 906,81.8 907.8,82.3 909.8,82.8 911.8,83.2 913.9,83.6 916.2,83.8 918.6,84.1 921.3,84.2 924.3,84.3 928.6,84.3 932.9,84.3 935.9,84.2 938.6,84.1 941,83.8 943.3,83.6 945.4,83.2 947.5,82.8 949.4,82.3 951.2,81.8 953,81.2 954.6,80.6 956.2,79.9 957.7,79.1 959.1,78.3 960.4,77.4 961.6,76.4 962.8,75.4 963.9,74.3 964.9,73.2 965.8,72 966.6,70.8 967.3,69.4 968,68.1 968.5,66.6 969,65 969.4,63.4 969.7,61.7 969.9,59.7 970.1,57.6z')
    ) }
    'Needs Attention' = @{ W = 1453.5; G = @(
        @(663, 'F1M3.9,92L3.9,-8 15.3,-8 95.4,82.4 95.4,-8 103.9,-8 103.9,92 92.5,92 12.4,1.6 12.4,92z'),
        @(475, 'F1M161.7,84.3L166,84.3 169,84.2 171.7,84.1 174.1,83.8 176.4,83.6 178.5,83.2 180.6,82.8 182.5,82.3 184.3,81.8 186.1,81.2 187.7,80.6 189.3,79.9 190.8,79.1 192.2,78.3 193.5,77.4 194.7,76.4 195.9,75.4 197,74.3 198,73.2 198.9,72 199.5,71 209.3,71 209.1,71.5 208.3,73.3 207.5,74.9 206.5,76.5 205.4,78 204.2,79.4 202.9,80.8 201.5,82 200,83.2 198.4,84.3 196.7,85.4 194.9,86.4 193,87.2 191,88.1 188.9,88.8 186.7,89.5 184.4,90.1 182,90.6 179.4,91 176.6,91.4 173.7,91.6 170.5,91.8 166.9,92 161.7,92 156.5,92 152.9,91.8 149.7,91.6 146.8,91.4 144,91 141.4,90.6 139,90.1 136.7,89.5 134.5,88.8 132.4,88.1 130.4,87.2 128.5,86.4 126.7,85.4 125,84.3 123.4,83.2 121.9,82 120.5,80.8 119.2,79.4 118,78 116.9,76.5 116,74.9 115.1,73.3 114.3,71.5 113.6,69.7 113,67.8 112.5,65.7 112.2,63.5 111.9,61.1 111.8,58.4 111.7,56.1 111.7,56.1 111.7,54.5 111.8,50.6 111.9,47.9 112.2,45.5 112.5,43.3 113,41.2 113.6,39.3 114.3,37.5 115.1,35.7 116,34.1 116.9,32.5 118,31 119.2,29.6 120.5,28.2 121.9,27 123.4,25.8 125,24.7 126.7,23.6 128.5,22.6 130.4,21.7 132.4,20.9 134.5,20.2 136.7,19.5 139,18.9 141.4,18.4 144,18 146.8,17.6 149.7,17.4 152.9,17.2 156.5,17 161.7,17 166.9,17 170.5,17.2 173.7,17.4 176.6,17.6 179.4,18 182,18.4 184.4,18.9 186.7,19.5 188.9,20.2 191,20.9 193,21.7 194.9,22.6 196.7,23.6 198.4,24.7 200,25.8 201.5,27 202.9,28.2 204.2,29.6 205.4,31 206.5,32.5 207.5,34.1 208.3,35.7 209.1,37.5 209.8,39.3 210.4,41.2 210.9,43.3 211.2,45.5 211.5,47.9 211.7,50.6 211.7,54.5 211.7,56.1 120.2,56.1 120.2,57.6 120.4,59.7 120.6,61.7 120.9,63.4 121.3,65 121.8,66.6 122.3,68.1 123,69.4 123.7,70.8 124.6,72 125.5,73.2 126.4,74.3 127.5,75.4 128.7,76.4 129.9,77.4 131.2,78.3 132.6,79.1 134.1,79.9 135.7,80.6 137.4,81.2 139.1,81.8 140.9,82.3 142.9,82.8 144.9,83.2 147,83.6 149.3,83.8 151.7,84.1 154.4,84.2 157.4,84.3z M120.5,48.4L202.9,48.4 202.8,47.3 202.5,45.6 202.1,43.9 201.6,42.4 201.1,40.9 200.4,39.6 199.7,38.2 198.9,37 198,35.8 197,34.7 195.9,33.6 194.7,32.6 193.5,31.6 192.2,30.7 190.8,29.9 189.3,29.1 187.7,28.4 186.1,27.8 184.3,27.2 182.5,26.7 180.6,26.2 178.5,25.8 176.4,25.4 174.1,25.1 171.7,24.9 169,24.8 166,24.7 161.7,24.6 157.4,24.7 154.4,24.8 151.7,24.9 149.3,25.1 147,25.4 144.9,25.8 142.9,26.2 140.9,26.7 139.1,27.2 137.4,27.8 135.7,28.4 134.1,29.1 132.6,29.9 131.2,30.7 129.9,31.6 128.7,32.6 127.5,33.6 126.4,34.7 125.5,35.8 124.6,37 123.7,38.2 123,39.6 122.3,40.9 121.8,42.4 121.3,43.9 120.9,45.6 120.6,47.3z'),
        @(475, 'F1M269.5,84.3L273.8,84.3 276.8,84.2 279.5,84.1 281.9,83.8 284.2,83.6 286.3,83.2 288.4,82.8 290.3,82.3 292.1,81.8 293.9,81.2 295.5,80.6 297.1,79.9 298.6,79.1 300,78.3 301.3,77.4 302.5,76.4 303.7,75.4 304.8,74.3 305.8,73.2 306.7,72 307.3,71 317.1,71 316.9,71.5 316.1,73.3 315.3,74.9 314.3,76.5 313.2,78 312,79.4 310.7,80.8 309.3,82 307.8,83.2 306.2,84.3 304.5,85.4 302.7,86.4 300.8,87.2 298.8,88.1 296.7,88.8 294.5,89.5 292.2,90.1 289.8,90.6 287.2,91 284.4,91.4 281.5,91.6 278.3,91.8 274.7,92 269.5,92 264.3,92 260.7,91.8 257.5,91.6 254.6,91.4 251.8,91 249.2,90.6 246.8,90.1 244.5,89.5 242.3,88.8 240.2,88.1 238.2,87.2 236.3,86.4 234.5,85.4 232.8,84.3 231.2,83.2 229.7,82 228.3,80.8 227,79.4 225.8,78 224.7,76.5 223.8,74.9 222.9,73.3 222.1,71.5 221.4,69.7 220.8,67.8 220.3,65.7 220,63.5 219.7,61.1 219.6,58.4 219.5,56.1 219.5,56.1 219.5,54.5 219.6,50.6 219.7,47.9 220,45.5 220.3,43.3 220.8,41.2 221.4,39.3 222.1,37.5 222.9,35.7 223.8,34.1 224.7,32.5 225.8,31 227,29.6 228.3,28.2 229.7,27 231.2,25.8 232.8,24.7 234.5,23.6 236.3,22.6 238.2,21.7 240.2,20.9 242.3,20.2 244.5,19.5 246.8,18.9 249.2,18.4 251.8,18 254.6,17.6 257.5,17.4 260.7,17.2 264.3,17 269.5,17 274.7,17 278.3,17.2 281.5,17.4 284.4,17.6 287.2,18 289.8,18.4 292.2,18.9 294.5,19.5 296.7,20.2 298.8,20.9 300.8,21.7 302.7,22.6 304.5,23.6 306.2,24.7 307.8,25.8 309.3,27 310.7,28.2 312,29.6 313.2,31 314.3,32.5 315.3,34.1 316.1,35.7 316.9,37.5 317.6,39.3 318.2,41.2 318.7,43.3 319,45.5 319.3,47.9 319.5,50.6 319.5,54.5 319.5,56.1 228,56.1 228,57.6 228.2,59.7 228.4,61.7 228.7,63.4 229.1,65 229.6,66.6 230.1,68.1 230.8,69.4 231.5,70.8 232.4,72 233.3,73.2 234.2,74.3 235.3,75.4 236.5,76.4 237.7,77.4 239,78.3 240.4,79.1 241.9,79.9 243.5,80.6 245.2,81.2 246.9,81.8 248.7,82.3 250.7,82.8 252.7,83.2 254.8,83.6 257.1,83.8 259.5,84.1 262.2,84.2 265.2,84.3z M228.3,48.4L310.7,48.4 310.6,47.3 310.3,45.6 309.9,43.9 309.4,42.4 308.9,40.9 308.2,39.6 307.5,38.2 306.7,37 305.8,35.8 304.8,34.7 303.7,33.6 302.5,32.6 301.3,31.6 300,30.7 298.6,29.9 297.1,29.1 295.5,28.4 293.9,27.8 292.1,27.2 290.3,26.7 288.4,26.2 286.3,25.8 284.2,25.4 281.9,25.1 279.5,24.9 276.8,24.8 273.8,24.7 269.5,24.6 265.2,24.7 262.2,24.8 259.5,24.9 257.1,25.1 254.8,25.4 252.7,25.8 250.7,26.2 248.7,26.7 246.9,27.2 245.2,27.8 243.5,28.4 241.9,29.1 240.4,29.9 239,30.7 237.7,31.6 236.5,32.6 235.3,33.6 234.2,34.7 233.3,35.8 232.4,37 231.5,38.2 230.8,39.6 230.1,40.9 229.6,42.4 229.1,43.9 228.7,45.6 228.4,47.3z'),
        @(399, 'F1M418.8,92L418.8,80.4 418.5,80.8 417.1,82 415.6,83.2 414,84.3 412.3,85.4 410.5,86.4 408.6,87.2 406.6,88.1 404.5,88.8 402.3,89.5 400,90.1 397.6,90.6 395,91 392.2,91.4 389.3,91.6 386.1,91.8 382.5,92 377.3,92 372.1,92 368.5,91.8 365.3,91.6 362.4,91.4 359.6,91 357,90.6 354.6,90.1 352.3,89.5 350.1,88.8 348,88.1 346,87.2 344.1,86.4 342.3,85.4 340.6,84.3 339,83.2 337.5,82 336.1,80.8 334.8,79.4 333.6,78 332.5,76.5 331.6,74.9 330.7,73.3 329.9,71.5 329.2,69.7 328.6,67.8 328.1,65.7 327.8,63.5 327.5,61.1 327.4,58.4 327.3,54.5 327.4,50.6 327.5,47.9 327.8,45.5 328.1,43.3 328.6,41.2 329.2,39.3 329.9,37.5 330.7,35.7 331.6,34.1 332.5,32.5 333.6,31 334.8,29.6 336.1,28.2 337.5,27 339,25.8 340.6,24.7 342.3,23.6 344.1,22.6 346,21.7 348,20.9 350.1,20.2 352.3,19.5 354.6,18.9 357,18.4 359.6,18 362.4,17.6 365.3,17.4 368.5,17.2 372.1,17 377.3,17 382.5,17 386.1,17.2 389.3,17.4 392.2,17.6 395,18 397.6,18.4 400,18.9 402.3,19.5 404.5,20.2 406.6,20.9 408.6,21.7 410.5,22.6 412.3,23.6 414,24.7 415.6,25.8 417.1,27 418.5,28.2 418.8,28.6 418.8,-8 427.3,-8 427.3,92z M418.8,54.5L418.8,51.4 418.6,49.2 418.4,47.3 418.1,45.6 417.7,43.9 417.2,42.4 416.7,40.9 416,39.6 415.3,38.2 414.5,37 413.6,35.8 412.6,34.7 411.5,33.6 410.3,32.6 409.1,31.6 407.8,30.7 406.4,29.9 404.9,29.1 403.3,28.4 401.7,27.8 399.9,27.2 398.1,26.7 396.2,26.2 394.1,25.8 392,25.4 389.7,25.1 387.3,24.9 384.6,24.8 381.6,24.7 377.3,24.6 373,24.7 370,24.8 367.3,24.9 364.9,25.1 362.6,25.4 360.5,25.8 358.5,26.2 356.5,26.7 354.7,27.2 353,27.8 351.3,28.4 349.7,29.1 348.2,29.9 346.8,30.7 345.5,31.6 344.3,32.6 343.1,33.6 342,34.7 341.1,35.8 340.2,37 339.3,38.2 338.6,39.6 337.9,40.9 337.4,42.4 336.9,43.9 336.5,45.6 336.2,47.3 336,49.2 335.8,51.4 335.8,54.5 335.8,57.6 336,59.7 336.2,61.7 336.5,63.4 336.9,65 337.4,66.6 337.9,68.1 338.6,69.4 339.3,70.8 340.2,72 341.1,73.2 342,74.3 343.1,75.4 344.3,76.4 345.5,77.4 346.8,78.3 348.2,79.1 349.7,79.9 351.3,80.6 353,81.2 354.7,81.8 356.5,82.3 358.5,82.8 360.5,83.2 362.6,83.6 364.9,83.8 367.3,84.1 370,84.2 373,84.3 377.3,84.3 381.6,84.3 384.6,84.2 387.3,84.1 389.7,83.8 392,83.6 394.1,83.2 396.2,82.8 398.1,82.3 399.9,81.8 401.7,81.2 403.3,80.6 404.9,79.9 406.4,79.1 407.8,78.3 409.1,77.4 410.3,76.4 411.5,75.4 412.6,74.3 413.6,73.2 414.5,72 415.3,70.8 416,69.4 416.7,68.1 417.2,66.6 417.7,65 418.1,63.4 418.4,61.7 418.6,59.7 418.8,57.6z'),
        @(679, 'F1M485.1,50.7L485.1,50.7 490.3,50.7 493.9,50.8 497.1,50.9 500,51 502.8,51.2 505.4,51.5 507.8,51.7 510.1,52.1 512.3,52.4 514.4,52.8 516.4,53.3 518.3,53.8 520.1,54.3 521.8,54.9 523.4,55.5 524.9,56.2 526.3,56.9 527.6,57.6 528.8,58.4 529.9,59.2 530.9,60.1 531.7,61 532.5,61.9 533.2,63 533.8,64 534.3,65.2 534.6,66.4 534.9,67.7 535.1,69.2 535.1,71.3 535.1,73.5 534.9,75 534.6,76.3 534.3,77.5 533.8,78.6 533.2,79.7 532.5,80.7 531.7,81.7 530.9,82.6 529.9,83.5 528.8,84.3 527.6,85.1 526.3,85.8 524.9,86.5 523.4,87.2 521.8,87.8 520.1,88.4 518.3,88.9 516.4,89.4 514.4,89.8 512.3,90.2 510.1,90.6 507.8,90.9 505.4,91.2 502.8,91.5 500,91.6 497.1,91.8 493.9,91.9 490.3,92 485.1,92 479.9,92 476.3,91.9 473.1,91.8 470.2,91.6 467.4,91.5 464.8,91.2 462.4,90.9 460.1,90.6 457.9,90.2 455.8,89.8 453.8,89.4 451.9,88.9 450.1,88.4 448.4,87.8 446.8,87.2 445.3,86.5 443.9,85.8 442.6,85.1 441.4,84.3 440.3,83.5 439.4,82.6 438.5,81.7 437.7,80.7 437,79.7 436.4,78.6 435.9,77.5 435.6,76.3 435.3,75 435.2,73.5 435.1,71.3 435.2,69.2 435.3,67.7 435.4,67.2 444.4,67.2 444.3,67.4 444,68.2 443.8,69 443.6,70 443.6,71.3 443.6,72.7 443.8,73.6 444,74.5 444.3,75.2 444.7,75.9 445.2,76.6 445.7,77.2 446.4,77.8 447.1,78.4 448,79 448.9,79.5 449.8,80 450.9,80.4 452.1,80.9 453.3,81.3 454.6,81.7 456,82.1 457.5,82.4 459.1,82.7 460.8,83 462.5,83.2 464.3,83.5 466.3,83.7 468.3,83.9 470.4,84 472.7,84.1 475.1,84.2 477.8,84.3 480.8,84.3 485.1,84.3 489.4,84.3 492.4,84.3 495.1,84.2 497.5,84.1 499.8,84 501.9,83.9 504,83.7 505.9,83.5 507.7,83.2 509.5,83 511.1,82.7 512.7,82.4 514.2,82.1 515.6,81.7 516.9,81.3 518.1,80.9 519.3,80.4 520.4,80 521.4,79.5 522.3,79 523.1,78.4 523.8,77.8 524.5,77.2 525,76.6 525.5,75.9 525.9,75.2 526.2,74.5 526.4,73.6 526.6,72.7 526.6,71.3 526.6,70 526.4,69 526.2,68.2 525.9,67.4 525.8,67.2 525.5,66.7 525,66.1 524.5,65.4 523.8,64.8 523.1,64.2 522.3,63.7 521.4,63.2 520.4,62.7 519.3,62.2 518.1,61.8 516.9,61.4 515.6,61 514.2,60.6 512.7,60.3 511.1,60 509.5,59.7 507.7,59.4 505.9,59.2 504,59 501.9,58.8 499.8,58.7 497.5,58.5 495.1,58.4 492.4,58.4 489.4,58.3 485.1,58.3 485.1,58.3 479.9,58.3 476.3,58.2 473.1,58.1 470.2,58 467.4,57.8 464.8,57.5 462.4,57.3 460.1,56.9 457.9,56.6 455.8,56.2 453.8,55.7 451.9,55.2 450.1,54.7 448.4,54.1 446.8,53.5 445.3,52.8 443.9,52.1 442.6,51.4 441.4,50.6 440.3,49.8 439.4,48.9 438.5,48 437.7,47 437,46 436.4,45 435.9,43.8 435.6,42.6 435.3,41.3 435.2,39.8 435.1,37.7 435.2,35.5 435.3,34 435.6,32.7 435.9,31.5 436.4,30.4 437,29.3 437.7,28.3 438.5,27.3 439.4,26.4 440.3,25.5 441.4,24.7 442.6,23.9 443.9,23.2 445.3,22.5 446.8,21.8 448.4,21.2 450.1,20.6 451.9,20.1 453.8,19.6 455.8,19.2 457.9,18.8 460.1,18.4 462.4,18.1 464.8,17.8 467.4,17.5 470.2,17.3 473.1,17.2 476.3,17.1 479.9,17 485.1,17 490.3,17 493.9,17.1 497.1,17.2 500,17.3 502.8,17.5 505.4,17.8 507.8,18.1 510.1,18.4 512.3,18.8 514.4,19.2 516.4,19.6 518.3,20.1 520.1,20.6 521.8,21.2 523.4,21.8 524.9,22.5 526.3,23.2 527.6,23.9 528.8,24.7 529.9,25.5 530.9,26.4 531.7,27.3 532.5,28.3 533.2,29.3 533.8,30.4 534.3,31.5 534.6,32.7 534.9,34 535.1,35.5 535.1,37.7 535.1,39.8 534.9,41.3 534.8,41.8 525.8,41.8 525.9,41.5 526.2,40.8 526.4,39.9 526.6,39 526.6,37.7 526.6,36.3 526.4,35.4 526.2,34.5 525.9,33.8 525.5,33.1 525,32.4 524.5,31.7 523.8,31.1 523.1,30.6 522.3,30 521.4,29.5 520.4,29 519.3,28.5 518.1,28.1 516.9,27.7 515.6,27.3 514.2,26.9 512.7,26.6 511.1,26.3 509.5,26 507.7,25.8 505.9,25.5 504,25.3 501.9,25.1 499.8,25 497.5,24.9 495.1,24.8 492.4,24.7 489.4,24.7 485.1,24.6 480.8,24.7 477.8,24.7 475.1,24.8 472.7,24.9 470.4,25 468.3,25.1 466.3,25.3 464.3,25.5 462.5,25.8 460.8,26 459.1,26.3 457.5,26.6 456,26.9 454.6,27.3 453.3,27.7 452.1,28.1 450.9,28.5 449.8,29 448.9,29.5 448,30 447.1,30.6 446.4,31.1 445.7,31.7 445.2,32.4 444.7,33.1 444.3,33.8 444,34.5 443.8,35.4 443.6,36.3 443.6,37.7 443.6,39 443.8,39.9 444,40.8 444.3,41.5 444.4,41.8 444.7,42.3 445.2,42.9 445.7,43.6 446.4,44.2 447.1,44.7 448,45.3 448.9,45.8 449.8,46.3 450.9,46.8 452.1,47.2 453.3,47.6 454.6,48 456,48.4 457.5,48.7 459.1,49 460.8,49.3 462.5,49.6 464.3,49.8 466.3,50 468.3,50.2 470.4,50.3 472.7,50.5 475.1,50.5 477.8,50.6 480.8,50.7z'),
        @(363, 'F1M582.9,92L628.2,-8 637.6,-8 682.9,92 673.6,92 661.6,65.6 604.2,65.6 592.2,92z M607.6,58L658.2,58 632.9,2.3z'),
        @(461, 'F1M712.7,69.6L712.7,24.6 690.7,24.6 690.7,17 712.7,17 712.7,0 721.2,0 721.2,17 770.7,17 770.7,24.6 721.2,24.6 721.2,69.5 721.2,71 721.3,72.1 721.5,73.1 721.7,73.9 722,74.7 722.4,75.5 722.8,76.2 723.3,76.9 723.8,77.6 724.4,78.2 724.7,78.5 724.7,78.5 725.1,78.8 725.8,79.4 726.6,79.9 727.4,80.4 728.3,80.9 729.3,81.3 730.3,81.7 731.4,82.1 732.6,82.5 733.8,82.8 735.1,83.1 736.4,83.3 737.9,83.6 739.3,83.8 740.9,84 742.6,84.1 744.4,84.2 746.3,84.3 748.6,84.3 751.7,84.3 754.9,84.3 757.1,84.3 759,84.2 760.8,84.1 762.5,84 764.1,83.8 765.6,83.6 767,83.3 768.3,83.1 769.6,82.8 770.8,82.5 772,82.1 773.1,81.7 774.1,81.3 775.1,80.9 776,80.4 776.8,79.9 777.6,79.4 778.3,78.8 778.7,78.5 789.3,78.5 789.2,78.6 788.7,79.7 788.1,80.8 787.4,81.8 786.6,82.7 785.8,83.6 784.8,84.4 783.8,85.3 782.7,86 781.6,86.7 780.3,87.4 779,88 777.6,88.6 776.1,89.1 774.6,89.6 772.9,90.1 771.2,90.5 769.4,90.8 767.5,91.1 765.5,91.4 763.4,91.6 761.1,91.8 758.6,91.9 755.7,92 751.7,92 747.7,92 744.8,91.9 742.3,91.8 740.1,91.6 737.9,91.4 735.9,91.1 734,90.8 732.2,90.5 730.5,90.1 728.8,89.6 727.3,89.1 725.8,88.6 724.4,88 723.1,87.4 721.8,86.7 720.7,86 719.6,85.3 718.6,84.4 717.6,83.6 716.8,82.7 716,81.8 715.3,80.8 714.7,79.7 714.2,78.6 714.1,78.5 714.1,78.5 713.7,77.5 713.4,76.2 713.1,74.9 712.9,73.5 712.7,71.8 712.7,69.6z'),
        @(461, 'F1M819.1,69.6L819.1,24.6 797.1,24.6 797.1,17 819.1,17 819.1,0 827.6,0 827.6,17 877.1,17 877.1,24.6 827.6,24.6 827.6,69.5 827.6,71 827.7,72.1 827.9,73.1 828.1,73.9 828.4,74.7 828.8,75.5 829.2,76.2 829.7,76.9 830.2,77.6 830.8,78.2 831.1,78.5 831.1,78.5 831.5,78.8 832.2,79.4 833,79.9 833.8,80.4 834.7,80.9 835.7,81.3 836.7,81.7 837.8,82.1 839,82.5 840.2,82.8 841.5,83.1 842.8,83.3 844.3,83.6 845.7,83.8 847.3,84 849,84.1 850.8,84.2 852.7,84.3 855,84.3 858.1,84.3 861.3,84.3 863.5,84.3 865.4,84.2 867.2,84.1 868.9,84 870.5,83.8 872,83.6 873.4,83.3 874.7,83.1 876,82.8 877.2,82.5 878.4,82.1 879.5,81.7 880.5,81.3 881.5,80.9 882.4,80.4 883.2,79.9 884,79.4 884.7,78.8 885.1,78.5 895.7,78.5 895.6,78.6 895.1,79.7 894.5,80.8 893.8,81.8 893,82.7 892.2,83.6 891.2,84.4 890.2,85.3 889.1,86 888,86.7 886.7,87.4 885.4,88 884,88.6 882.5,89.1 881,89.6 879.3,90.1 877.6,90.5 875.8,90.8 873.9,91.1 871.9,91.4 869.8,91.6 867.5,91.8 865,91.9 862.1,92 858.1,92 854.1,92 851.2,91.9 848.7,91.8 846.5,91.6 844.3,91.4 842.3,91.1 840.4,90.8 838.6,90.5 836.9,90.1 835.2,89.6 833.7,89.1 832.2,88.6 830.8,88 829.5,87.4 828.2,86.7 827.1,86 826,85.3 825,84.4 824,83.6 823.2,82.7 822.4,81.8 821.7,80.8 821.1,79.7 820.6,78.6 820.5,78.5 820.5,78.5 820.1,77.5 819.8,76.2 819.5,74.9 819.3,73.5 819.1,71.8 819.1,69.6z'),
        @(475, 'F1M953.5,84.3L957.8,84.3 960.8,84.2 963.5,84.1 965.9,83.8 968.2,83.6 970.3,83.2 972.4,82.8 974.3,82.3 976.1,81.8 977.9,81.2 979.5,80.6 981.1,79.9 982.6,79.1 984,78.3 985.3,77.4 986.5,76.4 987.7,75.4 988.8,74.3 989.8,73.2 990.7,72 991.3,71 1001.1,71 1000.9,71.5 1000.1,73.3 999.3,74.9 998.3,76.5 997.2,78 996,79.4 994.7,80.8 993.3,82 991.8,83.2 990.2,84.3 988.5,85.4 986.7,86.4 984.8,87.2 982.8,88.1 980.7,88.8 978.5,89.5 976.2,90.1 973.8,90.6 971.2,91 968.4,91.4 965.5,91.6 962.3,91.8 958.7,92 953.5,92 948.3,92 944.7,91.8 941.5,91.6 938.6,91.4 935.8,91 933.2,90.6 930.8,90.1 928.5,89.5 926.3,88.8 924.2,88.1 922.2,87.2 920.3,86.4 918.5,85.4 916.8,84.3 915.2,83.2 913.7,82 912.3,80.8 911,79.4 909.8,78 908.7,76.5 907.8,74.9 906.9,73.3 906.1,71.5 905.4,69.7 904.8,67.8 904.3,65.7 904,63.5 903.7,61.1 903.6,58.4 903.5,56.1 903.5,56.1 903.5,54.5 903.6,50.6 903.7,47.9 904,45.5 904.3,43.3 904.8,41.2 905.4,39.3 906.1,37.5 906.9,35.7 907.8,34.1 908.7,32.5 909.8,31 911,29.6 912.3,28.2 913.7,27 915.2,25.8 916.8,24.7 918.5,23.6 920.3,22.6 922.2,21.7 924.2,20.9 926.3,20.2 928.5,19.5 930.8,18.9 933.2,18.4 935.8,18 938.6,17.6 941.5,17.4 944.7,17.2 948.3,17 953.5,17 958.7,17 962.3,17.2 965.5,17.4 968.4,17.6 971.2,18 973.8,18.4 976.2,18.9 978.5,19.5 980.7,20.2 982.8,20.9 984.8,21.7 986.7,22.6 988.5,23.6 990.2,24.7 991.8,25.8 993.3,27 994.7,28.2 996,29.6 997.2,31 998.3,32.5 999.3,34.1 1000.1,35.7 1000.9,37.5 1001.6,39.3 1002.2,41.2 1002.7,43.3 1003,45.5 1003.3,47.9 1003.5,50.6 1003.5,54.5 1003.5,56.1 912,56.1 912,57.6 912.2,59.7 912.4,61.7 912.7,63.4 913.1,65 913.6,66.6 914.1,68.1 914.8,69.4 915.5,70.8 916.4,72 917.3,73.2 918.2,74.3 919.3,75.4 920.5,76.4 921.7,77.4 923,78.3 924.4,79.1 925.9,79.9 927.5,80.6 929.2,81.2 930.9,81.8 932.7,82.3 934.7,82.8 936.7,83.2 938.8,83.6 941.1,83.8 943.5,84.1 946.2,84.2 949.2,84.3z M912.3,48.4L994.7,48.4 994.6,47.3 994.3,45.6 993.9,43.9 993.4,42.4 992.9,40.9 992.2,39.6 991.5,38.2 990.7,37 989.8,35.8 988.8,34.7 987.7,33.6 986.5,32.6 985.3,31.6 984,30.7 982.6,29.9 981.1,29.1 979.5,28.4 977.9,27.8 976.1,27.2 974.3,26.7 972.4,26.2 970.3,25.8 968.2,25.4 965.9,25.1 963.5,24.9 960.8,24.8 957.8,24.7 953.5,24.6 949.2,24.7 946.2,24.8 943.5,24.9 941.1,25.1 938.8,25.4 936.7,25.8 934.7,26.2 932.7,26.7 930.9,27.2 929.2,27.8 927.5,28.4 925.9,29.1 924.4,29.9 923,30.7 921.7,31.6 920.5,32.6 919.3,33.6 918.2,34.7 917.3,35.8 916.4,37 915.5,38.2 914.8,39.6 914.1,40.9 913.6,42.4 913.1,43.9 912.7,45.6 912.4,47.3z'),
        @(460, 'F1M1011.3,92L1011.3,17 1019.8,17 1019.8,28.6 1020.1,28.2 1021.5,27 1023,25.8 1024.6,24.7 1026.3,23.6 1028.1,22.6 1030,21.7 1032,20.9 1034.1,20.2 1036.3,19.5 1038.6,18.9 1041,18.4 1043.6,18 1046.4,17.6 1049.3,17.4 1052.5,17.2 1056.1,17 1061.3,17 1066.5,17 1070.1,17.2 1073.3,17.4 1076.2,17.6 1079,18 1081.6,18.4 1084,18.9 1086.3,19.5 1088.5,20.2 1090.6,20.9 1092.6,21.7 1094.5,22.6 1096.3,23.6 1098,24.7 1099.6,25.8 1101.1,27 1102.5,28.2 1103.8,29.6 1105,31 1106.1,32.5 1107.1,34.1 1107.9,35.7 1108.7,37.5 1109.4,39.3 1110,41.2 1110.5,43.3 1110.8,45.5 1111.1,47.9 1111.3,50.6 1111.3,54.4 1111.3,54.4 1111.3,92 1102.8,92 1102.8,54.5 1102.8,51.4 1102.6,49.2 1102.4,47.3 1102.1,45.6 1101.7,43.9 1101.2,42.4 1100.7,40.9 1100,39.6 1099.3,38.2 1098.5,37 1097.6,35.8 1096.6,34.7 1095.5,33.6 1094.3,32.6 1093.1,31.6 1091.8,30.7 1090.4,29.9 1088.9,29.1 1087.3,28.4 1085.7,27.8 1083.9,27.2 1082.1,26.7 1080.2,26.2 1078.1,25.8 1076,25.4 1073.7,25.1 1071.3,24.9 1068.6,24.8 1065.6,24.7 1061.3,24.6 1057,24.7 1054,24.8 1051.3,24.9 1048.9,25.1 1046.6,25.4 1044.5,25.8 1042.5,26.2 1040.5,26.7 1038.7,27.2 1037,27.8 1035.3,28.4 1033.7,29.1 1032.2,29.9 1030.8,30.7 1029.5,31.6 1028.3,32.6 1027.1,33.6 1026,34.7 1025.1,35.8 1024.2,37 1023.3,38.2 1022.6,39.6 1021.9,40.9 1021.4,42.4 1020.9,43.9 1020.5,45.6 1020.2,47.3 1020,49.2 1019.8,51.4 1019.8,54.5 1019.8,92z'),
        @(461, 'F1M1141.1,69.6L1141.1,24.6 1119.1,24.6 1119.1,17 1141.1,17 1141.1,0 1149.6,0 1149.6,17 1199.1,17 1199.1,24.6 1149.6,24.6 1149.6,69.5 1149.6,71 1149.7,72.1 1149.9,73.1 1150.1,73.9 1150.4,74.7 1150.8,75.5 1151.2,76.2 1151.7,76.9 1152.2,77.6 1152.8,78.2 1153.1,78.5 1153.1,78.5 1153.5,78.8 1154.2,79.4 1155,79.9 1155.8,80.4 1156.7,80.9 1157.7,81.3 1158.7,81.7 1159.8,82.1 1161,82.5 1162.2,82.8 1163.5,83.1 1164.8,83.3 1166.3,83.6 1167.7,83.8 1169.3,84 1171,84.1 1172.8,84.2 1174.7,84.3 1177,84.3 1180.1,84.3 1183.3,84.3 1185.5,84.3 1187.4,84.2 1189.2,84.1 1190.9,84 1192.5,83.8 1194,83.6 1195.4,83.3 1196.7,83.1 1198,82.8 1199.2,82.5 1200.4,82.1 1201.5,81.7 1202.5,81.3 1203.5,80.9 1204.4,80.4 1205.2,79.9 1206,79.4 1206.7,78.8 1207.1,78.5 1217.7,78.5 1217.6,78.6 1217.1,79.7 1216.5,80.8 1215.8,81.8 1215,82.7 1214.2,83.6 1213.2,84.4 1212.2,85.3 1211.1,86 1210,86.7 1208.7,87.4 1207.4,88 1206,88.6 1204.5,89.1 1203,89.6 1201.3,90.1 1199.6,90.5 1197.8,90.8 1195.9,91.1 1193.9,91.4 1191.8,91.6 1189.5,91.8 1187,91.9 1184.1,92 1180.1,92 1176.1,92 1173.2,91.9 1170.7,91.8 1168.5,91.6 1166.3,91.4 1164.3,91.1 1162.4,90.8 1160.6,90.5 1158.9,90.1 1157.2,89.6 1155.7,89.1 1154.2,88.6 1152.8,88 1151.5,87.4 1150.2,86.7 1149.1,86 1148,85.3 1147,84.4 1146,83.6 1145.2,82.7 1144.4,81.8 1143.7,80.8 1143.1,79.7 1142.6,78.6 1142.5,78.5 1142.5,78.5 1142.1,77.5 1141.8,76.2 1141.5,74.9 1141.3,73.5 1141.1,71.8 1141.1,69.6z'),
        @(167, 'F1M1225.5,92L1225.5,17 1234,17 1234,92z M1225.5,4.5L1225.5,-4 1234,-4 1234,4.5z'),
        @(290, 'F1M1341.8,50.6L1341.8,54.5 1341.8,58.4 1341.6,61.1 1341.3,63.5 1341,65.7 1340.5,67.8 1339.9,69.7 1339.2,71.5 1338.4,73.3 1337.6,74.9 1336.6,76.5 1335.5,78 1334.3,79.4 1333,80.8 1331.6,82 1330.1,83.2 1328.5,84.3 1326.8,85.4 1325,86.4 1323.1,87.2 1321.1,88.1 1319,88.8 1316.8,89.5 1314.5,90.1 1312.1,90.6 1309.5,91 1306.7,91.4 1303.8,91.6 1300.6,91.8 1297,92 1291.8,92 1286.6,92 1283,91.8 1279.8,91.6 1276.9,91.4 1274.1,91 1271.5,90.6 1269.1,90.1 1266.8,89.5 1264.6,88.8 1262.5,88.1 1260.5,87.2 1258.6,86.4 1256.8,85.4 1255.1,84.3 1253.5,83.2 1252,82 1250.6,80.8 1249.3,79.4 1248.1,78 1247,76.5 1246.1,74.9 1245.2,73.3 1244.4,71.5 1243.7,69.7 1243.1,67.8 1242.6,65.7 1242.3,63.5 1242,61.1 1241.9,58.4 1241.8,54.5 1241.9,50.6 1242,47.9 1242.3,45.5 1242.6,43.3 1243.1,41.2 1243.7,39.3 1244.4,37.5 1245.2,35.7 1246.1,34.1 1247,32.5 1248.1,31 1249.3,29.6 1250.6,28.2 1252,27 1253.5,25.8 1255.1,24.7 1256.8,23.6 1258.6,22.6 1260.5,21.7 1262.5,20.9 1264.6,20.2 1266.8,19.5 1269.1,18.9 1271.5,18.4 1274.1,18 1276.9,17.6 1279.8,17.4 1283,17.2 1286.6,17 1291.8,17 1297,17 1300.6,17.2 1303.8,17.4 1306.7,17.6 1309.5,18 1312.1,18.4 1314.5,18.9 1316.8,19.5 1319,20.2 1321.1,20.9 1323.1,21.7 1325,22.6 1326.8,23.6 1328.5,24.7 1330.1,25.8 1331.6,27 1333,28.2 1334.3,29.6 1335.5,31 1336.6,32.5 1337.6,34.1 1338.4,35.7 1339.2,37.5 1339.9,39.3 1340.5,41.2 1341,43.3 1341.3,45.5 1341.6,47.9z M1333.3,54.5L1333.3,51.4 1333.1,49.2 1332.9,47.3 1332.6,45.6 1332.2,43.9 1331.7,42.4 1331.2,40.9 1330.5,39.6 1329.8,38.2 1329,37 1328.1,35.8 1327.1,34.7 1326,33.6 1324.8,32.6 1323.6,31.6 1322.3,30.7 1320.9,29.9 1319.4,29.1 1317.8,28.4 1316.2,27.8 1314.4,27.2 1312.6,26.7 1310.7,26.2 1308.6,25.8 1306.5,25.4 1304.2,25.1 1301.8,24.9 1299.1,24.8 1296.1,24.7 1291.8,24.6 1287.5,24.7 1284.5,24.8 1281.8,24.9 1279.4,25.1 1277.1,25.4 1275,25.8 1273,26.2 1271,26.7 1269.2,27.2 1267.5,27.8 1265.8,28.4 1264.2,29.1 1262.7,29.9 1261.3,30.7 1260,31.6 1258.8,32.6 1257.6,33.6 1256.5,34.7 1255.6,35.8 1254.7,37 1253.8,38.2 1253.1,39.6 1252.4,40.9 1251.9,42.4 1251.4,43.9 1251,45.6 1250.7,47.3 1250.5,49.2 1250.3,51.4 1250.3,54.5 1250.3,57.6 1250.5,59.7 1250.7,61.7 1251,63.4 1251.4,65 1251.9,66.6 1252.4,68.1 1253.1,69.4 1253.8,70.8 1254.7,72 1255.6,73.2 1256.5,74.3 1257.6,75.4 1258.8,76.4 1260,77.4 1261.3,78.3 1262.7,79.1 1264.2,79.9 1265.8,80.6 1267.5,81.2 1269.2,81.8 1271,82.3 1273,82.8 1275,83.2 1277.1,83.6 1279.4,83.8 1281.8,84.1 1284.5,84.2 1287.5,84.3 1291.8,84.3 1296.1,84.3 1299.1,84.2 1301.8,84.1 1304.2,83.8 1306.5,83.6 1308.6,83.2 1310.7,82.8 1312.6,82.3 1314.4,81.8 1316.2,81.2 1317.8,80.6 1319.4,79.9 1320.9,79.1 1322.3,78.3 1323.6,77.4 1324.8,76.4 1326,75.4 1327.1,74.3 1328.1,73.2 1329,72 1329.8,70.8 1330.5,69.4 1331.2,68.1 1331.7,66.6 1332.2,65 1332.6,63.4 1332.9,61.7 1333.1,59.7 1333.3,57.6z'),
        @(460, 'F1M1349.6,92L1349.6,17 1358.1,17 1358.1,28.6 1358.4,28.2 1359.8,27 1361.3,25.8 1362.9,24.7 1364.6,23.6 1366.4,22.6 1368.3,21.7 1370.3,20.9 1372.4,20.2 1374.6,19.5 1376.9,18.9 1379.3,18.4 1381.9,18 1384.7,17.6 1387.6,17.4 1390.8,17.2 1394.4,17 1399.6,17 1404.8,17 1408.4,17.2 1411.6,17.4 1414.5,17.6 1417.3,18 1419.9,18.4 1422.3,18.9 1424.6,19.5 1426.8,20.2 1428.9,20.9 1430.9,21.7 1432.8,22.6 1434.6,23.6 1436.3,24.7 1437.9,25.8 1439.4,27 1440.8,28.2 1442.1,29.6 1443.3,31 1444.4,32.5 1445.4,34.1 1446.2,35.7 1447,37.5 1447.7,39.3 1448.3,41.2 1448.8,43.3 1449.1,45.5 1449.4,47.9 1449.6,50.6 1449.6,54.4 1449.6,54.4 1449.6,92 1441.1,92 1441.1,54.5 1441.1,51.4 1440.9,49.2 1440.7,47.3 1440.4,45.6 1440,43.9 1439.5,42.4 1439,40.9 1438.3,39.6 1437.6,38.2 1436.8,37 1435.9,35.8 1434.9,34.7 1433.8,33.6 1432.6,32.6 1431.4,31.6 1430.1,30.7 1428.7,29.9 1427.2,29.1 1425.6,28.4 1424,27.8 1422.2,27.2 1420.4,26.7 1418.5,26.2 1416.4,25.8 1414.3,25.4 1412,25.1 1409.6,24.9 1406.9,24.8 1403.9,24.7 1399.6,24.6 1395.3,24.7 1392.3,24.8 1389.6,24.9 1387.2,25.1 1384.9,25.4 1382.8,25.8 1380.8,26.2 1378.8,26.7 1377,27.2 1375.3,27.8 1373.6,28.4 1372,29.1 1370.5,29.9 1369.1,30.7 1367.8,31.6 1366.6,32.6 1365.4,33.6 1364.3,34.7 1363.4,35.8 1362.5,37 1361.6,38.2 1360.9,39.6 1360.2,40.9 1359.7,42.4 1359.2,43.9 1358.8,45.6 1358.5,47.3 1358.3,49.2 1358.1,51.4 1358.1,54.5 1358.1,92z')
    ) }
}
# </typo-glyphs>

[xml]$Xaml = @'
<Window xmlns="http://schemas.microsoft.com/winfx/2006/xaml/presentation"
        xmlns:x="http://schemas.microsoft.com/winfx/2006/xaml"
        Title="Hermes Game Dev-Kit"
        Width="680" Height="700"
        WindowStartupLocation="CenterScreen"
        WindowStyle="None" ResizeMode="CanMinimize"
        Background="#000000" Foreground="#FFFFFF"
        FontFamily="NanumSquare Neo, Malgun Gothic, Segoe UI"
        UseLayoutRounding="True" SnapsToDevicePixels="True"
        TextOptions.TextFormattingMode="Display">
  <Window.Resources>
    <!-- 키보드로 이동할 때 보이는 흰 테두리 -->
    <Style x:Key="FocusRing">
      <Setter Property="Control.Template">
        <Setter.Value><ControlTemplate><Rectangle Margin="-3" Stroke="#5FE3F0" StrokeThickness="2"/></ControlTemplate></Setter.Value>
      </Setter>
    </Style>
    <Style x:Key="CardFocusRing">
      <Setter Property="Control.Template">
        <Setter.Value><ControlTemplate><Rectangle Margin="1" Stroke="#5FE3F0" StrokeThickness="2"/></ControlTemplate></Setter.Value>
      </Setter>
    </Style>
    <Style x:Key="Sub" TargetType="TextBlock">
      <Setter Property="FontSize" Value="12"/>
      <Setter Property="Foreground" Value="#A8A8A8"/>
      <Setter Property="TextWrapping" Value="Wrap"/>
      <Setter Property="Margin" Value="0,2,0,0"/>
    </Style>
    <Style x:Key="LogBox" TargetType="TextBox">
      <Setter Property="IsReadOnly" Value="True"/>
      <Setter Property="Background" Value="Transparent"/>
      <Setter Property="Foreground" Value="#D4D4D4"/>
      <Setter Property="BorderThickness" Value="0"/>
      <Setter Property="FontFamily" Value="JetBrains Mono, Cascadia Code, Consolas, Malgun Gothic"/>
      <Setter Property="FontSize" Value="12"/>
      <Setter Property="VerticalScrollBarVisibility" Value="Auto"/>
      <Setter Property="TextWrapping" Value="Wrap"/>
    </Style>
    <!-- 얇고 어두운 스크롤바 -->
    <Style TargetType="ScrollBar">
      <Setter Property="Width" Value="8"/>
      <Setter Property="MinWidth" Value="8"/>
      <Setter Property="Template">
        <Setter.Value>
          <ControlTemplate TargetType="ScrollBar">
            <Grid Background="Transparent">
              <Track x:Name="PART_Track" IsDirectionReversed="True">
                <Track.Thumb>
                  <Thumb><Thumb.Template><ControlTemplate TargetType="Thumb"><Border Background="#4A4A4A" Margin="2,0,0,0"/></ControlTemplate></Thumb.Template></Thumb>
                </Track.Thumb>
              </Track>
            </Grid>
          </ControlTemplate>
        </Setter.Value>
      </Setter>
    </Style>
    <!-- 플러그인 카드: 체크박스라서 Tab / Space로도 고를 수 있다 -->
    <Style x:Key="CardCheck" TargetType="CheckBox">
      <Setter Property="Foreground" Value="#FFFFFF"/>
      <Setter Property="Background" Value="#141414"/>
      <Setter Property="Cursor" Value="Hand"/>
      <Setter Property="Margin" Value="0,0,0,2"/>
      <Setter Property="FocusVisualStyle" Value="{StaticResource CardFocusRing}"/>
      <Setter Property="Template">
        <Setter.Value>
          <ControlTemplate TargetType="CheckBox">
            <Border x:Name="bd" Background="{TemplateBinding Background}" BorderBrush="#3D3D3D" BorderThickness="4,0,0,0" Padding="14,10">
              <Grid>
                <Grid.ColumnDefinitions><ColumnDefinition Width="Auto"/><ColumnDefinition Width="*"/></Grid.ColumnDefinitions>
                <Border x:Name="box" Width="18" Height="18" Background="#000000" BorderBrush="#777777" BorderThickness="1" Margin="0,1,14,0" VerticalAlignment="Top">
                  <Path x:Name="mark" Data="M 3,8 L 6.5,11.5 L 13,4.5" Stroke="#000000" StrokeThickness="2.2" Visibility="Collapsed"/>
                </Border>
                <ContentPresenter x:Name="body" Grid.Column="1" Opacity="0.6"/>
              </Grid>
            </Border>
            <ControlTemplate.Triggers>
              <Trigger Property="IsMouseOver" Value="True"><Setter TargetName="bd" Property="Background" Value="#1F1F1F"/></Trigger>
              <Trigger Property="IsChecked" Value="True">
                <Setter TargetName="bd" Property="BorderBrush" Value="{Binding BorderBrush, RelativeSource={RelativeSource TemplatedParent}}"/>
                <Setter TargetName="box" Property="Background" Value="{Binding BorderBrush, RelativeSource={RelativeSource TemplatedParent}}"/>
                <Setter TargetName="box" Property="BorderBrush" Value="{Binding BorderBrush, RelativeSource={RelativeSource TemplatedParent}}"/>
                <Setter TargetName="mark" Property="Visibility" Value="Visible"/>
                <Setter TargetName="body" Property="Opacity" Value="1"/>
              </Trigger>
            </ControlTemplate.Triggers>
          </ControlTemplate>
        </Setter.Value>
      </Setter>
    </Style>
    <!-- Primary solid white button (.btn.solid) -->
    <Style x:Key="BtnSolid" TargetType="Button">
      <Setter Property="FocusVisualStyle" Value="{StaticResource FocusRing}"/>
      <Setter Property="Background" Value="#FFFFFF"/>
      <Setter Property="Foreground" Value="#000000"/>
      <Setter Property="BorderBrush" Value="#FFFFFF"/>
      <Setter Property="BorderThickness" Value="1"/>
      <Setter Property="FontSize" Value="13"/>
      <Setter Property="FontWeight" Value="Bold"/>
      <Setter Property="Padding" Value="24,0"/>
      <Setter Property="Height" Value="44"/>
      <Setter Property="Cursor" Value="Hand"/>
      <Setter Property="Template">
        <Setter.Value>
          <ControlTemplate TargetType="Button">
            <Border x:Name="bd" Background="{TemplateBinding Background}" BorderBrush="{TemplateBinding BorderBrush}" BorderThickness="{TemplateBinding BorderThickness}" CornerRadius="0">
              <ContentPresenter HorizontalAlignment="Center" VerticalAlignment="Center" Margin="{TemplateBinding Padding}"/>
            </Border>
            <ControlTemplate.Triggers>
              <Trigger Property="IsMouseOver" Value="True">
                <Setter TargetName="bd" Property="Background" Value="#000000"/>
                <Setter Property="Foreground" Value="#FFFFFF"/>
              </Trigger>
              <Trigger Property="IsPressed" Value="True">
                <Setter TargetName="bd" Property="Background" Value="#1F1F1F"/>
                <Setter Property="Foreground" Value="#FFFFFF"/>
              </Trigger>
              <Trigger Property="IsEnabled" Value="False">
                <Setter TargetName="bd" Property="Background" Value="#242424"/>
                <Setter TargetName="bd" Property="BorderBrush" Value="#242424"/>
                <Setter Property="Foreground" Value="#666666"/>
              </Trigger>
            </ControlTemplate.Triggers>
          </ControlTemplate>
        </Setter.Value>
      </Setter>
    </Style>

    <!-- Outline secondary button (.btn) -->
    <Style x:Key="BtnOutline" TargetType="Button">
      <Setter Property="FocusVisualStyle" Value="{StaticResource FocusRing}"/>
      <Setter Property="Background" Value="#000000"/>
      <Setter Property="Foreground" Value="#FFFFFF"/>
      <Setter Property="BorderBrush" Value="#3D3D3D"/>
      <Setter Property="BorderThickness" Value="1"/>
      <Setter Property="FontSize" Value="13"/>
      <Setter Property="FontWeight" Value="Bold"/>
      <Setter Property="Padding" Value="20,0"/>
      <Setter Property="Height" Value="44"/>
      <Setter Property="Cursor" Value="Hand"/>
      <Setter Property="Template">
        <Setter.Value>
          <ControlTemplate TargetType="Button">
            <Border x:Name="bd" Background="{TemplateBinding Background}" BorderBrush="{TemplateBinding BorderBrush}" BorderThickness="{TemplateBinding BorderThickness}" CornerRadius="0">
              <ContentPresenter HorizontalAlignment="Center" VerticalAlignment="Center" Margin="{TemplateBinding Padding}"/>
            </Border>
            <ControlTemplate.Triggers>
              <Trigger Property="IsMouseOver" Value="True">
                <Setter TargetName="bd" Property="Background" Value="#FFFFFF"/>
                <Setter TargetName="bd" Property="BorderBrush" Value="#FFFFFF"/>
                <Setter Property="Foreground" Value="#000000"/>
              </Trigger>
              <Trigger Property="IsPressed" Value="True">
                <Setter TargetName="bd" Property="Background" Value="#D4D4D4"/>
                <Setter Property="Foreground" Value="#000000"/>
              </Trigger>
              <Trigger Property="IsEnabled" Value="False">
                <Setter TargetName="bd" Property="BorderBrush" Value="#242424"/>
                <Setter Property="Foreground" Value="#555555"/>
              </Trigger>
            </ControlTemplate.Triggers>
          </ControlTemplate>
        </Setter.Value>
      </Setter>
    </Style>

    <!-- Compact preset chip button -->
    <Style x:Key="BtnChip" TargetType="Button">
      <Setter Property="FocusVisualStyle" Value="{StaticResource FocusRing}"/>
      <Setter Property="Background" Value="#000000"/>
      <Setter Property="Foreground" Value="#B4B4B4"/>
      <Setter Property="BorderBrush" Value="#3D3D3D"/>
      <Setter Property="BorderThickness" Value="1"/>
      <Setter Property="FontSize" Value="12"/>
      <Setter Property="FontWeight" Value="Bold"/>
      <Setter Property="Padding" Value="12,6"/>
      <Setter Property="Cursor" Value="Hand"/>
      <Setter Property="Template">
        <Setter.Value>
          <ControlTemplate TargetType="Button">
            <Border x:Name="bd" Background="{TemplateBinding Background}" BorderBrush="{TemplateBinding BorderBrush}" BorderThickness="1" CornerRadius="0">
              <ContentPresenter HorizontalAlignment="Center" VerticalAlignment="Center" Margin="{TemplateBinding Padding}"/>
            </Border>
            <ControlTemplate.Triggers>
              <Trigger Property="IsMouseOver" Value="True">
                <Setter TargetName="bd" Property="BorderBrush" Value="#FFFFFF"/>
                <Setter Property="Foreground" Value="#FFFFFF"/>
              </Trigger>
            </ControlTemplate.Triggers>
          </ControlTemplate>
        </Setter.Value>
      </Setter>
    </Style>

    <!-- Window chrome button -->
    <Style x:Key="WinBtn" TargetType="Button">
      <Setter Property="FocusVisualStyle" Value="{StaticResource FocusRing}"/>
      <Setter Property="Background" Value="Transparent"/>
      <Setter Property="Foreground" Value="#898989"/>
      <Setter Property="Width" Value="42"/>
      <Setter Property="Height" Value="42"/>
      <Setter Property="FontSize" Value="13"/>
      <Setter Property="Cursor" Value="Hand"/>
      <Setter Property="Template">
        <Setter.Value>
          <ControlTemplate TargetType="Button">
            <Border x:Name="bd" Background="{TemplateBinding Background}" CornerRadius="0">
              <ContentPresenter HorizontalAlignment="Center" VerticalAlignment="Center"/>
            </Border>
            <ControlTemplate.Triggers>
              <Trigger Property="IsMouseOver" Value="True">
                <Setter TargetName="bd" Property="Background" Value="#1F1F1F"/>
                <Setter Property="Foreground" Value="#FFFFFF"/>
              </Trigger>
            </ControlTemplate.Triggers>
          </ControlTemplate>
        </Setter.Value>
      </Setter>
    </Style>
    <Style x:Key="WinCloseBtn" TargetType="Button" BasedOn="{StaticResource WinBtn}">
      <Setter Property="Template">
        <Setter.Value>
          <ControlTemplate TargetType="Button">
            <Border x:Name="bd" Background="{TemplateBinding Background}" CornerRadius="0">
              <ContentPresenter HorizontalAlignment="Center" VerticalAlignment="Center"/>
            </Border>
            <ControlTemplate.Triggers>
              <Trigger Property="IsMouseOver" Value="True">
                <Setter TargetName="bd" Property="Background" Value="#E10124"/>
                <Setter Property="Foreground" Value="#FFFFFF"/>
              </Trigger>
            </ControlTemplate.Triggers>
          </ControlTemplate>
        </Setter.Value>
      </Setter>
    </Style>

    <!-- Sharp 0px flat checkbox -->
    <Style x:Key="SharpCheck" TargetType="CheckBox">
      <Setter Property="FocusVisualStyle" Value="{StaticResource FocusRing}"/>
      <Setter Property="Foreground" Value="#E6E6E6"/>
      <Setter Property="FontSize" Value="12.5"/>
      <Setter Property="Cursor" Value="Hand"/>
      <Setter Property="Template">
        <Setter.Value>
          <ControlTemplate TargetType="CheckBox">
            <DockPanel VerticalAlignment="Center">
              <Border x:Name="box" Width="16" Height="16" Background="#000000" BorderBrush="#555555" BorderThickness="1" CornerRadius="0" Margin="0,1,10,0" VerticalAlignment="Top">
                <Path x:Name="mark" Data="M 3,8 L 6.5,11.5 L 13,4.5" Stroke="#000000" StrokeThickness="2" Visibility="Collapsed"/>
              </Border>
              <ContentPresenter VerticalAlignment="Center"/>
            </DockPanel>
            <ControlTemplate.Triggers>
              <Trigger Property="IsChecked" Value="True">
                <Setter TargetName="box" Property="Background" Value="#FFFFFF"/>
                <Setter TargetName="box" Property="BorderBrush" Value="#FFFFFF"/>
                <Setter TargetName="mark" Property="Visibility" Value="Visible"/>
              </Trigger>
              <Trigger Property="IsMouseOver" Value="True">
                <Setter TargetName="box" Property="BorderBrush" Value="#FFFFFF"/>
              </Trigger>
              <Trigger Property="IsEnabled" Value="False">
                <Setter Property="Opacity" Value="0.6"/>
              </Trigger>
            </ControlTemplate.Triggers>
          </ControlTemplate>
        </Setter.Value>
      </Setter>
    </Style>
  </Window.Resources>

  <Border BorderBrush="#3D3D3D" BorderThickness="1" Background="#000000">
    <Grid x:Name="Root">
      <Grid.RowDefinitions>
        <RowDefinition Height="4"/>
        <RowDefinition Height="46"/>
        <RowDefinition Height="*"/>
        <RowDefinition Height="68"/>
      </Grid.RowDefinitions>

      <!-- 상단 5색 띠 -->
      <UniformGrid Grid.Row="0" Rows="1">
        <Rectangle Fill="#FF4B9E"/><Rectangle Fill="#F2661A"/><Rectangle Fill="#5FE3F0"/><Rectangle Fill="#8B5CFF"/><Rectangle Fill="#E10124"/>
      </UniformGrid>

      <!-- 제목 줄: 이름 + 진행 단계 + 창 버튼 -->
      <Border x:Name="TitleBar" Grid.Row="1" Background="#000000" BorderBrush="#242424" BorderThickness="0,0,0,1">
        <DockPanel LastChildFill="False">
          <TextBlock DockPanel.Dock="Left" Text="Hermes Game Dev-Kit" FontSize="13" FontWeight="Bold" VerticalAlignment="Center" Margin="24,0,8,0"/>
          <TextBlock DockPanel.Dock="Left" x:Name="TxtKitVersion" FontSize="12" Foreground="#898989" VerticalAlignment="Center"/>
          <Button DockPanel.Dock="Right" x:Name="BtnClose" Content="&#x2715;" Style="{StaticResource WinCloseBtn}" ToolTipService.ShowOnDisabled="True"/>
          <Button DockPanel.Dock="Right" x:Name="BtnMin" Content="&#x2014;" Style="{StaticResource WinBtn}"/>
          <Button DockPanel.Dock="Right" x:Name="BtnLang" Style="{StaticResource BtnChip}" Padding="9,3" VerticalAlignment="Center" Margin="0,0,6,0"/>
          <StackPanel DockPanel.Dock="Right" Orientation="Horizontal" VerticalAlignment="Center" Margin="0,0,14,0">
            <TextBlock x:Name="Tab1Txt" FontSize="12" FontWeight="Bold"/>
            <Rectangle Width="18" Height="1" Fill="#3D3D3D" Margin="8,0"/>
            <TextBlock x:Name="Tab2Txt" FontSize="12" FontWeight="Bold"/>
            <Rectangle Width="18" Height="1" Fill="#3D3D3D" Margin="8,0"/>
            <TextBlock x:Name="Tab3Txt" FontSize="12" FontWeight="Bold"/>
          </StackPanel>
        </DockPanel>
      </Border>

      <Grid Grid.Row="2" Margin="24,18,24,14">

        <!-- 1단계: 선택 -->
        <Grid x:Name="PageSelect">
          <Grid.RowDefinitions>
            <RowDefinition Height="Auto"/>
            <RowDefinition Height="Auto"/>
            <RowDefinition Height="*"/>
            <RowDefinition Height="Auto"/>
          </Grid.RowDefinitions>

          <Grid Margin="0,0,0,12">
            <Grid.RowDefinitions><RowDefinition Height="38"/><RowDefinition Height="Auto"/></Grid.RowDefinitions>
            <Canvas x:Name="HeadSelect" HorizontalAlignment="Left" VerticalAlignment="Top"/>
            <StackPanel Orientation="Horizontal" HorizontalAlignment="Right" VerticalAlignment="Center">
              <Button x:Name="BtnAll" Style="{StaticResource BtnChip}" Margin="0,0,6,0"/>
              <Button x:Name="BtnCoreOnly" Style="{StaticResource BtnChip}"/>
            </StackPanel>
            <TextBlock x:Name="TxtTargetPath" Grid.Row="1" FontSize="12" Foreground="#A8A8A8" TextTrimming="CharacterEllipsis" Margin="0,6,0,0"/>
          </Grid>

          <Border x:Name="MissingBanner" Grid.Row="1" Background="#1A060C" BorderBrush="#E10124" BorderThickness="1" Padding="12,9" Margin="0,0,0,10" Visibility="Collapsed">
            <TextBlock x:Name="MissingText" FontSize="12.5" Foreground="#FF8B94" TextWrapping="Wrap"/>
          </Border>

          <ScrollViewer Grid.Row="2" VerticalScrollBarVisibility="Auto" Margin="0,0,0,12" Focusable="False">
            <StackPanel x:Name="PluginCards"/>
          </ScrollViewer>

          <Border x:Name="OptionsPanel" Grid.Row="3" Background="#111111" BorderBrush="#242424" BorderThickness="1" Padding="14,12,14,2">
            <StackPanel>
              <CheckBox x:Name="ChkCheckpoints" Style="{StaticResource SharpCheck}" IsChecked="True" Margin="0,0,0,11">
                <StackPanel>
                  <TextBlock x:Name="LblCheckpoints" FontSize="13"/>
                  <TextBlock x:Name="SubCheckpoints" Style="{StaticResource Sub}"/>
                </StackPanel>
              </CheckBox>
              <CheckBox x:Name="ChkLockSkills" Style="{StaticResource SharpCheck}" IsChecked="False" Margin="0,0,0,11">
                <StackPanel>
                  <TextBlock x:Name="LblLockSkills" FontSize="13"/>
                  <TextBlock x:Name="SubLockSkills" Style="{StaticResource Sub}"/>
                </StackPanel>
              </CheckBox>
              <CheckBox x:Name="ChkRestart" Style="{StaticResource SharpCheck}" IsChecked="True" Margin="0,0,0,11">
                <StackPanel>
                  <TextBlock x:Name="LblRestart" FontSize="13"/>
                  <TextBlock x:Name="SubRestart" Style="{StaticResource Sub}"/>
                </StackPanel>
              </CheckBox>
              <StackPanel x:Name="UnrealOptions">
                <CheckBox x:Name="ChkBuildIndex" Style="{StaticResource SharpCheck}" IsChecked="False" Margin="0,0,0,11">
                  <StackPanel>
                    <TextBlock x:Name="LblIndex" FontSize="13"/>
                    <TextBlock x:Name="SubIndex" Style="{StaticResource Sub}"/>
                  </StackPanel>
                </CheckBox>
                <Grid x:Name="AdminRow" Margin="26,0,0,8">
                  <Grid.ColumnDefinitions><ColumnDefinition Width="Auto"/><ColumnDefinition Width="*"/></Grid.ColumnDefinitions>
                  <Grid.RowDefinitions><RowDefinition/><RowDefinition Height="Auto"/></Grid.RowDefinitions>
                  <TextBlock x:Name="LblAdmin" FontSize="12" Foreground="#A8A8A8" VerticalAlignment="Center" Margin="0,0,10,0"/>
                  <TextBox x:Name="TxtAdminId" Grid.Column="1" Background="#000000" Foreground="#FFFFFF" CaretBrush="#5FE3F0"
                           BorderBrush="#555555" BorderThickness="1" Padding="8,4" FontSize="12.5"/>
                  <TextBlock x:Name="AdminHint" Grid.Row="1" Grid.Column="1" Style="{StaticResource Sub}"/>
                </Grid>
              </StackPanel>
            </StackPanel>
          </Border>
        </Grid>

        <!-- 2단계: 설치 -->
        <Grid x:Name="PageProgress" Visibility="Collapsed">
          <Grid.RowDefinitions>
            <RowDefinition Height="38"/>
            <RowDefinition Height="Auto"/>
            <RowDefinition Height="Auto"/>
            <RowDefinition Height="*"/>
          </Grid.RowDefinitions>
          <Canvas x:Name="HeadProgress" HorizontalAlignment="Left" VerticalAlignment="Top"/>
          <TextBlock x:Name="ProgPct" Text="0%" FontSize="24" Foreground="#5FE3F0" HorizontalAlignment="Right" VerticalAlignment="Center"/>
          <TextBlock x:Name="ProgHeadline" Grid.Row="1" FontSize="12.5" Foreground="#A8A8A8" Margin="0,6,0,12" TextTrimming="CharacterEllipsis"/>
          <Grid x:Name="ProgTrack" Grid.Row="2" Height="6" Background="#1F1F1F" Margin="0,0,0,18">
            <Border x:Name="ProgFill" HorizontalAlignment="Left" Width="0">
              <Border.Background>
                <LinearGradientBrush StartPoint="0,0" EndPoint="1,0">
                  <GradientStop Color="#8B5CFF" Offset="0"/><GradientStop Color="#5FE3F0" Offset="1"/>
                </LinearGradientBrush>
              </Border.Background>
            </Border>
          </Grid>
          <StackPanel x:Name="StepsHost" Grid.Row="3"/>
          <Border x:Name="LogPanel" Grid.Row="3" Background="#090909" BorderBrush="#242424" BorderThickness="1" Padding="12" Visibility="Collapsed">
            <TextBox x:Name="TxtLog" Style="{StaticResource LogBox}"/>
          </Border>
        </Grid>

        <!-- 3단계: 결과 -->
        <Grid x:Name="PageDone" Visibility="Collapsed">
          <Grid.RowDefinitions>
            <RowDefinition Height="38"/>
            <RowDefinition Height="Auto"/>
            <RowDefinition Height="*"/>
            <RowDefinition Height="Auto"/>
          </Grid.RowDefinitions>
          <Canvas x:Name="HeadDone" HorizontalAlignment="Left" VerticalAlignment="Top"/>
          <Border x:Name="DoneNote" Grid.Row="1" BorderBrush="#5FE3F0" BorderThickness="4,0,0,0" Background="#141414" Padding="12,10" Margin="0,10,0,16">
            <TextBlock x:Name="DoneSub" FontSize="13" Foreground="#E6E6E6" TextWrapping="Wrap"/>
          </Border>
          <StackPanel x:Name="TipsPanel" Grid.Row="2">
            <TextBlock x:Name="LblTips" FontSize="13" FontWeight="Bold" Margin="0,0,0,8"/>
            <StackPanel x:Name="TipsHost"/>
          </StackPanel>
          <Border x:Name="DoneLogPanel" Grid.Row="2" Background="#090909" BorderBrush="#242424" BorderThickness="1" Padding="12" Visibility="Collapsed">
            <TextBox x:Name="TxtDoneLog" Style="{StaticResource LogBox}"/>
          </Border>
          <DockPanel x:Name="BackupRow" Grid.Row="3" Margin="0,12,0,0">
            <Button x:Name="BtnOpenBackup" DockPanel.Dock="Right" Style="{StaticResource BtnChip}" Margin="12,0,0,0"/>
            <TextBlock x:Name="SumBackup" FontSize="12" Foreground="#A8A8A8" TextTrimming="CharacterEllipsis" VerticalAlignment="Center"/>
          </DockPanel>
        </Grid>
      </Grid>

      <!-- 하단 버튼 줄 -->
      <Border Grid.Row="3" Background="#000000" BorderBrush="#242424" BorderThickness="0,1,0,0" Padding="24,0">
        <Grid>
          <TextBlock x:Name="FooterStatus" FontSize="12.5" Foreground="#A8A8A8" VerticalAlignment="Center"/>
          <Button x:Name="BtnLog" Style="{StaticResource BtnChip}" HorizontalAlignment="Left" VerticalAlignment="Center" Visibility="Collapsed"/>
          <StackPanel x:Name="FooterSelect" Orientation="Horizontal" HorizontalAlignment="Right" VerticalAlignment="Center">
            <Button x:Name="BtnCancel" Style="{StaticResource BtnOutline}" Margin="0,0,10,0"/>
            <Button x:Name="BtnInstall" Style="{StaticResource BtnSolid}" MinWidth="130"/>
          </StackPanel>
          <StackPanel x:Name="FooterDone" Orientation="Horizontal" HorizontalAlignment="Right" VerticalAlignment="Center" Visibility="Collapsed">
            <Button x:Name="BtnCopyLog" Style="{StaticResource BtnOutline}" Margin="0,0,10,0" Visibility="Collapsed"/>
            <Button x:Name="BtnRetry" Style="{StaticResource BtnSolid}" Margin="0,0,10,0" Visibility="Collapsed"/>
            <Button x:Name="BtnFinish" Style="{StaticResource BtnSolid}" MinWidth="130"/>
          </StackPanel>
        </Grid>
      </Border>

      <!-- 인트로: 창 전체를 덮었다가 5색 띠가 올라가면서 걷힌다 -->
      <Grid x:Name="Intro" Grid.RowSpan="4" Background="#000000" Visibility="Collapsed" SnapsToDevicePixels="False" UseLayoutRounding="False" Cursor="Hand">
        <Grid x:Name="IntroBg" Opacity="0">
          <Rectangle Fill="#0A0F1F"/>
          <Rectangle><Rectangle.Fill><RadialGradientBrush Center="0.12,0.02" GradientOrigin="0.12,0.02" RadiusX="0.75" RadiusY="0.55"><GradientStop Color="#FF1A4FD6" Offset="0"/><GradientStop Color="#001A4FD6" Offset="1"/></RadialGradientBrush></Rectangle.Fill></Rectangle>
          <Rectangle><Rectangle.Fill><RadialGradientBrush Center="0.9,0.88" GradientOrigin="0.9,0.88" RadiusX="0.75" RadiusY="0.5"><GradientStop Color="#FF7A1FB8" Offset="0"/><GradientStop Color="#007A1FB8" Offset="1"/></RadialGradientBrush></Rectangle.Fill></Rectangle>
          <Rectangle><Rectangle.Fill><RadialGradientBrush Center="0.2,0.78" GradientOrigin="0.2,0.78" RadiusX="0.5" RadiusY="0.35"><GradientStop Color="#990E4668" Offset="0"/><GradientStop Color="#000E4668" Offset="1"/></RadialGradientBrush></Rectangle.Fill></Rectangle>
          <Rectangle>
            <Rectangle.Fill>
              <DrawingBrush TileMode="Tile" Viewport="0,0,28,28" ViewportUnits="Absolute" Viewbox="0,0,28,28" ViewboxUnits="Absolute">
                <DrawingBrush.Drawing><GeometryDrawing Brush="#8FB2FF"><GeometryDrawing.Geometry><RectangleGeometry Rect="12.5,12.5,3,3"/></GeometryDrawing.Geometry></GeometryDrawing></DrawingBrush.Drawing>
              </DrawingBrush>
            </Rectangle.Fill>
            <Rectangle.OpacityMask>
              <LinearGradientBrush StartPoint="0,0" EndPoint="1,0.25">
                <LinearGradientBrush.RelativeTransform><TranslateTransform x:Name="DotSweep" X="-1.1"/></LinearGradientBrush.RelativeTransform>
                <GradientStop Color="#00FFFFFF" Offset="0.1"/><GradientStop Color="#CCFFFFFF" Offset="0.5"/><GradientStop Color="#00FFFFFF" Offset="0.9"/>
              </LinearGradientBrush>
            </Rectangle.OpacityMask>
          </Rectangle>
        </Grid>
        <Canvas x:Name="IntroStage"/>
        <TextBlock x:Name="IntroHint" FontSize="12" Foreground="#A9B6DA" HorizontalAlignment="Right" VerticalAlignment="Bottom" Margin="0,0,24,22" Opacity="0"/>
        <UniformGrid x:Name="IntroBar" Rows="1" Height="4" VerticalAlignment="Top">
          <UniformGrid.RenderTransform><TranslateTransform x:Name="IntroBarY"/></UniformGrid.RenderTransform>
          <Rectangle Fill="#FF4B9E"/><Rectangle Fill="#F2661A"/><Rectangle Fill="#5FE3F0"/><Rectangle Fill="#8B5CFF"/><Rectangle Fill="#E10124"/>
        </UniformGrid>
      </Grid>
    </Grid>
  </Border>
</Window>
'@

$reader = New-Object System.Xml.XmlNodeReader $Xaml
$win    = [Windows.Markup.XamlReader]::Load($reader)
$bc     = New-Object System.Windows.Media.BrushConverter

function Ui([string]$name) { $win.FindName($name) }
function Brush([string]$hex) { $bc.ConvertFromString($hex) }

# ---- 애니메이션 도우미 ----
# Windows 설정에서 애니메이션 효과를 껐으면 모두 생략한다.
$UseMotion = [Windows.SystemParameters]::ClientAreaAnimation

function New-Anim([double]$from, [double]$to, [int]$ms, [int]$delay = 0, [string]$ease = "Out") {
    $a = New-Object System.Windows.Media.Animation.DoubleAnimation $from, $to, ([Windows.Duration][TimeSpan]::FromMilliseconds($ms))
    $a.BeginTime = [TimeSpan]::FromMilliseconds($delay)
    if ($ease -ne "Linear") {
        $e = New-Object System.Windows.Media.Animation.CubicEase
        $e.EasingMode = if ($ease -eq "InOut") { "EaseInOut" } else { "EaseOut" }
        $a.EasingFunction = $e
    }
    return $a
}

function New-TypoText([string]$key, [double]$size) {
    # 리틱체 문구를 글자별 Path로 만든다. 처음엔 안 보이고 Start-TypoDraw가 획을 그린다.
    $src    = $TypoGlyphs[$key]
    $scale  = $size / 100.0
    $canvas = New-Object System.Windows.Controls.Canvas
    $glyphs = @()
    foreach ($g in $src.G) {
        $geo = [Windows.Media.Geometry]::Parse($g[1]).Clone()
        $geo.Transform = New-Object System.Windows.Media.ScaleTransform $scale, $scale
        $p = New-Object System.Windows.Shapes.Path
        $p.Data   = $geo
        $p.Fill   = New-Object System.Windows.Media.SolidColorBrush ([Windows.Media.Colors]::White)
        $p.Stroke = New-Object System.Windows.Media.SolidColorBrush ([Windows.Media.Colors]::White)
        $p.StrokeThickness = 1
        $len = [double]$g[0] * $scale + 2
        $p.StrokeDashArray  = New-Object System.Windows.Media.DoubleCollection (,[double[]]@($len, $len))
        $p.StrokeDashOffset = $len
        $p.Fill.Opacity     = 0
        [void]$canvas.Children.Add($p)
        $glyphs += [pscustomobject]@{ Path = $p; Len = $len }
    }
    return [pscustomobject]@{ Canvas = $canvas; Glyphs = $glyphs; Width = $src.W * $scale }
}

function Start-TypoDraw($typo, [int]$delay, [int]$stagger, [int]$draw) {
    $i = 0
    foreach ($g in $typo.Glyphs) {
        $at = $delay + $i * $stagger
        $g.Path.BeginAnimation([Windows.Shapes.Shape]::StrokeDashOffsetProperty, (New-Anim $g.Len 0 $draw $at "InOut"))
        $g.Path.Fill.BeginAnimation([Windows.Media.Brush]::OpacityProperty, (New-Anim 0 1 $draw ($at + [int]($draw * 0.7))))
        $g.Path.Stroke.BeginAnimation([Windows.Media.Brush]::OpacityProperty, (New-Anim 1 0 200 ($at + [int]($draw * 1.7))))
        $i++
    }
}

function Set-Heading([string]$hostName, [string]$key) {
    $h = Ui $hostName
    $h.Children.Clear()
    [Windows.Automation.AutomationProperties]::SetName($h, $key)
    $t = New-TypoText $key 32
    [void]$h.Children.Add($t.Canvas)
    if ($UseMotion) { Start-TypoDraw $t 0 $UiMs.HeadStagger $UiMs.HeadDraw }
    else { foreach ($g in $t.Glyphs) { $g.Path.Fill.Opacity = 1; $g.Path.Stroke = $null } }
}

# ---- 선택 화면 채우기 ----
(Ui "TxtKitVersion").Text = $KitVersion
(Ui "TxtTargetPath").ToolTip = $HermesHome
if ($CpAlreadyOn) { (Ui "ChkCheckpoints").IsEnabled = $false }
elseif ($Checkpoints -eq "no") { (Ui "ChkCheckpoints").IsChecked = $false }
(Ui "ChkLockSkills").IsChecked = ($LockSkills -eq "yes") -or ($KitLocked -and $LockSkills -ne "no")
if ($Restart -eq "no")     { (Ui "ChkRestart").IsChecked = $false }
if ($BuildIndex -eq "yes") { (Ui "ChkBuildIndex").IsChecked = $true }
if ($AdminId) { (Ui "TxtAdminId").Text = $AdminId }
$ShowAdminRow = -not ($HasExistingAdmin -and -not $AdminId)
(Ui "AdminRow").Visibility = if ($ShowAdminRow) { "Visible" } else { "Collapsed" }
if (-not $HermesFound) {
    (Ui "MissingBanner").Visibility = "Visible"
    (Ui "OptionsPanel").Visibility = "Collapsed"
}

$Cards = [ordered]@{}
foreach ($k in $AllPluginNames) {
    $m    = $PluginMeta[$k]
    $have = Get-InstalledVersion $k
    $new  = $m.Version.TrimStart("v")
    $state = if (-not $have) { "New" } elseif ($have -eq "?" -or $have -ne $new) { "Update" } else { "Same" }

    $cb = New-Object System.Windows.Controls.CheckBox
    $cb.Style       = $win.FindResource("CardCheck")
    $cb.BorderBrush = Brush $m.Accent
    $cb.IsChecked   = $true
    $cb.Tag         = $k

    $stack = New-Object System.Windows.Controls.StackPanel
    $row   = New-Object System.Windows.Controls.DockPanel
    $chip  = New-Object System.Windows.Controls.TextBlock
    $chip.FontSize = 12
    $chip.VerticalAlignment = "Center"
    [Windows.Controls.DockPanel]::SetDock($chip, "Right")
    [void]$row.Children.Add($chip)
    $title = New-Object System.Windows.Controls.TextBlock
    $r1 = New-Object System.Windows.Documents.Run
    $r1.FontSize = 14; $r1.FontWeight = "Bold"
    $r2 = New-Object System.Windows.Documents.Run "   $k"
    $r2.FontSize = 12; $r2.Foreground = Brush "#898989"
    $title.Inlines.Add($r1); $title.Inlines.Add($r2)
    [void]$row.Children.Add($title)
    $desc = New-Object System.Windows.Controls.TextBlock
    $desc.FontSize = 12.5
    $desc.Foreground = Brush "#B4B4B4"
    $desc.TextWrapping = "Wrap"
    $desc.Margin = New-Object System.Windows.Thickness 0, 4, 0, 0
    [void]$stack.Children.Add($row)
    [void]$stack.Children.Add($desc)
    $cb.Content = $stack
    [void](Ui "PluginCards").Children.Add($cb)
    $Cards[$k] = [pscustomobject]@{ Box = $cb; State = $state; Have = $have; New = $new; Title = $r1; Desc = $desc; Chip = $chip }
}

function Get-Picked { @($Cards.Keys | Where-Object { $Cards[$_].Box.IsChecked }) }

function Update-SelectionUi {
    $picked = @(Get-Picked)
    $upd = @($picked | Where-Object { $Cards[$_].State -eq "Update" }).Count
    $new = @($picked | Where-Object { $Cards[$_].State -eq "New" }).Count
    $parts = @()
    if ($new) { $parts += (Tx "새로 설치 $new" "$new new") }
    if ($upd) { $parts += (Tx "업데이트 $upd" "$upd to update") }
    if ($picked.Count -gt ($new + $upd)) { $parts += (Tx "다시 설치 $($picked.Count - $new - $upd)" "$($picked.Count - $new - $upd) to reinstall") }
    (Ui "FooterStatus").Text = if (-not $HermesFound) { (Tx "Hermes가 있어야 설치할 수 있어요." "Hermes is required.") } elseif ($picked.Count) { $parts -join "  ·  " } else { (Tx "설치할 플러그인을 하나 이상 골라 주세요." "Choose at least one plugin.") }
    (Ui "BtnInstall").Content = if ($picked.Count) { (Tx "$($picked.Count)개 설치하기" "Install $($picked.Count)") } else { (Tx "설치하기" "Install") }
    (Ui "ChkLockSkills").Visibility = if ($picked -contains "dev-kit") { "Visible" } else { "Collapsed" }
    (Ui "UnrealOptions").Visibility = if ($picked -contains "unreal-autoindex") { "Visible" } else { "Collapsed" }

    # Discord ID는 숫자만 받는다
    $ids = @((Ui "TxtAdminId").Text -split "[,\s]+" | Where-Object { $_ })
    $bad = @($ids | Where-Object { $_ -notmatch "^\d{5,25}$" })
    $idOk = -not ($ShowAdminRow -and $bad.Count -and ($picked -contains "unreal-autoindex"))
    (Ui "TxtAdminId").BorderBrush = if ($idOk) { Brush "#555555" } else { Brush "#E10124" }
    (Ui "AdminHint").Foreground   = if ($idOk) { Brush "#A8A8A8" } else { Brush "#FF8B94" }
    (Ui "AdminHint").Text = if ($idOk) { (Tx "Discord에서 인덱스를 만들 수 있는 사람. 비우면 이 PC에서만 돼요." "Who can build indexes from Discord. Empty: this PC only.") } else { (Tx "ID는 숫자만 넣어 주세요. 여러 명이면 쉼표로 나눠요." "Use numbers only. Separate several IDs with commas.") }
    (Ui "BtnInstall").IsEnabled = $HermesFound -and $picked.Count -gt 0 -and $idOk
}

function Update-RestartNote {
    $n = Get-ActiveChats
    if ($n -gt 0 -and (Ui "ChkRestart").IsChecked) {
        (Ui "SubRestart").Text = (Tx "지금 답변 중인 대화가 $n개 있어요. 재시작하면 끊겨요." "Hermes is answering $n chat(s) now. Restarting will cut them off.")
        (Ui "SubRestart").Foreground = Brush "#FFB27A"
    } else {
        (Ui "SubRestart").Text = (Tx "재시작해야 플러그인이 적용돼요. 끄면 다음에 Hermes를 켤 때 적용돼요." "Plugins need a restart to work. If off, they start the next time you open Hermes.")
        (Ui "SubRestart").Foreground = Brush "#A8A8A8"
    }
}

function Set-Language([string]$to) {
    # 1단계 화면의 모든 문구를 고른 언어로 채운다. 나머지 화면은 열릴 때 Tx로 채워진다.
    $script:Lang = $to
    $win.FontFamily = New-Object System.Windows.Media.FontFamily $(if ($to -eq "en") { "NanumSquare Neo, Segoe UI, Malgun Gothic" } else { "NanumSquare Neo, Malgun Gothic, Segoe UI" })
    $win.Title = Tx "Hermes Game Dev-Kit 설치" "Hermes Game Dev-Kit Setup"
    $texts = @{
        Tab1Txt        = Tx "1 선택" "1 Select"
        Tab2Txt        = Tx "2 설치" "2 Install"
        Tab3Txt        = Tx "3 완료" "3 Done"
        LblCheckpoints = Tx "파일 되돌리기 켜기" "Turn on file rollback"
        SubCheckpoints = if ($CpAlreadyOn) { Tx "이미 켜져 있어요. /rollback으로 되돌릴 수 있어요." "Already on. Use /rollback to undo changes." } else { Tx "AI가 파일을 바꾸기 전에 저장해 두고, /rollback으로 되돌릴 수 있어요." "Saves files before the AI changes them, so you can undo with /rollback." }
        LblLockSkills  = Tx "dev-kit 스킬 잠그기" "Lock the dev-kit skills"
        SubLockSkills  = Tx "Hermes가 대화 뒤에 스킬을 스스로 고치는 것을 막아요. 나중에 풀 수 있어요." "Stops Hermes from rewriting these skills on its own. You can unlock them later."
        LblRestart     = Tx "설치가 끝나면 Hermes 재시작" "Restart Hermes when finished"
        LblIndex       = Tx "언리얼 검색 인덱스 미리 만들기" "Build the Unreal search index now"
        SubIndex       = Tx "뒤에서 몇 분쯤 걸려요. 끄면 언리얼 관련 첫 질문 때 만들어요." "Takes a few minutes in the background. If off, it is built on your first Unreal question."
        LblAdmin       = Tx "Discord 관리자 ID (선택)" "Discord admin ID (optional)"
        LblTips        = Tx "이렇게 써 보세요" "Try it out"
        IntroHint      = Tx "클릭하면 건너뛰기" "Click to skip"
        MissingText    = Tx "이 PC에서 Hermes를 찾지 못했어요. Hermes를 설치하고 한 번 실행한 다음, 이 설치 프로그램을 다시 열어 주세요." "Hermes was not found on this PC. Install Hermes, run it once, then open this installer again."
        TxtTargetPath  = (Tx "설치 위치  $HermesHome" "Install to  $HermesHome") + $(if ($SourceMode -like "GITHUB*") { Tx "   (최신 파일을 GitHub에서 받아요)" "   (latest files from GitHub)" })
    }
    foreach ($n in $texts.Keys) { (Ui $n).Text = $texts[$n] }
    $buttons = @{
        BtnAll        = Tx "전체 선택" "Select all"
        BtnCoreOnly   = Tx "언리얼 빼고 선택" "All but Unreal"
        BtnCancel     = Tx "취소" "Cancel"
        BtnRetry      = Tx "돌아가서 다시 시도" "Go back and retry"
        BtnOpenBackup = Tx "백업 폴더 열기" "Open backup folder"
        BtnLang       = Tx "English" "한국어"
    }
    foreach ($n in $buttons.Keys) { (Ui $n).Content = $buttons[$n] }
    $aid = [Windows.Automation.AutomationProperties]
    $aid::SetName((Ui "BtnClose"), (Tx "닫기" "Close"))
    $aid::SetName((Ui "BtnMin"), (Tx "최소화" "Minimize"))
    $aid::SetName((Ui "TxtAdminId"), (Ui "LblAdmin").Text)
    foreach ($k in $Cards.Keys) {
        $c = $Cards[$k]
        $c.Title.Text = Pick $PluginMeta[$k].Title
        $c.Desc.Text  = Pick $PluginMeta[$k].Desc
        $aid::SetName($c.Box, "$($c.Title.Text) ($k)")
        $have = $c.Have; $new = $c.New
        switch ($c.State) {
            "New"    { $c.Chip.Text = Tx "새로 설치" "New"; $c.Chip.Foreground = Brush "#5FE3F0" }
            "Update" { $c.Chip.Text = if ($have -eq "?") { Tx "업데이트 → $new" "Update → $new" } else { Tx "업데이트 $have → $new" "Update $have → $new" }; $c.Chip.Foreground = Brush "#FFB27A" }
            "Same"   { $c.Chip.Text = Tx "설치됨 $have" "Installed $have"; $c.Chip.Foreground = Brush "#898989"; $c.Chip.ToolTip = Tx "같은 버전이에요. 선택하면 파일을 다시 설치해요." "Same version. Selecting it reinstalls the files." }
        }
    }
    Update-SelectionUi
    Update-RestartNote
}
(Ui "BtnLang").Add_Click({
    Set-Language $(if ($script:Lang -eq "en") { "ko" } else { "en" })
    Set-Heading "HeadSelect" (Tx "플러그인 설치" "Install Plugins")
})

foreach ($k in $Cards.Keys) {
    $Cards[$k].Box.Add_Click({ Update-SelectionUi })
}
(Ui "TxtAdminId").Add_TextChanged({ Update-SelectionUi })
(Ui "ChkRestart").Add_Click({ Update-RestartNote })
$win.Add_Activated({ Update-RestartNote })
Set-Language $script:Lang

# ---- 창 동작 ----
$script:IsRunning  = $false
$script:Page       = 1
$script:IntroPhase = "off"      # off | play | leave
$script:BackupToOpen = ""

(Ui "TitleBar").Add_MouseLeftButtonDown({
    param($s, $e)
    if ($e.LeftButton -eq [Windows.Input.MouseButtonState]::Pressed) { $win.DragMove() }
})
(Ui "BtnMin").Add_Click({ $win.WindowState = "Minimized" })
(Ui "BtnClose").Add_Click({ $win.Close() })
(Ui "BtnCancel").Add_Click({ $win.Close() })
(Ui "BtnFinish").Add_Click({ $win.Close() })
# 설치 도중에는 Alt+F4로도 닫히지 않게 한다 (파일이 반만 복사되는 것 방지)
$win.Add_Closing({ param($s, $e) if ($script:IsRunning) { $e.Cancel = $true } })

$win.Add_PreviewKeyDown({
    param($s, $e)
    if ($script:IntroPhase -eq "play") {
        Stop-Intro $true
        $e.Handled = $true
    } elseif ($e.Key -eq [Windows.Input.Key]::Escape -and -not $script:IsRunning) {
        $win.Close()
    }
})
(Ui "Intro").Add_MouseLeftButtonDown({ if ($script:IntroPhase -eq "play") { Stop-Intro $true } })

(Ui "BtnAll").Add_Click({
    foreach ($k in $Cards.Keys) { $Cards[$k].Box.IsChecked = $true }
    Update-SelectionUi
})
(Ui "BtnCoreOnly").Add_Click({
    foreach ($k in $Cards.Keys) { $Cards[$k].Box.IsChecked = ($k -ne "unreal-autoindex") }
    Update-SelectionUi
})
(Ui "BtnOpenBackup").Add_Click({
    if ($script:BackupToOpen -and (Test-Path $script:BackupToOpen)) {
        Start-Process explorer.exe -ArgumentList "`"$($script:BackupToOpen)`""
    }
})
(Ui "BtnCopyLog").Add_Click({
    try { [Windows.Clipboard]::SetText((Ui "TxtLog").Text); (Ui "BtnCopyLog").Content = (Tx "복사했어요" "Copied") } catch { }
})
(Ui "BtnRetry").Add_Click({ Set-Page 1; Update-SelectionUi })

function Set-LogVisible([bool]$on) {
    if ($script:Page -eq 2) { $panel = "LogPanel"; $other = "StepsHost" } else { $panel = "DoneLogPanel"; $other = "TipsPanel" }
    (Ui $panel).Visibility = if ($on) { "Visible" } else { "Collapsed" }
    (Ui $other).Visibility = if ($on) { "Collapsed" } else { "Visible" }
    (Ui "BtnLog").Content  = if ($on) { (Tx "기록 닫기" "Hide log") } else { (Tx "자세한 기록 보기" "Show log") }
    $script:LogOpen = $on
}
(Ui "BtnLog").Add_Click({ Set-LogVisible (-not $script:LogOpen) })

function Set-Page([int]$n) {
    $script:Page = $n
    $pages = @("PageSelect", "PageProgress", "PageDone")
    for ($i = 1; $i -le 3; $i++) {
        (Ui $pages[$i - 1]).Visibility = if ($i -eq $n) { "Visible" } else { "Collapsed" }
        (Ui "Tab${i}Txt").Foreground = if ($i -eq $n) { Brush "#FFFFFF" } elseif ($i -lt $n) { Brush "#5FE3F0" } else { Brush "#777777" }
    }
    (Ui "FooterSelect").Visibility = if ($n -eq 1) { "Visible" } else { "Collapsed" }
    (Ui "FooterDone").Visibility   = if ($n -eq 3) { "Visible" } else { "Collapsed" }
    (Ui "FooterStatus").Visibility = if ($n -eq 1) { "Visible" } else { "Collapsed" }
    (Ui "BtnLog").Visibility       = if ($n -eq 1) { "Collapsed" } else { "Visible" }
    (Ui "BtnLang").Visibility      = if ($n -eq 1) { "Visible" } else { "Hidden" }
    (Ui "BtnInstall").IsDefault    = ($n -eq 1)
    (Ui "BtnFinish").IsDefault     = ($n -eq 3)
    if ($n -ne 1) { Set-LogVisible $false }
    if ($UseMotion) { (Ui $pages[$n - 1]).BeginAnimation([Windows.UIElement]::OpacityProperty, (New-Anim 0 1 $UiMs.Page)) }
}

# ---- 설치 단계 목록 ----
function New-StepRow([string]$label) {
    $row = New-Object System.Windows.Controls.DockPanel
    $row.Margin = New-Object System.Windows.Thickness 0, 0, 0, 14
    $icon = New-Object System.Windows.Controls.Grid
    $icon.Width = 18; $icon.Height = 18
    $icon.Margin = New-Object System.Windows.Thickness 0, 0, 12, 0
    $box = New-Object System.Windows.Shapes.Rectangle
    $box.StrokeThickness = 1.5
    $mark = New-Object System.Windows.Shapes.Path
    $mark.StrokeThickness = 2.2
    [void]$icon.Children.Add($box); [void]$icon.Children.Add($mark)
    $time = New-Object System.Windows.Controls.TextBlock
    $time.FontSize = 12; $time.Foreground = Brush "#898989"; $time.VerticalAlignment = "Center"
    [Windows.Controls.DockPanel]::SetDock($time, "Right")
    $txt = New-Object System.Windows.Controls.TextBlock
    $txt.Text = $label; $txt.FontSize = 14; $txt.VerticalAlignment = "Center"
    [void]$row.Children.Add($icon); [void]$row.Children.Add($time); [void]$row.Children.Add($txt)
    return [pscustomobject]@{ Row = $row; Box = $box; Mark = $mark; Text = $txt; Time = $time; State = ""; Started = $null }
}

function Set-StepState($st, [string]$state) {
    if ($st.State -eq $state) { return }
    $st.State = $state
    $dash = [Windows.Shapes.Shape]::StrokeDashOffsetProperty
    $st.Box.BeginAnimation($dash, $null)
    $st.Box.StrokeDashArray = $null
    $st.Box.Fill = $null
    $st.Mark.Data = $null
    switch ($state) {
        "wait" { $st.Box.Stroke = Brush "#4A4A4A"; $st.Text.Foreground = Brush "#898989" }
        "run"  {
            $st.Started = Get-Date
            $st.Box.Stroke = Brush "#5FE3F0"; $st.Text.Foreground = Brush "#FFFFFF"
            if ($UseMotion) {
                # 네모 둘레를 선이 도는 표시 (둘레 = 16.5 x 4 / 두께 1.5 = 44)
                $st.Box.StrokeDashArray = New-Object System.Windows.Media.DoubleCollection (,[double[]]@(26, 18))
                $a = New-Anim 44 0 1100 0 "Linear"
                $a.RepeatBehavior = [Windows.Media.Animation.RepeatBehavior]::Forever
                $st.Box.BeginAnimation($dash, $a)
            }
        }
        "done" {
            $st.Box.Stroke = Brush "#5FE3F0"; $st.Box.Fill = Brush "#5FE3F0"; $st.Text.Foreground = Brush "#E6E6E6"
            $st.Mark.Stroke = [Windows.Media.Brushes]::Black; $st.Mark.Data = [Windows.Media.Geometry]::Parse("M 4,9 L 7.8,12.8 L 14,5.5")
        }
        "fail" {
            $st.Box.Stroke = Brush "#E10124"; $st.Box.Fill = Brush "#E10124"; $st.Text.Foreground = Brush "#FF8B94"
            $st.Mark.Stroke = [Windows.Media.Brushes]::White; $st.Mark.Data = [Windows.Media.Geometry]::Parse("M 5,5 L 13,13 M 13,5 L 5,13")
        }
    }
}

function Update-Steps([int]$pct, [bool]$allDone) {
    # 엔진이 알려 주는 퍼센트로 지금 어느 단계인지 정한다
    $steps = $script:Steps
    $cur = 0
    for ($i = 0; $i -lt $steps.Count; $i++) { if ($pct -ge $steps[$i].From) { $cur = $i } }
    for ($i = 0; $i -lt $steps.Count; $i++) {
        $v = $steps[$i].View
        if ($allDone -or $i -lt $cur) { Set-StepState $v "done" }
        elseif ($i -eq $cur) { Set-StepState $v "run" }
        else { Set-StepState $v "wait" }
        if ($v.State -eq "run" -and $v.Started) {
            $sec = [int][Math]::Floor(((Get-Date) - $v.Started).TotalSeconds)
            $v.Time.Text = if ($sec -ge 3) { (Tx "$sec초" "${sec}s") } else { "" }
        }
    }
}

function Set-Progress([int]$pct) {
    if ($script:ShownPct -eq $pct) { return }
    $script:ShownPct = $pct
    (Ui "ProgPct").Text = "$pct%"
    $to = [Math]::Floor((Ui "ProgTrack").ActualWidth * $pct / 100.0)
    $fill = Ui "ProgFill"
    if ($UseMotion) { $fill.BeginAnimation([Windows.FrameworkElement]::WidthProperty, (New-Anim $fill.ActualWidth $to 400)) } else { $fill.Width = $to }
    $win.TaskbarItemInfo.ProgressState = "Normal"
    $win.TaskbarItemInfo.ProgressValue = $pct / 100.0
}
$win.TaskbarItemInfo = New-Object System.Windows.Shell.TaskbarItemInfo

# ---- 결과 화면 ----
function Show-Result($r, $picked) {
    $failed = -not $r.Ok
    $warned = $r.Ok -and @($r.Warnings).Count -gt 0
    (Ui "TxtDoneLog").Text = (Ui "TxtLog").Text
    $script:BackupToOpen = [string]$r.Backup
    $hasBackup = [bool]($r.Backup -and (Test-Path $r.Backup))
    (Ui "BackupRow").Visibility = if ($hasBackup) { "Visible" } else { "Collapsed" }
    $leaf = if ($hasBackup) { Split-Path -Leaf $r.Backup } else { "" }
    (Ui "SumBackup").Text = (Tx "이전 설정은 백업해 뒀어요  $leaf" "Previous settings backed up  $leaf")
    (Ui "SumBackup").ToolTip = [string]$r.Backup

    if ($failed) {
        (Ui "DoneNote").BorderBrush = Brush "#E10124"
        (Ui "DoneSub").Text = [string]$r.Error
    } elseif ($warned) {
        (Ui "DoneNote").BorderBrush = Brush "#F2661A"
        (Ui "DoneSub").Text = (Tx "플러그인은 설치됐어요. 아래 내용만 확인해 주세요.`n" "The plugins are installed. Please check the following.`n") + (@($r.Warnings) -join "`n")
    } else {
        (Ui "DoneNote").BorderBrush = Brush "#5FE3F0"
        (Ui "DoneSub").Text = if ((Ui "ChkRestart").IsChecked) { (Tx "플러그인 $($picked.Count)개를 설치하고 Hermes를 재시작했어요. 바로 쓸 수 있어요." "Installed $($picked.Count) plugin(s) and restarted Hermes. Ready to use.") } else { (Tx "플러그인 $($picked.Count)개를 설치했어요. Hermes를 다시 켜면 적용돼요." "Installed $($picked.Count) plugin(s). Restart Hermes to use them.") }
        if ($r.IndexBuild) { (Ui "DoneSub").Text += (Tx "`n언리얼 검색 인덱스는 뒤에서 만들고 있어요." "`nThe Unreal search index is being built in the background.") }
    }

    (Ui "TipsHost").Children.Clear()
    foreach ($k in $picked) {
        $line = New-Object System.Windows.Controls.Border
        $line.BorderBrush = Brush $PluginMeta[$k].Accent
        $line.BorderThickness = New-Object System.Windows.Thickness 4, 0, 0, 0
        $line.Background = Brush "#141414"
        $line.Padding = New-Object System.Windows.Thickness 12, 9, 12, 9
        $line.Margin  = New-Object System.Windows.Thickness 0, 0, 0, 2
        $sp = New-Object System.Windows.Controls.StackPanel
        $a = New-Object System.Windows.Controls.TextBlock
        $a.Text = Pick $PluginMeta[$k].Title; $a.FontSize = 12; $a.Foreground = Brush "#A8A8A8"
        $b = New-Object System.Windows.Controls.TextBlock
        $b.Text = Pick $PluginMeta[$k].Tip; $b.FontSize = 13; $b.TextWrapping = "Wrap"
        $b.Margin = New-Object System.Windows.Thickness 0, 3, 0, 0
        [void]$sp.Children.Add($a); [void]$sp.Children.Add($b)
        $line.Child = $sp
        [void](Ui "TipsHost").Children.Add($line)
    }

    (Ui "BtnCopyLog").Content    = (Tx "기록 복사" "Copy log")
    (Ui "BtnCopyLog").Visibility = if ($failed) { "Visible" } else { "Collapsed" }
    (Ui "BtnRetry").Visibility   = if ($failed) { "Visible" } else { "Collapsed" }
    (Ui "BtnFinish").Content     = if ($failed) { Tx "닫기" "Close" } else { Tx "완료" "Finish" }
    (Ui "BtnFinish").Style       = $win.FindResource($(if ($failed) { "BtnOutline" } else { "BtnSolid" }))
    (Ui "Tab3Txt").Text          = if ($failed) { (Tx "3 실패" "3 Failed") } else { Tx "3 완료" "3 Done" }
    $win.TaskbarItemInfo.ProgressState = if ($failed) { "Error" } else { "None" }

    Set-Page 3
    Set-Heading "HeadDone" $(if ($failed) { (Tx "설치 실패" "Install Failed") } elseif ($warned) { (Tx "확인 필요" "Needs Attention") } else { (Tx "설치 완료" "Installed") })
    if ($failed) { Set-LogVisible $true }
}

# ---- 설치 실행 (백그라운드 Runspace) ----
(Ui "BtnInstall").Add_Click({
    if ($script:IsRunning -or $script:IntroPhase -eq "play") { return }
    $picked = @(Get-Picked)
    if (-not $picked.Count) { return }

    $script:IsRunning = $true
    $script:ShownPct  = -1
    (Ui "BtnClose").IsEnabled = $false
    (Ui "BtnClose").ToolTip   = (Tx "설치가 끝나면 닫을 수 있어요." "You can close this when the install finishes.")
    (Ui "TxtLog").Text = ""
    (Ui "Tab3Txt").Text = Tx "3 완료" "3 Done"

    $opts = [ordered]@{
        HermesHome         = $HermesHome
        HermesExe          = $HermesBin
        Selected           = $picked
        AdminId            = if ($ShowAdminRow) { [string](Ui "TxtAdminId").Text } else { "" }
        EnableCheckpoints  = (-not $CpAlreadyOn) -and [bool](Ui "ChkCheckpoints").IsChecked
        # 체크를 끈 경우에만 잠금을 푼다. 원래 꺼져 있었으면 사용자가 따로 잠근 스킬을 건드리지 않는다
        LockSkills         = if ((Ui "ChkLockSkills").IsChecked) { "yes" } elseif ($KitLocked -or $LockSkills -eq "no") { "no" } else { "" }
        LockedSkills       = $LockedAtStart
        BuildIndex         = [bool](Ui "ChkBuildIndex").IsChecked
        Restart            = [bool](Ui "ChkRestart").IsChecked
        Repo               = $Repo
        Ref                = $Ref
        ScriptDir          = $ScriptDir
        DevKitSkills       = $DevKitSkills
        KeepFiles          = $KeepFiles
        SoulMarker         = $SoulMarker
        UnrealSettingsFile = $UnrealSettingsFile
        UnrealAdminKey     = $UnrealAdminKey
        Lang               = $script:Lang
    }

    # From = 엔진이 이 퍼센트에 닿으면 시작되는 단계
    $defs = @(
        @(0,  (Tx "설치 파일 확인" "Check install files"), $true),
        @(28, (Tx "지금 설정 백업" "Back up current settings"), $true),
        @(32, (Tx "플러그인 $($picked.Count)개 복사" "Copy $($picked.Count) plugin(s)"), $true),
        @(74, (Tx "Hermes에 플러그인 등록" "Enable plugins in Hermes"), $true),
        @(80, (Tx "파일 되돌리기 켜기" "Turn on file rollback"), $opts.EnableCheckpoints),
        @(83, $(if ($opts.LockSkills -eq "yes") { Tx "dev-kit 스킬 잠그기" "Lock the dev-kit skills" } else { Tx "dev-kit 스킬 잠금 풀기" "Unlock the dev-kit skills" }), ($opts.LockSkills -and ($picked -contains "dev-kit"))),
        @(86, (Tx "언리얼 검색 연결 확인" "Check Unreal search"), ($picked -contains "unreal-autoindex")),
        @(95, (Tx "Hermes 재시작" "Restart Hermes"), $opts.Restart)
    )
    (Ui "StepsHost").Children.Clear()
    $script:Steps = @(foreach ($d in $defs) {
        if ($d[2]) {
            $v = New-StepRow $d[1]
            [void](Ui "StepsHost").Children.Add($v.Row)
            [pscustomobject]@{ From = $d[0]; View = $v }
        }
    })
    Set-Page 2
    Set-Heading "HeadProgress" (Tx "설치 중" "Installing")
    Update-Steps 0 $false

    $sync = [hashtable]::Synchronized(@{
        Logs  = [System.Collections.ArrayList]::Synchronized((New-Object System.Collections.ArrayList))
        Pct   = 5
        Label = (Tx "설치를 시작하고 있어요..." "Starting...")
        Done  = $false
        Res   = $null
    })

    $rs = [RunspaceFactory]::CreateRunspace()
    $rs.Open()
    $ps = [PowerShell]::Create()
    $ps.Runspace = $rs
    # 엔진은 글자(소스)로 넘긴다. ScriptBlock째 넘기면 화면 쪽 세션에 묶인 채 돌아서 명령을 못 찾는 상태가 된다.
    [void]$ps.AddScript({
        param([string]$EngineSource, $Opts, $Sync)
        $engine = [scriptblock]::Create($EngineSource)
        $onProg = { param($p, $lbl) $Sync.Pct = $p; $Sync.Label = $lbl }
        $onLog  = { param($line) [void]$Sync.Logs.Add($line) }
        $Sync.Res = & $engine $Opts $onProg $onLog
        $Sync.Done = $true
    }).AddArgument($InstallEngine.ToString()).AddArgument($opts).AddArgument($sync)

    $timer = New-Object System.Windows.Threading.DispatcherTimer
    $timer.Interval = [TimeSpan]::FromMilliseconds(80)
    $script:RunState = @{ Sync = $sync; Rs = $rs; Ps = $ps; Handle = $ps.BeginInvoke(); Timer = $timer; Picked = $picked; LogCursor = 0 }
    $timer.Add_Tick({
        $st = $script:RunState
        if (-not $st) { return }
        $sync  = $st.Sync
        $ended = $st.Handle.IsCompleted      # 로그보다 먼저 읽어야 마지막 줄을 놓치지 않는다
        $count = $sync.Logs.Count
        if ($count -gt $st.LogCursor) {
            $sb = New-Object System.Text.StringBuilder
            for ($i = $st.LogCursor; $i -lt $count; $i++) { [void]$sb.AppendLine([string]$sync.Logs[$i]) }
            $st.LogCursor = $count
            (Ui "TxtLog").AppendText($sb.ToString())
            (Ui "TxtLog").ScrollToEnd()
        }
        (Ui "ProgHeadline").Text = [string]$sync.Label
        Set-Progress ([int]$sync.Pct)
        Update-Steps ([int]$sync.Pct) $false
        if (-not $ended) { return }

        $st.Timer.Stop()
        $why = ""
        try { [void]$st.Ps.EndInvoke($st.Handle) } catch { $why = $_.Exception.Message }
        $st.Ps.Dispose(); $st.Rs.Dispose()
        $r = $sync.Res
        if (-not $r) {
            $r = [ordered]@{ Ok = $false; Warnings = @(); Backup = ""; Summary = ""; UeNote = ""; GwNote = ""; Error = (Tx "설치가 예기치 않게 멈췄습니다. $why" "The install stopped unexpectedly. $why") }
        }
        $script:RunState  = $null
        $script:IsRunning = $false
        (Ui "BtnClose").IsEnabled = $true
        (Ui "BtnClose").ToolTip   = $null
        if ($r.Ok) { Update-Steps 100 $true }
        else { foreach ($s in $script:Steps) { if ($s.View.State -eq "run") { Set-StepState $s.View "fail" } } }
        Show-Result $r $st.Picked
    })
    $timer.Start()
})

# ---- 인트로 (검은 화면에서 Game / Dev-Kit 획 그리기 → 그라디언트로 천천히 물듦 → 5색 띠가 올라가며 걷힘) ----
# 시간 단위는 ms
$IntroMs = @{
    BgAt = 1500; Bg = 2300                               # 검정에서 그라디언트로 물드는 시점과 시간
    LineAt = 250; LineGap = 380; LineStagger = 85; LineDraw = 560
    SubAt = 2200                                         # 아래 작은 줄 for Hermes Agent
    BarAt = 2800; BarEach = 170                          # 아래 5색 띠가 한 칸씩 참
    LeaveAt = 4800; TextOut = 260; Wipe = 620
    Skip = 220
}
$IntroWidth = 0.7      # 창 너비에서 제목이 차지하는 비율 (두 줄 모두 이 폭에 맞춘다)

function Stop-Intro([bool]$fast) {
    if ($script:IntroPhase -ne "play") { return }
    $script:IntroPhase = "leave"
    if ($script:IntroTimer) { $script:IntroTimer.Stop() }
    $intro = Ui "Intro"
    $intro.IsHitTestVisible = $false
    $done = {
        (Ui "Intro").Visibility = "Collapsed"
        (Ui "IntroStage").Children.Clear()
        $script:IntroPhase = "off"
        [void](Ui "BtnInstall").Focus()
    }
    if ($fast) {
        Set-Heading "HeadSelect" (Tx "플러그인 설치" "Install Plugins")
        $a = New-Anim 1 0 $IntroMs.Skip
        $a.Add_Completed($done)
        $intro.BeginAnimation([Windows.UIElement]::OpacityProperty, $a)
        return
    }
    $opacity = [Windows.UIElement]::OpacityProperty
    $i = 0
    foreach ($el in @((Ui "IntroStage").Children)) { $el.BeginAnimation($opacity, (New-Anim 1 0 $IntroMs.TextOut ($i * 60))); $i++ }
    (Ui "IntroHint").BeginAnimation($opacity, (New-Anim 1 0 150))

    $w = $intro.ActualWidth; $h = $intro.ActualHeight
    $at = $IntroMs.TextOut
    $clip = New-Object System.Windows.Media.RectangleGeometry (New-Object System.Windows.Rect 0, 0, $w, $h)
    $intro.Clip = $clip
    $ra = New-Object System.Windows.Media.Animation.RectAnimation (New-Object System.Windows.Rect 0, 0, $w, $h), (New-Object System.Windows.Rect 0, 0, $w, 4), ([Windows.Duration][TimeSpan]::FromMilliseconds($IntroMs.Wipe))
    $ra.BeginTime = [TimeSpan]::FromMilliseconds($at)
    $e = New-Object System.Windows.Media.Animation.CubicEase; $e.EasingMode = "EaseInOut"; $ra.EasingFunction = $e
    $ra.Add_Completed($done)
    (Ui "IntroBarY").BeginAnimation([Windows.Media.TranslateTransform]::YProperty, (New-Anim ($h - 4) 0 $IntroMs.Wipe $at "InOut"))
    $clip.BeginAnimation([Windows.Media.RectangleGeometry]::RectProperty, $ra)

    # 띠가 제목을 지나갈 즈음 설치 화면 제목을 그리기 시작
    $script:HeadTimer = New-Object System.Windows.Threading.DispatcherTimer
    $script:HeadTimer.Interval = [TimeSpan]::FromMilliseconds($at + $IntroMs.Wipe * 0.6)
    $script:HeadTimer.Add_Tick({ $script:HeadTimer.Stop(); Set-Heading "HeadSelect" (Tx "플러그인 설치" "Install Plugins") })
    $script:HeadTimer.Start()
}

function Get-InkBounds([string]$key) {
    # 글자 크기 100일 때 실제로 그려지는 범위 (양옆 여백 제외)
    $b = [Windows.Rect]::Empty
    foreach ($g in $TypoGlyphs[$key].G) { $b.Union([Windows.Media.Geometry]::Parse($g[1]).Bounds) }
    return $b
}

function Add-CenteredTypo([string]$key, [double]$size, [double]$y) {
    # 글자 윗변이 $y에 오도록 가운데 정렬로 놓는다. 다음 줄 계산용으로 아랫변도 돌려준다.
    $ink = Get-InkBounds $key
    $s = $size / 100.0
    $typo = New-TypoText $key $size
    [Windows.Controls.Canvas]::SetLeft($typo.Canvas, ((Ui "Intro").ActualWidth - $ink.Width * $s) / 2 - $ink.X * $s)
    [Windows.Controls.Canvas]::SetTop($typo.Canvas, $y - $ink.Y * $s)
    [void](Ui "IntroStage").Children.Add($typo.Canvas)
    return [pscustomobject]@{ Typo = $typo; Bottom = $y + $ink.Height * $s }
}

function Start-Intro {
    $script:IntroPhase = "play"
    $m = $IntroMs
    $w = (Ui "Intro").ActualWidth; $h = (Ui "Intro").ActualHeight
    $opacity = [Windows.UIElement]::OpacityProperty
    $sx = [Windows.Media.ScaleTransform]::ScaleXProperty

    # 1) 제목 두 줄: 폭이 같아지도록 줄마다 글자 크기를 따로 정한다
    $target = $w * $IntroWidth
    $ink1 = Get-InkBounds "Game"; $ink2 = Get-InkBounds "Dev-Kit"
    $size1 = $target / $ink1.Width * 100; $size2 = $target / $ink2.Width * 100
    $subSize = 15; $gapLine = 26; $gapSub = 32
    $inkS = Get-InkBounds "for Hermes Agent"
    $total = $ink1.Height * $size1 / 100 + $gapLine + $ink2.Height * $size2 / 100 + $gapSub + $inkS.Height * $subSize / 100
    $line1 = Add-CenteredTypo "Game"    $size1 (($h - $total) / 2)
    $line2 = Add-CenteredTypo "Dev-Kit" $size2 ($line1.Bottom + $gapLine)
    $sub   = Add-CenteredTypo "for Hermes Agent" $subSize ($line2.Bottom + $gapSub)

    # 2) 검은 화면에서 제목을 그리고, 다 그려질 즈음 배경이 물든다
    (Ui "IntroBg").BeginAnimation($opacity, (New-Anim 0 1 $m.Bg $m.BgAt "InOut"))
    Start-TypoDraw $line1.Typo $m.LineAt $m.LineStagger $m.LineDraw
    Start-TypoDraw $line2.Typo ($m.LineAt + $m.LineGap) $m.LineStagger $m.LineDraw
    Start-TypoDraw $sub.Typo $m.SubAt 28 340
    (Ui "DotSweep").BeginAnimation([Windows.Media.TranslateTransform]::XProperty, (New-Anim -1.1 1.1 2200 ($m.BgAt + 900) "InOut"))
    (Ui "IntroHint").BeginAnimation($opacity, (New-Anim 0 1 400 700))

    # 3) 아래쪽 5색 띠
    (Ui "IntroBarY").Y = $h - 4
    $i = 0
    foreach ($seg in (Ui "IntroBar").Children) {
        $s = New-Object System.Windows.Media.ScaleTransform 0, 1
        $seg.RenderTransform = $s
        $s.BeginAnimation($sx, (New-Anim 0 1 $m.BarEach ($m.BarAt + $i * $m.BarEach) "Linear"))
        $i++
    }

    $script:IntroTimer = New-Object System.Windows.Threading.DispatcherTimer
    $script:IntroTimer.Interval = [TimeSpan]::FromMilliseconds($m.LeaveAt)
    $script:IntroTimer.Add_Tick({ Stop-Intro $false })
    $script:IntroTimer.Start()
}

Set-Page 1
if ($UseMotion -and -not $NoIntro) {
    (Ui "Intro").Visibility = "Visible"
    $win.Add_ContentRendered({ if ($script:IntroPhase -eq "off" -and -not $script:IntroRan) { $script:IntroRan = $true; Start-Intro } })
} else {
    Set-Heading "HeadSelect" (Tx "플러그인 설치" "Install Plugins")
}

[void]$win.ShowDialog()
exit 0
