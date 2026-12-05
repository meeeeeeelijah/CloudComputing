import json
import logging
import os
import threading
import time
import uuid
from datetime import datetime, timezone

import azure.functions as func

import auth_backend as auth
import pipeline
import result_store as store

app = func.FunctionApp()

# Flex Consumption only supports Event Grid blob triggers; Azurite/local dev uses container scanning.
TRIGGER_SOURCE = (
    func.BlobSource.LOGS_AND_CONTAINER_SCAN
    if os.environ.get("BLOB_TRIGGER_SOURCE", "EventGrid").lower() == "logsandcontainerscan"
    else func.BlobSource.EVENT_GRID
)
RESULTS_CACHE_SECONDS = int(os.environ.get("RESULTS_CACHE_SECONDS", "60"))
RECIPES_REVALIDATE_SECONDS = int(os.environ.get("RECIPES_REVALIDATE_SECONDS", "30"))
MAX_RUN_HISTORY = 20

_lock = threading.Lock()
_results_cache = {"doc": None, "loaded_at": 0.0}
_recipes_cache = {"rows": None, "etag": None, "checked_at": 0.0}


def now_utc():
    return datetime.now(timezone.utc).isoformat()


def json_response(body, status_code=200, cache_seconds=0):
    headers = {
        "Cache-Control": (
            f"private, max-age={cache_seconds}" if cache_seconds else "no-store"
        )
    }
    return func.HttpResponse(
        json.dumps(body),
        status_code=status_code,
        mimetype="application/json",
        headers=headers,
    )


def elapsed_ms(start):
    return round((time.perf_counter() - start) * 1000, 2)


def clear_caches():
    with _lock:
        _results_cache.update(doc=None, loaded_at=0.0)
        _recipes_cache.update(rows=None, etag=None, checked_at=0.0)


def require_login(req):
    try:
        if auth.current_user(req):
            return None
        return json_response({"error": "Authentication required."}, 401)
    except Exception:
        logging.exception("Authentication check failed")
        return json_response({"error": "Authentication service unavailable."}, 503)


def call_auth(handler, req):
    try:
        return handler(req)
    except Exception:
        logging.exception("Authentication request failed")
        return json_response({"error": "Authentication service unavailable."}, 503)


@app.route(route="auth/register", methods=["POST"], auth_level=func.AuthLevel.ANONYMOUS)
def auth_register(req: func.HttpRequest) -> func.HttpResponse:
    return call_auth(auth.register, req)


@app.route(route="auth/login", methods=["POST"], auth_level=func.AuthLevel.ANONYMOUS)
def auth_login(req: func.HttpRequest) -> func.HttpResponse:
    return call_auth(auth.login, req)


@app.route(route="auth/me", methods=["GET"], auth_level=func.AuthLevel.ANONYMOUS)
def auth_me(req: func.HttpRequest) -> func.HttpResponse:
    return call_auth(auth.me, req)


@app.route(route="auth/logout", methods=["POST"], auth_level=func.AuthLevel.ANONYMOUS)
def auth_logout(req: func.HttpRequest) -> func.HttpResponse:
    return call_auth(auth.logout, req)


@app.route(route="auth/github", methods=["GET"], auth_level=func.AuthLevel.ANONYMOUS)
def auth_github(req: func.HttpRequest) -> func.HttpResponse:
    return call_auth(auth.github_start, req)


@app.route(
    route="auth/github/callback",
    methods=["GET"],
    auth_level=func.AuthLevel.ANONYMOUS,
)
def auth_github_callback(req: func.HttpRequest) -> func.HttpResponse:
    return call_auth(auth.github_callback, req)


