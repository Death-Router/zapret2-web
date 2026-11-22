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
    [string]$Image = "zapret2-web:latest"
)

$ErrorActionPreference = "Stop"
$projectDir = Split-Path -Parent $PSScriptRoot
$sshArgs = @("-o", "BatchMode=yes", "-o", "IdentitiesOnly=yes", "-i", $Key)

Push-Location $projectDir
try {
    Write-Host "==> docker build $Image"
    docker build -t $Image .
    if ($LASTEXITCODE -ne 0) { throw "docker build failed" }

    $tar = Join-Path $env:TEMP "zapret2-web.tar"
    Write-Host "==> docker save -> $tar"
    docker save -o $tar $Image
    if ($LASTEXITCODE -ne 0) { throw "docker save failed" }

    Write-Host "==> scp -> ${User}@${Router}"
    & ssh @sshArgs "${User}@${Router}" "rm -rf ${RemoteDir}/app ${RemoteDir}/tools && mkdir -p ${RemoteDir}"
    & scp @sshArgs -r app tools Dockerfile requirements.txt docker-compose.yml .env.example "${User}@${Router}:${RemoteDir}/"
    & scp @sshArgs $tar "${User}@${Router}:/tmp/zapret2-web.tar"
    if ($LASTEXITCODE -ne 0) { throw "scp failed" }

    Write-Host "==> docker load + compose up"
    & ssh @sshArgs "${User}@${Router}" "sudo docker load -i /tmp/zapret2-web.tar && rm -f /tmp/zapret2-web.tar && cd $RemoteDir && sudo docker compose up -d --no-build"
    if ($LASTEXITCODE -ne 0) { throw "remote deploy failed" }

    Remove-Item $tar -Force -ErrorAction SilentlyContinue
    Write-Host "==> done"
}
finally {
    Pop-Location
}
