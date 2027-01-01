[CmdletBinding()]
param(
    [string]$ResourceGroupName = "India-AI-Hiring",
    [string]$Location = "centralindia",
    [double]$MonthlyCostTargetUsd = 10,
    [switch]$Apply,
    [switch]$ConfirmAzureSqlFreeTier,
    [switch]$ReapplyBaseInfrastructure
)

$ErrorActionPreference = "Stop"

if (-not $Apply) {
    throw "No resources were created. Re-run with -Apply after reviewing the deployment."
}
if (-not $ConfirmAzureSqlFreeTier) {
    throw "Confirm Azure SQL free-tier eligibility and the ACR allowance before applying."
}
if ($MonthlyCostTargetUsd -gt 10 -or $MonthlyCostTargetUsd -le 0) {
    throw "The deployment cost target must be positive and no more than USD 10/month. This is not a hard Azure spending cap."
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
    $groupState = (& az group show `
        --name $ResourceGroupName `
        --query "properties.provisioningState" `
        --output tsv `
        --only-show-errors).Trim()
    if ($LASTEXITCODE -ne 0 -or $groupState -eq "Deleting") {
        throw "The pilot resource group is still being deleted or could not be inspected; refusing to deploy."
    }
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
    $knownResourceNames = @(
        "dellivery-api",
        "dellivery-ops",
        "dellivery-ndr-poller",
        "dellivery-reminders"
    )
    $unexpectedResources = @(
        @($existingResources) | Where-Object {
            $_.name -notlike "delliverypilot*" -and
            $_.name -notin $knownResourceNames -and
            $_.type -ne "Microsoft.Authorization/roleAssignments"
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

function New-FernetKey {
    $bytes = New-Object byte[] 32
    $generator = [System.Security.Cryptography.RandomNumberGenerator]::Create()
    try {
        $generator.GetBytes($bytes)
        return [Convert]::ToBase64String($bytes).Replace("+", "-").Replace("/", "_")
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

$sqlPasswordBytes = New-Object byte[] 36
$randomGenerator = [System.Security.Cryptography.RandomNumberGenerator]::Create()
try {
    $randomGenerator.GetBytes($sqlPasswordBytes)
    $sqlAdminPassword = [Convert]::ToBase64String($sqlPasswordBytes) + "aA1!"
}
finally {
    $randomGenerator.Dispose()
}

$parameterFile = Join-Path $env:TEMP ("dellivery-parameters-" + [guid]::NewGuid().ToString("N") + ".json")
$parameterJson = @{
    '$schema' = "https://schema.management.azure.com/schemas/2019-04-01/deploymentParameters.json#"
    contentVersion = "1.0.0.0"
    parameters = @{
        sqlAdminPassword = @{
            value = $sqlAdminPassword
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

    $baseDeploymentJson = & az deployment group show `
        --resource-group $ResourceGroupName `
        --name "dellivery-base" `
        --output json `
        --only-show-errors 2>$null
    $baseDeploymentExists = $LASTEXITCODE -eq 0 -and $baseDeploymentJson
    $baseDeployment = $null
    if ($baseDeploymentExists) {
        $baseDeployment = $baseDeploymentJson | ConvertFrom-Json
    }
    $applyBaseInfrastructure = (
        $ReapplyBaseInfrastructure -or
        -not $baseDeploymentExists -or
        $baseDeployment.properties.provisioningState -ne "Succeeded"
    )
    if ($applyBaseInfrastructure) {
        Write-Host "Applying base networking, registry, identity, Key Vault, and SQL infrastructure."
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
    }
    else {
        Write-Host "Reusing existing base infrastructure; code-only deployments skip SQL and networking updates."
    }
    $outputs = $baseDeployment.properties.outputs
    $registryName = $outputs.registryName.value
    $registryServer = $outputs.registryLoginServer.value
    $vaultName = $outputs.vaultName.value
    $keyVaultUri = (& az keyvault show `
        --name $vaultName `
        --resource-group $ResourceGroupName `
        --query properties.vaultUri `
        --output tsv `
        --only-show-errors).Trim().TrimEnd("/")
    if ($LASTEXITCODE -ne 0 -or -not $keyVaultUri) {
        throw "Could not resolve the recovered Key Vault's public-cloud URI."
    }
    $containerEnvironmentName = $outputs.containerEnvironmentName.value
    $identityId = $outputs.appIdentityId.value

    if ($applyBaseInfrastructure) {
        $databasePassword = [uri]::EscapeDataString($sqlAdminPassword)
        $databaseUrl = "mssql+mssqlpython://delliverysqladmin:$databasePassword@$($outputs.sqlServerHost.value):1433/dellivery?encrypt=yes"
        Set-KeyVaultSecretFromFile $vaultName "database-url" $databaseUrl
        $encryptionKey = Get-KeyVaultSecretValue $vaultName "tms-key-encryption-key"
        if (-not $encryptionKey) {
            $encryptionKey = New-FernetKey
            Set-KeyVaultSecretFromFile $vaultName "tms-key-encryption-key" $encryptionKey
        }
        Set-KeyVaultSecretFromFile $vaultName "chat-link-signing-key" (New-RandomSecret)
        Set-KeyVaultSecretFromFile $vaultName "ops-username" "pilot-ops"
        $opsPassword = New-RandomSecret
        Set-KeyVaultSecretFromFile $vaultName "ops-password" $opsPassword
        Set-KeyVaultSecretFromFile $vaultName "reflex-secret-key" (New-RandomSecret)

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
    }
    else {
        $databaseUrl = Get-KeyVaultSecretValue $vaultName "database-url"
        $opsPassword = Get-KeyVaultSecretValue $vaultName "ops-password"
        $tmsApiKey = Get-KeyVaultSecretValue $vaultName "tms-api-key"
        if (-not $databaseUrl -or -not $opsPassword -or -not $tmsApiKey) {
            throw "Existing database, operations, or TMS secrets are missing; reapply base infrastructure after restoring them."
        }
    }

    $groqApiKey = Get-KeyVaultSecretValue $vaultName "groq-api-key"
    if (-not $groqApiKey) {
        throw "The Key Vault secret 'groq-api-key' is missing; configure it before deploying the live demo."
    }

    Write-Host "Building API image in Azure Container Registry..."
    & az acr build `
        --registry $registryName `
        --image "dellivery-api:$imageTag" `
        --file "Dockerfile" `
        --no-logs `
        --no-format `
        --output none `
        --only-show-errors `
        $repositoryRoot
    if ($LASTEXITCODE -ne 0) {
        throw "ACR cloud build failed. Review the registry task before retrying."
    }
    Write-Host "API image build completed."
    $apiTag = (& az acr repository show-tags `
        --name $registryName `
        --repository "dellivery-api" `
        --query "[?@=='$imageTag'] | [0]" `
        --output tsv `
        --only-show-errors).Trim()
    if ($LASTEXITCODE -ne 0 -or $apiTag -ne $imageTag) {
        throw "ACR API image tag '$imageTag' was not published."
    }
    Write-Host "Building operations frontend image in Azure Container Registry..."
    & az acr build `
        --registry $registryName `
        --image "dellivery-ops:$imageTag" `
        --file "Dockerfile.frontend" `
        --no-logs `
        --no-format `
        --output none `
        --only-show-errors `
        $repositoryRoot
    if ($LASTEXITCODE -ne 0) {
        throw "Reflex frontend ACR cloud build failed."
    }
    Write-Host "Operations frontend image build completed."
    $opsTag = (& az acr repository show-tags `
        --name $registryName `
        --repository "dellivery-ops" `
        --query "[?@=='$imageTag'] | [0]" `
        --output tsv `
        --only-show-errors).Trim()
    if ($LASTEXITCODE -ne 0 -or $opsTag -ne $imageTag) {
        throw "ACR Reflex image tag '$imageTag' was not published."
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

    Write-Host "Checking and applying Container Apps and scheduled job changes..."
    & az deployment group what-if `
        --resource-group $ResourceGroupName `
        --template-file (Join-Path $repositoryRoot "infra\app.bicep") `
        --parameters `
            "registryServer=$registryServer" `
            "imageTag=$imageTag" `
            "containerEnvironmentId=$environmentId" `
            "appIdentityId=$identityId" `
            "keyVaultUri=$keyVaultUri" `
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
        "keyVaultUri=$keyVaultUri",
        "--output", "json",
        "--only-show-errors"
    )

    $fqdn = $appDeployment.properties.outputs.appFqdn.value
    $opsFqdn = $appDeployment.properties.outputs.opsFrontendFqdn.value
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
    if (-not $opsFqdn) {
        $opsFqdn = (& az containerapp show `
            --resource-group $ResourceGroupName `
            --name dellivery-ops `
            --query properties.configuration.ingress.fqdn `
            --output tsv `
            --only-show-errors).Trim()
    }
    if ($LASTEXITCODE -ne 0 -or -not $opsFqdn) {
        throw "Reflex operations app hostname could not be resolved."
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

    $opsReady = $false
    for ($attempt = 0; $attempt -lt 12; $attempt++) {
        try {
            $opsPage = Invoke-WebRequest -Uri "https://$opsFqdn/" -TimeoutSec 30
            if ($opsPage.StatusCode -eq 200) {
                $opsReady = $true
                break
            }
        }
        catch {
            Start-Sleep -Seconds 10
        }
    }
    if (-not $opsReady) {
        throw "Reflex operations frontend did not return HTTP 200: https://$opsFqdn/"
    }
    $basicBytes = [System.Text.Encoding]::UTF8.GetBytes("pilot-ops:$opsPassword")
    $basicHeader = [Convert]::ToBase64String($basicBytes)
    $metrics = Invoke-RestMethod `
        -Uri "https://$fqdn/ops/metrics" `
        -Headers @{ Authorization = "Basic $basicHeader" } `
        -TimeoutSec 120
    if ($null -eq $metrics.total_conversations) {
        throw "Ops authentication succeeded but the metrics response was incomplete."
    }

    Write-Output "API and customer chat healthy: https://$fqdn"
    Write-Output "Reflex operations console: https://$opsFqdn"
    Write-Output "Ops username: pilot-ops"
    Write-Output "Retrieve the generated Ops password with: az keyvault secret show --vault-name $vaultName --name ops-password --query value --output tsv"
    Write-Output "Evaluation hooks are enabled. Poller and reminder jobs run every 30 minutes and skip database access outside 8 AM-9 PM IST."
    Write-Output "The reminder is recorded in the chat only; no WhatsApp/SMS provider is configured."
    Write-Output "Azure cost budgets are alerts, not hard spending caps. Re-check free-tier expiry before it ends."
}
finally {
    if (Test-Path -LiteralPath $parameterFile) {
        Remove-Item -LiteralPath $parameterFile -Force
    }
}
