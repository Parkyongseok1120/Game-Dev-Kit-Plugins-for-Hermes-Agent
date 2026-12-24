# Hermes Game Dev-Kit Plugins Uninstaller (Windows)
# Supports:
#   1) One-liner: irm https://raw.githubusercontent.com/Parkyongseok1120/Game-Dev-Kit-Plugins-for-Hermes-Agent/main/uninstall.ps1 | iex
#   2) Local: powershell -ExecutionPolicy Bypass -File uninstall.ps1 [-Plugins calculator,dev-kit] [-Restart yes|no] [-Quiet]
param(
    [string]$HermesHome = "",
    [string]$HermesExe = "",
    [string[]]$Plugins = @(),
    [ValidateSet("", "yes", "no")][string]$Restart = "",
    [ValidateSet("", "ko", "en")][string]$Lang = "",
    [switch]$Quiet
)

$ErrorActionPreference = "Stop"
$PluginMeta = [ordered]@{
    "dev-kit"          = @{ Accent = "#8B5CFF"; Desc = @("dev-kit 플러그인 + 스킬 4종 + SOUL.md 판정 규칙 (~/.dev-kit 기록은 보존)", "dev-kit plugin, its 4 skills and the SOUL.md review rule (~/.dev-kit records are kept)") }
    "unreal-autoindex" = @{ Accent = "#5FE3F0"; Desc = @("언리얼 자동 감지 플러그인 + 내장 unreal-rag 설정 (인덱스 파일은 보존)", "Unreal auto-detect plugin and its unreal-rag setup (index files are kept)") }
    "fresh-facts"      = @{ Accent = "#F2661A"; Desc = @("오늘 날짜·웹 검색 우선 리마인더 플러그인", "Today's date and web-first reminder plugin") }
    "calculator"       = @{ Accent = "#FF4B9E"; Desc = @("오프라인 공학용 계산기 플러그인", "Offline scientific calculator plugin") }
}
$AllPluginNames = @($PluginMeta.Keys)

# 언어: -Lang ko|en > 환경 변수 HERMES_PLUGINS_LANG > Windows 표시 언어 (한국어가 아니면 영어)
if (-not $Lang -and $env:HERMES_PLUGINS_LANG -in @("ko", "en")) { $Lang = $env:HERMES_PLUGINS_LANG }
if (-not $Lang) { $Lang = if ([Globalization.CultureInfo]::CurrentUICulture.TwoLetterISOLanguageName -eq "ko") { "ko" } else { "en" } }
$script:Lang = $Lang
function Tx([string]$ko, [string]$en) { if ($script:Lang -eq "en") { $en } else { $ko } }
function Pick($pair) { if ($script:Lang -eq "en") { $pair[1] } else { $pair[0] } }

$DevKitSkills   = @("bug-verdict", "code-review", "dev-plan", "plan-preview")
$SoulMarker     = "JUDGE WORK BY EVIDENCE, NOT BY REPORTS."

if (-not $HermesHome) {
    $HermesHome = if ($env:HERMES_HOME) { $env:HERMES_HOME } else { Join-Path $env:LOCALAPPDATA "hermes" }
}
$CfgPath   = Join-Path $HermesHome "config.yaml"
$HermesBin = if ($HermesExe) { $HermesExe } else { Join-Path $HermesHome "bin\hermes.exe" }

