@echo off
cd /d C:\Users\jan23\quant_trading
REM HYPERLIQUID_PRIVATE_KEY must be set in system environment or .env file
C:\Users\jan23\quant_trading\.venv\Scripts\python.exe grid_trend_strategy.py >> grid_trend.log 2>&1
