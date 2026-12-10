@echo off
cd /d "%~dp0"
py -m pip install -r requirements.txt
if errorlevel 1 (
 echo Could not install pyserial. Check Python and internet connection.
 pause
 exit /b 1
)
py UNOdec_Control_Panel.py
pause
