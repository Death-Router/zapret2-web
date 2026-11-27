<#
.SYNOPSIS
    Собирает образ zapret2-web под нужный роутер и готовит bundle для установки.

.DESCRIPTION
    Скрипт спрашивает параметры (роутер, SSH, порт, пароль, пути zapret2),
    собирает Docker-образ под выбранную платформу, сохраняет его в tar,
    создаёт install.env и копирует Linux-установщик.

    С ключом -Upload дополнительно копирует bundle на роутер и запускает
    scripts/install-router.sh.

.EXAMPLE
    .\scripts\build-image.ps1

.EXAMPLE
    .\scripts\build-image.ps1 -Router 192.168.10.1 -WebBind 192.168.10.1 -Upload

.EXAMPLE
    $env:WEB_PASSWORD = "MySecret12"
    .\scripts\build-image.ps1 -NonInteractive -Upload
#>
[CmdletBinding()]
param(
    [string]$Router,
    [string]$SshUser = "oleg",
    [string]$SshKey,
    [string]$InstallDir = "/opt/zapret2-web",
    [string]$Platform = "linux/amd64",
    [string]$Image = "zapret2-web:latest",
    [string]$ContainerName = "zapret2-web",
    [string]$WebBind,
    [int]$WebPort = 8090,
    [string]$WebUser = "admin",
    [string]$WebPassword,
    [string]$ZapretService = "zapret2",
    [string]$ControlMode = "nsenter",
    [int]$ControlTimeout = 20,
    [string]$ConfigPath = "/host/opt/zapret2/config",
    [string]$ZapretBin = "/opt/zapret2/nfq2/nfqws2",
    [string]$DataRoot = "/var/lib/zapret2",
    [string]$ZapretDir = "/opt/zapret2",
    [string]$BackupRoot = "/host/var/backups/zapret2",
    [int]$UpdateTimeout = 180,
    [string]$OutputDir,
    [switch]$Upload,
    [switch]$NonInteractive,
    [switch]$Yes,
    [switch]$Force
)

$ErrorActionPreference = "Stop"
$script:Provided = @{}
foreach ($key in $PSBoundParameters.Keys) {
    $script:Provided[$key] = $true
}
$script:NonInteractive = [bool]$NonInteractive

$ProjectDir = Split-Path -Parent $PSScriptRoot
$InstallerSource = Join-Path $PSScriptRoot "install-router.sh"
$bundleRemote = "/tmp/zapret2-web-bundle"
if (-not (Test-Path $InstallerSource)) {
    throw "Не найден установщик: $InstallerSource"
}

function Fail([string]$Message) {
    throw $Message
}

function Test-Provided([string]$Key) {
    return $script:Provided.ContainsKey($Key)
}

function Ask-Text {
    param(
        [Parameter(Mandatory)][string]$Key,
        [Parameter(Mandatory)][string]$Label,
        [string]$Current = "",
        [string]$Default = "",
        [switch]$Required
    )
    if (Test-Provided $Key) {
        $value = $Current
    }
    elseif ($script:NonInteractive) {
        if (-not [string]::IsNullOrWhiteSpace($Current)) { $value = $Current }
        else { $value = $Default }
    }
    else {
        $suffix = if ($Default) { " [$Default]" } else { "" }
        $value = Read-Host "$Label$suffix"
        if ([string]::IsNullOrWhiteSpace($value)) { $value = $Default }
        $value = $value.Trim()
    }
    if ($Required -and [string]::IsNullOrWhiteSpace($value)) {
        Fail "Не задано: $Label"
    }
    return $value
}

