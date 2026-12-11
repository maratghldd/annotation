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

1. На ПК с интернетом скачайте установщики Python, Ollama, LibreOffice
   и (для сканов) Tesseract, а также зависимости в папку `wheels`:

   ```bat
   python -m pip download -r requirements.txt -d wheels
   ```

2. Скачайте модели через `ollama pull` и скопируйте каталог
   `C:\Users\<Имя>\.ollama\models`.
3. Перенесите на флешке проект, `wheels`, `models` и установщики.
4. На офлайн-компьютере установите программы, скопируйте модели
   в `C:\Users\<Имя>\.ollama\models`, установите зависимости:

   ```bat
   python -m pip install --no-index --find-links=wheels -r requirements.txt
   ```

5. Запустите `python run.py` и откройте <http://127.0.0.1:8000>.

Подробно: [DEPLOYMENT.md](DEPLOYMENT.md).
