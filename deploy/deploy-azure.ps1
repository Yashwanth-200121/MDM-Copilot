<#
Deploys MDM Copilot to the team's Azure resource group as ONE Container App (consumption plan) with five containers
that talk over localhost: web (runtime + frontend, the public URL), backend, Postgres, Qdrant and Neo4j.
Uses only services the hackathon policy allows: Container Registry (Basic), Container Apps (consumption),
Log Analytics. Chat and embedding keys are read from the repo-root .env and stored as Container App secrets.

The databases keep no data across a restart: on every start the backend reloads the mock data and the SOP index
(about 2 to 4 minutes). Users who sign up and saved chats are lost on a restart.

Run from the repo root after `az login --tenant Welspungroup.onmicrosoft.com` (images are built in Azure; Docker
Desktop is only needed with -LocalBuild):
  .\deploy\deploy-azure.ps1
Re-run the same command to deploy a new version.
#>
param(
    [string]$ResourceGroup = "rg-hackathon-Code-Titans",
    [string]$Location = "centralindia",
    [string]$Subscription = "07db5e50-4e07-4390-b07f-9616c2be9fd4",
    # must be globally unique, 5-50 lowercase letters and digits
    [string]$Registry = "mdmcopilottitans",
    [string]$AppName = "mdm-copilot",
    [string]$EnvName = "mdm-copilot-env",
    [string]$Workspace = "mdm-copilot-logs",
    # reuse the newest images already in the registry (e.g. to change only settings)
    [switch]$SkipBuild,
    # build with local Docker instead of in Azure (fails behind Zscaler: the build cannot reach npm/PyPI)
    [switch]$LocalBuild
)

# "Continue": in Windows PowerShell 5.1, "Stop" turns any stderr text of az/docker into a fatal error. Failures are
# caught through exit codes in Invoke-Native instead.
$ErrorActionPreference = "Continue"
$root = Split-Path -Parent $PSScriptRoot

function Invoke-Native {
    param([string]$What, [scriptblock]$Cmd)
    Write-Host "==> $What" -ForegroundColor Cyan
    $out = & $Cmd
    if ($LASTEXITCODE -ne 0) { throw "Failed: $What (exit $LASTEXITCODE)" }
    return $out
}

