@echo off
rem For a copy you cloned yourself. Everyone else: use the one-line installer in the README.
cd /d "%~dp0"
py -3.12 -m pip install -q --disable-pip-version-check --only-binary :all: --upgrade --target lib -r requirements.txt || (echo Python 3.12 is needed: https://www.python.org/downloads/ & pause & exit /b 1)
py -3.12 doctor.py --voice-files
py -3.12 test_core.py || (pause & exit /b 1)
echo Done. Start Glide.bat
pause
