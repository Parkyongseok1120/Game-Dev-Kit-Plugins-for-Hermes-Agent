# Build HermesPluginsSetup.exe / HermesPluginsUninstall.exe (Windows IExpress SFX)
# Local mode (default): syncs latest plugins & skills from local Hermes home into repo, then builds exes.
# CI / Repo mode (-FromRepo): builds directly from this repository's plugins/ and skills/ folders.
param(
    [string]$From = "",
    [string]$DevKitSource = "",
    [switch]$FromRepo
)

$ErrorActionPreference = "Stop"
$Plugins = @("calculator", "fresh-facts", "unreal-autoindex")
$Skills = [ordered]@{
    "bug-verdict"  = @("SKILL.md", "scripts\verdict_facts.py")
    "code-review"  = @("SKILL.md", "scripts\review_facts.py")
    "dev-plan"     = @("SKILL.md", "scripts\dev_kit.py", "scripts\verify_plan_quotes.py")
    "plan-preview" = @("SKILL.md")
}
$SoulMarker = "JUDGE WORK BY EVIDENCE, NOT BY REPORTS."
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
$pkg = Join-Path $root "plugins"
$skillsPkg = Join-Path $root "skills"

if (-not $FromRepo) {
    $hh = if ($env:HERMES_HOME) { $env:HERMES_HOME } else { Join-Path $env:LOCALAPPDATA "hermes" }
    if (-not $From) { $From = Join-Path $hh "plugins" }

    # 1) Copy plugins (__pycache__ and personal top-level settings.json excluded)
    if (Test-Path $pkg) { Remove-Item $pkg -Recurse -Force }
    New-Item -ItemType Directory -Path $pkg | Out-Null
    foreach ($n in $Plugins) {
        $src = Join-Path $From $n
        if (-not (Test-Path (Join-Path $src "plugin.yaml"))) { throw "플러그인 없음: $src" }
        Copy-Item $src (Join-Path $pkg $n) -Recurse
        Get-ChildItem (Join-Path $pkg $n) -Recurse -Directory -Filter "__pycache__" | Remove-Item -Recurse -Force
        Get-ChildItem (Join-Path $pkg $n) -Recurse -File -Include "*.pyc", "*.tmp" | Remove-Item -Force
        Remove-Item (Join-Path $pkg "$n\installed_lang") -Force -ErrorAction SilentlyContinue
        $own = Join-Path $pkg "$n\settings.json"
        if (Test-Path $own) { Remove-Item $own -Force }
    }

    # 1-2) dev-kit + skills + SOUL.md line
    # An installed skill has one SKILL.md, in the language it was installed in. The repository keeps both languages:
    # SKILL.md (Korean) and SKILL.en.md, so the English one, and the Korean one when English is installed, stay as they are.
    $docs = @{}
    foreach ($s in $Skills.Keys) {
        foreach ($d in "SKILL.md", "SKILL.en.md") {
            $f = Join-Path $skillsPkg "$s\$d"
            if (Test-Path $f) { $docs["$s\$d"] = [System.IO.File]::ReadAllBytes($f) }
        }
    }
    if (Test-Path $skillsPkg) { Remove-Item $skillsPkg -Recurse -Force }
    $dk = Join-Path $pkg "dev-kit"
    if ($DevKitSource) {
        $srcPlugin = Join-Path $DevKitSource "hermes_plugin\dev-kit"
        if (-not (Test-Path (Join-Path $srcPlugin "plugin.yaml")) -or -not (Test-Path (Join-Path $DevKitSource "devkit\__init__.py"))) {
            throw "dev-kit 소스 폴더가 아닙니다: $DevKitSource"
        }
        Copy-Item $srcPlugin $dk -Recurse
        Copy-Item (Join-Path $DevKitSource "devkit") (Join-Path $dk "devkit") -Recurse
        $skillFrom = Join-Path $DevKitSource "skills"
        $soulLine = ([System.IO.File]::ReadAllText((Join-Path $DevKitSource "skills\bug-verdict\SOUL-addition.md"))).Trim()
    } else {
        $srcPlugin = Join-Path $From "dev-kit"
        if (-not (Test-Path (Join-Path $srcPlugin "devkit\__init__.py"))) {
            throw "이 PC의 Hermes에 dev-kit이 없습니다: $srcPlugin`n-DevKitSource <hermes-dev-kit 소스 폴더>로 소스에서 넣으세요."
        }
        Copy-Item $srcPlugin $dk -Recurse
        $skillFrom = Join-Path $hh "skills"
        $soulLine = (Get-Content (Join-Path $hh "SOUL.md") -Encoding UTF8 | Where-Object { $_.StartsWith($SoulMarker) } | Select-Object -First 1)
    }
    if (-not $soulLine -or -not $soulLine.StartsWith($SoulMarker)) { throw "SOUL.md 규칙 글을 찾지 못했습니다." }
    foreach ($s in $Skills.Keys) {
        foreach ($rel in $Skills[$s]) {
            $f = Join-Path $skillFrom "$s\$rel"
            if (-not (Test-Path $f)) { throw "스킬 파일 없음: $f" }
            $d = Join-Path $skillsPkg "$s\$rel"
            New-Item -ItemType Directory -Force -Path (Split-Path -Parent $d) | Out-Null
            Copy-Item $f $d
        }
        # the English document has a few Korean words too (the words that call the skill), so count them
        $korean = [regex]::Matches([System.IO.File]::ReadAllText((Join-Path $skillsPkg "$s\SKILL.md")), "[\uAC00-\uD7A3]").Count -gt 500
        foreach ($d in "SKILL.md", "SKILL.en.md") {
            if ($docs.ContainsKey("$s\$d") -and ($d -eq "SKILL.en.md" -or -not $korean)) {
                [System.IO.File]::WriteAllBytes((Join-Path $skillsPkg "$s\$d"), $docs["$s\$d"])
            }
        }
    }
    [System.IO.File]::WriteAllText((Join-Path $skillsPkg "bug-verdict\SOUL-addition.md"), $soulLine + "`n", (New-Object System.Text.UTF8Encoding($false)))
    Get-ChildItem $dk -Recurse -Directory -Filter "__pycache__" | Remove-Item -Recurse -Force
    Get-ChildItem $dk -Recurse -File -Include "*.pyc", "*.tmp" | Remove-Item -Force
    Remove-Item (Join-Path $dk "installed_lang") -Force -ErrorAction SilentlyContinue      # this PC's language, not everyone's
    Write-Host "dev-kit: 파일 $((Get-ChildItem $dk -Recurse -File).Count)개, 스킬 $($Skills.Count)개"
} else {
    if (-not (Test-Path $pkg) -or -not (Test-Path $skillsPkg)) {
        throw "-FromRepo requires plugins/ and skills/ inside $root"
    }
    Get-ChildItem $pkg -Recurse -Directory -Filter "__pycache__" -ErrorAction SilentlyContinue | Remove-Item -Recurse -Force -ErrorAction SilentlyContinue
    Get-ChildItem $pkg -Recurse -File -Include "*.pyc", "*.tmp" -ErrorAction SilentlyContinue | Remove-Item -Force -ErrorAction SilentlyContinue
    Write-Host "FromRepo mode: building directly from $root\plugins & skills"
}

