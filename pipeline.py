import csv
import hashlib
import io
import math
from collections import Counter, defaultdict

COLUMN_ALIASES = {
    "diet_type": ("Diet_type", "Diet Type", "diet"),
    "recipe_name": ("Recipe_name", "Recipe Name", "recipe"),
    "cuisine_type": ("Cuisine_type", "Cuisine Type", "cuisine"),
    "protein_g": ("Protein(g)", "Protein (g)", "Protein"),
    "carbs_g": ("Carbs(g)", "Carbs (g)", "Carbs"),
    "fat_g": ("Fat(g)", "Fat (g)", "Fat"),
}
NUMERIC_FIELDS = ("protein_g", "carbs_g", "fat_g")
CLEAN_FIELDS = (
    "diet_type", "recipe_name", "cuisine_type",
    "protein_g", "carbs_g", "fat_g",
    "protein_to_carbs_ratio", "carbs_to_fat_ratio",
)
SORT_FIELDS = {"name": "recipe_name", "protein": "protein_g", "carbs": "carbs_g", "fat": "fat_g"}
MAX_PAGE_SIZE = 100


def content_hash(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _normalize(name: str) -> str:
    return name.strip().lower().replace(" ", "").replace("_", "")


def _map_columns(header):
    lookup = {_normalize(col): col for col in header}
    mapping = {}
    for field, aliases in COLUMN_ALIASES.items():
        for alias in aliases:
            if _normalize(alias) in lookup:
                mapping[field] = lookup[_normalize(alias)]
                break
        else:
            if field != "cuisine_type":
                raise ValueError(f"Missing required column for {field}. Found: {header}")
    return mapping


def _to_number(value):
    try:
        number = float(str(value).strip())
    except (TypeError, ValueError):
        return None
    if math.isnan(number) or math.isinf(number) or number < 0:
        return None
    return number


def _ratio(numerator, denominator):
    return round(numerator / denominator, 4) if denominator else None


def clean_dataset(raw: bytes):
    """Clean All_Diets.csv content. Returns (rows, report)."""
    reader = csv.DictReader(io.StringIO(raw.decode("utf-8-sig")))
    if not reader.fieldnames:
        raise ValueError("The dataset is empty.")
    columns = _map_columns(reader.fieldnames)

    parsed = []
    missing_numeric = Counter()
    for source in reader:
        row = {}
        for field in ("diet_type", "recipe_name", "cuisine_type"):
            value = (source.get(columns.get(field, ""), "") or "").strip()
            row[field] = value.lower() if field != "recipe_name" else value
        for field in NUMERIC_FIELDS:
            row[field] = _to_number(source.get(columns[field]))
            if row[field] is None:
                missing_numeric[field] += 1
        parsed.append(row)

    means = {}
    for field in NUMERIC_FIELDS:
        values = [row[field] for row in parsed if row[field] is not None]
        if not values:
            raise ValueError(f"{field} contains no valid numeric values.")
        means[field] = sum(values) / len(values)

    rows, seen = [], set()
    dropped_missing = dropped_duplicates = 0
    for row in parsed:
        if not row["diet_type"] or not row["recipe_name"]:
            dropped_missing += 1
            continue
        for field in NUMERIC_FIELDS:
            row[field] = round(row[field] if row[field] is not None else means[field], 2)
        if not row["cuisine_type"]:
            row["cuisine_type"] = "unknown"
        key = tuple(row[f] for f in ("diet_type", "recipe_name", "cuisine_type", *NUMERIC_FIELDS))
        if key in seen:
            dropped_duplicates += 1
            continue
        seen.add(key)
        row["protein_to_carbs_ratio"] = _ratio(row["protein_g"], row["carbs_g"])
        row["carbs_to_fat_ratio"] = _ratio(row["carbs_g"], row["fat_g"])
        rows.append(row)

    report = {
        "rows_read": len(parsed),
        "rows_clean": len(rows),
        "rows_dropped_missing_diet_or_name": dropped_missing,
        "rows_dropped_duplicates": dropped_duplicates,
        "numeric_values_filled_with_mean": dict(missing_numeric),
    }
    return rows, report


def rows_to_csv(rows) -> str:
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=CLEAN_FIELDS, lineterminator="\n")
    writer.writeheader()
    for row in rows:
        writer.writerow({f: "" if row[f] is None else row[f] for f in CLEAN_FIELDS})
    return buffer.getvalue()


def csv_to_rows(text: str):
    rows = []
    for source in csv.DictReader(io.StringIO(text)):
        row = dict(source)
        for field in NUMERIC_FIELDS + ("protein_to_carbs_ratio", "carbs_to_fat_ratio"):
            row[field] = float(row[field]) if row.get(field) else None
        rows.append(row)
    return rows


