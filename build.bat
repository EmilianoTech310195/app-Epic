@echo off
setlocal
cd /d "%~dp0"

set PY=py
where py >nul 2>nul || set PY=python
%PY% --version >nul 2>nul || (
  echo Necesitas Python 3.10 o mas nuevo: https://www.python.org/downloads/
  echo Marca "Add python.exe to PATH" al instalarlo.
  pause
  exit /b 1
)

echo === Creando entorno ===
%PY% -m venv .venv || (pause & exit /b 1)
call .venv\Scripts\activate.bat

echo === Instalando dependencias ===
python -m pip install --upgrade pip
pip install -r requirements.txt pyinstaller || (pause & exit /b 1)

echo === Compilando EpicClaimer.exe ===
pyinstaller --noconfirm --clean --onefile --noconsole --name EpicClaimer --collect-all playwright epic_claimer.py || (pause & exit /b 1)

echo.
echo ============================================
echo  Listo: %~dp0dist\EpicClaimer.exe
echo ============================================
pause
