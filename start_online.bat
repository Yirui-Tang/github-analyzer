@echo off
cd /d %~dp0github_backend
start "GitMentor API" D:\conda\envs\github\python.exe -m uvicorn main:app --host 0.0.0.0 --port 8000
timeout /t 3 /nobreak >nul
echo 正在创建公网隧道，请稍候...
npx --yes cloudflared tunnel --url http://127.0.0.1:8000