$UninstallEngine = {
    param($Opts, $OnProgress, $OnLog)

    $ErrorActionPreference = "Stop"
    $hermesHome = $Opts.HermesHome
    $hermes     = $Opts.HermesExe
    $cfg        = Join-Path $hermesHome "config.yaml"
    $selected   = @($Opts.Selected)
    $restartGw  = [bool]$Opts.Restart
    $skills     = @($Opts.DevKitSkills)
    $soulMarker = [string]$Opts.SoulMarker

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
        GwNote   = ""
    }

    try {
        if (-not (Test-Path $cfg) -or -not (Test-Path $hermes)) { throw (Tx "Hermes를 찾지 못했습니다: $hermesHome" "Hermes not found: $hermesHome") }
        if (-not $selected.Count) { throw (Tx "제거할 플러그인이 선택되지 않았습니다." "No plugins selected.") }

        Emit-Step 15 (Tx "제거 전 백업 생성 중..." "Creating a backup...")
        $ts = Get-Date -Format "yyyyMMdd-HHmmss"
        $backup = Join-Path $hermesHome "backups\plugin-uninstaller-$ts"
        New-Item -ItemType Directory -Force -Path (Join-Path $backup "plugins") | Out-Null
        Copy-Item $cfg $backup
        $result.Backup = $backup
        Emit-Log ("BACKUP  " + $backup)

        if (($selected -contains "unreal-autoindex") -and (Test-Path (Join-Path $hermesHome "plugins\unreal-autoindex"))) {
            Emit-Step 32 (Tx "내장 언리얼 검색 서버(unreal-rag) 정리 중..." "Removing the Unreal search setup (unreal-rag)...")
            $ue = Run-Hermes unreal remove
            if ($lang -eq "en" -and $ue.Code -eq 0) { Emit-Log "UNREAL  unreal-rag setup removed" } elseif ($ue.Out) { Emit-Log ("UNREAL  " + $ue.Out) }
            if ($ue.Code -ne 0) {
                $result.Warnings += (Tx "unreal-rag MCP 설정은 자동 제거하지 못했습니다." "Could not remove the unreal-rag MCP setup.")
            }
        }

        $idx = 0
        foreach ($n in $selected) {
            $idx++
            $pct = 40 + [int](($idx / [Math]::Max(1, $selected.Count)) * 35)
            Emit-Step $pct ((Tx "플러그인 비활성화 및 제거 중: " "Removing plugin: ") + $n)
            [void](Run-Hermes plugins disable $n)
            $dst = Join-Path $hermesHome "plugins\$n"
            if (Test-Path $dst) {
                Copy-Item $dst (Join-Path $backup "plugins\$n") -Recurse
                Remove-Item $dst -Recurse -Force
                Emit-Log ("REMOVE  plugins/" + $n)
            } else {
                Emit-Log ("SKIP    plugins/" + $n + (Tx " (미설치)" " (not installed)"))
            }
        }

        if ($selected -contains "dev-kit") {
            Emit-Step 80 (Tx "dev-kit 스킬 및 SOUL.md 규칙 정리 중..." "Removing dev-kit skills and the SOUL.md rule...")
            # 잠금 기록을 남기면 나중에 같은 이름으로 만든 스킬까지 잠긴다. 지우기 전에 푼다
            $locked = @()
            $usage = Join-Path $hermesHome "skills\.usage.json"
            if (Test-Path $usage) {
                try {
                    $o = [IO.File]::ReadAllText($usage) | ConvertFrom-Json
                    $locked = @($o.PSObject.Properties | Where-Object { $_.Value.locked -eq $true } | ForEach-Object { $_.Name })
                } catch { }
            }
            foreach ($s in $skills) {
                $dst = Join-Path $hermesHome "skills\$s"
                if (Test-Path $dst) {
                    if ($locked -contains $s) {
                        $un = Run-Hermes curator unlock $s
                        if ($un.Code -eq 0) { Emit-Log ("UNLOCK  skills/" + $s) }
                        else { $result.Warnings += (Tx "스킬 잠금 기록을 지우지 못했습니다: $s" "Could not clear the lock record of: $s"); Emit-Log ("WARN    skills/" + $s + ": " + $un.Out) }
                    }
                    New-Item -ItemType Directory -Force -Path (Join-Path $backup "skills") | Out-Null
                    Copy-Item $dst (Join-Path $backup "skills\$s") -Recurse
                    Remove-Item $dst -Recurse -Force
                    Emit-Log ("REMOVE  skills/" + $s)
                }
            }
            $soul = Join-Path $hermesHome "SOUL.md"
            $utf8 = New-Object System.Text.UTF8Encoding($false)
            if (Test-Path $soul) {
                $text = [System.IO.File]::ReadAllText($soul, $utf8)
                if ($text.Contains($soulMarker)) {
                    Copy-Item $soul (Join-Path $backup "SOUL.md")
                    $new = [regex]::Replace($text, "(?:\r?\n){0,2}" + [regex]::Escape($soulMarker) + "[^\r\n]*", "")
                    if ($text.EndsWith("`n") -and -not $new.EndsWith("`n")) {
                        $new = $new + $(if ($text.Contains("`r`n")) { "`r`n" } else { "`n" })
                    }
                    [System.IO.File]::WriteAllText($soul, $new, $utf8)
                    Emit-Log (Tx "SOUL    판정 규칙 제거 완료" "SOUL    Review rule removed")
                }
            }
        }

        if ($restartGw) {
            Emit-Step 92 (Tx "Hermes Gateway 재시작 중..." "Restarting the Hermes gateway...")
            $gw = Run-Hermes gateway restart
            if ($gw.Out) { Emit-Log ("GATEWAY " + $gw.Out) }
            if ($gw.Code -eq 0) {
                $result.GwNote = (Tx "Gateway 재시작 완료" "Gateway restarted")
            } else {
                $result.Warnings += (Tx "Gateway 자동 재시작 실패 — Hermes를 직접 다시 켜 주세요." "The gateway did not restart. Please restart Hermes yourself.")
                $result.GwNote = (Tx "Gateway 수동 재시작 필요" "Manual gateway restart needed")
            }
        } else {
            $result.GwNote = (Tx "다음에 Hermes를 다시 켜면 반영됩니다." "Takes effect the next time Hermes starts.")
        }

        Emit-Step 100 (Tx "제거 완료" "Removed")
        $result.Ok = $true
        $result.Summary = ($selected -join ", ")
    } catch {
        $result.Ok = $false
        $result.Error = $_.Exception.Message
        Emit-Log ("ERROR   " + $_.Exception.Message)
    }
    return $result
}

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

