import argparse
import json
import re
import time
import urllib.parse
import urllib.request
from collections import Counter
from difflib import SequenceMatcher
from pathlib import Path

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_INPUT = ROOT / "work" / "cold_pipeline" / "cold_base_stage1_cleaned.xlsx"
DEFAULT_CLIENTS = ROOT / "work" / "cold_pipeline" / "cold_clients_for_enrichment.json"
DEFAULT_OUTPUT_DIR = ROOT / "work" / "cold_pipeline"
DEFAULT_CACHE = ROOT / "work" / "cold_pipeline" / ".cache" / "identifier_search"
USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"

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


def token_sort(value):
    return " ".join(sorted(str(value or "").split()))


def name_score(left, right):
    left = normalize_name(left)
    right = normalize_name(right)
    if not left or not right:
        return 0.0
    return max(
        SequenceMatcher(None, left, right).ratio(),
        SequenceMatcher(None, token_sort(left), token_sort(right)).ratio(),
    )


def compact_query_part(value):
    text = str(value or "").strip()
    text = re.sub(r"\s+", " ", text)
    text = re.sub(r"\b(тел|контакт|закуп|менеджер|почта|email)\b.*$", "", text, flags=re.IGNORECASE)
    return text.strip(" /|,;")


def query_candidates(name):
    raw = str(name or "")
    parts = []
    for chunk in re.split(r"\s+\|\s+|;|\n", raw):
        chunk = compact_query_part(chunk)
        if len(normalize_name(chunk)) >= 3 and chunk not in parts:
            parts.append(chunk)
    quoted = re.findall(r"[\"«]([^\"»]{3,80})[\"»]", raw)
    for chunk in quoted:
        chunk = compact_query_part(chunk)
        if len(normalize_name(chunk)) >= 3 and chunk not in parts:
            parts.insert(0, chunk)
    return parts[:4]


def request_json(url, data=None, timeout=30):
    headers = {"User-Agent": USER_AGENT}
    if data is not None:
        headers["Content-Type"] = "application/x-www-form-urlencoded; charset=UTF-8"
    request = urllib.request.Request(url, data=data, headers=headers)
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8", "ignore"))


def search_nalog(query, cache_dir, delay):
    cache_dir.mkdir(parents=True, exist_ok=True)
    cache_key = re.sub(r"[^a-zA-Zа-яА-Я0-9]+", "_", query.lower()).strip("_")[:120] or "empty"
    cache_path = cache_dir / f"{cache_key}.json"
    if cache_path.exists():
        return json.loads(cache_path.read_text(encoding="utf-8-sig"))

    payload = urllib.parse.urlencode({"query": query}).encode("utf-8")
    token_response = request_json("https://egrul.nalog.ru/", data=payload)
    if token_response.get("captchaRequired"):
        raise RuntimeError("ФНС запросила captcha")
    token = token_response.get("t")
    rows = []
    if token:
        result = request_json(f"https://egrul.nalog.ru/search-result/{token}")
        rows = result.get("rows") or []
    cache_path.write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8-sig")
    time.sleep(delay)
    return rows


def choose_match(source_name, rows):
    scored = []
    for row in rows:
        inn = valid_inn(row.get("i"))
        if not inn:
            continue
        full_name = row.get("n") or ""
        short_name = row.get("c") or ""
        score = max(name_score(source_name, full_name), name_score(source_name, short_name))
        scored.append((score, row))

    scored.sort(key=lambda item: item[0], reverse=True)
    if not scored:
        return None, "not_found", 0.0, []

    best_score, best_row = scored[0]
    second_score = scored[1][0] if len(scored) > 1 else 0.0
    exact_competitors = [item for item in scored if item[0] >= 0.985]

    if best_score >= 0.985 and (len(exact_competitors) == 1 or best_score - second_score >= 0.01):
        return best_row, "found_high", best_score, scored[:5]
    if best_score >= 0.94 and best_score - second_score >= 0.06:
        return best_row, "found_medium", best_score, scored[:5]
    return None, "ambiguous" if best_score >= 0.88 else "not_found", best_score, scored[:5]


def read_stage1(path):
    workbook = load_workbook(path, data_only=True)
    sheet = workbook["Оставшиеся после 1С"]
    headers = [cell.value if cell.value else f"col_{index + 1}" for index, cell in enumerate(sheet[1])]
    rows = []
    for values in sheet.iter_rows(min_row=2, values_only=True):
        if not any(value is not None and str(value).strip() for value in values):
            continue
        rows.append({headers[index]: values[index] if index < len(values) else None for index in range(len(headers))})
    return headers, rows


def write_workbook(path, sheets):
    path.parent.mkdir(parents=True, exist_ok=True)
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
            for column in sheet.iter_cols(min_col=index, max_col=index, min_row=2, max_row=min(sheet.max_row, 200), values_only=True):
                for value in column:
                    max_len = max(max_len, len(str(value or "")) if value is not None else 0)
            sheet.column_dimensions[get_column_letter(index)].width = min(max(max_len + 2, 10), 45)
    workbook.save(path)


