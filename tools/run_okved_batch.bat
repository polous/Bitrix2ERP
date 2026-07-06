@echo off
setlocal
cd /d C:\Development\Bitrix2ERP

python tools\enrich_clients.py ^
  --use-queue ^
  --batch-size 10 ^
  --stop-on-rate-limit ^
  --delay-min 90 ^
  --delay-max 180 ^
  --delay 0

python tools\enrich_clients.py --build-queue
python tools\enrich_clients.py --offline

endlocal
