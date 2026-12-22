[CmdletBinding()]
param(
    [string]$ResourceGroupName = "India-AI-Hiring",
    [string]$Location = "centralindia",
    [double]$MonthlyCeilingUsd = 10,
    [switch]$Apply,
    [switch]$ConfirmStudentFreeTiers
)

$ErrorActionPreference = "Stop"

if (-not $Apply) {
    throw "No resources were created. Re-run with -Apply after reviewing the deployment."
}
if (-not $ConfirmStudentFreeTiers) {
    throw "Confirm the PostgreSQL and ACR free allowances in Azure before applying."
}
if ($MonthlyCeilingUsd -gt 10 -or $MonthlyCeilingUsd -le 0) {
    throw "This cost-optimized deployment is approved only for a positive ceiling up to USD 10/month."
}

$account = (& az account show --query "{name:name,state:state}" --output json | ConvertFrom-Json)
if ($LASTEXITCODE -ne 0 -or $account.name -ne "Azure for Students" -or $account.state -ne "Enabled") {
    throw "The active Azure subscription is not the enabled Azure for Students subscription."
}

$groupExists = (& az group exists --name $ResourceGroupName).Trim()
if ($LASTEXITCODE -ne 0) {
    throw "Could not check the target resource group."
}
if ($groupExists -eq "true") {
    $groupProject = (& az group show `
        --name $ResourceGroupName `
        --query "tags.project" `
        --output tsv `
        --only-show-errors).Trim()
    if ($LASTEXITCODE -ne 0 -or $groupProject -ne "dellivery-ndr-pilot") {
        throw "Resource group '$ResourceGroupName' exists but is not tagged for this pilot."
    }
    $existingResources = (& az resource list `
        --resource-group $ResourceGroupName `
        --query "[].{name:name,type:type}" `
        --output json `
        --only-show-errors | ConvertFrom-Json)
    $unexpectedResources = @(
        @($existingResources) | Where-Object {
            $_.type -eq "Microsoft.DBforPostgreSQL/flexibleServers" -or
            (
                $_.name -notlike "delliverypilot*" -and
                $_.name -ne "private.postgres.database.azure.com" -and
                $_.name -notlike "private.postgres.database.azure.com/*"
            )
        }
    )
    if (
        $LASTEXITCODE -ne 0 -or
        $unexpectedResources.Count -gt 0
    ) {
        throw "The dedicated resource group contains unrelated resources or a database; refusing to overwrite it."
    }
}

$repositoryRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$imageTag = (& git -C $repositoryRoot rev-parse --short HEAD).Trim()
if ($LASTEXITCODE -ne 0 -or -not $imageTag) {
    throw "Run this deployment from a Git checkout with a committed source revision."
}

function New-RandomSecret {
    param([int]$ByteCount = 48)
    $bytes = New-Object byte[] $ByteCount
    $generator = [System.Security.Cryptography.RandomNumberGenerator]::Create()
    try {
        $generator.GetBytes($bytes)
        return [Convert]::ToBase64String($bytes).TrimEnd("=")
    }
    finally {
        $generator.Dispose()
    }
}

function Invoke-AzJson {
    param([string[]]$Arguments)
    $output = & az @Arguments
    if ($LASTEXITCODE -ne 0) {
        throw "Azure CLI command failed. Review the preceding non-secret CLI error output."
    }
    return ($output | ConvertFrom-Json)
}

