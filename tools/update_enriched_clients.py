import argparse
import json
import re
import shutil
import sys
import time
from copy import deepcopy
from pathlib import Path

import enrich_clients


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_ACTUAL = ROOT / "clients_actualBD_07072026.json"
DEFAULT_BASE_ENRICHED = ROOT / "clients.enriched.json"
DEFAULT_OUTPUT = ROOT / "clients.actual.enriched.json"
DEFAULT_REPORT = ROOT / "clients.actual.enrichment_report.json"
DEFAULT_CACHE = ROOT / "tools" / ".cache" / "egrul"

ENRICHMENT_FIELDS = {
    "okved",
    "okvedName",
    "okvedStatus",
    "activityType",
    "activityConfidence",
    "enrichmentSource",
    "enrichmentError",
}

ITERATION_FIELDS = {
    "isNewInLastUpdate",
    "lastUpdateStatus",
    "lastUpdateAt",
}

AUTHORITATIVE_FIELDS = {
    "externalId",
    "name",
    "address",
    "region",
    "manager",
    "lastOrderDate",
    "businessContour",
    "businessContours",
    "businessContourStats",
    "products",
    "revenue",
    "kg",
    "potential",
}

PRESERVE_WHEN_ACTUAL_EMPTY = {
    "inn",
    "ogrn",
    "phone",
    "email",
}


try:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
except Exception:
    pass


def norm_digits(value):
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    if isinstance(value, int):
        return str(value)
    return re.sub(r"\D+", "", str(value))