function Ask-Int {
    param(
        [Parameter(Mandatory)][string]$Key,
        [Parameter(Mandatory)][string]$Label,
        [int]$Current = 0,
        [int]$Default = 0,
        [int]$Min = 1,
        [int]$Max = 65535
    )
    if (Test-Provided $Key) {
        $value = $Current
    }
    elseif ($script:NonInteractive) {
        $value = $Current
    }
    else {
        while ($true) {
            $raw = Read-Host "$Label [$Default]"
            if ([string]::IsNullOrWhiteSpace($raw)) { $value = $Default; break }
            $parsed = 0
            if ([int]::TryParse($raw, [ref]$parsed) -and $parsed -ge $Min -and $parsed -le $Max) {
                $value = $parsed
                break
            }
            Write-Host "  Введите целое число от $Min до $Max." -ForegroundColor Yellow
        }
    }
    if ($value -lt $Min -or $value -gt $Max) {
        Fail "${Label}: допустимый диапазон $Min..$Max"
    }
    return [int]$value
}

function Convert-SecureToPlain([System.Security.SecureString]$Secure) {
    if ($null -eq $Secure) { return "" }
    return (New-Object System.Net.NetworkCredential("", $Secure)).Password
}

function New-RandomPassword {
    $alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz23456789"
    $bytes = New-Object byte[] 12
    $rng = [System.Security.Cryptography.RandomNumberGenerator]::Create()
    try { $rng.GetBytes($bytes) } finally { $rng.Dispose() }
    $chars = foreach ($byte in $bytes) { $alphabet[$byte % $alphabet.Length] }
    return -join $chars
}

function Assert-Password([string]$Value) {
    if ($Value.Contains("'") -or $Value.Contains("`r") -or $Value.Contains("`n")) {
        Fail "WEB_PASSWORD: без одинарных кавычек и переводов строки"
    }
    if ($Value.Length -lt 5 -or $Value.Length -gt 12) {
        Fail "WEB_PASSWORD: от 5 до 12 символов"
    }
}

function Ask-Password {
    if ((Test-Provided "WebPassword") -and -not [string]::IsNullOrEmpty($WebPassword)) {
        Assert-Password $WebPassword
        return $WebPassword
    }
    if (-not [string]::IsNullOrEmpty($env:WEB_PASSWORD)) {
        Assert-Password $env:WEB_PASSWORD
        Write-Host "Использую WEB_PASSWORD из переменной окружения." -ForegroundColor DarkGray
        return $env:WEB_PASSWORD
    }
    if ($script:NonInteractive) {
        Fail "Укажите -WebPassword или переменную окружения WEB_PASSWORD"
    }

    $first = Read-Host "Пароль WEB_PASSWORD (Enter — сгенерировать)" -AsSecureString
    $plain = Convert-SecureToPlain $first
    if ([string]::IsNullOrEmpty($plain)) {
        $plain = New-RandomPassword
        Write-Host ""
        Write-Host "Сгенерирован пароль WEB_PASSWORD: $plain" -ForegroundColor Yellow
        Write-Host "Он записан в install.env. Сохраните его в менеджере паролей." -ForegroundColor Yellow
        Write-Host ""
    }
    else {
        $second = Read-Host "Повторите пароль" -AsSecureString
        if ($plain -ne (Convert-SecureToPlain $second)) {
            Fail "Пароли не совпадают"
        }
    }
    Assert-Password $plain
    return $plain
}

function Assert-AbsolutePath {
    param(
        [string]$Value,
        [string]$Name,
        [switch]$UnderHost
    )
    if ($Value -notmatch '^/[A-Za-z0-9._/+@-]+$') {
        Fail "${Name}: нужен абсолютный Linux-путь без пробелов"
    }
    if ($Value -match '(^|/)\.\.(/|$)') {
        Fail "${Name}: путь не должен содержать .."
    }
    if ($UnderHost -and $Value -notmatch '^/host(/|$)') {
        Fail "${Name}: должен быть внутри /host, например /host/opt/zapret2/config"
    }
}

function Assert-IPv4([string]$Value) {
    $parts = $Value.Split('.')
    if ($parts.Count -ne 4) { Fail "WEB_BIND: нужен IPv4-адрес" }
    foreach ($part in $parts) {
        if ($part -notmatch '^\d{1,3}$') { Fail "WEB_BIND: нужен IPv4-адрес" }
        $number = [int]$part
        if ($number -lt 0 -or $number -gt 255) {
            Fail "WEB_BIND: октет вне диапазона 0..255"
        }
    }
}

