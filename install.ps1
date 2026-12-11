# 飞书视频附件挑选：一键安装（Windows PowerShell 5+）
#
# 用法：
#   powershell -ExecutionPolicy Bypass -File install.ps1
#   powershell -ExecutionPolicy Bypass -File install.ps1 -Plugin
#   powershell -ExecutionPolicy Bypass -File install.ps1 -Target "D:\skills"
#
# 默认装成"技能包"：复制到 <你的用户目录>\.trae-cn\skills\feishu-video-pick
# 加 -Plugin 则装成本地插件：<用户目录>\.trae-cn\plugins\local\feishu-video-pick\<版本>\
# 只复制文件，不删除任何东西，可重复执行（覆盖同名文件）。

[CmdletBinding()]
param(
    [string]$Target = "",
    [switch]$Plugin,
    [string]$PluginRoot = ""
)

$ErrorActionPreference = "Stop"

$Repo = Split-Path -Parent $MyInvocation.MyCommand.Path
$SkillSource = Join-Path $Repo "skills\feishu-video-pick"
if (-not (Test-Path -LiteralPath (Join-Path $SkillSource "SKILL.md"))) {
    throw "没找到技能源目录：$SkillSource（请在仓库根目录运行本脚本）"
}

function Find-Python {
    foreach ($name in @("python", "python3", "py")) {
        $cmd = Get-Command $name -ErrorAction SilentlyContinue
        if (-not $cmd) { continue }
        $version = & $cmd.Source -c "import sys;print('%d.%d' % sys.version_info[:2])" 2>$null
        if ($LASTEXITCODE -ne 0 -or -not $version) { continue }
        $parts = ($version -split '\.')
        if ([int]$parts[0] -lt 3) { continue }
        if ([int]$parts[0] -eq 3 -and [int]$parts[1] -lt 9) { continue }
        return @{ Path = $cmd.Source; Version = $version }
    }
    return $null
}

$python = Find-Python
if (-not $python) {
    throw "没找到 Python 3.9+。请先安装 Python（https://www.python.org/downloads/），并勾选 Add to PATH。"
}
Write-Host "Python：$($python.Path)（$($python.Version)）"

$larkCli = Get-Command "lark-cli" -ErrorAction SilentlyContinue
if ($larkCli) {
    Write-Host "lark-cli：$($larkCli.Source)"
} else {
    Write-Host "lark-cli：未找到（装好文件后启用飞书/Lark 插件即可，不影响安装）" -ForegroundColor Yellow
}

if ($Plugin) {
    $pluginJson = Join-Path $Repo ".trae-plugin\plugin.json"
    $version = (Select-String -LiteralPath $pluginJson -Pattern '"version"\s*:\s*"([^"]+)"').Matches[0].Groups[1].Value
    if (-not $PluginRoot) {
        $PluginRoot = Join-Path $HOME ".trae-cn\plugins\local"
    }
    $InstallDir = Join-Path $PluginRoot (Join-Path "feishu-video-pick" $version)
    New-Item -ItemType Directory -Force -Path $InstallDir | Out-Null
    # 复制仓库全部内容，跳过版本库与本地产物
    $exclude = @(".git", "out")
    Get-ChildItem -LiteralPath $Repo -Force | Where-Object { $exclude -notcontains $_.Name } | ForEach-Object {
        Copy-Item -LiteralPath $_.FullName -Destination $InstallDir -Recurse -Force
    }
    Write-Host "已安装为本地插件：$InstallDir"
    Write-Host "首次使用前请完全退出客户端再启动（插件只在启动时扫描）。"
} else {
    if (-not $Target) {
        $Target = Join-Path $HOME ".trae-cn\skills"
    }
    $InstallDir = Join-Path $Target "feishu-video-pick"
    New-Item -ItemType Directory -Force -Path $InstallDir | Out-Null
    Copy-Item -Path (Join-Path $SkillSource "*") -Destination $InstallDir -Recurse -Force
    Write-Host "已安装为技能包：$InstallDir"
    Write-Host "首次使用前请重启客户端，让技能列表重新扫描。"
}

# 装完立刻自检：脚本能跑起来才算装成功
$mainPy = Join-Path $InstallDir "scripts\main.py"
if (-not (Test-Path -LiteralPath $mainPy)) {
    $mainPy = Join-Path (Join-Path $InstallDir "skills\feishu-video-pick") "scripts\main.py"
}
& $python.Path $mainPy --help | Out-Null
if ($LASTEXITCODE -ne 0) {
    throw "安装后自检失败：$mainPy 无法运行，请把上面的报错发给维护者。"
}
Write-Host "自检通过：$mainPy" -ForegroundColor Green

Write-Host ""
Write-Host "下一步（每人只做一次）："
Write-Host "  1. 在 Trae 里启用并授权「飞书 / Lark」插件；"
Write-Host "  2. 配置表格："
Write-Host "     python `"$mainPy`" init --url `"https://xxx.feishu.cn/base/bascnXXXX?table=tblXXXX`" --name `"你的名字`""
Write-Host "  3. 体检：python `"$mainPy`" probe"
Write-Host "  4. 看时长：python `"$mainPy`" durations --max 10"