function New-Secret {
    $b = New-Object byte[] 24
    [Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($b)
    return -join ($b | ForEach-Object { $_.ToString("x2") })
}

function Test-AzResource([scriptblock]$Cmd) {
    $null = & $Cmd 2>$null
    return $LASTEXITCODE -eq 0
}

# ---------------------------------------------------------------- settings from .env
$envFile = Join-Path $root ".env"
if (-not (Test-Path $envFile)) { throw "No .env at $envFile. Copy .env.example to .env and add your keys." }
$dotenv = @{}
foreach ($line in Get-Content $envFile) {
    if ($line -match '^\s*([A-Z0-9_]+)\s*=\s*(.*?)\s*$') {
        $v = $Matches[2].Trim('"').Trim("'")
        if ($v -and $v -notmatch '<') { $dotenv[$Matches[1]] = $v }
    }
}
if (-not $dotenv["CHAT_API_KEY"]) { Write-Warning "CHAT_API_KEY is empty in .env: the app will answer without the chat model." }
if (-not ($dotenv["AZURE_OPENAI_API_KEY"] -or $dotenv["OPENAI_API_KEY"])) {
    Write-Warning "No embedding key in .env: SOP search will use keyword matching only."
}

# ---------------------------------------------------------------- subscription and CLI extension
Invoke-Native "Select subscription" { az account set --subscription $Subscription }
Invoke-Native "Install/upgrade the containerapp CLI extension" { az extension add --name containerapp --upgrade --only-show-errors }

# ---------------------------------------------------------------- container registry (Basic)
if (-not (Test-AzResource { az acr show -n $Registry -g $ResourceGroup -o none })) {
    Invoke-Native "Create container registry $Registry (Basic)" {
        az acr create -n $Registry -g $ResourceGroup -l $Location --sku Basic --admin-enabled true -o none
    }
}
$loginServer = Invoke-Native "Read registry address" { az acr show -n $Registry -g $ResourceGroup --query loginServer -o tsv }
$acrUser = Invoke-Native "Read registry user" { az acr credential show -n $Registry -g $ResourceGroup --query username -o tsv }
$acrPass = Invoke-Native "Read registry password" { az acr credential show -n $Registry -g $ResourceGroup --query "passwords[0].value" -o tsv }

# database images: copied into the registry once (avoids Docker Hub pull limits at start-up)
$dbImages = @{
    "pgvector:pg16"             = "docker.io/pgvector/pgvector:pg16"
    "qdrant:v1.13.4"            = "docker.io/qdrant/qdrant:v1.13.4"
    "neo4j:5.26-community"      = "docker.io/library/neo4j:5.26-community"
}
foreach ($target in $dbImages.Keys) {
    $repo, $tag = $target.Split(":")
    $have = az acr repository show-tags -n $Registry --repository $repo -o tsv 2>$null
    if ($LASTEXITCODE -ne 0 -or -not ($have -contains $tag)) {
        Invoke-Native "Import $($dbImages[$target]) into the registry" {
            az acr import -n $Registry --source $dbImages[$target] --image $target --force -o none
        }
    }
}

# ---------------------------------------------------------------- build and push our two images
$version = Get-Date -Format "yyyyMMdd-HHmmss"
if ($SkipBuild) {
    $version = (az acr repository show-tags -n $Registry --repository mdm-backend --orderby time_desc --top 1 -o tsv)
    if (-not $version) { throw "-SkipBuild: no image in the registry yet; run without -SkipBuild first." }
    Write-Host "==> Using existing images, version $version" -ForegroundColor Cyan
} elseif ($LocalBuild) {
    Invoke-Native "Docker login to $loginServer" { $acrPass | docker login $loginServer -u $acrUser --password-stdin }
    Push-Location $root
    try {
        Invoke-Native "Build backend image" { docker build --platform linux/amd64 -f deploy/backend.Dockerfile -t "$loginServer/mdm-backend:$version" . }
        Invoke-Native "Build web image" { docker build --platform linux/amd64 -f deploy/web.Dockerfile -t "$loginServer/mdm-web:$version" . }
        Invoke-Native "Push backend image" { docker push "$loginServer/mdm-backend:$version" }
        Invoke-Native "Push web image" { docker push "$loginServer/mdm-web:$version" }
    } finally { Pop-Location }
} else {
    # Built inside Azure: no Docker Desktop needed, and no corporate proxy (Zscaler) between the build and npm/PyPI.
    Push-Location $root
    try {
        Invoke-Native "Build backend image in Azure (a few minutes)" { az acr build -r $Registry -g $ResourceGroup -f deploy/backend.Dockerfile -t "mdm-backend:$version" --platform linux/amd64 . }
        Invoke-Native "Build web image in Azure (a few minutes)" { az acr build -r $Registry -g $ResourceGroup -f deploy/web.Dockerfile -t "mdm-web:$version" --platform linux/amd64 . }
    } finally { Pop-Location }
}

# ---------------------------------------------------------------- logs and Container Apps environment
if (-not (Test-AzResource { az monitor log-analytics workspace show -g $ResourceGroup -n $Workspace -o none })) {
    Invoke-Native "Create Log Analytics workspace $Workspace" {
        az monitor log-analytics workspace create -g $ResourceGroup -n $Workspace -l $Location --retention-time 30 -o none
    }
}
if (-not (Test-AzResource { az containerapp env show -g $ResourceGroup -n $EnvName -o none })) {
    $wsId = Invoke-Native "Read workspace id" { az monitor log-analytics workspace show -g $ResourceGroup -n $Workspace --query customerId -o tsv }
    $wsKey = Invoke-Native "Read workspace key" { az monitor log-analytics workspace get-shared-keys -g $ResourceGroup -n $Workspace --query primarySharedKey -o tsv }
    Invoke-Native "Create Container Apps environment $EnvName (consumption only, a few minutes)" {
        az containerapp env create -g $ResourceGroup -n $EnvName -l $Location --enable-workload-profiles false `
            --logs-destination log-analytics --logs-workspace-id $wsId --logs-workspace-key $wsKey -o none
    }
}
$envId = Invoke-Native "Read environment id" { az containerapp env show -g $ResourceGroup -n $EnvName --query id -o tsv }

# ---------------------------------------------------------------- app definition
$pgPass = New-Secret
$neoPass = New-Secret
$secrets = [ordered]@{
    "acr-password"        = $acrPass
    "pg-password"         = $pgPass
    "pg-dsn"              = "postgresql://mdm:$pgPass@127.0.0.1:5432/mdm_copilot"
    "neo4j-auth"          = "neo4j/$neoPass"
    "neo4j-password"      = $neoPass
    "internal-token"      = New-Secret
    "scope-signing-key"   = New-Secret
    "session-signing-key" = New-Secret
}
# .env settings: names with KEY or PASSWORD become secrets, the rest plain values
$fromDotenv = "CHAT_API_KEY CHAT_ENDPOINT CHAT_API_VERSION CHAT_MODEL CHAT_MODEL_STRONG CHAT_REASONING_EFFORT " +
    "CHAT_PRICE_INPUT_PER_1M CHAT_PRICE_CACHED_PER_1M CHAT_PRICE_OUTPUT_PER_1M USD_INR AZURE_OPENAI_ENDPOINT " +
    "AZURE_OPENAI_API_KEY AZURE_OPENAI_API_VERSION AZURE_DEPLOYMENT_EMBED EMBED_DIMENSIONS OPENAI_API_KEY " +
    "OPENAI_EMBED_MODEL EMBED_BUDGET_USD DEMO_PASSWORD RAG_MIN_SCORE REMINDER_COOLDOWN_H ESCALATE_AFTER_DAYS " +
    "ACTION_TTL_S LOG_LEVEL"
$backendEnv = @(
    @{ name = "PG_DSN"; secretRef = "pg-dsn" },
    @{ name = "QDRANT_URL"; value = "http://127.0.0.1:6333" },
    @{ name = "NEO4J_URI"; value = "bolt://127.0.0.1:7687" },
    @{ name = "NEO4J_USER"; value = "neo4j" },
    @{ name = "NEO4J_PASSWORD"; secretRef = "neo4j-password" },
    @{ name = "INTERNAL_TOKEN"; secretRef = "internal-token" },
    @{ name = "SCOPE_SIGNING_KEY"; secretRef = "scope-signing-key" },
    @{ name = "RERANKER_ALLOW_DOWNLOAD"; value = "false" }
)
foreach ($k in $fromDotenv.Split(" ")) {
    if (-not $dotenv[$k]) { continue }
    if ($k -match "KEY|PASSWORD") {
        $s = $k.ToLower().Replace("_", "-")
        $secrets[$s] = $dotenv[$k]
        $backendEnv += @{ name = $k; secretRef = $s }
    } else {
        $backendEnv += @{ name = $k; value = $dotenv[$k] }
    }
}

function New-Probes([int]$Port, [int]$StartDelay, [int]$StartPeriod) {
    return @(
        @{ type = "Startup"; tcpSocket = @{ port = $Port }; initialDelaySeconds = $StartDelay; periodSeconds = $StartPeriod; failureThreshold = 10 },
        @{ type = "Readiness"; tcpSocket = @{ port = $Port }; periodSeconds = 10; failureThreshold = 3 },
        @{ type = "Liveness"; tcpSocket = @{ port = $Port }; periodSeconds = 30; failureThreshold = 5 }
    )
}

$app = [ordered]@{
    location   = $Location
    properties = [ordered]@{
        managedEnvironmentId = $envId
        configuration        = [ordered]@{
            activeRevisionsMode = "Single"
            ingress             = @{ external = $true; targetPort = 4200; transport = "auto"; allowInsecure = $false }
            registries          = @(@{ server = $loginServer; username = $acrUser; passwordSecretRef = "acr-password" })
            secrets             = @($secrets.Keys | ForEach-Object { @{ name = $_; value = $secrets[$_] } })
        }
        template             = [ordered]@{
            containers = @(
                [ordered]@{
                    name = "web"; image = "$loginServer/mdm-web:$version"
                    resources = @{ cpu = 0.25; memory = "0.5Gi" }
                    env = @(
                        @{ name = "BACKEND_URL"; value = "http://127.0.0.1:8200" },
                        @{ name = "INTERNAL_TOKEN"; secretRef = "internal-token" },
                        @{ name = "SCOPE_SIGNING_KEY"; secretRef = "scope-signing-key" },
                        @{ name = "SESSION_SIGNING_KEY"; secretRef = "session-signing-key" },
                        @{ name = "SESSION_TTL_HOURS"; value = "12" }
                    )
                    probes = New-Probes 4200 5 5
                },
                [ordered]@{
                    name = "backend"; image = "$loginServer/mdm-backend:$version"
                    resources = @{ cpu = 1.0; memory = "2Gi" }
                    env = $backendEnv
                    # waits for the databases, then seeds and indexes: allow up to 6 minutes
                    probes = New-Probes 8200 60 30
                },
                [ordered]@{
                    name = "postgres"; image = "$loginServer/pgvector:pg16"
                    resources = @{ cpu = 0.5; memory = "1Gi" }
                    env = @(
                        @{ name = "POSTGRES_USER"; value = "mdm" },
                        @{ name = "POSTGRES_PASSWORD"; secretRef = "pg-password" },
                        @{ name = "POSTGRES_DB"; value = "mdm_copilot" },
                        @{ name = "PGDATA"; value = "/var/lib/postgresql/data/pgdata" }
                    )
                    volumeMounts = @(@{ volumeName = "pgdata"; mountPath = "/var/lib/postgresql/data" })
                    probes = New-Probes 5432 5 5
                },
                [ordered]@{
                    name = "qdrant"; image = "$loginServer/qdrant:v1.13.4"
                    resources = @{ cpu = 0.5; memory = "1Gi" }
                    volumeMounts = @(@{ volumeName = "qdrant"; mountPath = "/qdrant/storage" })
                    probes = New-Probes 6333 5 5
                },
                [ordered]@{
                    name = "neo4j"; image = "$loginServer/neo4j:5.26-community"
                    resources = @{ cpu = 1.0; memory = "2Gi" }
                    env = @(
                        @{ name = "NEO4J_AUTH"; secretRef = "neo4j-auth" },
                        @{ name = "NEO4J_server_memory_heap_initial__size"; value = "512m" },
                        @{ name = "NEO4J_server_memory_heap_max__size"; value = "768m" },
                        @{ name = "NEO4J_server_memory_pagecache_size"; value = "256m" }
                    )
                    volumeMounts = @(@{ volumeName = "neo4j"; mountPath = "/data" })
                    probes = New-Probes 7687 20 10
                }
            )
            # one replica: the databases live inside it
            scale   = @{ minReplicas = 1; maxReplicas = 1 }
            volumes = @(
                @{ name = "pgdata"; storageType = "EmptyDir" },
                @{ name = "qdrant"; storageType = "EmptyDir" },
                @{ name = "neo4j"; storageType = "EmptyDir" }
            )
        }
    }
}

# JSON is valid YAML; the file holds secrets, so it is deleted right after use
$spec = Join-Path ([IO.Path]::GetTempPath()) "mdm-copilot-app-$version.yaml"
[IO.File]::WriteAllText($spec, ($app | ConvertTo-Json -Depth 30), (New-Object Text.UTF8Encoding $false))
try {
    if (Test-AzResource { az containerapp show -g $ResourceGroup -n $AppName -o none }) {
        Invoke-Native "Update Container App $AppName" { az containerapp update -g $ResourceGroup -n $AppName --yaml $spec -o none }
    } else {
        Invoke-Native "Create Container App $AppName" { az containerapp create -g $ResourceGroup -n $AppName --yaml $spec -o none }
    }
} finally {
    Remove-Item $spec -Force -ErrorAction SilentlyContinue
}

$fqdn = Invoke-Native "Read app address" { az containerapp show -g $ResourceGroup -n $AppName --query properties.configuration.ingress.fqdn -o tsv }
Write-Host ""
Write-Host "MDM Copilot is deploying at: https://$fqdn" -ForegroundColor Green
Write-Host "The first start takes about 3 to 5 minutes while the backend loads data. Follow it with:"
Write-Host "  az containerapp logs show -g $ResourceGroup -n $AppName --container backend --follow"
