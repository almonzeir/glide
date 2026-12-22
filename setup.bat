@echo off
cd /d "%~dp0"
echo Installing Glide...
py -3.12 -m venv .venv || (echo Python 3.12 is needed: https://www.python.org/downloads/ & pause & exit /b 1)
.venv\Scripts\python -m pip install -q --upgrade pip
.venv\Scripts\python -m pip install -q -r requirements.txt || (echo Installing the packages failed. & pause & exit /b 1)
.venv\Scripts\python -c "import glide; glide.get_voice()" || echo The "Hey Jarvis" voice files could not be downloaded. Typing still works.
.venv\Scripts\python test_core.py || (pause & exit /b 1)
echo.
echo Done. Put your free Gemini key in %USERPROFILE%\.gemini-key.txt, then start Glide.bat
pause