def run_pipeline(raw: bytes, trigger: str, force: bool = False):
    """Clean the dataset and pre-calculate results only when the CSV content changes."""
    start = time.perf_counter()
    source_hash = pipeline.content_hash(raw)
    status = store.read_status()

    if not force and status.get("last_source_sha256") == source_hash:
        status["skipped_count"] = status.get("skipped_count", 0) + 1
        status["last_skipped_utc"] = now_utc()
        store.write_status(status)
        logging.info(
            "Pipeline skipped: All_Diets.csv content unchanged (sha256 %s)",
            source_hash[:12],
        )
        return {
            "processed": False,
            "reason": "unchanged",
            "source_sha256": source_hash,
        }

    run_id = str(uuid.uuid4())
    logging.info(
        "Pipeline run %s started (trigger=%s, %d bytes)",
        run_id,
        trigger,
        len(raw),
    )

    t = time.perf_counter()
    rows, report = pipeline.clean_dataset(raw)
    store.upload_text(
        store.clean_blob_name(),
        pipeline.rows_to_csv(rows),
        "text/csv",
    )
    cleaning_ms = elapsed_ms(t)

    t = time.perf_counter()
    results, insights = pipeline.calculate_results(rows)
    calculation_ms = elapsed_ms(t)

    processing_count = status.get("processing_count", 0) + 1
    run = {
        "run_id": run_id,
        "run_number": processing_count,
        "trigger": trigger,
        "processed_at_utc": now_utc(),
        "source_blob": (
            f"{store.setting('BLOB_CONTAINER', 'diet-data')}/"
            f"{store.source_blob_name()}"
        ),
        "source_sha256": source_hash,
        "source_bytes": len(raw),
        "cleaned_blob": store.clean_blob_name(),
        "cleaning": report,
        "cleaning_ms": cleaning_ms,
        "calculation_ms": calculation_ms,
        "total_ms": elapsed_ms(start),
        "results_store": store.backend_name(),
    }
    store.write_results({"results": results, "insights": insights, "run": run})

    status.update(
        processing_count=processing_count,
        last_source_sha256=source_hash,
        last_processed_utc=run["processed_at_utc"],
        runs=([run] + status.get("runs", []))[:MAX_RUN_HISTORY],
    )
    store.write_status(status)
    clear_caches()
    logging.info(
        "Pipeline run %s finished in %s ms (%d clean rows)",
        run_id,
        run["total_ms"],
        len(rows),
    )
    return {"processed": True, **run}


@app.blob_trigger(
    arg_name="dataset",
    path="%BLOB_CONTAINER%/%BLOB_NAME%",
    connection="BLOB_CONNECTION_STRING",
    source=TRIGGER_SOURCE,
)
def on_dataset_changed(dataset: func.InputStream):
    logging.info("Blob trigger fired for %s (%s bytes)", dataset.name, dataset.length)
    run_pipeline(dataset.read(), trigger="blob")


@app.route(route="pipeline/run", methods=["POST"], auth_level=func.AuthLevel.FUNCTION)
def pipeline_run(req: func.HttpRequest) -> func.HttpResponse:
    try:
        force = (req.params.get("force") or "").lower() == "true"
        return json_response(
            run_pipeline(store.download_source(), trigger="manual", force=force)
        )
    except Exception as e:
        logging.exception("Manual pipeline run failed")
        return json_response({"error": str(e)}, 500)


@app.route(
    route="pipeline/status",
    methods=["GET"],
    auth_level=func.AuthLevel.ANONYMOUS,
)
def pipeline_status(req: func.HttpRequest) -> func.HttpResponse:
    try:
        status = store.read_status()
        status.pop("id", None)
        status["results_store"] = store.backend_name()
        return json_response(status)
    except Exception as e:
        logging.exception("Status lookup failed")
        return json_response({"error": str(e)}, 500)


def get_results():
    with _lock:
        doc, loaded_at = _results_cache["doc"], _results_cache["loaded_at"]

    age = time.time() - loaded_at
    if doc is not None and age < RESULTS_CACHE_SECONDS:
        return doc, "memory-cache"

    doc = store.read_results()
    if doc is not None:
        with _lock:
            _results_cache.update(doc=doc, loaded_at=time.time())

    return doc, store.backend_name()


