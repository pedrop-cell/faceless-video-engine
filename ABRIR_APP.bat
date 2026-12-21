@echo off
rem Abre o app Canal Dark. Se faltar alguma biblioteca, instala antes.
cd /d "%~dp0"
set "PY="
py -3 --version >nul 2>&1 && set "PY=py -3"
if not defined PY python --version >nul 2>&1 && set "PY=python"
if not defined PY (
  echo O Python nao foi encontrado. Rode o INSTALAR.bat primeiro.
  pause
  exit /b 1
)
%PY% -c "import flask, edge_tts, dotenv, requests, pyflakes, googleapiclient, PIL" >nul 2>&1
if errorlevel 1 (
  echo Instalando o que falta, so na primeira vez...
  %PY% -m pip install -r requirements.txt --quiet
  if errorlevel 1 (
    echo A instalacao falhou. Confira a internet e tente de novo.
    pause
    exit /b 1
  )
)
%PY% app.py --detach
if errorlevel 1 pause
