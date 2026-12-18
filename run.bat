@echo off
cd /d "%~dp0"

set PYV=
py -3.12 -c "import sys" >nul 2>&1 && set PYV=3.12
if not defined PYV py -3.11 -c "import sys" >nul 2>&1 && set PYV=3.11
if not defined PYV py -3.10 -c "import sys" >nul 2>&1 && set PYV=3.10
if not defined PYV goto nopython

if not exist venv\Scripts\python.exe goto makevenv
venv\Scripts\python.exe -c "import sys;sys.exit(0 if sys.version_info[1]<=12 else 1)" >nul 2>&1
if errorlevel 1 goto resetvenv
goto runapp

:resetvenv
echo Xoa moi truong cu tao bang Python khong phu hop...
rmdir /s /q venv

:makevenv
echo Lan dau chay: tao moi truong bang Python %PYV% va cai thu vien. Can Internet, mat vai phut...
py -%PYV% -m venv venv
if errorlevel 1 goto fail
call venv\Scripts\activate.bat
python -m pip install -U pip wheel
pip install -r requirements.txt
if errorlevel 1 goto fail
nvidia-smi >nul 2>&1
if errorlevel 1 goto start
echo Phat hien GPU NVIDIA: cai PyTorch ban CUDA de OCR chay bang GPU...
pip install --upgrade torch torchvision --index-url https://download.pytorch.org/whl/cu128
if errorlevel 1 echo Khong cai duoc ban CUDA, se chay bang CPU. Co the chay enable_gpu.bat sau.
goto start

:runapp
call venv\Scripts\activate.bat

:start
python -c "import docx, reportlab" >nul 2>&1
if errorlevel 1 (
  echo Cai bo sung thu vien xuat DOCX va PDF...
  pip install python-docx reportlab
  if errorlevel 1 goto fail
)
python -c "import rfdetr; import safetensors" >nul 2>&1
if errorlevel 1 (
  echo Cai thu vien detector RF-DETR-Seg 2XLarge...
  pip install -r requirements.txt
  if errorlevel 1 goto fail
)
python main.py
if errorlevel 1 pause
exit /b 0

:nopython
echo Khong tim thay Python 3.10 den 3.12 tren may.
echo Dang thu cai Python 3.12 bang winget...
winget install -e --id Python.Python.3.12 --accept-package-agreements --accept-source-agreements
echo.
echo Cai xong thi DONG cua so nay va chay lai run.bat.
echo Neu winget loi, tai Python 3.12 tai python.org roi chay lai.
pause
exit /b 1

:fail
echo Co loi khi cai dat. Chup man hinh cua so nay gui lai.
pause
exit /b 1