function Assert-Name([string]$Value, [string]$Name) {
    if ($Value -notmatch '^[A-Za-z0-9][A-Za-z0-9_.-]*$') {
        Fail "$Name`: только A-Z a-z 0-9 . _ -"
    }
}

function Assert-ImageName([string]$Value) {
    if ($Value -notmatch '^[A-Za-z0-9][A-Za-z0-9._/:@-]*$') {
        Fail "Image: недопустимое имя образа"
    }
}

function Assert-ServiceName([string]$Value) {
    if ($Value -notmatch '^[A-Za-z0-9@_.:-]+$') {
        Fail "ZAPRET_SERVICE: недопустимое имя сервиса"
    }
}

# --- параметры ----------------------------------------------------------

$defaultRouter = "192.168.10.1"
$Router = Ask-Text -Key "Router" -Label "IP или hostname роутера" -Current $Router -Default $defaultRouter -Required
if ($Router -notmatch '^[A-Za-z0-9._-]+$') {
    Fail "Router: укажите IPv4 или hostname без пробелов"
}
$SshUser = Ask-Text -Key "SshUser" -Label "SSH-пользователь" -Current $SshUser -Default "oleg" -Required

$defaultKey = Join-Path $HOME ".ssh\zapret_router"
if (-not (Test-Path $defaultKey)) { $defaultKey = "" }
$SshKey = Ask-Text -Key "SshKey" -Label "SSH-ключ (Enter — без ключа)" -Current $SshKey -Default $defaultKey
if ($SshKey) {
    $expandedKey = [Environment]::ExpandEnvironmentVariables($SshKey)
    if ($expandedKey.StartsWith("~/")) {
        $expandedKey = Join-Path $HOME $expandedKey.Substring(2)
    }
    if (-not (Test-Path $expandedKey)) {
        Fail "SSH-ключ не найден: $expandedKey"
    }
    $SshKey = $expandedKey
}

$InstallDir = Ask-Text -Key "InstallDir" -Label "Каталог установки на роутере" -Current $InstallDir -Default "/opt/zapret2-web" -Required
$Platform = Ask-Text -Key "Platform" -Label "Платформа (linux/amd64, linux/arm64, linux/arm/v7)" -Current $Platform -Default "linux/amd64" -Required
if ($Platform -notin @("linux/amd64", "linux/arm64", "linux/arm/v7")) {
    Fail "Platform: допустимы linux/amd64, linux/arm64, linux/arm/v7"
}
$Image = Ask-Text -Key "Image" -Label "Имя образа" -Current $Image -Default "zapret2-web:latest" -Required
$ContainerName = Ask-Text -Key "ContainerName" -Label "Имя контейнера" -Current $ContainerName -Default "zapret2-web" -Required

if (-not $WebBind) {
    if ($Router -match '^(\d{1,3}\.){3}\d{1,3}$') { $WebBind = $Router }
    else { $WebBind = "192.168.10.1" }
}
$WebBind = Ask-Text -Key "WebBind" -Label "LAN IPv4 для веб-интерфейса" -Current $WebBind -Default $WebBind -Required
$WebPort = Ask-Int -Key "WebPort" -Label "Порт веб-интерфейса" -Current $WebPort -Default 8090 -Min 1 -Max 65535
$WebUser = Ask-Text -Key "WebUser" -Label "Логин веб-интерфейса" -Current $WebUser -Default "admin" -Required
$WebPassword = Ask-Password

