import json
import sys
from pathlib import Path

import azure.functions as func
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import function_app  # noqa: E402
import pipeline  # noqa: E402

SAMPLE = (
    "Diet_type,Recipe_name,Cuisine_type,Protein(g),Carbs(g),Fat(g),Extraction_day,Extraction_time\n"
    "keto, Egg Bowl ,American,20,2,15,1,1\n"
    "keto,Steak Salad,american,,4,20,1,1\n"
    "keto,Steak Salad,american,,4,20,1,1\n"
    "vegan,Tofu Stir Fry,chinese,18,30,abc,1,1\n"
    "vegan,Lentil Soup,indian,12,0,3,1,1\n"
    ",No Diet,mexican,1,1,1,1,1\n"
    "paleo,,mexican,1,1,1,1,1\n"
).encode()


def user_fn(fn):
    return fn.build().get_user_function() if hasattr(fn, "build") else fn


def test_cleaning_fills_drops_and_dedupes():
    rows, report = pipeline.clean_dataset(SAMPLE)
    assert report["rows_read"] == 7
    assert report["rows_clean"] == 4
    assert report["rows_dropped_missing_diet_or_name"] == 2
    assert report["rows_dropped_duplicates"] == 1
    assert report["numeric_values_filled_with_mean"] == {"protein_g": 2, "fat_g": 1}
    egg = rows[0]
    assert egg["recipe_name"] == "Egg Bowl" and egg["cuisine_type"] == "american"
    lentil = next(r for r in rows if r["recipe_name"] == "Lentil Soup")
    assert lentil["protein_to_carbs_ratio"] is None


def test_clean_csv_round_trip():
    rows, _ = pipeline.clean_dataset(SAMPLE)
    again = pipeline.csv_to_rows(pipeline.rows_to_csv(rows))
    assert [r["recipe_name"] for r in again] == [r["recipe_name"] for r in rows]
    assert again[0]["protein_g"] == rows[0]["protein_g"]


def test_results_shape():
    rows, _ = pipeline.clean_dataset(SAMPLE)
    results, insights = pipeline.calculate_results(rows)
    assert set(results) == {"keto", "vegan"}
    assert results["keto"]["recipe_count"] == 2
    assert insights["highest_protein_diet"]["diet_type"] in results
    assert insights["top_protein_recipes_by_diet"]["vegan"][0]["name"] == "Tofu Stir Fry"


def test_search_filter_keyword_pagination():
    rows, _ = pipeline.clean_dataset(SAMPLE)
    page = pipeline.search_recipes(rows, diet="keto", page_size=1)
    assert page["totalItems"] == 2 and page["totalPages"] == 2
    assert page["items"][0]["name"] == "Egg Bowl"
    assert pipeline.search_recipes(rows, q="soup indian")["totalItems"] == 1
    assert pipeline.search_recipes(rows, q="CHINESE")["items"][0]["diet_type"] == "vegan"
    top = pipeline.search_recipes(rows, sort="protein", order="desc")
    assert top["items"][0]["protein_g"] >= top["items"][-1]["protein_g"]
    assert pipeline.search_recipes(rows, page=99, page_size=3)["page"] == 2
    with pytest.raises(ValueError):
        pipeline.search_recipes(rows, page_size="x")


class FakeStore:
    def __init__(self):
        self.docs, self.blobs = {}, {}

    def install(self, monkeypatch):
        s = function_app.store
        monkeypatch.setattr(s, "read_doc", lambda i: self.docs.get(i))
        monkeypatch.setattr(s, "write_doc", lambda i, d: self.docs.__setitem__(i, {**d, "id": i}))
        monkeypatch.setattr(s, "upload_text", lambda n, t, c: self.blobs.__setitem__(n, t))
        monkeypatch.setattr(s, "clean_blob_etag", lambda: str(hash(self.blobs.get(s.clean_blob_name()))))
        monkeypatch.setattr(
            s, "download_clean_csv",
            lambda: (self.blobs[s.clean_blob_name()], str(hash(self.blobs[s.clean_blob_name()]))),
        )
        monkeypatch.setattr(s, "backend_name", lambda: "fake-db")


def request(route, params=None):
    return func.HttpRequest(method="GET", url=f"/api/{route}", params=params or {}, body=b"")


def test_pipeline_runs_once_per_version(monkeypatch):
    FakeStore().install(monkeypatch)
    function_app.clear_caches()

    first = function_app.run_pipeline(SAMPLE, "blob")
    repeat = function_app.run_pipeline(SAMPLE, "blob")
    second = function_app.run_pipeline(SAMPLE + b"keto,New Dish,greek,5,5,5,1,1\n", "blob")
    assert first["processed"] and not repeat["processed"] and second["processed"]

    status = function_app.store.read_status()
    assert status["processing_count"] == 2 and status["skipped_count"] == 1

    handler = user_fn(function_app.process_diet_data)
    a = json.loads(handler(request("process-diet-data")).get_body())
    b = json.loads(handler(request("process-diet-data")).get_body())
    assert a["metadata"]["served_from"] == "fake-db"
    assert b["metadata"]["served_from"] == "memory-cache"
    assert a["results"]["keto"]["recipe_count"] == 3

    recipes = user_fn(function_app.recipes)
    body = json.loads(recipes(request("recipes", {"diet": "keto", "q": "dish", "pageSize": "5"})).get_body())
    assert body["items"][0]["name"] == "New Dish" and body["totalPages"] == 1
    assert recipes(request("recipes", {"page": "-1"})).status_code == 400


def test_results_not_ready(monkeypatch):
    FakeStore().install(monkeypatch)
    function_app.clear_caches()
    assert user_fn(function_app.process_diet_data)(request("process-diet-data")).status_code == 503
