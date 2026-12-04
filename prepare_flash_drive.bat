@echo off
chcp 65001 >nul
title Подготовка флешки для офлайн-компьютера
echo ============================================================
echo   Подготовка проекта для переноса без интернета
echo ============================================================
echo.

docker --version >nul 2>&1
if %errorlevel% neq 0 (
    echo [ОШИБКА] Docker не найден. Установите Docker Desktop.
    pause
    exit /b 1
)

echo [1/4] Сборка Docker-образа...
docker build -t annotator:2 .
if %errorlevel% neq 0 (
    echo [ОШИБКА] Не удалось собрать образ.
    pause
    exit /b 1
)
echo       Готово.

echo [2/4] Сохранение образа в annotator.tar...
docker save annotator:2 -o annotator.tar
if %errorlevel% neq 0 (
    echo [ОШИБКА] Не удалось сохранить образ.
    pause
    exit /b 1
)
echo       Готово.

echo [3/4] Копирование файлов проекта...
for /d /r %%d in (__pycache__) do @if exist "%%d" rmdir /s /q "%%d"
if exist .pytest_cache rmdir /s /q .pytest_cache
if exist FLASH_DRIVE_READY rmdir /s /q FLASH_DRIVE_READY
mkdir FLASH_DRIVE_READY

copy /Y app.py               FLASH_DRIVE_READY\
copy /Y config.py            FLASH_DRIVE_READY\
copy /Y run.py               FLASH_DRIVE_READY\
copy /Y requirements.txt     FLASH_DRIVE_READY\
copy /Y requirements-ocr.txt FLASH_DRIVE_READY\
copy /Y Dockerfile           FLASH_DRIVE_READY\
copy /Y docker-compose.yml   FLASH_DRIVE_READY\
copy /Y DEPLOYMENT.md        FLASH_DRIVE_READY\
copy /Y QUICK_START.md       FLASH_DRIVE_READY\
copy /Y README.md            FLASH_DRIVE_READY\
copy /Y run_offline.bat      FLASH_DRIVE_READY\
copy /Y annotator.tar        FLASH_DRIVE_READY\

xcopy /E /I /Y core      FLASH_DRIVE_READY\core >nul
xcopy /E /I /Y prompts   FLASH_DRIVE_READY\prompts >nul
xcopy /E /I /Y templates FLASH_DRIVE_READY\templates >nul
xcopy /E /I /Y static    FLASH_DRIVE_READY\static >nul
echo       Готово.

echo [4/4] Копирование моделей Ollama...
if exist "%USERPROFILE%\.ollama\models" (
    xcopy /E /I /Y "%USERPROFILE%\.ollama\models" FLASH_DRIVE_READY\ollama_models >nul
    echo       Модели скопированы.
) else (
    echo       [!] Каталог моделей не найден: %USERPROFILE%\.ollama\models
    echo           Скачайте модели: ollama pull qwen2.5:7b
)

echo.
echo ============================================================
echo   ГОТОВО
echo ============================================================
echo.
echo Папка FLASH_DRIVE_READY содержит:
echo   - файлы проекта и annotator.tar (Docker-образ);
echo   - ollama_models (модели Ollama);
echo   - run_offline.bat для запуска.
echo.
echo Скопируйте её на флешку вместе с установщиками:
echo   - Docker Desktop: https://www.docker.com/products/docker-desktop/
echo   - Ollama:         https://ollama.com/download
echo.
pause
