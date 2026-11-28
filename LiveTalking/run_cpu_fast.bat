@echo off
chcp 65001 >nul
set OMP_NUM_THREADS=16
set MKL_NUM_THREADS=16
call C:\Programmingneeds\miniconda3\Scripts\activate.bat livetalking
cd /d "%~dp0"
python app.py --transport webrtc --model wav2lip --avatar_id wav2lip256_avatar1 --batch_size 8 --max_session 1
pause
