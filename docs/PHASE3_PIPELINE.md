# Phase 3 - Member 1: Data pipeline and performance

## How it works

```text
All_Diets.csv uploaded/changed in blob storage (diet-data/All_Diets.csv)
        │  Event Grid (BlobCreated)
        ▼
on_dataset_changed  (blob trigger)
        │  1. SHA-256 of the file - identical content is skipped
        │  2. Clean data -> diet-data/processed/cleaned_diets.csv
        │  3. Calculate all visualization results
        ▼
Cosmos DB (serverless)  dietdb / results
        ├── visualization-results   averages, counts, cuisines, top recipes, ratios
        └── pipeline-status         run history, processing_count, skipped_count

GET /api/process-diet-data  -> in-memory cache (60 s) -> Cosmos point read (no recalculation)
GET /api/recipes            -> cleaned CSV held in memory, revalidated by blob ETag every 30 s
```

Cleaning and calculation run once per dataset version. Every later dashboard request is a cache hit or a single database read.

### Cleaning steps
- Column names matched flexibly (`Protein(g)`, `Protein (g)`, ...)
- Text trimmed; diet and cuisine lower-cased; blank cuisine becomes `unknown`
- Protein/carbs/fat converted to numbers; blank, invalid or negative values filled with the column mean
- Rows without a diet type or recipe name removed
- Duplicate recipes (same diet, name, cuisine and macros) removed
- Protein:carbs and carbs:fat ratios added (empty when dividing by zero)

## API (for Member 3)

Base URL: `apiBaseUrl` in `azure-deployment.json`, e.g. `https://diet-analysis-func-6q470d.azurewebsites.net/api`

| Method | Route | Purpose |
|---|---|---|
| GET | `/process-diet-data` | Visualization results (same `results` shape as Phase 2, plus `insights`) |
| GET | `/recipes` | Filter, keyword search and pagination |
| GET | `/diets` | List of diet types for the filter dropdown |
| GET | `/pipeline/status` | Processing history for the demo |
| POST | `/pipeline/run?code=<function key>` | Manual run (`&force=true` to reprocess identical content) |

### `GET /process-diet-data`
```json
{
  "results": { "keto": { "average_protein_g": 101.42, "average_carbs_g": 58.32, "average_fat_g": 153.07, "recipe_count": 1496 } },
  "insights": {
    "highest_protein_diet": { "diet_type": "mediterranean", "average_protein_g": 101.95 },
    "most_common_cuisine_by_diet": { "keto": "american" },
    "cuisine_counts_by_diet": { "keto": { "american": 654, "italian": 233 } },
    "top_protein_recipes_by_diet": { "keto": [ { "name": "...", "cuisine_type": "american", "protein_g": 235.37, "carbs_g": 21.22, "fat_g": 126.31 } ] },
    "average_ratios_by_diet": { "keto": { "average_protein_to_carbs": 4.042, "average_carbs_to_fat": 1.324 } },
    "total_recipes": 7693,
    "diet_types": ["dash", "keto", "mediterranean", "paleo", "vegan"]
  },
  "metadata": { "served_from": "memory-cache | cosmos | blob", "execution_time_ms": 0.1, "processed_at_utc": "...", "run_number": 2, "total_recipes": 7693 }
}
```

### `GET /recipes`
| Param | Default | Notes |
|---|---|---|
| `q` | empty | Keywords, case-insensitive; every word must match the recipe name, cuisine or diet |
| `diet` | `all` | Exact diet type |
| `page` | 1 | Pages past the end return the last page |
| `pageSize` | 10 | 1-100 |
| `sort` | `name` | `name`, `protein`, `carbs`, `fat` |
| `order` | `asc` | `asc` or `desc` |

```json
{
  "items": [ { "id": 4063, "name": "Air Fryer Keto Low Carb Fried Chicken Recipe", "diet_type": "keto", "cuisine_type": "american",
               "protein_g": 235.37, "carbs_g": 21.22, "fat_g": 126.31,
               "description": "American cuisine - 235.37g protein, 21.22g carbs, 126.31g fat" } ],
  "page": 1, "pageSize": 10, "totalItems": 224, "totalPages": 23,
  "query": { "q": "chicken", "diet": "keto", "sort": "name", "order": "asc" },
  "metadata": { "served_from": "memory-cache", "execution_time_ms": 2.2 }
}
```
Invalid parameters return `400 {"error": "..."}`. Before the first pipeline run, data routes return `503`.

## Deploy

```powershell
powershell -ExecutionPolicy Bypass -File scripts\deploy-azure.ps1 -FrontendOrigin https://<static-web-app>.azurestaticapps.net
```
Adds to the Phase 2 setup: Cosmos DB serverless account, the Event Grid subscription that drives the blob trigger, new app settings, CORS for the dashboard origin with credentials (needed because the frontend sends cookies), and one initial pipeline run. `-SkipCosmos` stores results as JSON in blob storage instead. If Cosmos is unavailable in the region, add `-CosmosLocation westus3` (or another region).

## Presentation demo (rubric section 4a)

`data/All_Diets_v2.csv` is the second version: 300 paleo recipes removed, protein raised 50% on 200 vegan recipes, and 5 new rows (one missing protein, one invalid fat value and one missing diet - to show cleaning).

```powershell
powershell -ExecutionPolicy Bypass -File scripts\demo-pipeline.ps1 -Version 2   # processes once, then cached requests
powershell -ExecutionPolicy Bypass -File scripts\demo-pipeline.ps1 -Version 2   # same content - skipped
powershell -ExecutionPolicy Bypass -File scripts\demo-pipeline.ps1 -Version 1   # back to the original
```
Also show: Function App > Log stream (`Pipeline run ... started/finished`), the Cosmos DB Data Explorer (`visualization-results`, `pipeline-status`), and the paleo bar shrinking on the dashboard after version 2.

## Local development

Copy `local.settings.example.json` to `local.settings.json`, start Azurite, then `func start`. Locally the trigger uses `LogsAndContainerScan` (Event Grid needs a public URL). Leave `COSMOS_CONNECTION_STRING` blank to store results in Azurite.

Tests: `pytest`

## Notes for the team
- **Member 2:** the Cosmos DB account (`diet-cosmos-<suffix>`) is encrypted at rest by default; you can add a `users` container in `dietdb` for profiles. Auth cookies sent across origins need `SameSite=None; Secure`.
- **Member 3:** `app.js` already matches these contracts. `/recipes` also supports `sort`/`order`, and `insights` has extra chart data if you want more visualizations.
