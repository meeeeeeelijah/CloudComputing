<#
Presentation demo: upload a version of All_Diets.csv, wait for the blob trigger to process it once,
then show that repeat requests are served from the cache/database.

    powershell -ExecutionPolicy Bypass -File scripts\demo-pipeline.ps1 -Version 2
    powershell -ExecutionPolicy Bypass -File scripts\demo-pipeline.ps1 -Version 1
    powershell -ExecutionPolicy Bypass -File scripts\demo-pipeline.ps1 -Version 2 -Requests 5
#>
param(
    [ValidateSet("1", "2")][string]$Version = "2",
    [int]$Requests = 3,
    [int]$TimeoutSeconds = 180
)

$ErrorActionPreference = "Stop"
$ProjectRoot = Split-Path -Parent $PSScriptRoot
$state = Get-Content (Join-Path $ProjectRoot "azure-deployment.json") -Raw | ConvertFrom-Json
$api = $state.apiBaseUrl
$file = Join-Path $ProjectRoot $(if ($Version -eq "1") { "data\All_Diets.csv" } else { "data\All_Diets_v2.csv" })

$before = Invoke-RestMethod "$api/pipeline/status"
Write-Host "Processing runs so far: $($before.processing_count)  (skipped duplicates: $($before.skipped_count))" -ForegroundColor Cyan

Write-Host "`nUploading version $Version ($([math]::Round((Get-Item $file).Length / 1KB)) KB) as $($state.datasetBlob)..." -ForegroundColor Cyan
$key = az storage account keys list --account-name $state.storageAccount --resource-group $state.resourceGroup --query "[0].value" -o tsv
az storage blob upload --account-name $state.storageAccount --account-key $key --container-name $state.blobContainer `
    --name $state.datasetBlob --file $file --overwrite -o none
if ($LASTEXITCODE -ne 0) { throw "Upload failed" }

Write-Host "Waiting for the blob trigger" -NoNewline
$deadline = (Get-Date).AddSeconds($TimeoutSeconds)
do {
    Start-Sleep -Seconds 5
    Write-Host "." -NoNewline
    $now = Invoke-RestMethod "$api/pipeline/status"
} while ($now.processing_count -eq $before.processing_count -and $now.skipped_count -eq $before.skipped_count -and (Get-Date) -lt $deadline)
Write-Host ""

if ($now.processing_count -gt $before.processing_count) {
    $run = $now.runs[0]
    Write-Host "`nPipeline ran ONCE (run #$($run.run_number), trigger: $($run.trigger))" -ForegroundColor Green
    Write-Host "  Rows read: $($run.cleaning.rows_read)  clean: $($run.cleaning.rows_clean)  duplicates dropped: $($run.cleaning.rows_dropped_duplicates)  missing diet/name dropped: $($run.cleaning.rows_dropped_missing_diet_or_name)"
    Write-Host "  Values filled with column mean: $(($run.cleaning.numeric_values_filled_with_mean | ConvertTo-Json -Compress))"
    Write-Host "  Cleaning $($run.cleaning_ms) ms | calculation $($run.calculation_ms) ms | total $($run.total_ms) ms | results saved to $($run.results_store)"
} elseif ($now.skipped_count -gt $before.skipped_count) {
    Write-Host "`nTrigger fired but the content was identical - cleaning and calculation skipped" -ForegroundColor Yellow
} else {
    Write-Host "`nNo trigger seen within $TimeoutSeconds s. Check the Event Grid subscription and Log stream." -ForegroundColor Red
    exit 1
}

Write-Host "`nVisualization requests (no recalculation):" -ForegroundColor Cyan
for ($i = 1; $i -le $Requests; $i++) {
    $sw = [Diagnostics.Stopwatch]::StartNew()
    $r = Invoke-RestMethod "$api/process-diet-data"
    $sw.Stop()
    Write-Host ("  Request {0}: served from {1,-12} server {2,6} ms  round trip {3,5} ms  run #{4}  recipes {5}" -f `
        $i, $r.metadata.served_from, $r.metadata.execution_time_ms, $sw.ElapsedMilliseconds, $r.metadata.run_number, $r.metadata.total_recipes)
}

$after = Invoke-RestMethod "$api/pipeline/status"
Write-Host "`nProcessing runs now: $($after.processing_count) - unchanged by the requests above" -ForegroundColor Green
