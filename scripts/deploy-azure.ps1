<#
Phase 3 - Person 1: data pipeline and performance.
Creates/updates the resource group, storage, dataset upload, Cosmos DB (results cache),
Flex Consumption Function App, app settings, CORS and the Event Grid blob trigger,
then deploys, runs the pipeline once and tests the endpoints.

Run from the project root:
    powershell -ExecutionPolicy Bypass -File scripts\deploy-azure.ps1 -FrontendOrigin https://<your-static-web-app>.azurestaticapps.net
Re-running is safe: names are reused from azure-deployment.json.
#>
param(
    [string]$ResourceGroup = "diet-analysis-rg",
    [string]$Location = "westus2",
    [string]$CosmosLocation = "",
    [string]$Suffix = "",
    [string]$ContainerName = "diet-data",
    [string]$BlobName = "All_Diets.csv",
    [string]$PythonVersion = "3.11",
    [string]$FrontendOrigin = "",
    [switch]$SkipCosmos
)

$ErrorActionPreference = "Continue"
$ProjectRoot = Split-Path -Parent $PSScriptRoot
Set-Location $ProjectRoot
$StateFile = Join-Path $ProjectRoot "azure-deployment.json"
$DatasetPath = Join-Path $ProjectRoot "data\$BlobName"
$TriggerFunctionName = "on_dataset_changed"
$EventSubscriptionName = "diet-csv-changed"
$CosmosDatabase = "dietdb"
$CosmosContainer = "results"
if (-not $CosmosLocation) { $CosmosLocation = $Location }

function Step([string]$Message) { Write-Host "`n==> $Message" -ForegroundColor Cyan }
function Fail([string]$Message) { Write-Host "`nERROR: $Message" -ForegroundColor Red; exit 1 }
function Invoke-Az {
    $output = & az @args
    if ($LASTEXITCODE -ne 0) { Fail "Azure CLI command failed: az $($args[0..2] -join ' ')" }
    return $output
}

Step "Checking tools"
if (-not (Get-Command az -ErrorAction SilentlyContinue)) {
    Fail "Azure CLI not found. Install it: winget install -e --id Microsoft.AzureCLI (then reopen PowerShell)"
}
$HasFunc = [bool](Get-Command func -ErrorAction SilentlyContinue)
if (-not (Test-Path $DatasetPath)) { Fail "Dataset not found at $DatasetPath" }
Write-Host "Azure CLI found. Functions Core Tools: $(if ($HasFunc) { 'found' } else { 'not found - will deploy with zip' })"

$state = $null
if (Test-Path $StateFile) {
    $state = Get-Content $StateFile -Raw | ConvertFrom-Json
    if (-not $Suffix) { $Suffix = $state.suffix }
    if (-not $FrontendOrigin -and $state.frontendOrigin) { $FrontendOrigin = $state.frontendOrigin }
}
if (-not $Suffix) {
    $Suffix = -join ((97..122) + (48..57) | Get-Random -Count 6 | ForEach-Object { [char]$_ })
}
$FrontendOrigin = $FrontendOrigin.TrimEnd("/")
$StorageAccount = "dietdata$Suffix"
$FunctionApp = "diet-analysis-func-$Suffix"
$CosmosAccount = "diet-cosmos-$Suffix"

Step "Signing in to Azure"
az account show -o none 2>$null
if ($LASTEXITCODE -ne 0) {
    az login -o none
    if ($LASTEXITCODE -ne 0) { Fail "Azure sign-in failed" }
}
$subscription = Invoke-Az account show --query "{name:name, id:id}" -o json | Out-String | ConvertFrom-Json
Invoke-Az account set --subscription $subscription.id -o none
Write-Host "Subscription: $($subscription.name) ($($subscription.id))"

Step "Registering resource providers (first run can take a few minutes)"
foreach ($ns in "Microsoft.Web", "Microsoft.App", "Microsoft.Storage", "Microsoft.Insights", "Microsoft.OperationalInsights", "Microsoft.EventGrid", "Microsoft.DocumentDB") {
    Invoke-Az provider register --namespace $ns --wait -o none
    Write-Host "  $ns registered"
}

