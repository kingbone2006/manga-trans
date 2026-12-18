@echo off
cd /d "%~dp0"
echo ============================================================
echo  Bat GPU NVIDIA cho MangaTrans: cai PyTorch ban CUDA (2-3 GB)
echo ============================================================
timeout /t 3 /nobreak >nul
if not exist venv\Scripts\activate.bat goto novenv
call venv\Scripts\activate.bat
python -m pip install --upgrade torch torchvision --index-url https://download.pytorch.org/whl/cu128
if errorlevel 1 python -m pip install --upgrade torch torchvision --index-url https://download.pytorch.org/whl/cu126
if errorlevel 1 goto fail
python -c "import torch;print('CUDA san sang:',torch.cuda.is_available())"
echo Xong. Dang mo lai MangaTrans...
call run.bat
exit /b 0
:novenv
echo Chua co thu muc venv. Hay chay run.bat truoc.
pause
exit /b 1
:fail
echo Cai PyTorch CUDA that bai. Kiem tra mang / driver NVIDIA roi chay lai enable_gpu.bat
pause
exit /b 1
