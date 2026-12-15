@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"

echo ============================================
echo  打包 WorkBuddy 账号迁移工具 为单文件 exe
echo ============================================

set PY=E:\Python314\python.exe
if not exist "%PY%" set PY=python

echo [1/3] 检查 PyInstaller ...
"%PY%" -m PyInstaller --version >nul 2>&1
if errorlevel 1 (
    echo   未安装，正在安装 ...
    "%PY%" -m pip install --quiet pyinstaller || goto :fail
)

echo [2/3] 开始打包 ...
"%PY%" -m PyInstaller ^
  --noconfirm --clean --onefile --windowed ^
  --name "WorkBuddy账号迁移工具" ^
  --add-data "common.py;." ^
  --add-data "export_account.py;." ^
  --add-data "import_account.py;." ^
  --add-data "convert_to_claude_source.py;." ^
  --hidden-import tkinter ^
  --hidden-import tkinter.ttk ^
  --hidden-import tkinter.filedialog ^
  --hidden-import tkinter.messagebox ^
  wb_migrate_gui.py || goto :fail

echo [3/3] 完成
echo.
echo 产物：dist\WorkBuddy账号迁移工具.exe
echo.
goto :end

:fail
echo.
echo [X] 打包失败，请查看上面的错误信息
exit /b 1

:end
endlocal
