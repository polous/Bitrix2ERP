import argparse
import json
import re
from collections import Counter, defaultdict
from datetime import datetime
from difflib import SequenceMatcher
from pathlib import Path

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_COLD_XLSX = ROOT / "work" / "cold_base_raw.xlsx"
DEFAULT_ERP_JSON = ROOT / "clients.enriched.json"
DEFAULT_OUTPUT_DIR = ROOT / "work" / "cold_pipeline"


LEGAL_WORDS = {
    "общество",
    "ограниченной",
    "ответственностью",
    "ооо",
    "оао",
    "пао",
    "ао",
    "зао",
    "ип",
    "индивидуальный",
    "предприниматель",
    "тд",
    "тк",
    "гк",
    "группа",
    "компаний",
    "компания",
    "фирма",
}


def norm_digits(value):
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    if isinstance(value, int):
        return str(value)
    return re.sub(r"\D+", "", str(value))


def valid_inn(value):
    digits = norm_digits(value)
    return digits if len(digits) in {10, 12} else ""


def normalize_name(value):
    text = str(value or "").lower().replace("ё", "е")
    text = re.sub(r"[\"«»“”„']", " ", text)
    text = re.sub(r"[^a-zа-я0-9]+", " ", text)
    tokens = [token for token in text.split() if token not in LEGAL_WORDS and len(token) > 1]
    return " ".join(tokens)


def name_key(value):
    normalized = normalize_name(value)
    if len(normalized) < 3:
        return ""
    return normalized


def merge_values(values):
    result = []
    seen = set()
    for value in values:
        if value is None:
            continue
        text = str(value).strip()
        if not text:
            continue
        if isinstance(value, datetime):
            text = value.strftime("%Y-%m-%d")
        key = text.lower()
        if key not in seen:
            seen.add(key)
            result.append(text)
    return " | ".join(result)


def read_sheet(path):
    workbook = load_workbook(path, data_only=True)
    sheet = workbook.active
    headers = [cell.value if cell.value else f"col_{index + 1}" for index, cell in enumerate(sheet[1])]
    rows = []
    for row_index, row in enumerate(sheet.iter_rows(min_row=2, values_only=True), start=2):
        if not any(value is not None and str(value).strip() for value in row):
            continue
        item = {headers[index]: row[index] if index < len(row) else None for index in range(len(headers))}
        item["_sourceRow"] = row_index
        rows.append(item)
    return headers, rows


def load_erp(path):
    payload = json.loads(path.read_text(encoding="utf-8-sig"))
    clients = payload.get("clients", [])
    erp_inns = {valid_inn(client.get("inn")) for client in clients if valid_inn(client.get("inn"))}
    erp_ogrns = {norm_digits(client.get("ogrn")) for client in clients if norm_digits(client.get("ogrn"))}
    erp_names = {name_key(client.get("name")) for client in clients if name_key(client.get("name"))}
    erp_okveds = {str(client.get("okved") or "").strip() for client in clients if str(client.get("okved") or "").strip()}
    return clients, erp_inns, erp_ogrns, erp_names, erp_okveds


def duplicate_key(row):
    inn = valid_inn(row.get("ИНН"))
    if inn:
        return "inn", inn
    key = name_key(row.get("Название компании"))
    if key:
        return "name", key
    phone = norm_digits(row.get("Телефон"))
    email = str(row.get("Email") or "").strip().lower()
    site = re.sub(r"^https?://|^www\.", "", str(row.get("Сайт") or "").strip().lower()).strip("/")
    fallback = phone or email or site
    if fallback:
        return "contact", fallback
    return "row", str(row["_sourceRow"])


def deduplicate(rows, headers):
    groups = defaultdict(list)
    for row in rows:
        groups[duplicate_key(row)].append(row)

    deduped = []
    duplicate_rows = []
    for (kind, key), items in groups.items():
        if len(items) == 1:
            row = dict(items[0])
            row["_duplicateCount"] = 1
            row["_duplicateRows"] = str(items[0]["_sourceRow"])
            row["_duplicateRule"] = ""
            deduped.append(row)
            continue

        merged = {}
        for header in headers:
            merged[header] = merge_values(item.get(header) for item in items)
        merged["_sourceRow"] = items[0]["_sourceRow"]
        merged["_duplicateCount"] = len(items)
        merged["_duplicateRows"] = ", ".join(str(item["_sourceRow"]) for item in items)
        merged["_duplicateRule"] = kind
        deduped.append(merged)

        for item in items[1:]:
            duplicate = dict(item)
            duplicate["_duplicateOfRow"] = items[0]["_sourceRow"]
            duplicate["_duplicateRule"] = kind
            duplicate_rows.append(duplicate)

    deduped.sort(key=lambda item: int(item["_sourceRow"]))
    duplicate_rows.sort(key=lambda item: int(item["_sourceRow"]))
    return deduped, duplicate_rows


def token_sort(value):
    return " ".join(sorted(str(value or "").split()))


def best_fuzzy_match(name, erp_names):
    if not name:
        return "", 0.0
    name_sorted = token_sort(name)
    best_name = ""
    best_score = 0.0
    for erp_name in erp_names:
        if abs(len(erp_name) - len(name)) > max(10, len(name) * 0.45):
            continue
        score = max(
            SequenceMatcher(None, name, erp_name).ratio(),
            SequenceMatcher(None, name_sorted, token_sort(erp_name)).ratio(),
        )
        if score > best_score:
            best_score = score
            best_name = erp_name
    return best_name, best_score