def calculate_results(rows):
    """All values the dashboard visualizations need, computed once per dataset version."""
    by_diet = defaultdict(list)
    for row in rows:
        by_diet[row["diet_type"]].append(row)

    results, insights_cuisines, top_protein, ratios = {}, {}, {}, {}
    for diet in sorted(by_diet):
        items = by_diet[diet]
        count = len(items)
        results[diet] = {
            "average_protein_g": round(sum(r["protein_g"] for r in items) / count, 2),
            "average_carbs_g": round(sum(r["carbs_g"] for r in items) / count, 2),
            "average_fat_g": round(sum(r["fat_g"] for r in items) / count, 2),
            "recipe_count": count,
        }
        insights_cuisines[diet] = dict(Counter(r["cuisine_type"] for r in items).most_common())
        top_protein[diet] = [
            {
                "name": r["recipe_name"],
                "cuisine_type": r["cuisine_type"],
                "protein_g": r["protein_g"],
                "carbs_g": r["carbs_g"],
                "fat_g": r["fat_g"],
            }
            for r in sorted(items, key=lambda r: r["protein_g"], reverse=True)[:5]
        ]
        pc = [r["protein_to_carbs_ratio"] for r in items if r["protein_to_carbs_ratio"] is not None]
        cf = [r["carbs_to_fat_ratio"] for r in items if r["carbs_to_fat_ratio"] is not None]
        ratios[diet] = {
            "average_protein_to_carbs": round(sum(pc) / len(pc), 3) if pc else None,
            "average_carbs_to_fat": round(sum(cf) / len(cf), 3) if cf else None,
        }

    highest = max(results, key=lambda d: results[d]["average_protein_g"]) if results else None
    insights = {
        "highest_protein_diet": {
            "diet_type": highest,
            "average_protein_g": results[highest]["average_protein_g"] if highest else None,
        },
        "most_common_cuisine_by_diet": {
            d: next(iter(c), None) for d, c in insights_cuisines.items()
        },
        "cuisine_counts_by_diet": insights_cuisines,
        "top_protein_recipes_by_diet": top_protein,
        "average_ratios_by_diet": ratios,
        "total_recipes": len(rows),
        "diet_types": sorted(by_diet),
    }
    return results, insights


def _int_param(value, default, minimum, maximum, name):
    if value in (None, ""):
        return default
    try:
        number = int(value)
    except ValueError:
        raise ValueError(f"{name} must be a whole number.")
    if number < minimum:
        raise ValueError(f"{name} must be at least {minimum}.")
    return min(number, maximum)


def _describe(row):
    cuisine = row["cuisine_type"].title()
    return (f"{cuisine} cuisine - {row['protein_g']:g}g protein, "
            f"{row['carbs_g']:g}g carbs, {row['fat_g']:g}g fat")


def search_recipes(rows, q="", diet="all", page=1, page_size=10, sort="name", order="asc"):
    page = _int_param(page, 1, 1, 10**6, "page")
    page_size = _int_param(page_size, 10, 1, MAX_PAGE_SIZE, "pageSize")
    sort = (sort or "name").lower()
    order = (order or "asc").lower()
    if sort not in SORT_FIELDS:
        raise ValueError(f"sort must be one of: {', '.join(SORT_FIELDS)}.")
    if order not in ("asc", "desc"):
        raise ValueError("order must be asc or desc.")

    diet = (diet or "all").strip().lower()
    terms = (q or "").strip().lower().split()

    matches = []
    for index, row in enumerate(rows):
        if diet != "all" and row["diet_type"] != diet:
            continue
        if terms:
            haystack = f"{row['recipe_name']} {row['cuisine_type']} {row['diet_type']}".lower()
            if not all(term in haystack for term in terms):
                continue
        matches.append((index, row))

    key = SORT_FIELDS[sort]
    matches.sort(
        key=lambda item: item[1][key].lower() if key == "recipe_name" else item[1][key],
        reverse=order == "desc",
    )

    total = len(matches)
    total_pages = max(1, math.ceil(total / page_size))
    page = min(page, total_pages)
    start = (page - 1) * page_size

    items = [
        {
            "id": index,
            "name": row["recipe_name"],
            "diet_type": row["diet_type"],
            "cuisine_type": row["cuisine_type"],
            "protein_g": row["protein_g"],
            "carbs_g": row["carbs_g"],
            "fat_g": row["fat_g"],
            "description": _describe(row),
        }
        for index, row in matches[start:start + page_size]
    ]
    return {
        "items": items,
        "page": page,
        "pageSize": page_size,
        "totalItems": total,
        "totalPages": total_pages,
        "query": {"q": " ".join(terms), "diet": diet, "sort": sort, "order": order},
    }
