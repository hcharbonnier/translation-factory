#Requires -Version 5.1
<#
.SYNOPSIS
    Démarrage / arrêt de Temporal (serveur + UI) pour translation-factory.

.DESCRIPTION
    Gère les conteneurs Docker Temporal (postgres + temporal + temporal-ui)
    et le worker local.

    Le serveur Temporal a besoin de PostgreSQL pour son état interne.
    La base de données de l'application (factory) est indépendante
    (SQLite en dev, PostgreSQL en prod) et n'est pas gérée par ce script.

.PARAMETER Action
    Action à effectuer : start, stop, status, worker, worker-stop.

.EXAMPLE
    .\scripts\temporal.ps1 start
    Démarre Temporal et l'UI, attend la disponibilité du port 7233.

.EXAMPLE
    .\scripts\temporal.ps1 stop
    Arrête les conteneurs Temporal (les données sont préservées dans le volume).

.EXAMPLE
    .\scripts\temporal.ps1 status
    Vérifie si Temporal est en cours d'exécution.

.EXAMPLE
    .\scripts\temporal.ps1 worker
    Démarre le worker Temporal en arrière-plan.

.EXAMPLE
    .\scripts\temporal.ps1 worker-stop
    Arrête le worker Temporal.
#>

[CmdletBinding()]
param(
    [Parameter(Position = 0, Mandatory = $true)]
    [ValidateSet("start", "stop", "status", "worker", "worker-stop")]
    [string]$Action
)

$ErrorActionPreference = "Stop"
$ProjectRoot = Split-Path -Parent $PSScriptRoot
$TemporalPort = 7233
$UiPort = 8233
$WorkerPidFile = Join-Path $ProjectRoot ".worker.pid"

Set-Location $ProjectRoot

function Test-Port([int]$Port) {
    try {
        $client = New-Object System.Net.Sockets.TcpClient
        $client.Connect("localhost", $Port)
        $client.Close()
        return $true
    } catch {
        return $false
    }
}

function Test-Docker {
    $docker = Get-Command docker -ErrorAction SilentlyContinue
    if (-not $docker) {
        Write-Error "Docker n'est pas installé ou n'est pas dans le PATH."
        exit 1
    }
    $null = docker info 2>&1
    if ($LASTEXITCODE -ne 0) {
        Write-Error "Docker n'est pas en cours d'exécution. Démarrez le daemon Docker."
        exit 1
    }
}

function Wait-Ready([int]$Port, [string]$Name, [int]$TimeoutSec = 60) {
    Write-Host "Attente de la disponibilité de $Name (port $Port)…" -NoNewline
    $elapsed = 0
    while ($elapsed -lt $TimeoutSec) {
        if (Test-Port $Port) {
            Write-Host " OK" -ForegroundColor Green
            return
        }
        Start-Sleep -Seconds 1
        $elapsed++
        Write-Host "." -NoNewline
    }
    Write-Host ""
    Write-Error "$Name n'est pas disponible après $TimeoutSec s (port $Port)."
    exit 1
}