$ZapretService = Ask-Text -Key "ZapretService" -Label "systemd-сервис zapret2" -Current $ZapretService -Default "zapret2" -Required
$ControlMode = Ask-Text -Key "ControlMode" -Label "CONTROL_MODE (nsenter)" -Current $ControlMode -Default "nsenter" -Required
$ControlTimeout = Ask-Int -Key "ControlTimeout" -Label "CONTROL_TIMEOUT, секунды" -Current $ControlTimeout -Default 20 -Min 1 -Max 3600
$ConfigPath = Ask-Text -Key "ConfigPath" -Label "Конфиг (путь в контейнере)" -Current $ConfigPath -Default "/host/opt/zapret2/config" -Required
$ZapretBin = Ask-Text -Key "ZapretBin" -Label "nfqws2 (путь на хосте)" -Current $ZapretBin -Default "/opt/zapret2/nfq2/nfqws2" -Required
$DataRoot = Ask-Text -Key "DataRoot" -Label "Каталог данных zapret2" -Current $DataRoot -Default "/var/lib/zapret2" -Required
$ZapretDir = Ask-Text -Key "ZapretDir" -Label "Каталог установки zapret2" -Current $ZapretDir -Default "/opt/zapret2" -Required
$BackupRoot = Ask-Text -Key "BackupRoot" -Label "Каталог бэкапов (путь в контейнере)" -Current $BackupRoot -Default "/host/var/backups/zapret2" -Required
$UpdateTimeout = Ask-Int -Key "UpdateTimeout" -Label "Таймаут обновления, секунды" -Current $UpdateTimeout -Default 180 -Min 10 -Max 3600

$defaultOutput = Join-Path $ProjectDir "dist"
$OutputDir = Ask-Text -Key "OutputDir" -Label "Каталог для bundle" -Current $OutputDir -Default $defaultOutput -Required
$OutputDir = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($OutputDir)

# --- проверка -----------------------------------------------------------

Assert-AbsolutePath $InstallDir "INSTALL_DIR"
Assert-AbsolutePath $ZapretDir "ZAPRET_INSTALL_DIR"
Assert-AbsolutePath $ZapretBin "ZAPRET_BIN"
Assert-AbsolutePath $DataRoot "ZAPRET_DATA_ROOT"
Assert-AbsolutePath $ConfigPath "ZAPRET_CONFIG_PATH" -UnderHost
Assert-AbsolutePath $BackupRoot "ZAPRET_BACKUP_ROOT" -UnderHost
Assert-IPv4 $WebBind
Assert-Name $ContainerName "CONTAINER_NAME"
Assert-Name $WebUser "WEB_USER"
Assert-Name $SshUser "SSH_USER"
if ($Router -notmatch '^[A-Za-z0-9][A-Za-z0-9._:-]{0,252}$') {
    Fail "Router: некорректный адрес роутера"
}
Assert-ImageName $Image
Assert-ServiceName $ZapretService

if ($ControlMode -notin @("auto", "nsenter", "systemctl", "mock")) {
    Fail "CONTROL_MODE: допустимы auto, nsenter, systemctl, mock"
}
if ($InstallDir -eq "/") { Fail "INSTALL_DIR не может быть /" }
if ($InstallDir -eq $ZapretDir -or $InstallDir -like "$ZapretDir/*") {
    Fail "INSTALL_DIR не должен совпадать с каталогом zapret2 или быть внутри него"
}
if ($DataRoot -match '^/host(/|$)') {
    Fail "ZAPRET_DATA_ROOT: укажите путь внутри контейнера, обычно /var/lib/zapret2"
}
if ($WebBind -eq "0.0.0.0") {
    Write-Host "WARN: WEB_BIND=0.0.0.0 — UI будет доступен со всех интерфейсов." -ForegroundColor Yellow
}
if ($Upload -and [string]::IsNullOrWhiteSpace($SshKey) -and $NonInteractive) {
    Fail "Для -Upload -NonInteractive нужен -SshKey"
}

# --- версия и имена файлов ----------------------------------------------

$appVersion = "dev"
$mainPy = Join-Path $ProjectDir "app\main.py"
if (Test-Path $mainPy) {
    $mainText = Get-Content $mainPy -Raw
    if ($mainText -match 'FastAPI\([^\r\n]*version="([^"]+)"') {
        $appVersion = $Matches[1]
    }
}

