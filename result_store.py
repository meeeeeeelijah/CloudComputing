import json
import os

from azure.core.exceptions import ResourceNotFoundError
from azure.storage.blob import BlobServiceClient, ContentSettings

RESULTS_ID = "visualization-results"
STATUS_ID = "pipeline-status"

_blob_service = None
_cosmos_container = None


def setting(name, default=None):
    return os.environ.get(name, default)


def container_client():
    global _blob_service
    if _blob_service is None:
        _blob_service = BlobServiceClient.from_connection_string(setting("BLOB_CONNECTION_STRING"))
    return _blob_service.get_container_client(setting("BLOB_CONTAINER", "diet-data"))


def source_blob_name():
    return setting("BLOB_NAME", "All_Diets.csv")


def clean_blob_name():
    return setting("CLEAN_BLOB_NAME", "processed/cleaned_diets.csv")


def download_source():
    return container_client().get_blob_client(source_blob_name()).download_blob().readall()


def upload_text(name, text, content_type):
    container_client().get_blob_client(name).upload_blob(
        text.encode("utf-8"),
        overwrite=True,
        content_settings=ContentSettings(content_type=content_type),
    )


def clean_blob_etag():
    try:
        return container_client().get_blob_client(clean_blob_name()).get_blob_properties().etag
    except ResourceNotFoundError:
        return None


def download_clean_csv():
    blob = container_client().get_blob_client(clean_blob_name()).download_blob()
    return blob.readall().decode("utf-8"), blob.properties.etag


def backend_name():
    return "cosmos" if setting("COSMOS_CONNECTION_STRING") else "blob"


def _cosmos():
    global _cosmos_container
    if _cosmos_container is None:
        from azure.cosmos import CosmosClient, PartitionKey

        client = CosmosClient.from_connection_string(setting("COSMOS_CONNECTION_STRING"))
        database = client.create_database_if_not_exists(setting("COSMOS_DATABASE", "dietdb"))
        _cosmos_container = database.create_container_if_not_exists(
            id=setting("COSMOS_CONTAINER", "results"),
            partition_key=PartitionKey(path="/id"),
        )
    return _cosmos_container


def _blob_doc_name(doc_id):
    prefix = setting("RESULTS_BLOB_PREFIX", "processed/")
    return f"{prefix}{doc_id}.json"


def read_doc(doc_id):
    if backend_name() == "cosmos":
        from azure.cosmos.exceptions import CosmosResourceNotFoundError

        try:
            doc = _cosmos().read_item(item=doc_id, partition_key=doc_id)
        except CosmosResourceNotFoundError:
            return None
        return {k: v for k, v in doc.items() if not k.startswith("_")}
    try:
        data = container_client().get_blob_client(_blob_doc_name(doc_id)).download_blob().readall()
    except ResourceNotFoundError:
        return None
    return json.loads(data)


def write_doc(doc_id, doc):
    doc = {**doc, "id": doc_id}
    if backend_name() == "cosmos":
        _cosmos().upsert_item(doc)
    else:
        upload_text(_blob_doc_name(doc_id), json.dumps(doc), "application/json")


def read_results():
    return read_doc(RESULTS_ID)


def write_results(doc):
    write_doc(RESULTS_ID, doc)


def read_status():
    return read_doc(STATUS_ID) or {"processing_count": 0, "skipped_count": 0, "runs": []}


def write_status(doc):
    write_doc(STATUS_ID, doc)