Step "Checking Flex Consumption support in $Location"
$flexRegions = Invoke-Az functionapp list-flexconsumption-locations --query "[].name" -o tsv
if ($flexRegions -notcontains $Location) {
    Fail "Region '$Location' does not support Flex Consumption. Re-run with -Location <region>. Supported: $($flexRegions -join ', ')"
}

Step "Creating resource group $ResourceGroup"
$existingRgLocation = az group show --name $ResourceGroup --query location -o tsv 2>$null
if ($LASTEXITCODE -eq 0 -and $existingRgLocation) {
    Write-Host "Already exists in $existingRgLocation"
}
else {
    Invoke-Az group create --name $ResourceGroup --location $Location -o none
}

Step "Creating storage account $StorageAccount"
az storage account show --name $StorageAccount --resource-group $ResourceGroup -o none 2>$null
if ($LASTEXITCODE -ne 0) {
    Invoke-Az storage account create --name $StorageAccount --resource-group $ResourceGroup `
        --location $Location --sku Standard_LRS --kind StorageV2 `
        --allow-blob-public-access false --min-tls-version TLS1_2 --https-only true -o none
}
else {
    Write-Host "Already exists"
}
$storageId = Invoke-Az storage account show --name $StorageAccount --resource-group $ResourceGroup --query id -o tsv
$accountKey = Invoke-Az storage account keys list --account-name $StorageAccount --resource-group $ResourceGroup --query "[0].value" -o tsv
$connectionString = Invoke-Az storage account show-connection-string --name $StorageAccount --resource-group $ResourceGroup --query connectionString -o tsv

Step "Creating blob container '$ContainerName'"
$env:AZURE_STORAGE_ACCOUNT = $StorageAccount
$env:AZURE_STORAGE_KEY = $accountKey
Invoke-Az storage container create --name $ContainerName -o none
$blobExists = Invoke-Az storage blob exists --container-name $ContainerName --name $BlobName --query exists -o tsv
if ($blobExists -ne "true") {
    Invoke-Az storage blob upload --container-name $ContainerName --name $BlobName --file $DatasetPath --overwrite -o none
    Write-Host "Uploaded $BlobName"
}
else {
    Write-Host "$BlobName already in storage (use scripts\demo-pipeline.ps1 to upload a new version)"
}
Remove-Item Env:AZURE_STORAGE_ACCOUNT, Env:AZURE_STORAGE_KEY