$tagPart = if ($Image -match ':([^/:]+)$') { $Matches[1] } else { "latest" }
$safeTag = $tagPart -replace '[^A-Za-z0-9_.-]', '_'
$safePlatform = $Platform -replace '/', '-'
$imageArchiveName = "zapret2-web-$safeTag-$safePlatform.tar"
$imageArchive = Join-Path $OutputDir $imageArchiveName
$bundleName = "zapret2-web-prod-$appVersion-$safePlatform"
$archiveName = "$bundleName.tar.gz"
$archivePath = Join-Path $OutputDir $archiveName

if ((Test-Path $imageArchive) -and -not $Force) {
    Fail "Файл уже существует: $imageArchive (используйте -Force для перезаписи)"
}
if ((Test-Path $archivePath) -and -not $Force) {
    Fail "Архив уже существует: $archivePath (используйте -Force для перезаписи)"
}

# --- подтверждение ------------------------------------------------------

Write-Host ""
Write-Host "=== Параметры установки ===" -ForegroundColor Cyan
Write-Host "Роутер:        $Router ($SshUser)"
Write-Host "Установка:     $InstallDir"
Write-Host "Образ:         $Image ($Platform)"
Write-Host "Bundle:        $OutputDir"
Write-Host "UI:            http://${WebBind}:${WebPort}, логин $WebUser"
Write-Host "Пароль:        ********"
Write-Host "zapret2:       сервис $ZapretService, данные $DataRoot"
Write-Host "Бэкапы:        $BackupRoot"
Write-Host "Конфиг:        $ConfigPath"
Write-Host ""

if (-not (Test-Provided "Upload") -and -not $script:NonInteractive) {
    $answer = Read-Host "Загрузить bundle на роутер и установить сейчас? [y/N]"
    if ($answer -match '^(y|yes|д|да)$') { $Upload = $true }
}

if (-not $Yes -and -not $script:NonInteractive) {
    $answer = Read-Host "Продолжить сборку? [Y/n]"
    if ($answer -and $answer -notmatch '^(y|yes|д|да)$') {
        Write-Host "отменено" -ForegroundColor Yellow
        exit 0
    }
}

if (-not (Test-Path $OutputDir)) {
    New-Item -ItemType Directory -Path $OutputDir -Force | Out-Null
}

# --- сборка -------------------------------------------------------------

if (-not (Get-Command docker -ErrorAction SilentlyContinue)) {
    Fail "Docker не найден в PATH. Установите Docker Desktop и запустите его."
}
& docker version --format '{{.Server.Version}}' | Out-Null
if ($LASTEXITCODE -ne 0) {
    Fail "Docker Desktop не запущен или недоступен."
}

Write-Host ""
Write-Host "==> Сборка $Image для $Platform" -ForegroundColor Cyan
& docker build --platform $Platform --provenance=false --sbom=false --build-arg "APP_VERSION=$appVersion" -t $Image $ProjectDir
if ($LASTEXITCODE -ne 0) {
    Fail "docker build завершился с ошибкой"
}

Write-Host ""
Write-Host "==> Сохранение образа в $imageArchive" -ForegroundColor Cyan
& docker save -o $imageArchive $Image
if ($LASTEXITCODE -ne 0) {
    Fail "docker save завершился с ошибкой"
}
$imageSha256 = (Get-FileHash $imageArchive -Algorithm SHA256).Hash.ToLower()
Write-Host "    sha256: $imageSha256"

Copy-Item $InstallerSource (Join-Path $OutputDir "install-router.sh") -Force

