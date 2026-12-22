@echo off
rem Apaga o Canal Dark e tudo o que ele criou. Pede confirmacao antes.
cd /d "%~dp0"
set "PY="
py -3 --version >nul 2>&1 && set "PY=py -3"
if not defined PY python --version >nul 2>&1 && set "PY=python"
if not defined PY (
  echo O Python nao foi encontrado. Apague esta pasta a mao.
  pause
  exit /b 1
)
set PYTHONUTF8=1
chcp 65001 >nul
%PY% team\uninstall.py
cd /d "%TEMP%" & pause & exit