$cosmosConnection = ""
if (-not $SkipCosmos) {
    Step "Creating Cosmos DB account $CosmosAccount (serverless, results cache - first run takes 5-10 minutes)"
    az cosmosdb show --name $CosmosAccount --resource-group $ResourceGroup -o none 2>$null
    if ($LASTEXITCODE -ne 0) {
        Invoke-Az cosmosdb create --name $CosmosAccount --resource-group $ResourceGroup `
            --locations regionName=$CosmosLocation failoverPriority=0 isZoneRedundant=False `
            --capabilities EnableServerless --default-consistency-level Session -o none
    }
    else {
        Write-Host "Already exists"
    }
    az cosmosdb sql database show --account-name $CosmosAccount --resource-group $ResourceGroup --name $CosmosDatabase -o none 2>$null
    if ($LASTEXITCODE -ne 0) {
        Invoke-Az cosmosdb sql database create --account-name $CosmosAccount --resource-group $ResourceGroup --name $CosmosDatabase -o none
    }
    az cosmosdb sql container show --account-name $CosmosAccount --resource-group $ResourceGroup --database-name $CosmosDatabase --name $CosmosContainer -o none 2>$null
    if ($LASTEXITCODE -ne 0) {
        Invoke-Az cosmosdb sql container create --account-name $CosmosAccount --resource-group $ResourceGroup `
            --database-name $CosmosDatabase --name $CosmosContainer --partition-key-path "/id" -o none
    }
    $cosmosConnection = Invoke-Az cosmosdb keys list --name $CosmosAccount --resource-group $ResourceGroup `
        --type connection-strings --query "connectionStrings[0].connectionString" -o tsv
    Write-Host "Database '$CosmosDatabase', container '$CosmosContainer' ready"
}
else {
    Write-Host "`nSkipping Cosmos DB - results will be cached as JSON in blob storage" -ForegroundColor Yellow
}

Step "Creating Function App $FunctionApp (Flex Consumption, Python $PythonVersion)"
function Test-FunctionApp([int]$Tries = 1) {
    for ($i = 1; $i -le $Tries; $i++) {
        $names = az resource list --resource-group $ResourceGroup --resource-type Microsoft.Web/sites --query "[].name" -o tsv 2>$null
        if ($LASTEXITCODE -eq 0 -and (@($names) | ForEach-Object { "$_".Trim() }) -contains $FunctionApp) { return $true }
        if ($i -lt $Tries) { Start-Sleep -Seconds 15 }
    }
    return $false
}

if (Test-FunctionApp) {
    Write-Host "Already exists"
}
else {
    az functionapp create --name $FunctionApp --resource-group $ResourceGroup `
        --subscription $subscription.id --storage-account $StorageAccount `
        --flexconsumption-location $Location --runtime python --runtime-version $PythonVersion -o none

    if (-not (Test-FunctionApp -Tries 4)) {
        Write-Host "CLI create failed - creating with an ARM template instead" -ForegroundColor Yellow
        az deployment group create --resource-group $ResourceGroup --name "functionapp-$Suffix" `
            --template-file (Join-Path $PSScriptRoot "flex-functionapp.json") `
            --parameters functionAppName=$FunctionApp storageAccountName=$StorageAccount location=$Location pythonVersion=$PythonVersion `
            -o none
    }
    if (-not (Test-FunctionApp -Tries 4)) {
        Fail "Could not create the Function App. Create it in the portal (Flex Consumption, Python $PythonVersion, storage $StorageAccount, name $FunctionApp) and re-run."
    }
    Write-Host "Created"
}

Step "Setting app settings"
$settingsFile = Join-Path $env:TEMP "diet-app-settings-$Suffix.json"
$settings = @(
    @{ name = "BLOB_CONNECTION_STRING"; value = $connectionString; slotSetting = $false },
    @{ name = "BLOB_CONTAINER"; value = $ContainerName; slotSetting = $false },
    @{ name = "BLOB_NAME"; value = $BlobName; slotSetting = $false },
    @{ name = "BLOB_TRIGGER_SOURCE"; value = "EventGrid"; slotSetting = $false },
    @{ name = "CLEAN_BLOB_NAME"; value = "processed/cleaned_diets.csv"; slotSetting = $false },
    @{ name = "RESULTS_BLOB_PREFIX"; value = "processed/"; slotSetting = $false },
    @{ name = "RESULTS_CACHE_SECONDS"; value = "60"; slotSetting = $false },
    @{ name = "RECIPES_REVALIDATE_SECONDS"; value = "30"; slotSetting = $false },
    @{ name = "COSMOS_DATABASE"; value = $CosmosDatabase; slotSetting = $false },
    @{ name = "COSMOS_CONTAINER"; value = $CosmosContainer; slotSetting = $false }
)
if ($cosmosConnection) {
    $settings += @{ name = "COSMOS_CONNECTION_STRING"; value = $cosmosConnection; slotSetting = $false }
}
try {
    [System.IO.File]::WriteAllText($settingsFile, (ConvertTo-Json -InputObject $settings))
    Invoke-Az functionapp config appsettings set --name $FunctionApp --resource-group $ResourceGroup --settings "@$settingsFile" -o none
}
finally {
    Remove-Item $settingsFile -ErrorAction SilentlyContinue
}
if (-not $cosmosConnection) {
    az functionapp config appsettings delete --name $FunctionApp --resource-group $ResourceGroup --setting-names COSMOS_CONNECTION_STRING -o none 2>$null
}
Write-Host "Settings applied (results store: $(if ($cosmosConnection) { 'Cosmos DB' } else { 'blob JSON' }))"

Step "Configuring CORS"
$origins = @(Invoke-Az functionapp cors show --name $FunctionApp --resource-group $ResourceGroup --query "allowedOrigins" -o tsv)
if ($FrontendOrigin) {
    if ($origins -contains "*") {
        Invoke-Az functionapp cors remove --name $FunctionApp --resource-group $ResourceGroup --allowed-origins '*' -o none
    }
    $wanted = @($FrontendOrigin, "http://localhost:5500", "http://127.0.0.1:5500")
    $missing = $wanted | Where-Object { $origins -notcontains $_ }
    if ($missing) {
        Invoke-Az functionapp cors add --name $FunctionApp --resource-group $ResourceGroup --allowed-origins @missing -o none
    }
    Invoke-Az functionapp cors credentials --name $FunctionApp --resource-group $ResourceGroup --enable true -o none
    Write-Host "Allowed origins: $($wanted -join ', ') (credentials enabled for login cookies)"
}
else {
    if ($origins -notcontains "*") {
        Invoke-Az functionapp cors add --name $FunctionApp --resource-group $ResourceGroup --allowed-origins '*' -o none
    }
    Write-Host "Allowed origins: * (re-run with -FrontendOrigin <static web app URL> once login cookies are used)" -ForegroundColor Yellow
}

Step "Deploying the function code (remote build)"
$deployed = $false
if ($HasFunc) {
    for ($attempt = 1; $attempt -le 2 -and -not $deployed; $attempt++) {
        func azure functionapp publish $FunctionApp --python
        if ($LASTEXITCODE -eq 0) { $deployed = $true }
        elseif ($attempt -eq 1) { Write-Host "Publish failed, retrying in 45 seconds..."; Start-Sleep -Seconds 45 }
    }
}
if (-not $deployed) {
    Write-Host "Deploying with zip package instead"
    $zipPath = Join-Path $env:TEMP "diet-function-$Suffix.zip"
    Remove-Item $zipPath -ErrorAction SilentlyContinue
    Compress-Archive -Path function_app.py, auth_backend.py, pipeline.py, result_store.py, host.json, requirements.txt -DestinationPath $zipPath -ErrorAction Stop
    Invoke-Az functionapp deployment source config-zip --name $FunctionApp --resource-group $ResourceGroup `
        --src $zipPath --build-remote true -o none
    Remove-Item $zipPath -ErrorAction SilentlyContinue
}

$hostName = ""
for ($attempt = 1; $attempt -le 6 -and -not $hostName; $attempt++) {
    $hostName = az functionapp show --name $FunctionApp --resource-group $ResourceGroup `
        --query "defaultHostName || hostNames[0] || enabledHostNames[0] || properties.defaultHostName" -o tsv 2>$null
    if ($hostName) { $hostName = "$hostName".Trim() } else { Start-Sleep -Seconds 10 }
}
if (-not $hostName) { Fail "Could not read the Function App host name. Copy 'Default domain' from the portal and re-run." }
$ApiBase = "https://$hostName/api"

Step "Connecting the blob trigger to Event Grid (fires when $BlobName changes)"
$blobKey = ""
for ($attempt = 1; $attempt -le 12 -and -not $blobKey; $attempt++) {
    $blobKey = az functionapp keys list --name $FunctionApp --resource-group $ResourceGroup --query "systemKeys.blobs_extension" -o tsv 2>$null
    if (-not $blobKey) {
        if ($attempt -eq 1) { Invoke-WebRequest -Uri "$ApiBase/pipeline/status" -UseBasicParsing -TimeoutSec 60 -ErrorAction SilentlyContinue | Out-Null }
        Write-Host "  Waiting for the function host to create the blobs_extension key..."
        Start-Sleep -Seconds 15
    }
}
if (-not $blobKey) { Fail "blobs_extension key not found. Open the Function App in the portal once, then re-run." }
$webhook = "https://$hostName/runtime/webhooks/blobs?functionName=Host.Functions.$TriggerFunctionName&code=$blobKey"
az eventgrid event-subscription show --name $EventSubscriptionName --source-resource-id $storageId -o none 2>$null
if ($LASTEXITCODE -ne 0) {
    Invoke-Az eventgrid event-subscription create --name $EventSubscriptionName --source-resource-id $storageId `
        --endpoint $webhook --endpoint-type webhook `
        --included-event-types Microsoft.Storage.BlobCreated `
        --subject-begins-with "/blobServices/default/containers/$ContainerName/blobs/$BlobName" -o none
    Write-Host "Event subscription '$EventSubscriptionName' created"
}
else {
    Invoke-Az eventgrid event-subscription update --name $EventSubscriptionName --source-resource-id $storageId --endpoint $webhook -o none
    Write-Host "Event subscription '$EventSubscriptionName' updated"
}

Step "Running the pipeline once for the dataset already in storage"
$functionKey = Invoke-Az functionapp keys list --name $FunctionApp --resource-group $ResourceGroup --query "functionKeys.default" -o tsv
$run = $null
for ($attempt = 1; $attempt -le 6 -and -not $run; $attempt++) {
    try {
        $run = Invoke-RestMethod -Uri "$ApiBase/pipeline/run?code=$functionKey" -Method Post -TimeoutSec 180
    }
    catch {
        Write-Host "  Attempt $attempt failed ($($_.Exception.Message)). Waiting 20 seconds..."
        Start-Sleep -Seconds 20
    }
}
if (-not $run) { Fail "Pipeline run did not respond. Check Log stream in the portal, then re-run." }
if ($run.processed) {
    Write-Host "Processed run #$($run.run_number): $($run.cleaning.rows_clean) clean rows in $($run.total_ms) ms"
}
else {
    Write-Host "Already processed - dataset unchanged, nothing recalculated"
}

Step "Testing endpoints"
$dash = Invoke-RestMethod -Uri "$ApiBase/process-diet-data" -TimeoutSec 60
$recipes = Invoke-RestMethod -Uri "$ApiBase/recipes?q=chicken&diet=keto&page=1&pageSize=5" -TimeoutSec 60
Write-Host "process-diet-data: $($dash.metadata.diet_count) diets, served from $($dash.metadata.served_from) in $($dash.metadata.execution_time_ms) ms"
Write-Host "recipes:          $($recipes.totalItems) keto recipes match 'chicken' ($($recipes.totalPages) pages)"

[ordered]@{
    suffix          = $Suffix
    subscription    = $subscription.name
    resourceGroup   = $ResourceGroup
    location        = $Location
    storageAccount  = $StorageAccount
    blobContainer   = $ContainerName
    datasetBlob     = $BlobName
    cosmosAccount   = $(if ($cosmosConnection) { $CosmosAccount } else { $null })
    functionApp     = $FunctionApp
    functionUrl     = "$ApiBase/process-diet-data"
    apiBaseUrl      = $ApiBase
    frontendOrigin  = $(if ($FrontendOrigin) { $FrontendOrigin } else { $null })
    lastDeployedUtc = (Get-Date).ToUniversalTime().ToString("o")
} | ConvertTo-Json | Set-Content -Path $StateFile -Encoding ASCII

Write-Host "`n=========================================================" -ForegroundColor Green
Write-Host " API base URL (give this to Person 3): $ApiBase" -ForegroundColor Yellow
Write-Host "   GET  /process-diet-data   visualization results (cached)"
Write-Host "   GET  /recipes             ?q=&diet=&page=&pageSize=&sort=&order="
Write-Host "   GET  /diets               diet type list"
Write-Host "   GET  /pipeline/status     processing history (for the demo)"
Write-Host "=========================================================" -ForegroundColor Green