$envLines = @(
    "# Сгенерировано scripts/build-image.ps1 $(Get-Date -Format o)",
    "APP_VERSION=$appVersion",
    "TARGET_PLATFORM=$Platform",
    "IMAGE_NAME=$Image",
    "IMAGE_ARCHIVE=$imageArchiveName",
    "IMAGE_SHA256=$imageSha256",
    "CONTAINER_NAME=$ContainerName",
    "COMPOSE_PROJECT_NAME=$ContainerName",
    "INSTALL_DIR=$InstallDir",
    "WEB_BIND=$WebBind",
    "WEB_PORT=$WebPort",
    "WEB_USER=$WebUser",
    "WEB_PASSWORD='$WebPassword'",
    "ZAPRET_SERVICE=$ZapretService",
    "CONTROL_MODE=$ControlMode",
    "CONTROL_TIMEOUT=$ControlTimeout",
    "ZAPRET_CONFIG_PATH=$ConfigPath",
    "ZAPRET_BIN=$ZapretBin",
    "ZAPRET_DATA_ROOT=$DataRoot",
    "ZAPRET_INSTALL_DIR=$ZapretDir",
    "ZAPRET_BACKUP_ROOT=$BackupRoot",
    "ZAPRET_UPDATE_TIMEOUT=$UpdateTimeout"
)
foreach ($line in $envLines) {
    if ($line -match "[\r\n]") {
        Fail "Значение параметра содержит перевод строки"
    }
}
$envPath = Join-Path $OutputDir "install.env"
$utf8NoBom = New-Object System.Text.UTF8Encoding($false)
[System.IO.File]::WriteAllText($envPath, (($envLines -join "`n") + "`n"), $utf8NoBom)

$readmeText = @"
zapret2-web: PROD-установка на роутер
=====================================

В комплекте:
  - $imageArchiveName
  - install.env
  - install-router.sh
  - SHA256SUMS
  - README.txt

Установка из архива:
  1. Проверьте скачанный архив (файл .sha256 лежит рядом с ним):
       sha256sum -c $archiveName.sha256
  2. Распакуйте и проверьте содержимое:
       tar -xzf $archiveName
       cd $bundleName
       sha256sum -c SHA256SUMS
  3. Установите:
       sudo bash install-router.sh

Если файлы уже распакованы:
       sha256sum -c SHA256SUMS
       sudo bash install-router.sh

Передача без архива:
       scp install.env install-router.sh $imageArchiveName ${SshUser}@${Router}:/tmp/zapret2-web-bundle/
       ssh ${SshUser}@${Router}
       sudo bash /tmp/zapret2-web-bundle/install-router.sh

Параметры:
  UI:        http://${WebBind}:${WebPort}
  Логин:     $WebUser
  Пароль:    в install.env (не публикуйте его)
  Установка: $InstallDir
  Платформа: $Platform
  SHA256:    $imageSha256

Проверка:
  cd $InstallDir && sudo docker compose ps
  cd $InstallDir && sudo docker compose logs -f

Примечание: install.env содержит пароль. После установки bundle в /tmp
можно удалить.
"@
$readmePath = Join-Path $OutputDir "README.txt"
$readmeText = $readmeText -replace "`r`n", "`n"
[System.IO.File]::WriteAllText($readmePath, $readmeText, $utf8NoBom)

$installerPath = Join-Path $OutputDir "install-router.sh"
$sumFiles = @($imageArchiveName, "install.env", "install-router.sh", "README.txt")
$sumLines = foreach ($name in $sumFiles) {
    $hash = (Get-FileHash (Join-Path $OutputDir $name) -Algorithm SHA256).Hash.ToLower()
    "$hash  $name"
}
$sumPath = Join-Path $OutputDir "SHA256SUMS"
[System.IO.File]::WriteAllText($sumPath, (($sumLines -join "`n") + "`n"), $utf8NoBom)

$bundleFiles = @($imageArchive, $envPath, $installerPath, $readmePath, $sumPath)
$stageParent = Join-Path ([System.IO.Path]::GetTempPath()) (
    "zapret2-web-package-" + [guid]::NewGuid().ToString("N")
)
$stage = Join-Path $stageParent $bundleName
New-Item -ItemType Directory -Path $stage -Force | Out-Null
foreach ($file in $bundleFiles) {
    Copy-Item $file $stage -Force
}
if (-not (Get-Command tar -ErrorAction SilentlyContinue)) {
    Remove-Item $stageParent -Recurse -Force -ErrorAction SilentlyContinue
    Fail "Не найден tar. Нужен tar.exe (Windows 10+) или Git tar."
}
& tar -czf $archivePath -C $stageParent $bundleName
if ($LASTEXITCODE -ne 0) {
    Remove-Item $stageParent -Recurse -Force -ErrorAction SilentlyContinue
    Fail "tar не смог создать $archivePath"
}
Remove-Item $stageParent -Recurse -Force -ErrorAction SilentlyContinue
$archiveHash = (Get-FileHash $archivePath -Algorithm SHA256).Hash.ToLower()
[System.IO.File]::WriteAllText(
    "$archivePath.sha256",
    "$archiveHash  $archiveName`n",
    $utf8NoBom
)