if (-not $UseWpf) {
    $Selected = @()
    if ($Plugins.Count) {
        foreach ($item in $Plugins) {
            foreach ($tok in ($item -split "[,\s]+")) {
                $t = $tok.Trim()
                if (-not $t) { continue }
                if ($t -eq "all") { $Selected = @($AllPluginNames); break }
                if (-not $PluginMeta.Contains($t)) { Write-Error (Tx "알 수 없는 플러그인 이름: $t" "Unknown plugin name: $t"); exit 1 }
                if ($Selected -notcontains $t) { $Selected += $t }
            }
        }
    } else {
        $Selected = @($AllPluginNames)
    }
    $opts = [ordered]@{
        HermesHome   = $HermesHome
        HermesExe    = $HermesBin
        Selected     = $Selected
        Restart      = ($Restart -eq "yes")
        DevKitSkills = $DevKitSkills
        SoulMarker   = $SoulMarker
        Lang         = $script:Lang
    }
    $res = & $UninstallEngine $opts $null { param($line) Write-Host $line }
    if (-not $res.Ok) { Write-Host ((Tx "제거 실패: " "Uninstall failed: ") + $res.Error) -ForegroundColor Red; exit 1 }
    Write-Host ((Tx "제거 완료 (" "Removed (") + $res.Summary + (Tx ") · 백업: " ") · Backup: ") + $res.Backup) -ForegroundColor Green
    exit 0
}

# ---------------- Stylish WPF Uninstaller UI ----------------
$HermesFound = (Test-Path $CfgPath) -and (Test-Path $HermesBin)

