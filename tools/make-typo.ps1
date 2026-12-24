# 설치 화면의 리틱체(REATIC) 문구를 벡터 윤곽선으로 떠서 installer\install.ps1에 넣는다.
# 리틱체는 폰트 파일 재배포가 금지라서 TTF 대신 문구의 윤곽선만 넣는다. 폰트가 없는 PC에서도 똑같이 보인다.
# 문구를 바꾸려면: 아래 $Phrases를 고치고, install.ps1에서 쓰는 이름도 맞춘 뒤 다시 실행한다. (리틱체가 설치된 PC에서만)
param([string]$Font = "$env:WINDIR\Fonts\REATIC-Regular.ttf")

$ErrorActionPreference = "Stop"
$Phrases = @("Game", "Dev-Kit", "for Hermes Agent", "플러그인 설치", "설치 중", "설치 완료", "설치 실패", "확인 필요",
             "Install Plugins", "Installing", "Installed", "Install Failed", "Needs Attention")

Add-Type -AssemblyName PresentationCore, WindowsBase
if (-not (Test-Path $Font)) { throw "리틱체를 찾지 못했습니다: $Font" }
$inv = [Globalization.CultureInfo]::InvariantCulture
$gt  = New-Object System.Windows.Media.GlyphTypeface ([uri]$Font)
$em  = 100.0

function Get-MaxContour($pg) {
    # 획 그리기 애니메이션의 점선 길이로 쓸, 글자 안에서 가장 긴 윤곽선의 길이
    $max = 0.0
    foreach ($fig in $pg.GetFlattenedPathGeometry(0.2, [System.Windows.Media.ToleranceType]::Absolute).Figures) {
        $len = 0.0; $p = $fig.StartPoint
        foreach ($seg in $fig.Segments) {
            $pts = if ($seg -is [System.Windows.Media.LineSegment]) { @($seg.Point) } else { $seg.Points }
            foreach ($q in $pts) { $len += ($q - $p).Length; $p = $q }
        }
        $len += ($fig.StartPoint - $p).Length
        if ($len -gt $max) { $max = $len }
    }
    return [int][Math]::Ceiling($max)
}

$out = New-Object System.Collections.Generic.List[string]
$out.Add('$TypoGlyphs = @{')
foreach ($text in $Phrases) {
    $x = 0.0; $items = @()
    foreach ($ch in $text.ToCharArray()) {
        $idx = [uint16]0
        if (-not $gt.CharacterToGlyphMap.TryGetValue([int]$ch, [ref]$idx)) { throw "글꼴에 없는 글자: $ch" }
        $adv = $gt.AdvanceWidths[$idx] * $em
        if ($ch -ne ' ') {
            $geo = $gt.GetGlyphOutline($idx, $em, $em).Clone()
            $geo.Transform = New-Object System.Windows.Media.TranslateTransform $x, 80
            $pg  = [System.Windows.Media.PathGeometry]::CreateFromGeometry($geo)
            $flat = New-Object System.Windows.Media.PathGeometry
            $flat.FillRule = "Nonzero"
            $flat.AddGeometry($pg)
            $data = [regex]::Replace($flat.ToString($inv), '-?\d+\.\d+(E-?\d+)?', { param($m) [Math]::Round([double]::Parse($m.Value, $inv), 1).ToString($inv) })
            if ($data -notmatch '^F1') { $data = "F1" + $data }
            $items += "        @($(Get-MaxContour $flat), '$data')"
        }
        $x += $adv
    }
    $out.Add("    '$text' = @{ W = $([Math]::Round($x, 1).ToString($inv)); G = @(")
    $out.Add(($items -join ",`r`n"))
    $out.Add("    ) }")
}
$out.Add('}')

$target = Join-Path (Split-Path -Parent $PSScriptRoot) "installer\install.ps1"
$src = [IO.File]::ReadAllText($target)
$rx  = [regex]'(?s)(# <typo-glyphs>[^\r\n]*\r?\n).*?(# </typo-glyphs>)'
if (-not $rx.IsMatch($src)) { throw "install.ps1에서 <typo-glyphs> 구역을 찾지 못했습니다." }
$block = ($out -join "`r`n") + "`r`n"
$new = $rx.Replace($src, { param($m) $m.Groups[1].Value + $block + $m.Groups[2].Value }, 1)
[IO.File]::WriteAllText($target, $new, (New-Object System.Text.UTF8Encoding($true)))
Write-Host "문구 $($Phrases.Count)개, $([Math]::Round($block.Length / 1KB, 1)) KB를 넣었습니다."