Write-Host ""
Write-Host "==> PROD bundle готов: $OutputDir" -ForegroundColor Green
Write-Host "    образ:   $imageArchiveName"
Write-Host "    env:     install.env"
Write-Host "    install: install-router.sh"
Write-Host "    архив:   $archiveName"
Write-Host "    sha256:  $archiveHash"

if ($Upload) {
    if (-not (Get-Command ssh -ErrorAction SilentlyContinue) -or -not (Get-Command scp -ErrorAction SilentlyContinue)) {
        Fail "ssh/scp не найдены в PATH. Установите OpenSSH Client."
    }
    $sshArgs = @("-o", "StrictHostKeyChecking=accept-new")
    if ($SshKey) {
        $sshArgs += @("-i", $SshKey, "-o", "IdentitiesOnly=yes")
    }
    if ($script:NonInteractive) {
        $sshArgs += @("-o", "BatchMode=yes")
    }
    $target = "$SshUser@$Router"

    Write-Host ""
    Write-Host "==> Копирование bundle на $target" -ForegroundColor Cyan
    & ssh @sshArgs -- $target "rm -rf $bundleRemote && mkdir -p -m 700 $bundleRemote"
    if ($LASTEXITCODE -ne 0) { Fail "ssh не смог подготовить $bundleRemote" }

    try {
        foreach ($file in $bundleFiles) {
            & scp @sshArgs -- $file "${target}:${bundleRemote}/"
            if ($LASTEXITCODE -ne 0) { Fail "scp не удался: $file" }
        }
        & ssh @sshArgs -- $target "chmod 600 $bundleRemote/install.env"
        if ($LASTEXITCODE -ne 0) { Fail "Не удалось выставить права на install.env" }

        Write-Host ""
        Write-Host "==> Запуск установщика на роутере" -ForegroundColor Cyan
        & ssh @sshArgs -- $target "sudo bash $bundleRemote/install-router.sh --yes"
        if ($LASTEXITCODE -ne 0) { Fail "Установщик завершился с ошибкой" }
    }
    finally {
        & ssh @sshArgs -- $target "rm -rf $bundleRemote" 2>$null
    }

    Write-Host ""
    Write-Host "==> Установка завершена" -ForegroundColor Green
}
else {
    $keyArg = if ($SshKey) { "-i `"$SshKey`" " } else { "" }
    Write-Host ""
    Write-Host "Установка вручную:" -ForegroundColor Cyan
    Write-Host "  архив (рекомендуется): $archivePath"
    Write-Host "  scp ${keyArg}`"$archivePath`" ${SshUser}@${Router}:/tmp/"
    Write-Host "  ssh ${keyArg}${SshUser}@${Router} `"tar -xzf /tmp/$archiveName -C /tmp && sudo bash /tmp/$bundleName/install-router.sh`""
    Write-Host ""
    Write-Host "  без архива:"
    Write-Host "  ssh ${keyArg}${SshUser}@${Router} `"rm -rf $bundleRemote && mkdir -p $bundleRemote`""
    Write-Host "  scp ${keyArg}`"$envPath`" `"$installerPath`" `"$imageArchive`" ${SshUser}@${Router}:$bundleRemote/"
    Write-Host "  ssh ${keyArg}${SshUser}@${Router} `"sudo bash $bundleRemote/install-router.sh`""
    Write-Host ""
    Write-Host "Или запустите этот скрипт с -Upload, чтобы он сделал всё сам." -ForegroundColor DarkGray
}
