# Развёртывание на компьютере без интернета

Приложение полностью локальное: нужны Python, Ollama с моделями и, для
`.doc`, LibreOffice.

---

## На компьютере с интернетом

1. Скачайте установщики:

   | Программа | Ссылка |
   |---|---|
   | Python 3.9+ | https://www.python.org/downloads/windows/ |
   | Ollama | https://ollama.com/download |
   | LibreOffice (для `.doc`) | https://ru.libreoffice.org/download/ |
   | Tesseract (для сканов, необязательно) | https://github.com/UB-Mannheim/tesseract/wiki |

2. Скачайте Python-зависимости в папку `wheels`:

   ```bat
   python -m pip download -r requirements.txt -d wheels
   ```

   Если нужны сканы, добавьте OCR-зависимости:

   ```bat
   python -m pip download -r requirements-ocr.txt -d wheels
   ```

3. Скачайте модели:

   ```bat
   ollama pull qwen2.5:7b
   ollama pull llama3.1:8b
   ```

   Каталог моделей: `C:\Users\<Имя>\.ollama\models`
   (Linux/macOS: `~/.ollama/models`).

4. Скопируйте на флешку:

   - папку проекта целиком (без `data`, `__pycache__`, `.git`, `.pytest_cache`);
   - папку `wheels`;
   - папку `models` из `.ollama`;
   - установщики Python, Ollama, LibreOffice, Tesseract;
   - при необходимости `rus.traineddata` для Tesseract.

---

## На компьютере без интернета

1. Установите Python (отметьте «Add Python to PATH»), Ollama и, при
   необходимости, LibreOffice и Tesseract. Перезагрузите компьютер.
2. Скопируйте папку `models` в `C:\Users\<Имя>\.ollama\models`.
3. Скопируйте проект в любую папку, например `C:\Аннотатор`.
4. Установите зависимости из локальных колёс:

   ```bat
   cd C:\Аннотатор
   python -m pip install --no-index --find-links=wheels -r requirements.txt
   ```

   Для OCR дополнительно:

   ```bat
   python -m pip install --no-index --find-links=wheels -r requirements-ocr.txt
   ```

5. Проверьте модели и запустите:

   ```bat
   ollama list
   python run.py
   ```

   Браузер откроется на <http://127.0.0.1:8000>. Если Ollama не отвечает,
   запустите её командой `ollama serve`.

---

## Если нужны сканы и изображения (OCR)

1. Установите Tesseract с русским языком:
   - Windows: <https://github.com/UB-Mannheim/tesseract/wiki> (при установке
     отметьте Russian);
   - Linux: `sudo apt install tesseract-ocr tesseract-ocr-rus`.
2. Установите Python-обвязку:

   ```bat
   python -m pip install -r requirements-ocr.txt
   ```

3. Проверьте языки:

   ```bat
   tesseract --list-langs
   ```

   Если `rus` нет, скачайте `rus.traineddata`
   (https://github.com/tesseract-ocr/tessdata_fast) и положите в папку
   `Tesseract-OCR\tessdata`. Если прав на `Program Files` нет, создайте
   `%LOCALAPPDATA%\Tesseract-OCR\tessdata`, скопируйте туда `eng` и `osd`,
   добавьте `rus` и задайте `TESSDATA_PREFIX` на эту папку.

4. Если Tesseract установлен в нестандартное место, задайте
   `TESSERACT_CMD` с полным путём к `tesseract.exe`.

5. При необходимости задайте языки: `set OCR_LANG=rus+eng`.
   Без Tesseract приложение продолжит работать, но сканы будут пропускаться
   с сообщением об OCR.

---

## Возможные проблемы

| Симптом | Что делать |
|---|---|
| «Ollama недоступна» | Запустите `ollama serve`; проверьте `http://127.0.0.1:11434`. |
| В списке нет моделей | `ollama list`; скачайте модель: `ollama pull qwen2.5:7b`. |
| Модель слишком тяжёлая | Возьмите 3–8B; большие модели требуют много ОЗУ/VRAM. |
| `.doc` пропускается | Установите LibreOffice или сохраните файл как `.docx`. |
| PDF-скан не читается | Установите Tesseract и `requirements-ocr.txt`; проверьте журнал OCR. |
| Порт 8000 занят | Задайте другой: `set PORT=8001` и `python run.py`. |
| Долго обрабатывается | Первый запуск грузит модель в память; следите за журналом. |
| CUDA error: device kernel image is invalid (RTX 5090) | Выполните `setx OLLAMA_LLM_LIBRARY cuda_v12` и `setx OLLAMA_FLASH_ATTENTION 0`, перезапустите Ollama. |

## Обновление версии

1. Остановите приложение (`Ctrl+C`).
2. Замените файлы проекта (папку `data` можно удалить — это временные данные).
3. Повторите установку зависимостей.
4. Запустите снова: `python run.py`.