[xml]$Xaml = @'
<Window xmlns="http://schemas.microsoft.com/winfx/2006/xaml/presentation"
        xmlns:x="http://schemas.microsoft.com/winfx/2006/xaml"
        Title="Hermes Game Dev-Kit"
        Width="660" Height="564"
        WindowStartupLocation="CenterScreen"
        WindowStyle="None" ResizeMode="CanMinimize"
        Background="#000000" Foreground="#FFFFFF"
        FontFamily="NanumSquare Neo, Malgun Gothic, Segoe UI"
        UseLayoutRounding="True" SnapsToDevicePixels="True"
        TextOptions.TextFormattingMode="Display">
  <Window.Resources>
    <Style x:Key="BtnDanger" TargetType="Button">
      <Setter Property="Background" Value="#E10124"/>
      <Setter Property="Foreground" Value="#FFFFFF"/>
      <Setter Property="BorderBrush" Value="#E10124"/>
      <Setter Property="BorderThickness" Value="1"/>
      <Setter Property="FontSize" Value="13"/>
      <Setter Property="FontWeight" Value="Bold"/>
      <Setter Property="Padding" Value="24,0"/>
      <Setter Property="Height" Value="44"/>
      <Setter Property="Cursor" Value="Hand"/>
      <Setter Property="Template">
        <Setter.Value>
          <ControlTemplate TargetType="Button">
            <Border x:Name="bd" Background="{TemplateBinding Background}" BorderBrush="{TemplateBinding BorderBrush}" BorderThickness="1" CornerRadius="0">
              <ContentPresenter HorizontalAlignment="Center" VerticalAlignment="Center" Margin="{TemplateBinding Padding}"/>
            </Border>
            <ControlTemplate.Triggers>
              <Trigger Property="IsMouseOver" Value="True">
                <Setter TargetName="bd" Property="Background" Value="#000000"/>
                <Setter Property="Foreground" Value="#FF7088"/>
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
    <Style x:Key="BtnSolid" TargetType="Button">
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
            <Border x:Name="bd" Background="{TemplateBinding Background}" BorderBrush="{TemplateBinding BorderBrush}" BorderThickness="1" CornerRadius="0">
              <ContentPresenter HorizontalAlignment="Center" VerticalAlignment="Center" Margin="{TemplateBinding Padding}"/>
            </Border>
            <ControlTemplate.Triggers>
              <Trigger Property="IsMouseOver" Value="True">
                <Setter TargetName="bd" Property="Background" Value="#000000"/>
                <Setter Property="Foreground" Value="#FFFFFF"/>
              </Trigger>
            </ControlTemplate.Triggers>
          </ControlTemplate>
        </Setter.Value>
      </Setter>
    </Style>
    <Style x:Key="BtnOutline" TargetType="Button">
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
            <Border x:Name="bd" Background="{TemplateBinding Background}" BorderBrush="{TemplateBinding BorderBrush}" BorderThickness="1" CornerRadius="0">
              <ContentPresenter HorizontalAlignment="Center" VerticalAlignment="Center" Margin="{TemplateBinding Padding}"/>
            </Border>
            <ControlTemplate.Triggers>
              <Trigger Property="IsMouseOver" Value="True">
                <Setter TargetName="bd" Property="Background" Value="#FFFFFF"/>
                <Setter TargetName="bd" Property="BorderBrush" Value="#FFFFFF"/>
                <Setter Property="Foreground" Value="#000000"/>
              </Trigger>
            </ControlTemplate.Triggers>
          </ControlTemplate>
        </Setter.Value>
      </Setter>
    </Style>
    <Style x:Key="WinBtn" TargetType="Button">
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
    <Style x:Key="SharpCheck" TargetType="CheckBox">
      <Setter Property="Foreground" Value="#E6E6E6"/>
      <Setter Property="FontSize" Value="12.5"/>
      <Setter Property="Cursor" Value="Hand"/>
      <Setter Property="Template">
        <Setter.Value>
          <ControlTemplate TargetType="CheckBox">
            <StackPanel Orientation="Horizontal" VerticalAlignment="Center">
              <Border x:Name="box" Width="16" Height="16" Background="#000000" BorderBrush="#555555" BorderThickness="1" CornerRadius="0" Margin="0,0,10,0" VerticalAlignment="Center">
                <Path x:Name="mark" Data="M 3,8 L 6.5,11.5 L 13,4.5" Stroke="#000000" StrokeThickness="2" Visibility="Collapsed"/>
              </Border>
              <ContentPresenter VerticalAlignment="Center"/>
            </StackPanel>
            <ControlTemplate.Triggers>
              <Trigger Property="IsChecked" Value="True">
                <Setter TargetName="box" Property="Background" Value="#FFFFFF"/>
                <Setter TargetName="box" Property="BorderBrush" Value="#FFFFFF"/>
                <Setter TargetName="mark" Property="Visibility" Value="Visible"/>
              </Trigger>
            </ControlTemplate.Triggers>
          </ControlTemplate>
        </Setter.Value>
      </Setter>
    </Style>
  </Window.Resources>

  <Border BorderBrush="#3D3D3D" BorderThickness="1" Background="#000000">
    <Grid>
      <Grid.RowDefinitions>
        <RowDefinition Height="4"/>
        <RowDefinition Height="44"/>
        <RowDefinition Height="38"/>
        <RowDefinition Height="*"/>
        <RowDefinition Height="68"/>
      </Grid.RowDefinitions>

      <Rectangle Grid.Row="0" Fill="#E10124"/>

      <Border x:Name="TitleBar" Grid.Row="1" Background="#000000" BorderBrush="#242424" BorderThickness="0,0,0,1">
        <Grid>
          <StackPanel Orientation="Horizontal" VerticalAlignment="Center" Margin="22,0,0,0">
            <TextBlock Text="HERMES GAME DEV-KIT" FontSize="13" FontWeight="Bold" Foreground="#FFFFFF" VerticalAlignment="Center"/>
            <Border BorderBrush="#E10124" BorderThickness="1" Padding="7,2" Margin="10,0,0,0" VerticalAlignment="Center">
              <TextBlock Text="UNINSTALL" FontFamily="JetBrains Mono, Cascadia Code, Consolas" FontSize="10.5" FontWeight="Bold" Foreground="#FF7088"/>
            </Border>
          </StackPanel>
          <StackPanel Orientation="Horizontal" HorizontalAlignment="Right">
            <Button x:Name="BtnLang" Style="{StaticResource BtnOutline}" Height="24" FontSize="12" Padding="9,0" Margin="0,0,6,0"/>
            <Button x:Name="BtnMin" Content="&#x2014;" Style="{StaticResource WinBtn}"/>
            <Button x:Name="BtnClose" Content="&#x2715;" Style="{StaticResource WinCloseBtn}"/>
          </StackPanel>
        </Grid>
      </Border>

      <Border Grid.Row="2" Background="#080808" BorderBrush="#242424" BorderThickness="0,0,0,1" Padding="22,0">
        <StackPanel Orientation="Horizontal">
          <Border x:Name="Tab1" BorderBrush="#FFFFFF" BorderThickness="0,0,0,2" Padding="0,0,18,0" Margin="0,0,14,0">
            <TextBlock x:Name="Tab1Txt" Text="01  SELECT" FontFamily="JetBrains Mono, Cascadia Code, Consolas" FontSize="11" FontWeight="Bold" Foreground="#FFFFFF" VerticalAlignment="Center"/>
          </Border>
          <Border x:Name="Tab2" BorderBrush="Transparent" BorderThickness="0,0,0,2" Padding="0,0,18,0" Margin="0,0,14,0">
            <TextBlock x:Name="Tab2Txt" Text="02  REMOVE" FontFamily="JetBrains Mono, Cascadia Code, Consolas" FontSize="11" FontWeight="Bold" Foreground="#555555" VerticalAlignment="Center"/>
          </Border>
          <Border x:Name="Tab3" BorderBrush="Transparent" BorderThickness="0,0,0,2" Padding="0,0,18,0">
            <TextBlock x:Name="Tab3Txt" Text="03  DONE" FontFamily="JetBrains Mono, Cascadia Code, Consolas" FontSize="11" FontWeight="Bold" Foreground="#555555" VerticalAlignment="Center"/>
          </Border>
        </StackPanel>
      </Border>

      <Grid Grid.Row="3" Margin="24,18,24,14">
        <Grid x:Name="PageSelect">
          <Grid.RowDefinitions>
            <RowDefinition Height="Auto"/>
            <RowDefinition Height="*"/>
            <RowDefinition Height="Auto"/>
          </Grid.RowDefinitions>

          <StackPanel Grid.Row="0" Margin="0,0,0,12">
            <TextBlock x:Name="TxtHead" FontSize="22" FontWeight="Light" Foreground="#FFFFFF"/>
            <TextBlock x:Name="TxtIntro" FontSize="12" Foreground="#898989" Margin="0,6,0,0" TextWrapping="Wrap"/>
          </StackPanel>

          <ScrollViewer Grid.Row="1" VerticalScrollBarVisibility="Auto" Margin="0,0,0,12">
            <StackPanel x:Name="PluginCards"/>
          </ScrollViewer>

          <Border Grid.Row="2" Background="#111111" BorderBrush="#242424" BorderThickness="1" Padding="14,12">
            <CheckBox x:Name="ChkRestart" Style="{StaticResource SharpCheck}" IsChecked="True"/>
          </Border>
        </Grid>

        <Grid x:Name="PageProgress" Visibility="Collapsed">
          <Grid.RowDefinitions>
            <RowDefinition Height="Auto"/>
            <RowDefinition Height="Auto"/>
            <RowDefinition Height="*"/>
          </Grid.RowDefinitions>
          <Grid Grid.Row="0" Margin="0,4,0,12">
            <TextBlock x:Name="ProgHeadline" FontSize="20" FontWeight="Light" Foreground="#FFFFFF"/>
            <TextBlock x:Name="ProgPct" Text="0%" FontFamily="JetBrains Mono, Cascadia Code, Consolas" FontSize="18" FontWeight="Bold" Foreground="#FF7088" HorizontalAlignment="Right"/>
          </Grid>
          <Grid Grid.Row="1" Height="6" Background="#1F1F1F" Margin="0,0,0,16">
            <Border x:Name="ProgFill" HorizontalAlignment="Left" Width="0" Background="#E10124"/>
          </Grid>
          <Border Grid.Row="2" Background="#090909" BorderBrush="#242424" BorderThickness="1" Padding="12">
            <TextBox x:Name="TxtLog" IsReadOnly="True" Background="Transparent" Foreground="#D4D4D4" BorderThickness="0"
                     FontFamily="JetBrains Mono, Cascadia Code, Consolas" FontSize="11.5"
                     VerticalScrollBarVisibility="Auto" HorizontalScrollBarVisibility="Auto" TextWrapping="NoWrap"/>
          </Border>
        </Grid>

        <Grid x:Name="PageDone" Visibility="Collapsed">
          <Grid.RowDefinitions>
            <RowDefinition Height="Auto"/>
            <RowDefinition Height="*"/>
          </Grid.RowDefinitions>
          <StackPanel Grid.Row="0" Margin="0,4,0,14">
            <Border x:Name="DoneBadge" HorizontalAlignment="Left" Background="#FFFFFF" Padding="10,4" Margin="0,0,0,10">
              <TextBlock x:Name="DoneBadgeTxt" Text="REMOVED" FontFamily="JetBrains Mono, Cascadia Code, Consolas" FontSize="11" FontWeight="Bold" Foreground="#000000"/>
            </Border>
            <TextBlock x:Name="DoneTitle" FontSize="22" FontWeight="Light" Foreground="#FFFFFF"/>
            <TextBlock x:Name="DoneSub" Text="" FontSize="12" Foreground="#898989" Margin="0,6,0,0" TextWrapping="Wrap"/>
          </StackPanel>
          <Border Grid.Row="1" Background="#090909" BorderBrush="#242424" BorderThickness="1" Padding="12">
            <TextBox x:Name="TxtDoneLog" IsReadOnly="True" Background="Transparent" Foreground="#A0A0A0" BorderThickness="0"
                     FontFamily="JetBrains Mono, Cascadia Code, Consolas" FontSize="11"
                     VerticalScrollBarVisibility="Auto" HorizontalScrollBarVisibility="Auto" TextWrapping="NoWrap"/>
          </Border>
        </Grid>
      </Grid>

      <Border Grid.Row="4" Background="#000000" BorderBrush="#242424" BorderThickness="0,1,0,0" Padding="24,0">
        <Grid>
          <TextBlock x:Name="FooterStatus" Text="" FontFamily="JetBrains Mono, Cascadia Code, Consolas" FontSize="11.5" Foreground="#898989" VerticalAlignment="Center"/>
          <StackPanel x:Name="FooterSelect" Orientation="Horizontal" HorizontalAlignment="Right" VerticalAlignment="Center">
            <Button x:Name="BtnCancel" Style="{StaticResource BtnOutline}" Margin="0,0,10,0"/>
            <Button x:Name="BtnRemove" Style="{StaticResource BtnDanger}"/>
          </StackPanel>
          <StackPanel x:Name="FooterDone" Orientation="Horizontal" HorizontalAlignment="Right" VerticalAlignment="Center" Visibility="Collapsed">
            <Button x:Name="BtnOpenBackup" Style="{StaticResource BtnOutline}" Margin="0,0,10,0"/>
            <Button x:Name="BtnFinish" Style="{StaticResource BtnSolid}"/>
          </StackPanel>
        </Grid>
      </Border>
    </Grid>
  </Border>
