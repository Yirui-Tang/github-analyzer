@echo off
cd /d %~dp0
D:\conda\envs\github\python.exe -m uvicorn main:app --host 0.0.0.0 --port 8000
