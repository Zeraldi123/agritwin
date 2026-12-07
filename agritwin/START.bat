@echo off
title AgriTwin Auto-Launcher
color 0A

:: Pindah otomatis ke folder tempat file .bat ini berada
cd /d "%~dp0"

echo ===================================================
echo        MEMULAI SISTEM AGRITWIN OTOMATIS
echo ===================================================
echo.

:: 1. Jalankan Mosquitto MQTT Broker di jendela terpisah
echo [1/4] Menjalankan Mosquitto Broker...
start "Mosquitto MQTT Broker" "C:\Program Files\mosquitto\mosquitto.exe" -c mosquitto.conf -v

:: Beri jeda 2 detik agar broker siap menerima koneksi
timeout /t 2 /nobreak >nul

:: 2. Jalankan Collector (pengambil data MQTT ke database SQLite)
echo [2/4] Menjalankan Collector (collector.py)...
start "AgriTwin Collector" cmd /k "python collector.py"

:: Beri jeda 2 detik agar collector terhubung ke broker
timeout /t 2 /nobreak >nul

:: 3. Jalankan Web Dashboard Streamlit lewat modul Python
echo [3/4] Menjalankan Server Web Streamlit (app.py)...
start "AgriTwin Web Server" cmd /k "python -m streamlit run app.py --server.headless true"

:: Beri jeda 4 detik agar server web siap diakses
timeout /t 4 /nobreak >nul

:: 4. Buka langsung di Google Chrome
echo [4/4] Membuka Dashboard di Google Chrome...
start chrome "http://localhost:8501"

echo.
echo ===================================================
echo  SEMUA LAYANAN BERHASIL DIJALANKAN!
echo  Biarkan 3 jendela terminal tetap terbuka saat pakai.
echo ===================================================
timeout /t 3 /nobreak >nul
exit