@app.route(
    route="process-diet-data",
    methods=["GET"],
    auth_level=func.AuthLevel.ANONYMOUS,
)
def process_diet_data(req: func.HttpRequest) -> func.HttpResponse:
    unauthorized = require_login(req)
    if unauthorized:
        return unauthorized

    start = time.perf_counter()
    try:
        doc, served_from = get_results()
        if doc is None:
            return json_response(
                {
                    "error": (
                        "Results are not ready yet. Upload All_Diets.csv "
                        "or run the pipeline."
                    )
                },
                503,
            )

        run = doc.get("run", {})
        metadata = {
            "served_from": served_from,
            "execution_time_ms": elapsed_ms(start),
            "processed_at_utc": run.get("processed_at_utc"),
            "run_id": run.get("run_id"),
            "run_number": run.get("run_number"),
            "source_blob": run.get("source_blob"),
            "source_sha256": run.get("source_sha256"),
            "diet_count": len(doc["results"]),
            "total_recipes": sum(
                item["recipe_count"] for item in doc["results"].values()
            ),
            "skipped_rows": run.get("cleaning", {}).get(
                "rows_dropped_missing_diet_or_name", 0
            ),
            "cleaning": run.get("cleaning"),
        }
        return json_response(
            {
                "results": doc["results"],
                "insights": doc["insights"],
                "metadata": metadata,
            }
        )
    except Exception as e:
        logging.exception("Failed to read visualization results")
        return json_response({"error": str(e)}, 500)


def get_clean_rows():
    with _lock:
        rows, etag, checked_at = (
            _recipes_cache[key] for key in ("rows", "etag", "checked_at")
        )

    if rows is not None and time.time() - checked_at < RECIPES_REVALIDATE_SECONDS:
        return rows, "memory-cache"

    current_etag = store.clean_blob_etag()
    if current_etag is None:
        return None, None

    if rows is not None and current_etag == etag:
        with _lock:
            _recipes_cache["checked_at"] = time.time()
        return rows, "memory-cache"

    text, etag = store.download_clean_csv()
    rows = pipeline.csv_to_rows(text)
    with _lock:
        _recipes_cache.update(rows=rows, etag=etag, checked_at=time.time())

    return rows, "blob"


@app.route(route="recipes", methods=["GET"], auth_level=func.AuthLevel.ANONYMOUS)
def recipes(req: func.HttpRequest) -> func.HttpResponse:
    unauthorized = require_login(req)
    if unauthorized:
        return unauthorized

    start = time.perf_counter()
    try:
        rows, served_from = get_clean_rows()
        if rows is None:
            return json_response({"error": "Cleaned data is not ready yet."}, 503)

        body = pipeline.search_recipes(
            rows,
            q=req.params.get("q", ""),
            diet=req.params.get("diet", "all"),
            page=req.params.get("page"),
            page_size=req.params.get("pageSize"),
            sort=req.params.get("sort"),
            order=req.params.get("order"),
        )
    except ValueError as e:
        return json_response({"error": str(e)}, 400)
    except Exception as e:
        logging.exception("Recipe search failed")
        return json_response({"error": str(e)}, 500)

    body["metadata"] = {
        "served_from": served_from,
        "execution_time_ms": elapsed_ms(start),
    }
    return json_response(body)


@app.route(route="diets", methods=["GET"], auth_level=func.AuthLevel.ANONYMOUS)
def diets(req: func.HttpRequest) -> func.HttpResponse:
    unauthorized = require_login(req)
    if unauthorized:
        return unauthorized

    try:
        doc, _ = get_results()
        if doc is None:
            return json_response({"error": "Results are not ready yet."}, 503)
        return json_response({"diets": sorted(doc["results"])}, cache_seconds=60)
    except Exception as e:
        logging.exception("Diet list failed")
        return json_response({"error": str(e)}, 500)