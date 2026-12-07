@echo off
cd /d "%~dp0"
echo Cleaning old build...
rem dist is NOT deleted: it holds config.json and library.db beside the exe.
if exist build rmdir /s /q build
if exist FilmApp.spec del FilmApp.spec
if exist Framed.spec del Framed.spec
if exist dist\FilmApp.exe del dist\FilmApp.exe
set ICON=
if exist icon.ico set ICON=--icon icon.ico
python -m PyInstaller --noconfirm --clean --name Framed --onefile --windowed %ICON% --add-data "templates;templates" --add-data "static;static" app.py
echo.
if exist dist\Framed.exe (echo Done: dist\Framed.exe) else (echo BUILD FAILED)
pause
