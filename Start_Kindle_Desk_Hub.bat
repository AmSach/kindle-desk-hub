@echo off
cd /d "E:\kindle-desk-hub"
set PYTHONPATH=E:\kindle-desk-hub\src
start "" http://127.0.0.1:8787
python -m kindle_desk_hub.app
pause
