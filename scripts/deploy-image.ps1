<#
.SYNOPSIS
Собирает образ на Windows и переносит его на роутер по LAN.
Обход медленного Docker Hub: базовый образ берётся из кэша Docker Desktop.

Быстрый повторный деплой уже настроенного роутера. Для новой установки
с опросом всех параметров используйте scripts/build-image.ps1 и
scripts/install-router.sh.

.EXAMPLE
./scripts/deploy-image.ps1
./scripts/deploy-image.ps1 -Router 192.168.10.1 -User oleg
#>
param(
    [string]$Router = "192.168.10.1",
    [string]$User = "oleg",
    [string]$Key = "$HOME\.ssh\zapret_router",
    [string]$RemoteDir = "/opt/zapret2-web",
    [string]$Image = "zapret2-web:latest",
    [switch]$SyncCompose
)

$ErrorActionPreference = "Stop"

if ($Router -notmatch '^[A-Za-z0-9][A-Za-z0-9._:-]{0,252}$') {
    throw "Некорректный адрес роутера: $Router"
}
if ($User -notmatch '^[A-Za-z0-9_][A-Za-z0-9._-]{0,63}$') {
    throw "Некорректное имя SSH-пользователя: $User"
}
$RemoteDir = $RemoteDir.TrimEnd('/')
if (-not $RemoteDir -or $RemoteDir -eq "/" -or $RemoteDir -notmatch '^/[A-Za-z0-9._/+@-]+$' -or $RemoteDir -match '(^|/)\.\.(/|$)') {
    throw "Некорректный удалённый каталог: $RemoteDir"
}
if ($Image -notmatch '^[A-Za-z0-9][A-Za-z0-9._/:@-]{0,199}$') {
    throw "Некорректное имя образа: $Image"
}

$projectDir = Split-Path -Parent $PSScriptRoot
$sshArgs = @("-o", "BatchMode=yes", "-o", "IdentitiesOnly=yes")
if ($Key) {
    $sshArgs += @("-i", $Key)
}
$target = "${User}@${Router}"
$tar = Join-Path $env:TEMP ("zapret2-web-" + [System.Guid]::NewGuid().ToString("N") + ".tar")
$remoteTar = "/tmp/zapret2-web-deploy.tar"

Push-Location $projectDir
try {
    Write-Host "==> docker build $Image"
    docker build -t $Image .
    if ($LASTEXITCODE -ne 0) { throw "docker build failed" }

    Write-Host "==> docker save -> $tar"
    docker save -o $tar $Image
    if ($LASTEXITCODE -ne 0) { throw "docker save failed" }

    Write-Host "==> scp -> $target"
    & ssh @sshArgs -- $target "mkdir -p '$RemoteDir' && rm -rf '$RemoteDir/app' '$RemoteDir/tools'"
    if ($LASTEXITCODE -ne 0) { throw "ssh prepare failed" }

    $copyItems = @("app", "tools", "Dockerfile", "requirements.txt", ".env.example")
    if ($SyncCompose) {
        $copyItems += "docker-compose.yml"
    }
    & scp @sshArgs -r -- @copyItems "${target}:${RemoteDir}/"
    if ($LASTEXITCODE -ne 0) { throw "scp project files failed" }

    & scp @sshArgs -- $tar "${target}:${remoteTar}"
    if ($LASTEXITCODE -ne 0) { throw "scp image tar failed" }

    Write-Host "==> docker load + compose up"
    $remoteCmd = "trap 'rm -f $remoteTar' EXIT; sudo docker load -i $remoteTar && cd '$RemoteDir' && sudo docker compose up -d --no-build"
    & ssh @sshArgs -- $target $remoteCmd
    if ($LASTEXITCODE -ne 0) { throw "remote deploy failed" }

    Write-Host "==> done"
}
finally {
    Remove-Item $tar -Force -ErrorAction SilentlyContinue
    Pop-Location
}