</Window>
'@

$reader = New-Object System.Xml.XmlNodeReader $Xaml
$win    = [Windows.Markup.XamlReader]::Load($reader)
function Ui([string]$name) { $win.FindName($name) }
$bc = New-Object System.Windows.Media.BrushConverter
if ($Restart -eq "no") { (Ui "ChkRestart").IsChecked = $false }

$CardState = [ordered]@{}
$CardsHost = Ui "PluginCards"

function Update-Sel {
    $count = 0
    foreach ($k in $CardState.Keys) {
        $st = $CardState[$k]
        if ($st.Checked) {
            $count++
            $st.Card.Opacity = 1.0
            $st.Box.Background = $bc.ConvertFromString("#E10124")
            $st.Box.BorderBrush = $st.Box.Background
            $st.Mark.Visibility = "Visible"
        } else {
            $st.Card.Opacity = 0.48
            $st.Box.Background = [Windows.Media.Brushes]::Black
            $st.Box.BorderBrush = $bc.ConvertFromString("#555555")
            $st.Mark.Visibility = "Collapsed"
        }
    }
    (Ui "FooterStatus").Text = "$count / $($CardState.Count) SELECTED"
    (Ui "BtnRemove").IsEnabled = ($HermesFound -and $count -gt 0)
}

foreach ($k in $AllPluginNames) {
    $installed = Test-Path (Join-Path $HermesHome "plugins\$k")
    $m = $PluginMeta[$k]

    $card = New-Object System.Windows.Controls.Border
    $card.Background = $bc.ConvertFromString("#141414")
    $card.BorderBrush = $bc.ConvertFromString($m.Accent)
    $card.BorderThickness = New-Object System.Windows.Thickness(4, 0, 0, 0)
    $card.Padding = New-Object System.Windows.Thickness(14, 11, 14, 11)
    $card.Margin = New-Object System.Windows.Thickness(0, 0, 0, 2)
    $card.Cursor = [Windows.Input.Cursors]::Hand

    $grid = New-Object System.Windows.Controls.Grid
    $c0 = New-Object System.Windows.Controls.ColumnDefinition; $c0.Width = "Auto"
    $c1 = New-Object System.Windows.Controls.ColumnDefinition; $c1.Width = "*"
    $grid.ColumnDefinitions.Add($c0); $grid.ColumnDefinitions.Add($c1)

    $box = New-Object System.Windows.Controls.Border
    $box.Width = 18; $box.Height = 18; $box.BorderThickness = New-Object System.Windows.Thickness(1)
    $box.Margin = New-Object System.Windows.Thickness(0, 2, 14, 0); $box.VerticalAlignment = "Top"
    $mark = New-Object System.Windows.Shapes.Path
    $mark.Data = [Windows.Media.Geometry]::Parse("M 3,9 L 7,13 L 14,5")
    $mark.Stroke = [Windows.Media.Brushes]::White; $mark.StrokeThickness = 2.2
    $box.Child = $mark
    [Windows.Controls.Grid]::SetColumn($box, 0); $grid.Children.Add($box) | Out-Null

    $info = New-Object System.Windows.Controls.StackPanel
    [Windows.Controls.Grid]::SetColumn($info, 1)
    $topRow = New-Object System.Windows.Controls.StackPanel; $topRow.Orientation = "Horizontal"
    $nameTb = New-Object System.Windows.Controls.TextBlock
    $nameTb.Text = $k; $nameTb.FontFamily = New-Object System.Windows.Media.FontFamily("JetBrains Mono, Cascadia Code, Consolas")
    $nameTb.FontSize = 13.5; $nameTb.FontWeight = "Bold"; $nameTb.Foreground = [Windows.Media.Brushes]::White
    $topRow.Children.Add($nameTb) | Out-Null

    $stBd = New-Object System.Windows.Controls.Border
    $stBd.BorderThickness = New-Object System.Windows.Thickness(1); $stBd.Padding = New-Object System.Windows.Thickness(6, 1, 6, 1)
    $stBd.Margin = New-Object System.Windows.Thickness(8, 0, 0, 0)
    $stBd.BorderBrush = $bc.ConvertFromString($(if ($installed) { "#5FE3F0" } else { "#3D3D3D" }))
    $stTb = New-Object System.Windows.Controls.TextBlock
    $stTb.Text = if ($installed) { "INSTALLED" } else { "NOT FOUND" }
    $stTb.FontFamily = New-Object System.Windows.Media.FontFamily("JetBrains Mono, Cascadia Code, Consolas")
    $stTb.FontSize = 10; $stTb.Foreground = $bc.ConvertFromString($(if ($installed) { "#5FE3F0" } else { "#666666" }))
    $stBd.Child = $stTb; $topRow.Children.Add($stBd) | Out-Null

    $descTb = New-Object System.Windows.Controls.TextBlock
    $descTb.FontSize = 11.5; $descTb.Foreground = $bc.ConvertFromString("#A8A8A8")
    $descTb.TextWrapping = "Wrap"; $descTb.Margin = New-Object System.Windows.Thickness(0, 5, 0, 0)

    $info.Children.Add($topRow) | Out-Null; $info.Children.Add($descTb) | Out-Null
    $grid.Children.Add($info) | Out-Null; $card.Child = $grid
    $CardsHost.Children.Add($card) | Out-Null

    $CardState[$k] = [pscustomobject]@{ Name = $k; Checked = $installed; Card = $card; Box = $box; Mark = $mark; Desc = $descTb }
    $card.Tag = $k
    $card.Add_MouseEnter({ param($s, $e) $s.Background = [Windows.Media.BrushConverter]::new().ConvertFromString("#1F1F1F") })
    $card.Add_MouseLeave({ param($s, $e) $s.Background = [Windows.Media.BrushConverter]::new().ConvertFromString("#141414") })
    $card.Add_MouseLeftButtonUp({
        param($s, $e)
        $key = [string]$s.Tag
        $CardState[$key].Checked = -not $CardState[$key].Checked
        Update-Sel
    })
}