# 2) Build SFX via IExpress in ASCII temp path
$build = Join-Path $env:TEMP "hermes-plugin-build"
if (Test-Path $build) { Remove-Item $build -Recurse -Force }
New-Item -ItemType Directory -Path $build | Out-Null
Compress-Archive -Path (Join-Path $pkg "*"), $skillsPkg -DestinationPath (Join-Path $build "payload.zip")
Copy-Item (Join-Path $root "installer\install.ps1") $build
Copy-Item (Join-Path $root "installer\uninstall.ps1") $build

function New-Sfx([string]$name, [string]$script, [string[]]$files) {
    $target = Join-Path $build "$name.exe"
    $lines = @(
        "[Version]", "Class=IEXPRESS", "SEDVersion=3",
        "[Options]", "PackagePurpose=InstallApp", "ShowInstallProgramWindow=1", "HideExtractAnimation=1",
        "UseLongFileName=1", "InsideCompressed=0", "CAB_FixedSize=0", "CAB_ResvCodeSigning=0", "RebootMode=N",
        "InstallPrompt=%InstallPrompt%", "DisplayLicense=%DisplayLicense%", "FinishMessage=%FinishMessage%",
        "TargetName=%TargetName%", "FriendlyName=%FriendlyName%", "AppLaunched=%AppLaunched%",
        "PostInstallCmd=%PostInstallCmd%", "AdminQuietInstCmd=%AdminQuietInstCmd%",
        "UserQuietInstCmd=%UserQuietInstCmd%", "SourceFiles=SourceFiles",
        "[Strings]", "InstallPrompt=", "DisplayLicense=", "FinishMessage=",
        "TargetName=$target", "FriendlyName=$name",
        "AppLaunched=powershell.exe -NoProfile -STA -ExecutionPolicy Bypass -File $script",
        "PostInstallCmd=<None>", "AdminQuietInstCmd=", "UserQuietInstCmd="
    )
    for ($i = 0; $i -lt $files.Count; $i++) { $lines += "FILE$i=`"$($files[$i])`"" }
    $lines += @("[SourceFiles]", "SourceFiles0=$build\", "[SourceFiles0]")
    for ($i = 0; $i -lt $files.Count; $i++) { $lines += "%FILE$i%=" }
    $sed = Join-Path $build "$name.sed"
    [System.IO.File]::WriteAllLines($sed, $lines, [System.Text.Encoding]::ASCII)
    $p = Start-Process -FilePath "$env:WINDIR\System32\iexpress.exe" -ArgumentList "/N", "/Q", $sed -Wait -PassThru
    if (-not (Test-Path $target)) { throw "IExpress 빌드 실패: $name (exit $($p.ExitCode))" }
    Copy-Item $target (Join-Path $root "$name.exe") -Force
    Write-Host "만듦: $name.exe ($([math]::Round((Get-Item $target).Length / 1KB)) KB)"
}

New-Sfx "HermesPluginsSetup" "install.ps1" @("install.ps1", "payload.zip")
New-Sfx "HermesPluginsUninstall" "uninstall.ps1" @("uninstall.ps1")
Remove-Item $build -Recurse -Force
