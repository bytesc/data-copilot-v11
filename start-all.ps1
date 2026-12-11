# ============================================================
# 一键编排：data-copilot-v11 的 6 个独立单容器部署。
#
# 本脚本只是把 docker/docker-cmd.txt 里那组「各自独立 project」的 docker compose
# 命令按顺序串起来执行，不新增/修改任何 compose 文件，不合并 project，不引入共享
# 网络 —— 因此完全保留「6 个独立单容器、走宿主机发布端口互访」的现有模型。
#
# 顺序：querydb -> sysdb -> authdb -> auth -> backend -> frontend
#   依赖：backend 等 querydb/sysdb/auth；authserver 等 authdb；frontend 等 backend。
#   （前端只连 backend，backend 再把 /auth/* 透明转发给 authserver。）
#
# 用法：
#   .\start-all.ps1                 # 一键启动（不重建镜像）
#   .\start-all.ps1 -Build          # 一键启动并重建 auth/backend/frontend 镜像
#   .\start-all.ps1 -Action status  # 只看 6 个容器状态
#   .\start-all.ps1 -Action logs    # 看每个 stack 最近日志
#   .\start-all.ps1 -Action down    # 一键停止（反序）
#   .\start-all.ps1 -Action restart # 一键重启（反序停、顺序起）
# ============================================================
param(
    [ValidateSet('up', 'down', 'restart', 'logs', 'status')]
    [string]$Action = 'up',
    # 传 -Build 才重建镜像；不带则只做 up -d（幂等，仅补起缺失/变更的容器）。
    [switch]$Build
)

$ErrorActionPreference = 'Stop'
$Root = $PSScriptRoot
$DockerDir = Join-Path $Root 'docker'

# project 名 -> compose 文件（数组顺序即「启动顺序」，停止时反序）。
$stacks = @(
    [pscustomobject]@{ Project = 'dc-querydb';  File = 'docker-compose.querydb.yml';  Build = $false },
    [pscustomobject]@{ Project = 'dc-sysdb';    File = 'docker-compose.sysdb.yml';    Build = $false },
    [pscustomobject]@{ Project = 'dc-authdb';   File = 'docker-compose.authdb.yml';   Build = $false },
    [pscustomobject]@{ Project = 'dc-auth';     File = 'docker-compose.auth.yml';     Build = $true  },
    [pscustomobject]@{ Project = 'dc-backend';  File = 'docker-compose.backend.yml';  Build = $true  },
    [pscustomobject]@{ Project = 'dc-frontend'; File = 'docker-compose.frontend.yml'; Build = $true  }
)

if (-not (Get-Command docker -ErrorAction SilentlyContinue)) {
    throw "未找到 docker 命令，请先安装并启动 Docker。"
}

# 停止/重启用的反序视图（先停 frontend，最后停 querydb）。
$stacksReversed = @($stacks)
[array]::Reverse($stacksReversed)

# 前置检查：共享凭证文件必须存在（与 compose 里 create_host_path:false 的行为一致，
# 缺失时提前给出可读错误，而不是等 bind mount 报 "bind source path does not exist"）。
function Assert-Prereqs {
    $tokens = @(
        (Join-Path $Root 'auth_service_token.txt'),
        (Join-Path $Root 'authserver\auth_service_token.txt')
    )
    $missing = @($tokens | Where-Object { -not (Test-Path -LiteralPath $_ -PathType Leaf) })
    if ($missing.Count -gt 0) {
        throw ("缺少共享凭证文件（两文件内容需一致，且已在 .gitignore 中）:`n  - " + ($missing -join "`n  - "))
    }
}

function Invoke-Compose {
    param(
        [pscustomobject]$Stack,
        [string[]]$Arguments
    )
    $file = Join-Path $DockerDir $Stack.File
    if (-not (Test-Path -LiteralPath $file -PathType Leaf)) {
        throw "找不到 compose 文件: $file"
    }
    Write-Host "==> [$($Stack.Project)] docker compose $($Arguments -join ' ')" -ForegroundColor Cyan
    & docker compose -f $file -p $Stack.Project @Arguments
    if ($LASTEXITCODE -ne 0) {
        throw "docker compose 执行失败（project=$($Stack.Project)，退出码 $LASTEXITCODE）"
    }
}

function Start-One {
    param([pscustomobject]$Stack)
    $composeArgs = @('up', '-d')
    if ($Build -and $Stack.Build) { $composeArgs += '--build' }
    Invoke-Compose -Stack $Stack -Arguments $composeArgs
}

switch ($Action) {
    'up' {
        Assert-Prereqs
        foreach ($s in $stacks) { Start-One -Stack $s }
        Write-Host "`n完成。前端 http://localhost:8020/ ，后端 http://localhost:8019/ ，authserver :9001 。" -ForegroundColor Green
    }
    'restart' {
        Assert-Prereqs
        foreach ($s in $stacksReversed) {
            Invoke-Compose -Stack $s -Arguments @('down')
        }
        foreach ($s in $stacks) { Start-One -Stack $s }
        Write-Host "`n重启完成。" -ForegroundColor Green
    }
    'down' {
        foreach ($s in $stacksReversed) {
            Invoke-Compose -Stack $s -Arguments @('down')
        }
        Write-Host "`n已停止全部 6 个容器（数据卷保留，未加 -v）。" -ForegroundColor Green
    }
    'logs' {
        foreach ($s in $stacks) {
            Invoke-Compose -Stack $s -Arguments @('logs', '--tail', '50')
        }
    }
    'status' {
        & docker ps -a --filter "name=data-copilot-" `
            --format "table {{.Names}}`t{{.Image}}`t{{.Status}}`t{{.Ports}}"
    }
}