function Set-Language([string]$to) {
    $script:Lang = $to
    $win.Title = Tx "Hermes Game Dev-Kit 제거" "Hermes Game Dev-Kit Uninstall"
    (Ui "TxtHead").Text  = Tx "플러그인 제거" "Remove plugins"
    (Ui "TxtIntro").Text = Tx "제거한 폴더와 설정은 Hermes의 backups 폴더에 보관되며, ~/.dev-kit 기록과 언리얼 인덱스는 지우지 않습니다." "Removed folders and settings are kept in the Hermes backups folder. ~/.dev-kit records and Unreal indexes are not deleted."
    (Ui "ChkRestart").Content    = Tx "제거 후 Hermes Gateway 자동 재시작" "Restart the Hermes gateway when finished"
    (Ui "BtnCancel").Content     = Tx "취소" "Cancel"
    (Ui "BtnRemove").Content     = Tx "선택 항목 제거" "Remove selected"
    (Ui "BtnOpenBackup").Content = Tx "백업 폴더 열기" "Open backup folder"
    (Ui "BtnFinish").Content     = Tx "완료" "Finish"
    (Ui "DoneTitle").Text        = Tx "제거가 완료되었습니다." "Plugins removed."
    (Ui "BtnLang").Content       = Tx "English" "한국어"
    foreach ($k in $CardState.Keys) { $CardState[$k].Desc.Text = Pick $PluginMeta[$k].Desc }
}
(Ui "BtnLang").Add_Click({ Set-Language $(if ($script:Lang -eq "en") { "ko" } else { "en" }) })
Set-Language $script:Lang
Update-Sel

