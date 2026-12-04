# Быстрый старт

## Обычный запуск

1. Установите [Ollama](https://ollama.com/download) и запустите её.
2. Скачайте модель:

   ```bash
   ollama pull qwen2.5:7b
   ```

3. Установите зависимости и запустите:

   ```bash
   python -m pip install -r requirements.txt
   python run.py
   ```

4. Откройте <http://127.0.0.1:8000>, выберите модели, укажите папки
   и нажмите «Запустить».

## Офлайн-компьютер

1. На ПК с интернетом запустите `prepare_flash_drive.bat` — он соберёт
   Docker-образ и подготовит папку `FLASH_DRIVE_READY`.
2. Скопируйте её на флешку вместе с установщиками Docker Desktop и Ollama.
3. На офлайн-компьютере установите программы, перенесите модели
   в `C:\Users\<Имя>\.ollama\models`.
4. Запустите `run_offline.bat` и откройте <http://localhost:8000>.

Подробно: [DEPLOYMENT.md](DEPLOYMENT.md).