def update_clients_json(input_path, output_path, by_source_row):
    payload = json.loads(input_path.read_text(encoding="utf-8-sig"))
    for client in payload.get("clients", []):
        source_row = str(client.get("externalId") or "").replace("cold:", "")
        found = by_source_row.get(source_row)
        if not found:
            continue
        client["inn"] = found.get("_foundInn") or client.get("inn") or ""
        client["ogrn"] = found.get("_foundOgrn") or client.get("ogrn") or ""
        client["identifierSource"] = found.get("_identifierSource") or ""
        client["identifierStatus"] = found.get("_identifierStatus") or ""
        client["identifierConfidence"] = found.get("_identifierConfidence") or ""
    output_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8-sig")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--input", default=str(DEFAULT_INPUT))
    parser.add_argument("--clients", default=str(DEFAULT_CLIENTS))
    parser.add_argument("--output-dir", default=str(DEFAULT_OUTPUT_DIR))
    parser.add_argument("--cache", default=str(DEFAULT_CACHE))
    parser.add_argument("--delay", type=float, default=0.4)
    parser.add_argument("--limit", type=int, default=0)
    args = parser.parse_args()

    output_dir = Path(args.output_dir)
    headers, rows = read_stage1(Path(args.input))
    cache_dir = Path(args.cache)
    enriched = []
    candidates_sheet = []
    processed = 0

    for row in rows:
        row = dict(row)
        row["_foundInn"] = valid_inn(row.get("ИНН"))
        row["_foundOgrn"] = ""
        row["_identifierStatus"] = "already_had_inn" if row["_foundInn"] else "not_searched"
        row["_identifierConfidence"] = ""
        row["_identifierSource"] = ""
        row["_identifierMatchName"] = ""
        row["_identifierScore"] = ""

        if row["_foundInn"]:
            enriched.append(row)
            continue
        if args.limit and processed >= args.limit:
            enriched.append(row)
            continue

        name = row.get("Название компании") or ""
        candidates = query_candidates(name)
        processed += 1
        best_payload = None
        best_status = "not_found"
        best_score = 0.0
        best_candidates = []
        used_query = ""

        for query in candidates:
            try:
                found_rows = search_nalog(query, cache_dir, args.delay)
            except Exception as exc:
                best_status = "error"
                row["_identifierSource"] = str(exc)
                break
            match, status, score, scored = choose_match(query, found_rows)
            if score > best_score:
                best_score = score
                best_status = status
                best_payload = match
                best_candidates = scored
                used_query = query
            if match and status in {"found_high", "found_medium"}:
                break

        if best_payload and best_status in {"found_high", "found_medium"}:
            row["_foundInn"] = valid_inn(best_payload.get("i"))
            row["_foundOgrn"] = norm_digits(best_payload.get("o"))
            row["_identifierStatus"] = best_status
            row["_identifierConfidence"] = "high" if best_status == "found_high" else "medium"
            row["_identifierSource"] = "egrul.nalog.ru"
            row["_identifierMatchName"] = best_payload.get("c") or best_payload.get("n") or ""
            row["_identifierScore"] = round(best_score, 4)
        else:
            row["_identifierStatus"] = best_status
            row["_identifierScore"] = round(best_score, 4) if best_score else ""
            row["_identifierSource"] = "egrul.nalog.ru" if used_query else row["_identifierSource"]

        for score, candidate in best_candidates:
            candidates_sheet.append({
                "_sourceRow": row.get("_sourceRow"),
                "Название компании": row.get("Название компании"),
                "_query": used_query,
                "_candidateInn": valid_inn(candidate.get("i")),
                "_candidateOgrn": norm_digits(candidate.get("o")),
                "_candidateName": candidate.get("c") or candidate.get("n") or "",
                "_candidateScore": round(score, 4),
                "_acceptedStatus": row["_identifierStatus"],
            })

        enriched.append(row)
        if processed == 1 or processed % 50 == 0:
            print(f"identifier search {processed}: found={sum(1 for item in enriched if item.get('_identifierStatus') in {'found_high', 'found_medium'})}", flush=True)

    identifier_headers = headers + [
        "_foundInn",
        "_foundOgrn",
        "_identifierStatus",
        "_identifierConfidence",
        "_identifierSource",
        "_identifierMatchName",
        "_identifierScore",
    ]
    candidate_headers = [
        "_sourceRow",
        "Название компании",
        "_query",
        "_candidateInn",
        "_candidateOgrn",
        "_candidateName",
        "_candidateScore",
        "_acceptedStatus",
    ]
    write_workbook(
        output_dir / "cold_base_stage2_identifiers.xlsx",
        [
            ("С найденными ИНН", identifier_headers, enriched),
            ("Кандидаты ФНС", candidate_headers, candidates_sheet),
        ],
    )
    by_source_row = {str(row.get("_sourceRow")): row for row in enriched if row.get("_foundInn")}
    update_clients_json(
        Path(args.clients),
        output_dir / "cold_clients_identified_for_enrichment.json",
        by_source_row,
    )

    report = {
        "rows": len(rows),
        "alreadyHadInn": sum(1 for row in enriched if row.get("_identifierStatus") == "already_had_inn"),
        "foundHigh": sum(1 for row in enriched if row.get("_identifierStatus") == "found_high"),
        "foundMedium": sum(1 for row in enriched if row.get("_identifierStatus") == "found_medium"),
        "ambiguous": sum(1 for row in enriched if row.get("_identifierStatus") == "ambiguous"),
        "notFound": sum(1 for row in enriched if row.get("_identifierStatus") == "not_found"),
        "errors": sum(1 for row in enriched if row.get("_identifierStatus") == "error"),
        "statuses": dict(Counter(row.get("_identifierStatus") for row in enriched)),
    }
    (output_dir / "cold_identifier_report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2),
        encoding="utf-8-sig",
    )
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