(Ui "TitleBar").Add_MouseLeftButtonDown({
    param($s, $e)
    if ($e.LeftButton -eq [Windows.Input.MouseButtonState]::Pressed) { $win.DragMove() }
})
(Ui "BtnMin").Add_Click({ $win.WindowState = "Minimized" })
$script:IsRunning = $false
(Ui "BtnClose").Add_Click({ if (-not $script:IsRunning) { $win.Close() } })
(Ui "BtnCancel").Add_Click({ $win.Close() })
(Ui "BtnFinish").Add_Click({ $win.Close() })
$script:BackupToOpen = ""
(Ui "BtnOpenBackup").Add_Click({
    if ($script:BackupToOpen -and (Test-Path $script:BackupToOpen)) { Start-Process explorer.exe -ArgumentList $script:BackupToOpen }
})

function Set-Step([int]$step) {
    (Ui "PageSelect").Visibility   = if ($step -eq 1) { "Visible" } else { "Collapsed" }
    (Ui "PageProgress").Visibility = if ($step -eq 2) { "Visible" } else { "Collapsed" }
    (Ui "PageDone").Visibility     = if ($step -eq 3) { "Visible" } else { "Collapsed" }
    (Ui "FooterSelect").Visibility = if ($step -eq 1) { "Visible" } else { "Collapsed" }
    (Ui "FooterDone").Visibility   = if ($step -eq 3) { "Visible" } else { "Collapsed" }
    (Ui "BtnLang").Visibility = if ($step -eq 1) { "Visible" } else { "Hidden" }
    for ($i = 1; $i -le 3; $i++) {
        $tab = Ui ("Tab$i"); $txt = Ui ("Tab$i" + "Txt")
        if ($i -eq $step)     { $tab.BorderBrush = [Windows.Media.Brushes]::White; $txt.Foreground = [Windows.Media.Brushes]::White }
        elseif ($i -lt $step) { $tab.BorderBrush = $bc.ConvertFromString("#FF7088"); $txt.Foreground = $bc.ConvertFromString("#FF7088") }
        else                  { $tab.BorderBrush = [Windows.Media.Brushes]::Transparent; $txt.Foreground = $bc.ConvertFromString("#555555") }
    }
}

