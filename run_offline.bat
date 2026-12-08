@echo off
chcp 65001 >nul
title Аннотирование документов
echo ============================================================
echo   Аннотирование документов - запуск через Docker
echo ============================================================
echo.

docker --version >nul 2>&1
if %errorlevel% neq 0 (
    echo [ОШИБКА] Docker не найден. Установите Docker Desktop и перезагрузите ПК.
    pause
    exit /b 1
)

echo [1/4] Проверка образа...
docker image inspect annotator:2 >nul 2>&1
if %errorlevel% neq 0 (
    if exist annotator.tar (
        echo       Загрузка образа из annotator.tar...
        docker load -i annotator.tar
        if %errorlevel% neq 0 (
            echo [ОШИБКА] Не удалось загрузить образ.
            pause
            exit /b 1
        )
    ) else (
        echo [ОШИБКА] Образ annotator:2 не найден и файла annotator.tar нет.
        pause
        exit /b 1
    )
)
echo       Образ готов.

echo [2/4] Проверка Ollama...
powershell -NoProfile -Command "try { (Invoke-WebRequest -UseBasicParsing http://127.0.0.1:11434/api/tags -TimeoutSec 3) | Out-Null; exit 0 } catch { exit 1 }"
if %errorlevel% neq 0 (
    echo       [!] Ollama не отвечает. Запустите Ollama и повторите.
    echo           Проверка: ollama list
) else (
    echo       Ollama доступна.
)

echo [3/4] Запуск контейнера...
docker compose up -d
if %errorlevel% neq 0 (
    echo [ОШИБКА] Не удалось запустить контейнер. Логи: docker compose logs
    pause
    exit /b 1
)
echo       Контейнер запущен.

echo [4/4] Ожидание сервера...
timeout /t 6 /nobreak >nul
start "" http://localhost:8000

echo.
echo ============================================================
echo   Готово: http://localhost:8000
echo ============================================================
echo.
echo В интерфейсе выберите модели, папку с документами и папку результатов.
echo Если работаете с папками, смонтируйте их в docker-compose.yml.
echo.
echo Остановка:  docker compose down
echo Логи:       docker compose logs -f
echo.
pause
