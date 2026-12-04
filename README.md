## Current project status

Tasks 1–3 are implemented. Task 4 covers the GitHub Actions CI/CD pipeline, and Task 5 covers enhancement research and implementation. These will be documented when completed.

## Requirements

### Task 1 and Task 2

- Python 3.9 or later
- Docker Desktop
- Docker Compose
- pandas
- Matplotlib
- Seaborn

The Dockerfile installs the Python packages required to run the data analysis application.

### Task 3

- Azure Functions Core Tools
- Azurite
- Azure Storage Blob SDK
- Azure Functions Python library

Azure and serverless dependencies are listed in `requirements.txt`.

## Project structure

```text
.
├── data/
│   └── All_Diets.csv
├── outputs/
│   ├── CSV analysis results
│   └── PNG visualizations
├── serverless/
│   ├── upload_data.py
│   └── database/
│       └── diet_results.json
├── data_analysis.py
├── function_app.py
├── Dockerfile
├── compose.yml
├── host.json
├── requirements.txt
├── README.md
└── .gitignore

## Phase 2 - Azure backend

Deploy everything to Azure (resource group, storage, dataset upload, Function App, settings, CORS, code):

```powershell
powershell -ExecutionPolicy Bypass -File scripts\deploy-azure.ps1
```

The deployed function URL is saved to `azure-deployment.json`. Setup details: `docs/AZURE_BACKEND.md`.

## Phase 3 - Data pipeline and caching (Member 1)

All_Diets.csv changes fire an Event Grid blob trigger that cleans the data once, saves `processed/cleaned_diets.csv`, and stores every visualization result in Cosmos DB. Dashboard requests read the stored results; `/api/recipes` provides diet filtering, keyword search and pagination.

```powershell
powershell -ExecutionPolicy Bypass -File scripts\deploy-azure.ps1 -FrontendOrigin https://<static-web-app>.azurestaticapps.net
powershell -ExecutionPolicy Bypass -File scripts\demo-pipeline.ps1 -Version 2
```

API reference, cleaning steps and demo script: `docs/PHASE3_PIPELINE.md`.