(Ui "BtnRemove").Add_Click({
    $picked = @($CardState.Keys | Where-Object { $CardState[$_].Checked })
    if (-not $picked.Count) { return }
    $script:IsRunning = $true
    (Ui "BtnClose").IsEnabled = $false
    Set-Step 2
    (Ui "FooterStatus").Text = "REMOVING..."

    $opts = [ordered]@{
        HermesHome   = $HermesHome
        HermesExe    = $HermesBin
        Selected     = $picked
        Restart      = [bool](Ui "ChkRestart").IsChecked
        DevKitSkills = $DevKitSkills
        SoulMarker   = $SoulMarker
        Lang         = $script:Lang
    }
    $sync = [hashtable]::Synchronized(@{
        Logs  = [System.Collections.ArrayList]::Synchronized((New-Object System.Collections.ArrayList))
        Pct   = 5
        Label = (Tx "제거를 시작하는 중..." "Starting...")
        Done  = $false
        Res   = $null
    })
    $rs = [RunspaceFactory]::CreateRunspace(); $rs.Open()
    $ps = [PowerShell]::Create(); $ps.Runspace = $rs
    # 엔진은 글자(소스)로 넘긴다. ScriptBlock째 넘기면 화면 쪽 세션에 묶인 채 돌아서 명령을 못 찾는 상태가 된다.
    [void]$ps.AddScript({
        param([string]$EngineSource, $Opts, $Sync)
        $engine = [scriptblock]::Create($EngineSource)
        $onProg = { param($p, $lbl) $Sync.Pct = $p; $Sync.Label = $lbl }
        $onLog  = { param($line) [void]$Sync.Logs.Add($line) }
        $Sync.Res = & $engine $Opts $onProg $onLog
        $Sync.Done = $true
    }).AddArgument($UninstallEngine.ToString()).AddArgument($opts).AddArgument($sync)
    $handle = $ps.BeginInvoke()

    $timer = New-Object System.Windows.Threading.DispatcherTimer
    $timer.Interval = [TimeSpan]::FromMilliseconds(80)
    $script:RunState = @{
        Sync      = $sync
        Rs        = $rs
        Ps        = $ps
        Handle    = $handle
        Timer     = $timer
        LogCursor = 0
    }
    $timer.Add_Tick({
        $st = $script:RunState
        if (-not $st) { return }
        $sync = $st.Sync
        $logBox = Ui "TxtLog"
        $count = $sync.Logs.Count
        if ($count -gt $st.LogCursor) {
            $sb = New-Object System.Text.StringBuilder
            for ($i = $st.LogCursor; $i -lt $count; $i++) { [void]$sb.AppendLine([string]$sync.Logs[$i]) }
            $st.LogCursor = $count
            $logBox.AppendText($sb.ToString()); $logBox.ScrollToEnd()
        }
        (Ui "ProgHeadline").Text = [string]$sync.Label
        (Ui "ProgPct").Text      = "$($sync.Pct)%"
        (Ui "ProgFill").Width    = [Math]::Floor([Math]::Max(1, (Ui "PageProgress").ActualWidth) * ($sync.Pct / 100.0))

        if ($sync.Done) {
            $st.Timer.Stop()
            try { $st.Ps.EndInvoke($st.Handle) | Out-Null } catch { }
            $st.Ps.Dispose(); $st.Rs.Close(); $st.Rs.Dispose()
            $script:IsRunning = $false; (Ui "BtnClose").IsEnabled = $true
            $r = $sync.Res
            $script:BackupToOpen = [string]$r.Backup
            (Ui "BtnOpenBackup").IsEnabled = [bool]($r.Backup -and (Test-Path $r.Backup))
            (Ui "TxtDoneLog").Text = $logBox.Text
            if (-not $r.Ok) {
                (Ui "DoneBadge").Background = $bc.ConvertFromString("#E10124")
                (Ui "DoneBadgeTxt").Text = "FAILED"; (Ui "DoneBadgeTxt").Foreground = [Windows.Media.Brushes]::White
                (Ui "DoneTitle").Text = (Tx "제거 중 오류가 발생했습니다." "Something went wrong while removing.")
                (Ui "DoneSub").Text = [string]$r.Error
                (Ui "FooterStatus").Text = "FAILED"
            } else {
                (Ui "DoneSub").Text = (Tx "백업 위치: $($r.Backup) · $($r.GwNote)" "Backup: $($r.Backup) · $($r.GwNote)")
                (Ui "FooterStatus").Text = "DONE"
            }
            $script:RunState = $null
            Set-Step 3
        }
    })
    $timer.Start()
})

[void]$win.ShowDialog()
exit 0
