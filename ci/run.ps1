# co_http CI 的 Windows 入口：把参数转交给 WSL2 里的同一份 ci/run.py。
# 项目依赖 epoll / fork / sendfile，Windows 原生不可构建；编辑器侧只做编辑。
$ErrorActionPreference = "Stop"

$root = Split-Path -Parent $PSScriptRoot
$winPath = $root -replace '\\', '/'
$wslRoot = (& wsl wslpath -a $winPath).Trim()
if (-not $wslRoot) {
    Write-Error "无法把 $root 映射到 WSL 路径；请确认已安装 WSL2。"
    exit 2
}

$quoted = @()
foreach ($arg in $args) {
    if ($arg -match '\s') {
        $quoted += "'" + ($arg -replace "'", "'\''") + "'"
    } else {
        $quoted += $arg
    }
}
$cmd = "cd '$wslRoot' && exec python3 ci/run.py " + ($quoted -join ' ')
& wsl bash -lc $cmd
exit $LASTEXITCODE