def mark_erp_overlaps(rows, erp_inns, erp_ogrns, erp_names):
    kept = []
    excluded = []
    for row in rows:
        inn = valid_inn(row.get("ИНН"))
        name = name_key(row.get("Название компании"))
        reason = ""
        confidence = ""
        fuzzy_name = ""
        fuzzy_score = 0.0

        if inn and inn in erp_inns:
            reason = "erp_exact_inn"
            confidence = "high"
        elif name and name in erp_names:
            reason = "erp_exact_normalized_name"
            confidence = "medium"
        elif name and len(name) >= 7:
            fuzzy_name, fuzzy_score = best_fuzzy_match(name, erp_names)
            if fuzzy_score >= 0.96:
                reason = "erp_fuzzy_name"
                confidence = "medium"

        row = dict(row)
        row["_erpOverlapReason"] = reason
        row["_erpOverlapConfidence"] = confidence
        row["_erpFuzzyMatch"] = fuzzy_name
        row["_erpFuzzyScore"] = round(fuzzy_score, 4) if fuzzy_score else ""

        if reason:
            excluded.append(row)
        else:
            kept.append(row)

    return kept, excluded


def write_workbook(path, sheets):
    workbook = Workbook()
    workbook.remove(workbook.active)
    header_fill = PatternFill("solid", fgColor="1F4E78")
    header_font = Font(color="FFFFFF", bold=True)

    for title, headers, rows in sheets:
        sheet = workbook.create_sheet(title[:31])
        sheet.append(headers)
        for row in rows:
            sheet.append([row.get(header, "") for header in headers])
        for cell in sheet[1]:
            cell.fill = header_fill
            cell.font = header_font
            cell.alignment = Alignment(wrap_text=True, vertical="top")
        sheet.freeze_panes = "A2"
        sheet.auto_filter.ref = sheet.dimensions
        for index, header in enumerate(headers, start=1):
            max_len = len(str(header))
            for cell in sheet.iter_cols(min_col=index, max_col=index, min_row=2, max_row=min(sheet.max_row, 200), values_only=True):
                for value in cell:
                    max_len = max(max_len, len(str(value or "")) if value is not None else 0)
            sheet.column_dimensions[get_column_letter(index)].width = min(max(max_len + 2, 10), 45)

    path.parent.mkdir(parents=True, exist_ok=True)
    workbook.save(path)


def write_enrichment_input(path, rows):
    clients = []
    for row in rows:
        clients.append({
            "externalId": f"cold:{row.get('_sourceRow')}",
            "name": row.get("Название компании") or "",
            "inn": valid_inn(row.get("ИНН")),
            "ogrn": "",
            "okved": "",
            "address": row.get("Адрес") or "",
            "region": row.get("Регион / Область") or "",
            "manager": row.get("Менеджер") or "",
            "lastOrderDate": "",
            "products": [],
            "revenue": 0,
            "kg": 0,
            "potential": "",
            "activityType": "",
            "phone": row.get("Телефон") or "",
            "email": row.get("Email") or "",
        })
    payload = {
        "generatedAt": datetime.now().isoformat(timespec="seconds"),
        "source": "cold_base_google_sheet",
        "clients": clients,
    }
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8-sig")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--cold-xlsx", default=str(DEFAULT_COLD_XLSX))
    parser.add_argument("--erp-json", default=str(DEFAULT_ERP_JSON))
    parser.add_argument("--output-dir", default=str(DEFAULT_OUTPUT_DIR))
    args = parser.parse_args()

    output_dir = Path(args.output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)

    headers, rows = read_sheet(Path(args.cold_xlsx))
    _, erp_inns, erp_ogrns, erp_names, erp_okveds = load_erp(Path(args.erp_json))

    deduped, duplicates = deduplicate(rows, headers)
    kept, erp_excluded = mark_erp_overlaps(deduped, erp_inns, erp_ogrns, erp_names)

    extra_headers = [
        "_sourceRow",
        "_duplicateCount",
        "_duplicateRows",
        "_duplicateRule",
        "_erpOverlapReason",
        "_erpOverlapConfidence",
        "_erpFuzzyMatch",
        "_erpFuzzyScore",
    ]
    final_headers = headers + [header for header in extra_headers if header not in headers]
    duplicate_headers = headers + ["_duplicateOfRow", "_duplicateRule"]

    write_workbook(
        output_dir / "cold_base_stage1_cleaned.xlsx",
        [
            ("Оставшиеся после 1С", final_headers, kept),
            ("Исключены как дубли", duplicate_headers, duplicates),
            ("Исключены пересечение 1С", final_headers, erp_excluded),
        ],
    )
    write_enrichment_input(output_dir / "cold_clients_for_enrichment.json", kept)

    report = {
        "sourceRows": len(rows),
        "dedupedRows": len(deduped),
        "duplicatesRemoved": len(duplicates),
        "erpOverlapsRemoved": len(erp_excluded),
        "remainingForOkved": len(kept),
        "remainingWithInn": sum(1 for row in kept if valid_inn(row.get("ИНН"))),
        "erpUniqueOkved": len(erp_okveds),
        "duplicateRules": Counter(row.get("_duplicateRule") for row in duplicates),
        "erpOverlapRules": Counter(row.get("_erpOverlapReason") for row in erp_excluded),
    }
    report["duplicateRules"] = dict(report["duplicateRules"])
    report["erpOverlapRules"] = dict(report["erpOverlapRules"])
    (output_dir / "cold_pipeline_stage1_report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2),
        encoding="utf-8-sig",
    )
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
