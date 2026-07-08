@echo off
setlocal

set "FLOW_DIR=%~dp0"
set "ROOT=%FLOW_DIR%.."
set "INPUT_DIR=%FLOW_DIR%input"
set "OUTPUT_DIR=%FLOW_DIR%output"
set "PY=python"

if not exist "%INPUT_DIR%" mkdir "%INPUT_DIR%"
if not exist "%OUTPUT_DIR%" mkdir "%OUTPUT_DIR%"

set "BASE_ENRICHED=%OUTPUT_DIR%\clients.enriched.json"
if not exist "%BASE_ENRICHED%" set "BASE_ENRICHED=%ROOT%\clients.enriched.json"

echo Input: %INPUT_DIR%
echo Base enriched: %BASE_ENRICHED%
echo Output: %OUTPUT_DIR%

%PY% "%ROOT%\tools\update_enriched_clients.py" ^
  --actual "%INPUT_DIR%" ^
  --base-enriched "%BASE_ENRICHED%" ^
  --output "%OUTPUT_DIR%\clients.enriched.json" ^
  --report "%OUTPUT_DIR%\clients.enrichment_report.json" ^
  --enrich-scope new ^
  --fast-fail-rate-limit ^
  --stop-on-rate-limit ^
  --backup

if errorlevel 1 (
  echo Client enrichment failed.
  exit /b 1
)

%PY% "%ROOT%\tools\build_clients_excel.py" ^
  --input "%OUTPUT_DIR%\clients.enriched.json" ^
  --output "%OUTPUT_DIR%\clients_1c_okved.xlsx"

if errorlevel 1 (
  echo Excel build failed.
  exit /b 1
)

echo Done.
echo JSON: %OUTPUT_DIR%\clients.enriched.json
echo Excel: %OUTPUT_DIR%\clients_1c_okved.xlsx
