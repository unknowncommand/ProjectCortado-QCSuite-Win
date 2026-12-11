@echo off
setlocal
echo ============================================================
echo  Building Project Cortado - QC Suite (Windows x64)
echo ============================================================
python -m pip install --upgrade pip
pip install -r requirements.txt
pyinstaller --noconfirm --clean ProjectCortadoQCSuite.spec
echo.
echo Build complete! Output folder:
echo   dist\Project Cortado - QC Suite\Project Cortado - QC Suite.exe
pause
