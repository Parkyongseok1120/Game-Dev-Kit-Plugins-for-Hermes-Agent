# Hermes Game Dev-Kit Plugins - uninstaller launcher (Windows)
#   One-liner:  irm https://raw.githubusercontent.com/Parkyongseok1120/Game-Dev-Kit-Plugins-for-Hermes-Agent/main/uninstall.ps1 | iex
#   From clone: powershell -ExecutionPolicy Bypass -File uninstall.ps1 [options]     (options: see installer\uninstall.ps1)
#
# Keep this file plain ASCII without a BOM: "irm | iex" fails on a BOM. The real script (installer\uninstall.ps1) needs
# one for Windows PowerShell 5.1, so it is started as a file in its own process. That also keeps this window open.
& {
    param($Here, $Passed)
    $ErrorActionPreference = "Stop"
    $ProgressPreference = "SilentlyContinue"
    $ps = Join-Path $env:WINDIR "System32\WindowsPowerShell\v1.0\powershell.exe"
    $run = @("-NoProfile", "-STA", "-ExecutionPolicy", "Bypass", "-File")

    $local = if ($Here) { Join-Path $Here "installer\uninstall.ps1" } else { "" }
    if ($local -and (Test-Path -LiteralPath $local)) {
        $pass = @($Passed | ForEach-Object { if ($_ -is [array]) { $_ -join "," } else { "$_" } })
        & $ps @run $local @pass
        exit $LASTEXITCODE
    }

    $repo = if ($env:HERMES_PLUGINS_REPO) { $env:HERMES_PLUGINS_REPO } else { "Parkyongseok1120/Game-Dev-Kit-Plugins-for-Hermes-Agent" }
    $ref  = if ($env:HERMES_PLUGINS_REF)  { $env:HERMES_PLUGINS_REF }  else { "main" }
    [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
    $tmp = Join-Path $env:TEMP ("hermes-devkit-" + [guid]::NewGuid().ToString("N"))
    $dir = Join-Path $tmp "installer"
    New-Item -ItemType Directory -Force -Path $dir | Out-Null
    try {
        $file = Join-Path $dir "uninstall.ps1"
        Invoke-WebRequest -UseBasicParsing -Uri "https://raw.githubusercontent.com/$repo/$ref/installer/uninstall.ps1" -OutFile $file
        & $ps @run $file
    } finally {
        Remove-Item -LiteralPath $tmp -Recurse -Force -ErrorAction SilentlyContinue
    }
} $PSScriptRoot $args