function Set-KeyVaultSecretFromFile {
    param(
        [string]$VaultName,
        [string]$SecretName,
        [string]$SecretValue
    )
    if ([string]::IsNullOrWhiteSpace($SecretValue)) {
        throw "Refusing to store an empty Key Vault secret."
    }
    $secretFile = Join-Path $env:TEMP ("dellivery-secret-" + [guid]::NewGuid().ToString("N"))
    try {
        [System.IO.File]::WriteAllText(
            $secretFile,
            $SecretValue,
            (New-Object System.Text.UTF8Encoding($false))
        )
        & az keyvault secret set `
            --vault-name $VaultName `
            --name $SecretName `
            --file $secretFile `
            --output none `
            --only-show-errors
        if ($LASTEXITCODE -ne 0) {
            throw "Could not store secret '$SecretName' in Key Vault."
        }
    }
    finally {
        if (Test-Path -LiteralPath $secretFile) {
            Remove-Item -LiteralPath $secretFile -Force
        }
    }
}

function Get-KeyVaultSecretValue {
    param([string]$VaultName, [string]$SecretName)
    $value = & az keyvault secret show `
        --vault-name $VaultName `
        --name $SecretName `
        --query value `
        --output tsv `
        --only-show-errors 2>$null
    if ($LASTEXITCODE -ne 0 -or -not $value) {
        return $null
    }
    return ($value | Out-String).Trim()
}

$postgresPasswordBytes = New-Object byte[] 36
$randomGenerator = [System.Security.Cryptography.RandomNumberGenerator]::Create()
try {
    $randomGenerator.GetBytes($postgresPasswordBytes)
    $postgresAdminPassword = [Convert]::ToBase64String($postgresPasswordBytes) + "aA1!"
}
finally {
    $randomGenerator.Dispose()
}

$parameterFile = Join-Path $env:TEMP ("dellivery-parameters-" + [guid]::NewGuid().ToString("N") + ".json")
$parameterJson = @{
    '$schema' = "https://schema.management.azure.com/schemas/2019-04-01/deploymentParameters.json#"
    contentVersion = "1.0.0.0"
    parameters = @{
        postgresAdminPassword = @{
            value = $postgresAdminPassword
        }
    }
} | ConvertTo-Json -Depth 6
[System.IO.File]::WriteAllText(
    $parameterFile,
    $parameterJson,
    (New-Object System.Text.UTF8Encoding($false))
)

try {
    if ($groupExists -ne "true") {
        & az group create `
            --name $ResourceGroupName `
            --location $Location `
            --tags project=dellivery-ndr-pilot studentFreeTier=confirmed `
            --output none `
            --only-show-errors
        if ($LASTEXITCODE -ne 0) {
            throw "Could not create the dedicated resource group."
        }
    }

    & az deployment group what-if `
        --resource-group $ResourceGroupName `
        --template-file (Join-Path $repositoryRoot "infra\main.bicep") `
        --parameters "@$parameterFile" `
        --only-show-errors
    if ($LASTEXITCODE -ne 0) {
        throw "Base infrastructure what-if failed. No billable infrastructure was deployed."
    }

    $baseDeployment = Invoke-AzJson @(
        "deployment", "group", "create",
        "--resource-group", $ResourceGroupName,
        "--name", "dellivery-base",
        "--template-file", (Join-Path $repositoryRoot "infra\main.bicep"),
        "--parameters", "@$parameterFile",
        "--output", "json",
        "--only-show-errors"
    )
    $outputs = $baseDeployment.properties.outputs
    $registryName = $outputs.registryName.value
    $registryServer = $outputs.registryLoginServer.value
    $vaultName = $outputs.vaultName.value
    $postgresName = $outputs.postgresName.value
    $containerEnvironmentName = $outputs.containerEnvironmentName.value
    $identityId = $outputs.appIdentityId.value

    & az postgres flexible-server db show `
        --resource-group $ResourceGroupName `
        --server-name $postgresName `
        --database-name dellivery `
        --output none `
        --only-show-errors 2>$null
    if ($LASTEXITCODE -ne 0) {
        & az postgres flexible-server db create `
            --resource-group $ResourceGroupName `
            --server-name $postgresName `
            --database-name dellivery `
            --output none `
            --only-show-errors
        if ($LASTEXITCODE -ne 0) {
            throw "Could not create the workflow database."
        }
    }

    $databasePassword = [uri]::EscapeDataString($postgresAdminPassword)
    $databaseUrl = "postgresql+psycopg2://delliveryadmin:$databasePassword@$($outputs.postgresHost.value):5432/dellivery?sslmode=require"
    Set-KeyVaultSecretFromFile $vaultName "database-url" $databaseUrl
    $encryptionKey = (& python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode('ascii'))" | Out-String).Trim()
    if ($LASTEXITCODE -ne 0) {
        throw "Could not generate the TMS credential-encryption key."
    }
    Set-KeyVaultSecretFromFile $vaultName "tms-key-encryption-key" $encryptionKey
    Set-KeyVaultSecretFromFile $vaultName "chat-link-signing-key" (New-RandomSecret)
    Set-KeyVaultSecretFromFile $vaultName "ops-username" "pilot-ops"
    $opsPassword = New-RandomSecret
    Set-KeyVaultSecretFromFile $vaultName "ops-password" $opsPassword

    $tmsApiKey = Get-KeyVaultSecretValue $vaultName "tms-api-key"
    if (-not $tmsApiKey) {
        $tenantResponse = Invoke-RestMethod `
            -Uri "https://d2fx6o52qv8n2b.cloudfront.net/v1/sandbox/tenants" `
            -Method Post `
            -ContentType "application/json" `
            -Body (@{ name = "India AI Hiring Pilot" } | ConvertTo-Json -Compress)
        $tmsApiKey = $tenantResponse.api_key
        if (-not $tmsApiKey) {
            throw "Sandbox tenant creation did not return an API key."
        }
        Set-KeyVaultSecretFromFile $vaultName "tms-api-key" $tmsApiKey
    }

    Start-Sleep -Seconds 45

    & az acr build `
        --registry $registryName `
        --image "dellivery-api:$imageTag" `
        --file "Dockerfile" `
        $repositoryRoot
    if ($LASTEXITCODE -ne 0) {
        throw "ACR cloud build failed. Review the registry task before retrying."
    }

    $environmentId = (& az containerapp env show `
        --resource-group $ResourceGroupName `
        --name $containerEnvironmentName `
        --query id `
        --output tsv `
        --only-show-errors).Trim()
    if ($LASTEXITCODE -ne 0 -or -not $environmentId) {
        throw "Could not resolve the Container Apps environment resource ID."
    }

    & az deployment group what-if `
        --resource-group $ResourceGroupName `
        --template-file (Join-Path $repositoryRoot "infra\app.bicep") `
        --parameters `
            "registryServer=$registryServer" `
            "imageTag=$imageTag" `
            "containerEnvironmentId=$environmentId" `
            "appIdentityId=$identityId" `
            "vaultName=$vaultName" `
        --only-show-errors
    if ($LASTEXITCODE -ne 0) {
        throw "App deployment what-if failed."
    }

    $appDeployment = Invoke-AzJson @(
        "deployment", "group", "create",
        "--resource-group", $ResourceGroupName,
        "--name", "dellivery-app",
        "--template-file", (Join-Path $repositoryRoot "infra\app.bicep"),
        "--parameters",
        "registryServer=$registryServer",
        "imageTag=$imageTag",
        "containerEnvironmentId=$environmentId",
        "appIdentityId=$identityId",
        "vaultName=$vaultName",
        "--output", "json",
        "--only-show-errors"
    )

    $fqdn = $appDeployment.properties.outputs.appFqdn.value
    if (-not $fqdn) {
        $fqdn = (& az containerapp show `
            --resource-group $ResourceGroupName `
            --name dellivery-api `
            --query properties.configuration.ingress.fqdn `
            --output tsv `
            --only-show-errors).Trim()
    }
    if ($LASTEXITCODE -ne 0 -or -not $fqdn) {
        throw "Container App deployed but its public hostname could not be resolved."
    }

    & az containerapp update `
        --resource-group $ResourceGroupName `
        --name dellivery-api `
        --set-env-vars "PUBLIC_BASE_URL=https://$fqdn" `
        --output none `
        --only-show-errors
    if ($LASTEXITCODE -ne 0) {
        throw "Could not configure the public customer-chat base URL."
    }

    $healthUri = "https://$fqdn/healthz"
    $healthy = $false
    for ($attempt = 0; $attempt -lt 12; $attempt++) {
        try {
            $health = Invoke-RestMethod -Uri $healthUri -TimeoutSec 15
            if ($health.status -eq "ok") {
                $healthy = $true
                break
            }
        }
        catch {
            Start-Sleep -Seconds 10
        }
    }
    if (-not $healthy) {
        throw "Deployment completed but the health endpoint did not become ready: $healthUri"
    }

    $unauthorized = $false
    try {
        Invoke-WebRequest -Uri "https://$fqdn/ops" -TimeoutSec 15 | Out-Null
    }
    catch {
        $statusCode = 0
        if ($_.Exception.Response) {
            $statusCode = [int]$_.Exception.Response.StatusCode
        }
        $unauthorized = $statusCode -eq 401
    }
    if (-not $unauthorized) {
        throw "Ops authentication did not fail closed for an unauthenticated request."
    }
    $basicBytes = [System.Text.Encoding]::UTF8.GetBytes("pilot-ops:$opsPassword")
    $basicHeader = [Convert]::ToBase64String($basicBytes)
    $metrics = Invoke-RestMethod `
        -Uri "https://$fqdn/ops/metrics" `
        -Headers @{ Authorization = "Basic $basicHeader" } `
        -TimeoutSec 15
    if ($null -eq $metrics.total_conversations) {
        throw "Ops authentication succeeded but the metrics response was incomplete."
    }

    Write-Output "Deployment healthy: https://$fqdn"
    Write-Output "Ops username: pilot-ops"
    Write-Output "Retrieve the generated Ops password with: az keyvault secret show --vault-name $vaultName --name ops-password --query value --output tsv"
    Write-Output "Evaluation hooks are enabled. Scheduled NDR polling and reminder jobs run every five minutes."
    Write-Output "The reminder is recorded in the chat only; no WhatsApp/SMS provider is configured."
    Write-Output "Azure cost budgets are alerts, not hard spending caps. Re-check free-tier expiry before it ends."
}
finally {
    if (Test-Path -LiteralPath $parameterFile) {
        Remove-Item -LiteralPath $parameterFile -Force
    }
}
