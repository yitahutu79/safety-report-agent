$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot
$runtime = Join-Path $PSScriptRoot '.venv-enterprise\Scripts\python.exe'
if (-not (Test-Path $runtime)) { throw '先运行 py -3.13 -m venv .venv-enterprise，再运行 .venv-enterprise\Scripts\python -m pip install -r requirements-enterprise.txt' }
$realm = Read-Host '部署域 internal / commercial，回车默认 internal'
if ([string]::IsNullOrWhiteSpace($realm)) { $realm = 'internal' }
if ($realm -notin @('internal','commercial')) { throw '部署域无效' }
$port = if ($realm -eq 'internal') { 8871 } else { 8872 }
$base = Join-Path $env:LOCALAPPDATA "AnSheEnterprise\$realm"
$key = Join-Path $base 'keys\storage.key'
New-Item -ItemType Directory -Force (Split-Path $key) | Out-Null
if (-not (Test-Path $key)) { & $runtime -m safety_report.enterprise_server --realm $realm --data "$base\data" --key-file $key --init }
Write-Host "浏览器地址 http://127.0.0.1:$port；本实例凭据 $base\keys\storage.admin.json"
$serviceArgs = @('-m','safety_report.enterprise_server','--realm',$realm,'--data',"`"$base\data`"",'--key-file',"`"$key`"",'--port',"$port")
$service = Start-Process -FilePath $runtime -ArgumentList $serviceArgs -NoNewWindow -PassThru
try {
    $ready = $false
    for ($attempt=0; $attempt -lt 50; $attempt++) {
        if ($service.HasExited) { throw '服务未启动，请查看终端错误' }
        try { Invoke-WebRequest "http://127.0.0.1:$port/" -UseBasicParsing -TimeoutSec 1 | Out-Null; $ready = $true; break } catch { Start-Sleep -Milliseconds 100 }
    }
    if (-not $ready) { throw '服务启动超时，未打开空白页面；请查看终端错误' }
    Start-Process "http://127.0.0.1:$port"
    Write-Host '关闭终端或按Ctrl+C停止服务。'
    $service.WaitForExit()
} finally {
    if (-not $service.HasExited) { Stop-Process -Id $service.Id }
}