def normalize_name(value):
    text = str(value or "").lower().replace("ё", "е")
    text = re.sub(r"[\"«»“”„']", " ", text)
    text = re.sub(r"[^a-zа-я0-9]+", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def client_key(client):
    external_id = str(client.get("externalId") or "").strip()
    if external_id:
        return "externalId", external_id
    inn = norm_digits(client.get("inn"))
    if inn:
        return "inn", inn
    return "name", normalize_name(client.get("name"))


def client_match_keys(client):
    keys = []
    external_id = str(client.get("externalId") or "").strip()
    if external_id:
        keys.append(("externalId", external_id))
    inn = norm_digits(client.get("inn"))
    if inn:
        keys.append(("inn", inn))
    name = normalize_name(client.get("name"))
    if name:
        keys.append(("name", name))
    return keys


def build_client_index(clients):
    index = {}
    ambiguous = set()
    for client in clients:
        for key in client_match_keys(client):
            if key in ambiguous:
                continue
            if key in index:
                index.pop(key, None)
                ambiguous.add(key)
            else:
                index[key] = client
    return index


def find_base_client(actual_client, base_index):
    for key in client_match_keys(actual_client):
        client = base_index.get(key)
        if client is not None:
            return client, key[0]
    return None, ""


def load_payload(path):
    payload = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    if not isinstance(payload, dict) or not isinstance(payload.get("clients"), list):
        raise ValueError(f"{path} must be a JSON object with a clients array")
    return payload


def resolve_actual_path(path_value):
    path = Path(path_value)
    if path.is_file():
        return path
    search_dir = path if path.is_dir() else ROOT
    patterns = ["clients_actual*.json", "*.json"] if path.is_dir() else ["clients_actual*.json"]
    candidates = []
    for pattern in patterns:
        for candidate in search_dir.glob(pattern):
            if candidate in candidates:
                continue
            try:
                payload = json.loads(candidate.read_text(encoding="utf-8-sig"))
            except Exception:
                continue
            if isinstance(payload, dict) and isinstance(payload.get("clients"), list):
                candidates.append(candidate)
    candidates.sort(key=lambda candidate: candidate.stat().st_mtime, reverse=True)
    if not candidates:
        raise FileNotFoundError(f"Actual clients export not found: {path}")
    return candidates[0]


def value_is_empty(value):
    if value is None:
        return True
    if isinstance(value, str):
        return not value.strip()
    if isinstance(value, list):
        return len(value) == 0
    return False


def is_office_sale_client(client):
    name = str(client.get("name") or "").strip().upper()
    return name in {"ОФИС/ПРОДАЖА", "ОФИС / ПРОДАЖА"}


def normalize_business_contour(client):
    contours = client.get("businessContours")
    if isinstance(contours, list):
        clean = []
        seen = set()
        for item in contours:
            text = str(item or "").strip()
            key = text.lower()
            if text and key not in seen:
                seen.add(key)
                clean.append(text)
        client["businessContours"] = clean
        client["businessContour"] = ", ".join(clean)
    else:
        text = str(client.get("businessContour") or "").strip()
        if text:
            clean = [item.strip() for item in text.split(",") if item.strip()]
            client["businessContours"] = clean
            client["businessContour"] = ", ".join(clean)
        else:
            client.setdefault("businessContours", [])
            client.setdefault("businessContour", "")


def merge_existing(actual_client, enriched_client):
    merged = deepcopy(enriched_client)
    for field in ITERATION_FIELDS:
        merged.pop(field, None)

    for field in AUTHORITATIVE_FIELDS:
        if field in actual_client:
            merged[field] = actual_client.get(field)

    for field in PRESERVE_WHEN_ACTUAL_EMPTY:
        actual_value = actual_client.get(field)
        if not value_is_empty(actual_value):
            merged[field] = actual_value
        elif field not in merged:
            merged[field] = actual_value

    if "businessContour" in actual_client and "businessContours" not in actual_client:
        merged.pop("businessContours", None)
    if "businessContours" in actual_client and "businessContour" not in actual_client:
        merged.pop("businessContour", None)

    for field in actual_client:
        if field in AUTHORITATIVE_FIELDS or field in PRESERVE_WHEN_ACTUAL_EMPTY or field in ENRICHMENT_FIELDS:
            continue
        if field not in merged:
            merged[field] = actual_client[field]

    normalize_business_contour(merged)
    return merged


def prepare_new(actual_client):
    client = deepcopy(actual_client)
    for field in ITERATION_FIELDS:
        client.pop(field, None)
    client.setdefault("okved", "")
    client.setdefault("okvedName", "")
    client.setdefault("okvedStatus", "pending")
    client.setdefault("activityType", "")
    client.setdefault("activityConfidence", "")
    client.setdefault("enrichmentSource", "")
    normalize_business_contour(client)
    return client


def should_enrich(client, is_new, scope):
    if scope == "none":
        return False
    if scope == "new" and not is_new:
        return False
    if scope == "missing" and not (is_new or not str(client.get("okved") or "").strip()):
        return False
    status = str(client.get("okvedStatus") or "").strip()
    if str(client.get("okved") or "").strip():
        return False
    if status.startswith("not_applicable") and not norm_digits(client.get("inn")):
        return False
    return True


def apply_enrichment(client, enrichment):
    client["okved"] = enrichment.get("okved") or ""
    client["okvedName"] = enrichment.get("okvedName") or ""
    client["okvedStatus"] = enrichment.get("okvedStatus") or ("found" if client["okved"] else "pending")
    client["activityType"] = enrichment.get("activityType") or "Не определен"
    client["activityConfidence"] = enrichment.get("activityConfidence") or "low"
    client["enrichmentSource"] = enrichment.get("source") or ""
    if enrichment.get("error"):
        client["enrichmentError"] = enrichment["error"]
    elif "enrichmentError" in client:
        del client["enrichmentError"]


def update_payload(actual_payload, base_enriched_payload, args):
    base_index = build_client_index(base_enriched_payload["clients"])
    cache_dir = Path(args.cache)
    cache_dir.mkdir(parents=True, exist_ok=True)

    output_clients = []
    new_count = 0
    updated_count = 0
    enriched_count = 0
    okved_found_count = 0
    errors_count = 0
    excluded_office_sale_count = 0
    matched_by = {}
    enrich_targets = []
    update_timestamp = time.strftime("%Y-%m-%dT%H:%M:%S")

    for actual_client in actual_payload["clients"]:
        if is_office_sale_client(actual_client):
            excluded_office_sale_count += 1
            continue

        base_client, match_kind = find_base_client(actual_client, base_index)
        is_new = base_client is None
        if is_new:
            client = prepare_new(actual_client)
            client["isNewInLastUpdate"] = True
            client["lastUpdateStatus"] = "new"
            client["lastUpdateAt"] = update_timestamp
            new_count += 1
        else:
            matched_by[match_kind] = matched_by.get(match_kind, 0) + 1
            client = merge_existing(actual_client, base_client)
            client["isNewInLastUpdate"] = False
            client["lastUpdateStatus"] = "existing"
            client["lastUpdateAt"] = update_timestamp
            updated_count += 1

        if should_enrich(client, is_new, args.enrich_scope):
            enrich_targets.append(client)
        output_clients.append(client)

    if args.limit > 0:
        enrich_targets = enrich_targets[: args.limit]

    for index, client in enumerate(enrich_targets, start=1):
        print(f"Enrich {index}/{len(enrich_targets)}: {client.get('inn')} {client.get('name')}", flush=True)
        enrichment = enrich_clients.enrich_one(
            client,
            cache_dir,
            args.delay,
            args.offline,
            args.fast_fail_rate_limit,
            args.enable_nalog,
        )
        apply_enrichment(client, enrichment)
        enriched_count += 1
        if client.get("okved"):
            okved_found_count += 1
        if enrichment.get("error"):
            errors_count += 1
        if args.stop_on_rate_limit and enrichment.get("rateLimited"):
            print(f"Rate limit detected: {enrichment.get('error')}", flush=True)
            break

    output_payload = deepcopy(actual_payload)
    output_payload["clients"] = output_clients
    output_payload["source"] = actual_payload.get("source") or base_enriched_payload.get("source") or "1c_actual_incremental"
    output_payload["enrichedFrom"] = {
        "actualInput": str(Path(args.actual).resolve()),
        "baseEnriched": str(Path(args.base_enriched).resolve()),
        "updatedAt": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "enrichScope": args.enrich_scope,
    }

    missing_okved = sum(1 for client in output_clients if not str(client.get("okved") or "").strip())
    report = {
        "actualClients": len(actual_payload["clients"]),
        "baseEnrichedClients": len(base_enriched_payload["clients"]),
        "updatedExisting": updated_count,
        "newClients": new_count,
        "removedFromActual": max(0, len(base_enriched_payload["clients"]) - updated_count),
        "enrichmentTargets": len(enrich_targets),
        "enrichedProcessed": enriched_count,
        "okvedFoundInThisRun": okved_found_count,
        "errorsInThisRun": errors_count,
        "excludedOfficeSale": excluded_office_sale_count,
        "matchedBy": matched_by,
        "outputClients": len(output_clients),
        "outputWithOkved": len(output_clients) - missing_okved,
        "outputMissingOkved": missing_okved,
    }
    return output_payload, report


def write_outputs(payload, report, args):
    output_path = Path(args.output)
    report_path = Path(args.report)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.parent.mkdir(parents=True, exist_ok=True)

    if args.backup and output_path.exists():
        backup_path = output_path.with_suffix(output_path.suffix + f".bak-{time.strftime('%Y%m%d-%H%M%S')}")
        shutil.copy2(output_path, backup_path)
        print(f"Backup: {backup_path}", flush=True)

    output_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8-sig")
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8-sig")
    print(json.dumps(report, ensure_ascii=False, indent=2), flush=True)
    print(output_path, flush=True)


def main():
    parser = argparse.ArgumentParser(description="Incrementally update enriched clients from a fresh 1C export.")
    parser.add_argument("--actual", default=str(DEFAULT_ACTUAL), help="Fresh clients JSON exported from actual 1C DB.")
    parser.add_argument("--base-enriched", default=str(DEFAULT_BASE_ENRICHED), help="Previous enriched clients JSON.")
    parser.add_argument("--output", default=str(DEFAULT_OUTPUT), help="Updated enriched clients JSON.")
    parser.add_argument("--report", default=str(DEFAULT_REPORT), help="Update report JSON.")
    parser.add_argument("--cache", default=str(DEFAULT_CACHE), help="OKVED enrichment cache directory.")
    parser.add_argument("--enrich-scope", choices=["new", "missing", "none"], default="new")
    parser.add_argument("--limit", type=int, default=0, help="Limit enrichment targets, useful for testing.")
    parser.add_argument("--delay", type=float, default=0.25)
    parser.add_argument("--offline", action="store_true", help="Use only cached OKVED results.")
    parser.add_argument("--fast-fail-rate-limit", action="store_true")
    parser.add_argument("--enable-nalog", action="store_true", help="Allow slower FNS PDF fallback.")
    parser.add_argument("--stop-on-rate-limit", action="store_true")
    parser.add_argument("--backup", action="store_true", help="Backup output before overwriting it.")
    args = parser.parse_args()

    actual_path = resolve_actual_path(args.actual)
    args.actual = str(actual_path)
    actual_payload = load_payload(actual_path)
    base_enriched_payload = load_payload(args.base_enriched)
    output_payload, report = update_payload(actual_payload, base_enriched_payload, args)
    write_outputs(output_payload, report, args)


if __name__ == "__main__":
    main()