switch ($Action) {

    "start" {
        Test-Docker
        Write-Host "Démarrage de Temporal (postgres + temporal + temporal-ui)…" -ForegroundColor Cyan
        docker compose up -d postgres temporal temporal-ui
        if ($LASTEXITCODE -ne 0) {
            Write-Error "docker compose a échoué."
            exit 1
        }
        Wait-Ready $TemporalPort "Temporal" 60
        Write-Host ""
        Write-Host "Temporal est prêt." -ForegroundColor Green
        Write-Host "  Serveur : localhost:$TemporalPort"
        Write-Host "  UI      : http://localhost:$UiPort"
    }

    "stop" {
        Test-Docker
        # Arrêter le worker d'abord s'il tourne
        $workerRunning = $false
        if (Test-Path $WorkerPidFile) {
            $pid_ = Get-Content $WorkerPidFile -Raw
            if ($pid_ -match "^\d+$") {
                $proc = Get-Process -Id ([int]$pid_) -ErrorAction SilentlyContinue
                if ($proc) {
                    $workerRunning = $true
                    Write-Host "Arrêt du worker (PID $pid_)…" -ForegroundColor Yellow
                    Stop-Process -Id ([int]$pid_) -Force -ErrorAction SilentlyContinue
                    Start-Sleep -Seconds 2
                }
            }
            Remove-Item $WorkerPidFile -Force -ErrorAction SilentlyContinue
        }
        if (-not $workerRunning) {
            Remove-Item $WorkerPidFile -Force -ErrorAction SilentlyContinue
        }

        Write-Host "Arrêt de Temporal (postgres + temporal + temporal-ui)…" -ForegroundColor Cyan
        docker compose stop postgres temporal temporal-ui
        if ($LASTEXITCODE -ne 0) {
            Write-Error "docker compose stop a échoué."
            exit 1
        }
        Write-Host "Temporal arrêté. Les données sont préservées dans le volume pgdata." -ForegroundColor Green
    }

    "status" {
        $temporalUp = Test-Port $TemporalPort
        $uiUp = Test-Port $UiPort

        Write-Host "Temporal :"
        if ($temporalUp) {
            Write-Host "  Serveur ($TemporalPort) : en cours" -ForegroundColor Green
        } else {
            Write-Host "  Serveur ($TemporalPort) : arrêté" -ForegroundColor Red
        }
        if ($uiUp) {
            Write-Host "  UI      (http://localhost:$UiPort) : en cours" -ForegroundColor Green
        } else {
            Write-Host "  UI      (http://localhost:$UiPort) : arrêté" -ForegroundColor Red
        }

        if (Test-Path $WorkerPidFile) {
            $pid_ = Get-Content $WorkerPidFile -Raw
            if ($pid_ -match "^\d+$") {
                $proc = Get-Process -Id ([int]$pid_) -ErrorAction SilentlyContinue
                if ($proc) {
                    Write-Host "  Worker : en cours (PID $pid_)" -ForegroundColor Green
                } else {
                    Write-Host "  Worker : arrêté (PID obsolète)" -ForegroundColor Red
                    Remove-Item $WorkerPidFile -Force -ErrorAction SilentlyContinue
                }
            }
        } else {
            Write-Host "  Worker : arrêté" -ForegroundColor Yellow
        }
    }

    "worker" {
        if (-not (Test-Port $TemporalPort)) {
            Write-Error "Temporal n'est pas démarré (port $TemporalPort). Lancez d'abord : .\scripts\temporal.ps1 start"
            exit 1
        }

        if (Test-Path $WorkerPidFile) {
            $pid_ = Get-Content $WorkerPidFile -Raw
            if ($pid_ -match "^\d+$") {
                $proc = Get-Process -Id ([int]$pid_) -ErrorAction SilentlyContinue
                if ($proc) {
                    Write-Error "Le worker est déjà en cours (PID $pid_)."
                    exit 1
                }
            }
        }

        Write-Host "Démarrage du worker Temporal en arrière-plan…" -ForegroundColor Cyan
        $proc = Start-Process -FilePath "uv" -ArgumentList "run", "translate-factory", "worker" `
            -WorkingDirectory $ProjectRoot `
            -PassThru -WindowStyle Hidden

        $proc.Id | Set-Content $WorkerPidFile -NoNewline
        Write-Host "Worker démarré (PID $($proc.Id))." -ForegroundColor Green
        Write-Host "Arrêt : .\scripts\temporal.ps1 worker-stop"
    }

    "worker-stop" {
        if (-not (Test-Path $WorkerPidFile)) {
            Write-Host "Aucun worker en cours." -ForegroundColor Yellow
            return
        }
        $pid_ = Get-Content $WorkerPidFile -Raw
        if ($pid_ -match "^\d+$") {
            $proc = Get-Process -Id ([int]$pid_) -ErrorAction SilentlyContinue
            if ($proc) {
                Write-Host "Arrêt du worker (PID $pid_)…" -ForegroundColor Yellow
                Stop-Process -Id ([int]$pid_) -Force
                Start-Sleep -Seconds 1
                Write-Host "Worker arrêté." -ForegroundColor Green
            } else {
                Write-Host "Worker déjà arrêté (PID $pid_ obsolète)." -ForegroundColor Yellow
            }
        }
        Remove-Item $WorkerPidFile -Force -ErrorAction SilentlyContinue
    }
}
