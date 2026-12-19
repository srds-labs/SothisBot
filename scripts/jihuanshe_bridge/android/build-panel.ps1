$ErrorActionPreference = 'Stop'
$sdk = Join-Path $env:LOCALAPPDATA 'Android/Sdk'
$platform = Join-Path $sdk 'platforms/android-36/android.jar'
$d8 = Join-Path $sdk 'build-tools/36.0.0/lib/d8.jar'
$output = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '../../../.cache/jhs-panel'))
New-Item -ItemType Directory -Force -Path $output | Out-Null
& javac --release 11 -cp $platform -d $output (Join-Path $PSScriptRoot 'PanelPower.java')
if ($LASTEXITCODE -ne 0) { throw 'PanelPower 编译失败' }
& java -cp $d8 com.android.tools.r8.D8 --lib $platform --min-api 31 --output (Join-Path $output 'panel.jar') (Join-Path $output 'PanelPower.class')
if ($LASTEXITCODE -ne 0) { throw 'PanelPower DEX 构建失败' }
Write-Output (Join-Path $output 'panel.jar')
