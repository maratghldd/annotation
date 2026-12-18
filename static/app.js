/* Аннотатор документов — клиент без зависимостей */
(() => {
  'use strict';

  const KEY_THEME = 'annotator.theme';
  const KEY_MODELS = 'annotator.models';
  const KEY_PARAMS = 'annotator.params';
  const KEY_TOGGLES = 'annotator.toggles';
  const KEY_TASK = 'annotator.task';

  const TERMINAL = ['completed', 'failed', 'cancelled'];
  const STATUS_LABELS = {
    queued: ['В очереди', 'is-accent'],
    running: ['Обработка', 'is-accent'],
    completed: ['Готово', 'is-ok'],
    failed: ['Ошибка', 'is-err'],
    cancelled: ['Остановлено', 'is-warn'],
  };
  const PROMPT_ORDER = ['translate', 'digest', 'annotate', 'review', 'fix', 'chat'];

  const state = {
    config: null,
    models: [],
    loaded: new Set(),
    connected: false,
    connError: '',
    taskId: null,
    task: null,
    pollTimer: null,
    pollFailures: 0,
    logOffset: 0,
    logSeq: 0,
    pollGeneration: 0,
    results: [],
    filter: 'all',
    search: '',
    sort: { key: 'relative_path', asc: true },
    params: {},
    prompts: null,
    promptName: 'translate',
    browse: { target: null, path: '', parent: null },
    chat: { taskId: null, resultId: null, messages: [], busy: false, mode: 'auto' },
  };

  const $ = (id) => document.getElementById(id);
  const $$ = (selector, root = document) => Array.from(root.querySelectorAll(selector));

  // --------------------------------------------------------------- утилиты

  function icon(name, extra = '') {
    return `<svg class="icon ${extra}" aria-hidden="true"><use href="#i-${name}"></use></svg>`;
  }

  function escapeHtml(value) {
    return String(value === undefined || value === null ? '' : value).replace(
      /[&<>"']/g,
      (char) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[char]),
    );
  }

  function readJson(key, fallback) {
    try {
      const raw = localStorage.getItem(key);
      return raw ? JSON.parse(raw) : fallback;
    } catch (error) {
      return fallback;
    }
  }

  function toInt(value, fallback, minimum, maximum) {
    const parsed = Number.parseInt(value, 10);
    if (!Number.isFinite(parsed)) return fallback;
    return Math.min(maximum, Math.max(minimum, parsed));
  }

  function formatNumber(value) {
    return new Intl.NumberFormat('ru-RU').format(Number(value) || 0);
  }

  function formatDuration(seconds) {
    const total = Math.max(0, Math.round(Number(seconds) || 0));
    if (total < 60) return `${total} с`;
    const minutes = Math.floor(total / 60);
    const rest = total % 60;
    return `${minutes}:${String(rest).padStart(2, '0')}`;
  }

  function pluralizeRu(count, one, few, many) {
    const value = Math.abs(Number(count) || 0);
    const lastTwo = value % 100;
    const last = value % 10;
    if (lastTwo >= 11 && lastTwo <= 14) return many;
    if (last === 1) return one;
    if (last >= 2 && last <= 4) return few;
    return many;
  }

  function modelCountLabel(count) {
    return `${count} ${pluralizeRu(count, 'модель', 'модели', 'моделей')}`;
  }

  function debounce(fn, delay) {
    let timer = null;
    return (...args) => {
      clearTimeout(timer);
      timer = setTimeout(() => fn(...args), delay);
    };
  }

  async function api(path, options = {}) {
    const init = { method: options.method || 'GET', headers: {} };
    if (options.json !== undefined) {
      init.headers['Content-Type'] = 'application/json';
      init.body = JSON.stringify(options.json);
    } else if (options.body) {
      init.body = options.body;
    }

    let response;
    try {
      response = await fetch(path, init);
    } catch (error) {
      throw new Error('Не удалось связаться с сервером. Приложение запущено?');
    }

    const text = await response.text();
    let data = null;
    if (text) {
      try {
        data = JSON.parse(text);
      } catch (error) {
        data = null;
      }
    }

    if (!response.ok) {
      const detail = data && data.detail ? data.detail : `Ошибка ${response.status}`;
      throw new Error(typeof detail === 'string' ? detail : JSON.stringify(detail));
    }
    return data;
  }

  function toast(message, variant = 'info', timeout = 4200) {
    const container = $('toasts');
    const icons = { success: 'check', error: 'alert', warn: 'alert', info: 'info' };
    const element = document.createElement('div');
    element.className = `toast toast--${variant}`;
    element.innerHTML = `${icon(icons[variant] || 'info')}<span>${escapeHtml(message)}</span>`;
    container.appendChild(element);

    while (container.children.length > 4) {
      container.removeChild(container.firstElementChild);
    }

    setTimeout(() => {
      element.style.opacity = '0';
      element.style.transform = 'translateY(4px)';
      setTimeout(() => element.remove(), 180);
    }, timeout);
  }

  async function copyText(text) {
    try {
      await navigator.clipboard.writeText(text);
      return true;
    } catch (error) {
      const area = document.createElement('textarea');
      area.value = text;
      area.style.position = 'fixed';
      area.style.opacity = '0';
      document.body.appendChild(area);
      area.select();
      let ok = false;
      try {
        ok = document.execCommand('copy');
      } catch (copyError) {
        ok = false;
      }
      area.remove();
      return ok;
    }
  }

  // ----------------------------------------------------------------- тема

  function applyTheme(theme) {
    document.documentElement.dataset.theme = theme;
    localStorage.setItem(KEY_THEME, theme);
    const use = document.querySelector('#btnTheme use');
    if (use) use.setAttribute('href', theme === 'dark' ? '#i-sun' : '#i-moon');
  }

  function initTheme() {
    const saved = localStorage.getItem(KEY_THEME);
    const preferred = window.matchMedia && window.matchMedia('(prefers-color-scheme: dark)').matches
      ? 'dark'
      : 'light';
    applyTheme(saved || preferred);
  }

  function toggleTheme() {
    applyTheme(document.documentElement.dataset.theme === 'dark' ? 'light' : 'dark');
  }

  // ------------------------------------------------------------- конфигурация

  async function loadConfig() {
    try {
      state.config = await api('/api/config');
    } catch (error) {
      toast(error.message, 'error', 7000);
      state.config = {
        ollama_url: 'http://127.0.0.1:11434',
        max_upload_mb: 50,
        supported_extensions: ['.docx', '.doc', '.pdf'],
        defaults: {
          enable_translation: true,
          enable_review: true,
          max_annotation_chars: 800,
          max_review_iterations: 1,
          chunk_chars: 6000,
          max_chunks: 12,
        },
        limits: {},
      };
    }

    const savedParams = readJson(KEY_PARAMS, {});
    state.params = { ...(state.config.defaults || {}), ...(savedParams || {}) };

    $('maxAnnotationChars').value = state.params.max_annotation_chars;
    $('maxReviewIterations').value = state.params.max_review_iterations;
    $('maxUploadHint').textContent = state.config.max_upload_mb;
    $('ollamaUrlFooter').textContent = state.config.ollama_url;

    const toggles = readJson(KEY_TOGGLES, null);
    $('enableTranslation').checked = toggles
      ? Boolean(toggles.enable_translation)
      : state.params.enable_translation !== false;
    $('enableReview').checked = toggles
      ? Boolean(toggles.enable_review)
      : state.params.enable_review !== false;
  }

  function saveParams() {
    state.params = {
      ...state.params,
      max_annotation_chars: toInt($('maxAnnotationChars').value, 800, 200, 4000),
      max_review_iterations: toInt($('maxReviewIterations').value, 2, 1, 5),
    };
    localStorage.setItem(KEY_PARAMS, JSON.stringify(state.params));
  }

  function saveToggles() {
    localStorage.setItem(
      KEY_TOGGLES,
      JSON.stringify({
        enable_translation: $('enableTranslation').checked,
        enable_review: $('enableReview').checked,
      }),
    );
  }

  // -------------------------------------------------------------- модели

  async function refreshModels(notify = false) {
    const pill = $('connPill');
    pill.className = 'pill is-busy';
    $('connText').textContent = 'Проверка…';

    try {
      const data = await api('/api/models');
      state.models = data.models || [];
      state.loaded = new Set(data.loaded || []);
      state.connected = true;
      state.connError = '';
      renderModelSelects();
      updateConnectionPill();
      if (notify) toast(`Найдено: ${modelCountLabel(state.models.length)}`, 'success', 2200);
    } catch (error) {
      state.models = [];
      state.loaded = new Set();
      state.connected = false;
      state.connError = error.message;
      renderModelSelects();
      updateConnectionPill();
      if (notify) toast(error.message, 'error', 7000);
    }
  }

  function updateConnectionPill() {
    const pill = $('connPill');
    const ok = state.connected;
    pill.className = `pill ${ok ? 'is-ok' : 'is-err'}`;
    $('connText').textContent = ok ? modelCountLabel(state.models.length) : 'Ollama недоступна';
    pill.title = ok
      ? `Подключено: ${state.config ? state.config.ollama_url : ''}`
      : state.connError || 'Нет подключения к Ollama';

    let hint = '';
    if (!ok) {
      hint = 'Запустите Ollama: ollama serve — затем нажмите «Обновить».';
    } else if (!state.models.length) {
      hint = 'Модели не найдены. Скачайте: ollama pull qwen2.5:7b';
    } else if (state.loaded.size) {
      hint = `В памяти: ${state.loaded.size}`;
    }
    $('modelsHint').textContent = hint;
  }

  function renderModelSelects() {
    const ids = ['translateModel', 'annotateModel', 'reviewModel'];
    const saved = readJson(KEY_MODELS, {});
    const keys = { translateModel: 'translate', annotateModel: 'annotate', reviewModel: 'review' };

    ids.forEach((id) => {
      const select = $(id);
      const previous = select.value || (saved ? saved[keys[id]] : '') || '';
      select.innerHTML = '';

      if (!state.connected) {
        const option = new Option('Ollama недоступна', '');
        option.disabled = true;
        option.selected = true;
        select.appendChild(option);
        select.disabled = true;
        return;
      }

      select.disabled = false;
      if (!state.models.length) {
        const option = new Option('Нет доступных моделей', '');
        option.disabled = true;
        option.selected = true;
        select.appendChild(option);
        return;
      }

      const placeholder = new Option('Выберите модель', '');
      placeholder.disabled = true;
      placeholder.selected = true;
      select.appendChild(placeholder);

      state.models.forEach((model) => {
        const sizeGb = Number(model.size || 0) / (1024 ** 3);
        const parts = [model.name];
        if (sizeGb) parts.push(`${sizeGb.toFixed(1)} ГБ`);
        if (model.loaded) parts.push('в памяти');
        if (sizeGb > 30) parts.push('может не поместиться в VRAM');
        const label = parts.join(' · ');
        const option = new Option(label, model.name);
        select.appendChild(option);
      });

      if (previous && state.models.some((model) => model.name === previous)) {
        select.value = previous;
      }
    });
  }

  function collectModels() {
    return {
      translate_model: $('translateModel').value,
      annotate_model: $('annotateModel').value,
      review_model: $('reviewModel').value,
    };
  }

  function validateModels() {
    if (!state.connected) {
      toast('Ollama недоступна. Запустите её и обновите список моделей.', 'error', 6000);
      return false;
    }
    const models = collectModels();
    const missing = [];
    if (!models.translate_model) missing.push('перевод');
    if (!models.annotate_model) missing.push('аннотирование');
    if (!models.review_model) missing.push('проверка');
    if (missing.length) {
      toast(`Выберите модели: ${missing.join(', ')}.`, 'warn', 5000);
      return false;
    }
    return true;
  }

  function saveModelSelection() {
    localStorage.setItem(
      KEY_MODELS,
      JSON.stringify({
        translate: $('translateModel').value,
        annotate: $('annotateModel').value,
        review: $('reviewModel').value,
      }),
    );
  }

  function collectOptions() {
    const defaults = (state.config && state.config.defaults) || {};
    return {
      enable_translation: $('enableTranslation').checked,
      enable_review: $('enableReview').checked,
      max_annotation_chars: toInt(
        state.params.max_annotation_chars,
        defaults.max_annotation_chars || 800,
        200,
        4000,
      ),
      max_review_iterations: toInt(
        state.params.max_review_iterations,
        defaults.max_review_iterations || 1,
        1,
        5,
      ),
    };
  }

  // --------------------------------------------------------------- задачи

  function isTaskActive() {
    return Boolean(state.task && !TERMINAL.includes(state.task.status));
  }

  function setBusy(busy) {
    $('btnRunFolder').disabled = busy;
    $('dropzone').classList.toggle('is-disabled', busy);
  }

  function showTaskCard(task) {
    state.task = task;
    $('taskCard').hidden = false;
    $('taskTitle').textContent = task.kind === 'file' ? 'Обработка файла' : 'Обработка папки';
    $('logPanel').textContent = '';
    $('logWrap').hidden = true;
    $('btnToggleLog').setAttribute('aria-expanded', 'false');
    $('btnStop').hidden = false;
    $('btnStop').disabled = false;
    $('taskSpinner').hidden = false;
  }

  function beginTask(task) {
    closeChat();
    state.taskId = task.id;
    localStorage.setItem(KEY_TASK, task.id);
    state.logOffset = 0;
    state.logSeq = Number(task.log_seq ?? task.log_total ?? 0);
    state.pollFailures = 0;
    state.results = [];
    renderResults();
    showTaskCard(task);
    setBusy(true);
    updateTask(task);
    startPolling();
    $('taskCard').scrollIntoView({ behavior: 'smooth', block: 'nearest' });
  }

  async function resumeTask(snapshot) {
    state.taskId = snapshot.id;
    state.task = snapshot;
    showTaskCard(snapshot);
    state.logSeq = snapshot.log_seq || snapshot.log_total || 0;
    updateTask(snapshot);

    if (!TERMINAL.includes(snapshot.status)) {
      setBusy(true);
      startPolling();
      await loadResults();
    } else {
      await applyTerminalState(snapshot, true);
    }
  }

  function startPolling() {
    clearTimeout(state.pollTimer);
    state.pollGeneration += 1;
    poll(state.pollGeneration);
  }

  async function poll(generation) {
    if (!state.taskId || generation !== state.pollGeneration) return;
    const taskId = state.taskId;

    try {
      const snapshot = await api(`/api/tasks/${taskId}?log_after=${state.logSeq}`);
      if (state.taskId !== taskId || generation !== state.pollGeneration) return;
      state.pollFailures = 0;
      state.logSeq = Number(snapshot.log_seq ?? state.logSeq);
      if (TERMINAL.includes(snapshot.status)) {
        finishTask(snapshot);
        return;
      }
      updateTask(snapshot);
    } catch (error) {
      state.pollFailures += 1;
      if (state.pollFailures >= 5) {
        toast('Связь с сервером потеряна. Обновите страницу.', 'error', 8000);
        clearTimeout(state.pollTimer);
        return;
      }
    }

    if (generation !== state.pollGeneration) return;
    state.pollTimer = setTimeout(() => poll(generation), 900);
  }

  function updateTask(snapshot) {
    state.task = { ...(state.task || {}), ...snapshot };
    const percent = Math.round((Number(snapshot.progress) || 0) * 100);
    $('progressBar').style.width = `${percent}%`;
    $('progressTrack').setAttribute('aria-valuenow', String(percent));
    $('taskProgress').textContent = `${percent}%`;

    let counts = '';
    if (snapshot.total_files) {
      counts = `Обработано ${snapshot.processed_files} из ${snapshot.total_files}`;
    }
    if (snapshot.cancel_requested && snapshot.status === 'running') {
      counts = 'Останавливаю после текущего шага…';
    }
    $('taskCounts').textContent = counts;

    const [label, variant] = STATUS_LABELS[snapshot.status] || ['—', ''];
    $('taskState').className = `badge ${variant}`;
    $('taskState').innerHTML = `<span class="dot"></span><span>${label}</span>`;

    const active = snapshot.status === 'queued' || snapshot.status === 'running';
    $('taskSpinner').hidden = !active;
    $('btnStop').hidden = !active;
    if (active) $('btnStop').disabled = Boolean(snapshot.cancel_requested);

    appendLogs(snapshot.logs || []);
  }

  function appendLogs(lines) {
    if (!lines || !lines.length) return;
    const panel = $('logPanel');
    const nearBottom = panel.scrollHeight - panel.scrollTop - panel.clientHeight < 60;
    const addition = lines.join('\n');
    panel.textContent += (panel.textContent ? '\n' : '') + addition;
    if (panel.textContent.length > 400000) {
      panel.textContent = panel.textContent.slice(-300000);
    }
    if (nearBottom || $('logWrap').hidden === false) {
      panel.scrollTop = panel.scrollHeight;
    }
  }

  async function applyTerminalState(snapshot, silent = false) {
    $('btnStop').hidden = true;
    $('taskSpinner').hidden = true;
    $('btnStop').disabled = true;
    setBusy(false);

    if (snapshot.status === 'completed') {
      const errors = snapshot.error_count || 0;
      const total = snapshot.success_count || 0;
      if (!silent) {
        toast(
          errors
            ? `Готово: ${total} успешно, ${errors} с ошибками.`
            : `Обработка завершена: ${total} ${pluralizeRu(total, 'файл', 'файла', 'файлов')}.`,
          errors ? 'warn' : 'success',
        );
      }
      await loadResults();
    } else if (snapshot.status === 'failed') {
      if (!silent) {
        toast(snapshot.error || 'Обработка завершилась ошибкой.', 'error', 8000);
      }
      await loadResults();
    } else if (snapshot.status === 'cancelled') {
      if (!silent) {
        toast('Обработка остановлена, созданные файлы удалены.', 'warn', 5000);
      }
      state.results = [];
      renderResults();
      $('progressBar').style.width = '0%';
      $('taskProgress').textContent = '0%';
    }

    if (snapshot.kind === 'file') {
      updateFileStatus(snapshot);
    }
  }

  async function finishTask(snapshot) {
    clearTimeout(state.pollTimer);
    state.pollTimer = null;
    updateTask(snapshot);
    await applyTerminalState(snapshot);
  }

  async function stopTask() {
    if (!state.taskId) return;
    const button = $('btnStop');
    button.disabled = true;
    try {
      const snapshot = await api(`/api/tasks/${state.taskId}/cancel`, { method: 'POST' });
      updateTask(snapshot);
      toast('Останавливаю после текущего шага модели…', 'info', 3000);
    } catch (error) {
      toast(error.message, 'error', 6000);
      button.disabled = false;
    }
  }

  function updateFileStatus(snapshot) {
    const status = $('fileStatus');
    if (!status) return;
    status.hidden = false;

    if (snapshot && snapshot.status === 'completed') {
      if (state.results.length) {
        const item = state.results[0];
        const link = item.status === 'success'
          ? ` <a href="/api/files/${encodeURIComponent(state.taskId)}/${encodeURIComponent(item.id)}" target="_blank" rel="noopener">открыть файл</a>`
          : '';
        status.innerHTML = `${icon('check')}<span>${escapeHtml(item.original_name || '')}: ${escapeHtml(item.title || '')}${link}</span>`;
      } else {
        status.innerHTML = `${icon('check')}<span>Обработка завершена</span>`;
      }
    } else if (snapshot && snapshot.status === 'failed') {
      status.innerHTML = `${icon('alert')}<span>${escapeHtml(snapshot.error || 'Ошибка обработки')}</span>`;
    } else if (snapshot && snapshot.status === 'cancelled') {
      status.innerHTML = `${icon('info')}<span>Обработка остановлена</span>`;
    }
  }

  // ------------------------------------------------------------- результаты

  async function loadResults() {
    if (!state.taskId) return;
    try {
      const data = await api(`/api/results/${state.taskId}`);
      state.results = data.results || [];
      renderResults();
    } catch (error) {
      toast(error.message, 'error', 6000);
    }
  }

  function filteredResults() {
    let rows = state.results.slice();
    if (state.filter === 'success') rows = rows.filter((item) => item.status === 'success');
    if (state.filter === 'error') rows = rows.filter((item) => item.status !== 'success');

    const query = state.search.trim().toLowerCase();
    if (query) {
      rows = rows.filter((item) =>
        [item.relative_path, item.original_name, item.title, item.error]
          .filter(Boolean)
          .some((value) => String(value).toLowerCase().includes(query)),
      );
    }

    const { key, asc } = state.sort;
    rows.sort((a, b) => {
      let left = a[key];
      let right = b[key];
      if (key === 'status') {
        left = a.status === 'success' ? 0 : 1;
        right = b.status === 'success' ? 0 : 1;
      }
      const comparison = typeof left === 'number' && typeof right === 'number'
        ? left - right
        : String(left || '').localeCompare(String(right || ''), 'ru', { numeric: true });
      return asc ? comparison : -comparison;
    });
    return rows;
  }

  function reviewBadge(status) {
    if (status === 'passed') return '<span class="badge is-ok"><span class="dot"></span>Пройдена</span>';
    if (status === 'warnings') return '<span class="badge is-warn"><span class="dot"></span>Замечания</span>';
    if (status === 'failed') return '<span class="badge is-err"><span class="dot"></span>Проблемы</span>';
    return '<span class="badge"><span class="dot"></span>Не проводилась</span>';
  }

  function rowHtml(item) {
    const path = item.relative_path || item.original_name || item.file_name || '';
    const meta = [];
    if (item.chars) meta.push(`${formatNumber(item.chars)} симв.`);
    if (item.ocr_used) meta.push('OCR');
    if (item.hierarchical) meta.push('групповая сводка');
    if (item.truncated) meta.push('обработано частично');
    if (item.chunks > 1) meta.push(`${item.chunks} фрагм.`);
    if (item.duration_s) meta.push(formatDuration(item.duration_s));

    const error = item.status !== 'success'
      ? `<div class="sub" style="color:var(--err)">${escapeHtml(item.error || 'Не удалось обработать')}</div>`
      : '';

    const status = item.status === 'success'
      ? '<span class="badge is-ok"><span class="dot"></span>Готово</span>'
      : '<span class="badge is-err"><span class="dot"></span>Ошибка</span>';

    const open = item.status === 'success'
      ? `<a class="icon-btn" href="/api/files/${encodeURIComponent(state.taskId)}/${encodeURIComponent(item.id)}" target="_blank" rel="noopener" title="Открыть файл" aria-label="Открыть файл">${icon('external')}</a>`
      : '';
    const chat = item.status === 'success'
      ? `<button class="icon-btn" type="button" data-action="chat" title="Спросить по документу" aria-label="Спросить по документу">${icon('chat')}</button>`
      : '';
    const info = item.review_report
      ? `<button class="icon-btn" type="button" data-action="review" title="Отчёт проверки" aria-label="Отчёт проверки">${icon('info')}</button>`
      : '';
    const fix = (item.review_status === 'warnings' || item.review_status === 'failed') && item.status === 'success'
      ? `<button class="icon-btn" type="button" data-action="fix" title="Устранить замечания" aria-label="Устранить замечания">${icon('check')}</button>`
      : '';
    const copy = `<button class="icon-btn" type="button" data-action="copy" data-title="${escapeHtml(item.title || '')}" title="Копировать аннотацию" aria-label="Копировать аннотацию">${icon('copy')}</button>`;

    return `<tr data-id="${escapeHtml(item.id)}">
      <td>${status}</td>
      <td class="cell-path">
        <div class="path" title="${escapeHtml(path)}">${escapeHtml(path)}</div>
        <div class="sub">${escapeHtml(meta.join(' · '))}</div>
        ${error}
      </td>
      <td class="cell-ann">
        <div class="ann" contenteditable="true" spellcheck="false" role="textbox" aria-label="Аннотация" data-original="${escapeHtml(item.title || '')}">${escapeHtml(item.title || '')}</div>
        <div class="ann-actions" hidden>
          <button class="btn btn-primary btn-xs" type="button" data-action="save">Сохранить</button>
          <span>или Esc — отменить</span>
        </div>
      </td>
      <td><div class="review-cell">${reviewBadge(item.review_status)}${info}</div></td>
      <td class="cell-actions">
        <div class="row-actions">
          ${open}
          ${chat}
          <button class="icon-btn" type="button" data-action="regen" title="Перегенерировать" aria-label="Перегенерировать">${icon('refresh')}</button>
          ${fix}
          ${copy}
        </div>
      </td>
    </tr>`;
  }

  function renderResults() {
    const rows = filteredResults();
    $('resultCount').textContent = state.results.length;

    const table = $('resultsTable');
    const empty = $('emptyState');
    const body = $('resultsBody');

    if (!rows.length) {
      body.innerHTML = '';
      table.hidden = true;
      empty.hidden = false;
      $('emptyTitle').textContent = state.results.length ? 'Ничего не найдено' : 'Пока нет результатов';
      $('emptyText').textContent = state.results.length
        ? 'Измените запрос или фильтр.'
        : 'Выберите папку или файл и запустите обработку.';
      return;
    }

    empty.hidden = true;
    table.hidden = false;
    body.innerHTML = rows.map(rowHtml).join('');

    $$('#resultsTable th').forEach((cell) => {
      const button = cell.querySelector('button[data-sort]');
      if (!button) return;
      const active = button.dataset.sort === state.sort.key;
      cell.classList.toggle('is-sorted', active);
      cell.classList.toggle('is-asc', active && state.sort.asc);
    });
  }

  function replaceResult(updated) {
    const index = state.results.findIndex((item) => item.id === updated.id);
    if (index >= 0) state.results[index] = updated;
    renderResults();
  }

  async function commitTitle(cell) {
    const row = cell.closest('tr');
    if (!row) return;
    const id = row.dataset.id;
    const actions = cell.parentElement.querySelector('.ann-actions');
    const original = cell.dataset.original || '';
    const value = cell.textContent.replace(/\u00a0/g, ' ').trim();

    if (!value) {
      cell.textContent = original;
      if (actions) actions.hidden = true;
      toast('Аннотация не может быть пустой.', 'warn');
      return;
    }
    if (value === original) {
      if (actions) actions.hidden = true;
      return;
    }
    if (cell.dataset.saving === '1') return;

    cell.dataset.saving = '1';
    try {
      const data = await api(`/api/results/${state.taskId}/${id}`, {
        method: 'PATCH',
        json: { title: value },
      });
      cell.dataset.original = data.result.title;
      cell.textContent = data.result.title;
      const item = state.results.find((entry) => entry.id === id);
      if (item) item.title = data.result.title;
      if (actions) actions.hidden = true;
      toast('Аннотация сохранена.', 'success', 1600);
    } catch (error) {
      cell.textContent = original;
      if (actions) actions.hidden = true;
      toast(error.message, 'error', 6000);
    } finally {
      cell.dataset.saving = '0';
    }
  }

  async function regenerateResult(id, button) {
    if (isTaskActive()) {
      toast('Дождитесь завершения текущей обработки.', 'warn');
      return;
    }
    if (!validateModels()) return;

    const original = button.innerHTML;
    button.disabled = true;
    button.innerHTML = '<span class="spinner"></span>';
    try {
      const data = await api(`/api/results/${state.taskId}/${id}/regenerate`, {
        method: 'POST',
        json: { ...collectModels(), ...collectOptions() },
      });
      replaceResult(data.result);
      toast('Аннотация перегенерирована.', 'success');
    } catch (error) {
      toast(error.message, 'error', 8000);
    } finally {
      button.disabled = false;
      button.innerHTML = original;
    }
  }

  async function fixResult(id, button) {
    if (isTaskActive()) {
      toast('Дождитесь завершения текущей обработки.', 'warn');
      return;
    }
    if (!validateModels()) return;

    const original = button.innerHTML;
    button.disabled = true;
    button.innerHTML = '<span class="spinner"></span>';
    try {
      const data = await api(`/api/results/${state.taskId}/${id}/fix`, {
        method: 'POST',
        json: { ...collectModels(), ...collectOptions() },
      });
      replaceResult(data.result);
      toast(
        data.result.review_status === 'passed'
          ? 'Замечания устранены, проверка пройдена.'
          : 'Аннотация обновлена, но замечания остались.',
        data.result.review_status === 'passed' ? 'success' : 'warn',
        5000,
      );
    } catch (error) {
      toast(error.message, 'error', 8000);
    } finally {
      button.disabled = false;
      button.innerHTML = original;
    }
  }

  function openReview(id) {
    const item = state.results.find((entry) => entry.id === id);
    if (!item) return;
    const status = item.review_status === 'passed'
      ? 'Проверка пройдена'
      : item.review_status === 'warnings'
        ? 'Есть замечания'
        : 'Проверка не проводилась';
    $('reviewStatus').innerHTML = `${reviewBadge(item.review_status)} <span class="hint">${status}</span>`;
    $('reviewReport').textContent = item.review_report || 'Отчёт отсутствует.';
    $('reviewDialog').showModal();
  }

  // --------------------------------------------------------------- чат

  function setChatMode(mode) {
    if (!['auto', 'fast', 'deep'].includes(mode)) return;
    state.chat.mode = mode;
    $$('[data-chat-mode]').forEach((button) => {
      const active = button.dataset.chatMode === mode;
      button.classList.toggle('is-active', active);
      button.setAttribute('aria-pressed', String(active));
    });
  }

  function openChat(id) {
    const item = state.results.find((entry) => entry.id === id);
    if (!item || item.status !== 'success') return;

    state.chat.taskId = state.taskId;
    state.chat.resultId = id;
    state.chat.messages = [];
    state.chat.busy = false;
    $('chatTitle').textContent = 'Чат по документу';
    $('chatSubtitle').textContent = item.relative_path || item.original_name || item.file_name || '';
    $('chatInput').value = '';
    $('chatPanel').hidden = false;
    $('chatOverlay').hidden = false;
    document.body.classList.add('chat-open');
    setChatMode(state.chat.mode);
    renderChat();
    loadChatHistory();
    setTimeout(() => $('chatInput').focus(), 80);
  }

  function closeChat() {
    if ($('chatPanel').hidden) return;
    $('chatPanel').hidden = true;
    $('chatOverlay').hidden = true;
    document.body.classList.remove('chat-open');
    state.chat.taskId = null;
    state.chat.resultId = null;
    state.chat.messages = [];
    state.chat.busy = false;
  }

  async function loadChatHistory() {
    if (!state.chat.taskId || !state.chat.resultId) return;
    const taskId = state.chat.taskId;
    const resultId = state.chat.resultId;
    try {
      const data = await api(`/api/results/${taskId}/${resultId}/chat`);
      if (state.chat.taskId !== taskId || state.chat.resultId !== resultId) return;
      state.chat.messages = data.messages || [];
      if (data.file_name) $('chatSubtitle').textContent = data.file_name;
      renderChat();
    } catch (error) {
      toast(error.message, 'error', 6000);
      closeChat();
    }
  }

  function renderChat() {
    const box = $('chatMessages');
    const messages = state.chat.messages;
    if (!messages.length && !state.chat.busy) {
      box.innerHTML = '<div class="chat-empty">Спросите о содержании документа. Режим «Авто» сам выберет быстрый ответ или глубокий обзор.</div>';
      return;
    }

    const html = messages
      .map((message) => {
        const role = message.role === 'user' ? 'user' : 'assistant';
        const errorClass = message.error ? ' chat-msg--error' : '';
        return `<div class="chat-msg chat-msg--${role}${errorClass}">${escapeHtml(message.content || '')}</div>`;
      })
      .join('');
    const typing = state.chat.busy
      ? '<div class="chat-msg chat-msg--assistant chat-typing"><span class="spinner"></span><span>Модель отвечает…</span></div>'
      : '';
    box.innerHTML = html + typing;
    box.scrollTop = box.scrollHeight;
  }

  async function sendChat(rawMessage) {
    const message = (rawMessage || '').trim();
    if (!message || state.chat.busy || !state.chat.resultId) return;
    if (!validateModels()) return;

    const taskId = state.chat.taskId;
    const resultId = state.chat.resultId;
    state.chat.messages.push({ role: 'user', content: message });
    state.chat.busy = true;
    $('chatInput').value = '';
    $('btnChatSend').disabled = true;
    $('btnChatCoverage').disabled = true;
    renderChat();

    try {
      const data = await api(`/api/results/${taskId}/${resultId}/chat`, {
        method: 'POST',
        json: { message, mode: state.chat.mode, ...collectModels(), ...collectOptions() },
      });
      if (state.chat.taskId !== taskId || state.chat.resultId !== resultId) return;
      state.chat.messages = data.messages || [
        ...state.chat.messages,
        { role: 'assistant', content: data.reply },
      ];
    } catch (error) {
      if (state.chat.taskId === taskId && state.chat.resultId === resultId) {
        state.chat.messages.push({
          role: 'assistant',
          content: `Не удалось получить ответ: ${error.message}`,
          error: true,
        });
      }
    } finally {
      state.chat.busy = false;
      $('btnChatSend').disabled = false;
      $('btnChatCoverage').disabled = false;
      renderChat();
      $('chatInput').focus();
    }
  }

  async function clearChat() {
    if (!state.chat.taskId || !state.chat.resultId) return;
    if (!window.confirm('Очистить историю чата?')) return;
    try {
      await api(`/api/results/${state.chat.taskId}/${state.chat.resultId}/chat`, {
        method: 'DELETE',
      });
      state.chat.messages = [];
      renderChat();
      toast('История чата очищена.', 'info', 1800);
    } catch (error) {
      toast(error.message, 'error', 5000);
    }
  }

  function bindChat() {
    $('btnChatClose').addEventListener('click', closeChat);
    $('chatOverlay').addEventListener('click', closeChat);
    $('btnChatClear').addEventListener('click', clearChat);
    $$('[data-chat-mode]').forEach((button) => {
      button.addEventListener('click', () => setChatMode(button.dataset.chatMode));
    });
    $('btnChatCoverage').addEventListener('click', () => {
      setChatMode('deep');
      sendChat(
        'Проверь, охватывает ли сохранённая аннотация весь документ. ' +
          'Опирайся на сводку по всему документу. Кратко укажи, что подтверждено, ' +
          'а что не вошло в аннотацию.'
      );
    });
    $('chatForm').addEventListener('submit', (event) => {
      event.preventDefault();
      sendChat($('chatInput').value);
    });
    $('chatInput').addEventListener('keydown', (event) => {
      if (event.isComposing) return;
      if (event.key === 'Enter' && !event.shiftKey) {
        event.preventDefault();
        sendChat($('chatInput').value);
      }
    });
    document.addEventListener('keydown', (event) => {
      if (event.key === 'Escape' && !$('chatPanel').hidden) closeChat();
    });
  }

  // ------------------------------------------------------------- запуск

  async function startFolder() {
    if (isTaskActive()) {
      toast('Обработка уже идёт.', 'warn');
      return;
    }
    const source = $('sourceFolder').value.trim().replace(/^["']|["']$/g, '');
    const output = $('outputFolder').value.trim().replace(/^["']|["']$/g, '');
    if (!source || !output) {
      toast('Укажите исходную папку и папку результатов.', 'warn');
      return;
    }
    if (!validateModels()) return;

    setBusy(true);
    try {
      const task = await api('/api/tasks/folder', {
        method: 'POST',
        json: {
          source_folder: source,
          output_folder: output,
          ...collectModels(),
          ...collectOptions(),
        },
      });
      beginTask(task);
    } catch (error) {
      toast(error.message, 'error', 8000);
      setBusy(false);
    }
  }

  async function startFile(file) {
    if (isTaskActive()) {
      toast('Обработка уже идёт. Дождитесь завершения.', 'warn');
      return;
    }
    if (!validateModels()) return;

    const allowed = (state.config && state.config.supported_extensions) || ['.docx', '.doc', '.pdf'];
    const lower = (file.name || '').toLowerCase();
    if (!allowed.some((extension) => lower.endsWith(extension))) {
      toast(`Формат не поддерживается. Разрешены: ${allowed.join(', ')}.`, 'error', 5000);
      return;
    }
    if (state.config && file.size > state.config.max_upload_mb * 1024 * 1024) {
      toast(`Файл больше ${state.config.max_upload_mb} МБ.`, 'error', 5000);
      return;
    }

    const form = new FormData();
    form.append('file', file, file.name);
    const models = collectModels();
    form.append('translate_model', models.translate_model);
    form.append('annotate_model', models.annotate_model);
    form.append('review_model', models.review_model);
    Object.entries(collectOptions()).forEach(([key, value]) => {
      form.append(key, String(value));
    });

    setBusy(true);
    const status = $('fileStatus');
    status.hidden = false;
    status.innerHTML = `<span class="spinner"></span><span>Загрузка «${escapeHtml(file.name)}»…</span>`;

    try {
      const task = await api('/api/tasks/file', { method: 'POST', body: form });
      beginTask(task);
      status.innerHTML = `${icon('file')}<span>${escapeHtml(file.name)} — в обработке</span>`;
    } catch (error) {
      toast(error.message, 'error', 8000);
      status.hidden = true;
      setBusy(false);
    }
  }

  // ------------------------------------------------------------- настройки

  async function loadPrompts() {
    try {
      const data = await api('/api/prompts');
      state.prompts = data.prompts;
      renderPromptSelect();
      selectPrompt(state.promptName);
    } catch (error) {
      toast(error.message, 'error', 6000);
    }
  }

  function renderPromptSelect() {
    const select = $('promptSelect');
    select.innerHTML = '';
    if (!state.prompts) return;

    const names = Object.keys(state.prompts).sort(
      (a, b) => PROMPT_ORDER.indexOf(a) - PROMPT_ORDER.indexOf(b),
    );
    names.forEach((name) => {
      const prompt = state.prompts[name];
      const label = `${prompt.title}${prompt.overridden ? ' · изменён' : ''}`;
      select.appendChild(new Option(label, name));
    });
    if (names.length) select.value = state.promptName;
  }

  function renderPromptMeta(prompt) {
    const details = Array.isArray(prompt.variable_details) && prompt.variable_details.length
      ? prompt.variable_details
      : (prompt.variables || []).map((name) => ({ name, description: '' }));

    const items = details
      .map((item) => {
        const description = item.description ? ` — ${escapeHtml(item.description)}` : '';
        return `<li><span class="var-token">{{ ${escapeHtml(item.name)} }}</span>${description}</li>`;
      })
      .join('');

    $('promptMeta').innerHTML = `
      <div class="prompt-vars-title">Переменные шаблона</div>
      <ul class="prompt-vars-list">${items}</ul>
    `;
  }

  function clearPromptError() {
    const error = $('promptError');
    error.textContent = '';
    error.hidden = true;
  }

  function showPromptError(message) {
    const error = $('promptError');
    error.textContent = message;
    error.hidden = false;
    error.scrollIntoView({ block: 'nearest', behavior: 'smooth' });
  }

  function refreshPromptHint() {
    const prompt = state.prompts && state.prompts[state.promptName];
    if (!prompt) return;
    const dirty = $('promptText').value !== prompt.content;
    $('promptHint').textContent = dirty
      ? 'Есть несохранённые изменения.'
      : prompt.overridden
        ? 'Используется ваш изменённый шаблон.'
        : 'Встроенный шаблон.';
  }

  function selectPrompt(name) {
    if (!state.prompts || !state.prompts[name]) return;
    state.promptName = name;
    $('promptSelect').value = name;
    const prompt = state.prompts[name];
    $('promptText').value = prompt.content;
    clearPromptError();
    renderPromptMeta(prompt);
    refreshPromptHint();
  }

  async function savePrompt() {
    const name = state.promptName;
    const content = $('promptText').value;
    clearPromptError();
    if (!content.trim()) {
      showPromptError('Промпт не может быть пустым.');
      return;
    }
    const button = $('btnSavePrompt');
    button.disabled = true;
    try {
      const data = await api(`/api/prompts/${name}`, {
        method: 'PUT',
        json: { content },
      });
      state.prompts = data.prompts;
      renderPromptSelect();
      selectPrompt(name);
      toast('Промпт сохранён. Применится к следующим запускам.', 'success');
    } catch (error) {
      showPromptError(error.message);
    } finally {
      button.disabled = false;
    }
  }

  async function resetPrompt() {
    const name = state.promptName;
    const prompt = state.prompts && state.prompts[name];
    if (!prompt) return;

    clearPromptError();

    // Сначала отменяем несохранённые правки, затем (повторным нажатием)
    // можно вернуть встроенный шаблон.
    if ($('promptText').value !== prompt.content) {
      $('promptText').value = prompt.content;
      refreshPromptHint();
      toast('Несохранённые изменения отменены.', 'info', 2000);
      return;
    }
    if (!prompt.overridden) {
      toast('Шаблон уже встроенный.', 'info', 2000);
      return;
    }
    if (!window.confirm('Вернуть встроенный шаблон? Ваши изменения будут удалены.')) return;

    try {
      const data = await api(`/api/prompts/${name}`, { method: 'DELETE' });
      state.prompts = data.prompts;
      renderPromptSelect();
      selectPrompt(name);
      toast('Восстановлен встроенный шаблон.', 'success');
    } catch (error) {
      showPromptError(error.message);
    }
  }

  // ------------------------------------------------------------ выбор папки

  async function openBrowse(target) {
    state.browse.target = target;
    $('browseDialog').showModal();
    const current = $(target).value.trim();
    await loadBrowse(current);
  }

  async function loadBrowse(path) {
    $('browseError').textContent = '';
    $('browseList').innerHTML = '<div class="browse-empty">Загрузка…</div>';

    try {
      const data = await api(`/api/browse?path=${encodeURIComponent(path || '')}`);
      state.browse.path = data.path;
      state.browse.parent = data.parent;
      $('browsePath').value = data.path;
      $('browseUp').disabled = !data.parent;
      $('browseError').textContent = data.error || '';

      const list = $('browseList');
      if (!data.items.length) {
        list.innerHTML = '<div class="browse-empty">Вложенных папок нет</div>';
        return;
      }
      list.innerHTML = data.items
        .map(
          (item) =>
            `<button type="button" class="browse-item" data-path="${escapeHtml(item.path)}">${icon(
              'folder',
            )}<span>${escapeHtml(item.name)}</span></button>`,
        )
        .join('');
    } catch (error) {
      $('browseError').textContent = error.message;
      $('browseList').innerHTML = '';
    }
  }

  function selectBrowseFolder() {
    const target = state.browse.target;
    if (!target) return;
    $(target).value = state.browse.path;
    $('browseDialog').close();
  }

  // ------------------------------------------------------------------ init

  function bindCommon() {
    $('btnTheme').addEventListener('click', toggleTheme);
    $('connPill').addEventListener('click', () => refreshModels(true));
    $('btnRefreshModels').addEventListener('click', () => refreshModels(true));

    ['translateModel', 'annotateModel', 'reviewModel'].forEach((id) => {
      $(id).addEventListener('change', saveModelSelection);
    });
    $('enableTranslation').addEventListener('change', saveToggles);
    $('enableReview').addEventListener('change', saveToggles);
  }

  function bindTabs() {
    $$('.tab').forEach((tab) => {
      tab.addEventListener('click', () => {
        $$('.tab').forEach((other) => {
          const active = other === tab;
          other.classList.toggle('is-active', active);
          other.setAttribute('aria-selected', String(active));
        });
        $('panel-folder').hidden = tab.dataset.tab !== 'folder';
        $('panel-file').hidden = tab.dataset.tab !== 'file';
      });
    });
  }

  function bindRun() {
    $('btnRunFolder').addEventListener('click', startFolder);

    const dropzone = $('dropzone');
    const input = $('fileInput');
    dropzone.addEventListener('click', () => {
      if (!isTaskActive()) input.click();
    });
    dropzone.addEventListener('keydown', (event) => {
      if (event.key === 'Enter' || event.key === ' ') {
        event.preventDefault();
        dropzone.click();
      }
    });
    ['dragenter', 'dragover'].forEach((name) => {
      dropzone.addEventListener(name, (event) => {
        event.preventDefault();
        dropzone.classList.add('is-drag');
      });
    });
    ['dragleave', 'drop'].forEach((name) => {
      dropzone.addEventListener(name, (event) => {
        event.preventDefault();
        if (name === 'dragleave' && dropzone.contains(event.relatedTarget)) return;
        dropzone.classList.remove('is-drag');
      });
    });
    dropzone.addEventListener('drop', (event) => {
      const file = event.dataTransfer && event.dataTransfer.files && event.dataTransfer.files[0];
      if (file) startFile(file);
    });
    input.addEventListener('change', () => {
      const file = input.files && input.files[0];
      input.value = '';
      if (file) startFile(file);
    });
  }

  function bindTask() {
    $('btnStop').addEventListener('click', stopTask);
    $('btnToggleLog').addEventListener('click', () => {
      const wrap = $('logWrap');
      const open = wrap.hidden;
      wrap.hidden = !open;
      $('btnToggleLog').setAttribute('aria-expanded', String(open));
      if (open) $('logPanel').scrollTop = $('logPanel').scrollHeight;
    });
    $('btnClearLog').addEventListener('click', () => {
      $('logPanel').textContent = '';
    });
    $('btnCopyLog').addEventListener('click', async () => {
      const ok = await copyText($('logPanel').textContent || '');
      toast(ok ? 'Журнал скопирован.' : 'Не удалось скопировать журнал.', ok ? 'success' : 'error', 2000);
    });
  }

  function bindResults() {
    const search = debounce(() => {
      state.search = $('searchInput').value;
      renderResults();
    }, 160);
    $('searchInput').addEventListener('input', search);

    $$('#filterGroup [data-filter]').forEach((button) => {
      button.addEventListener('click', () => {
        state.filter = button.dataset.filter;
        $$('#filterGroup [data-filter]').forEach((other) => {
          other.classList.toggle('is-active', other === button);
        });
        renderResults();
      });
    });

    $$('#resultsTable th button[data-sort]').forEach((button) => {
      button.addEventListener('click', () => {
        const key = button.dataset.sort;
        if (state.sort.key === key) {
          state.sort.asc = !state.sort.asc;
        } else {
          state.sort = { key, asc: true };
        }
        renderResults();
      });
    });

    const body = $('resultsBody');

    body.addEventListener('click', (event) => {
      const button = event.target.closest('[data-action]');
      if (!button) return;
      const row = button.closest('tr');
      if (!row) return;
      const id = row.dataset.id;

      if (button.dataset.action === 'save') {
        const cell = row.querySelector('.ann');
        if (cell) cell.blur();
        return;
      }
      if (button.dataset.action === 'copy') {
        copyText(button.dataset.title || '').then((ok) => {
          toast(ok ? 'Аннотация скопирована.' : 'Не удалось скопировать.', ok ? 'success' : 'error', 1800);
        });
        return;
      }
      if (button.dataset.action === 'review') {
        openReview(id);
        return;
      }
      if (button.dataset.action === 'chat') {
        openChat(id);
        return;
      }
      if (button.dataset.action === 'regen') {
        regenerateResult(id, button);
        return;
      }
      if (button.dataset.action === 'fix') {
        fixResult(id, button);
      }
    });

    body.addEventListener('focusin', (event) => {
      const cell = event.target.closest('.ann');
      if (!cell) return;
      cell.dataset.original = cell.textContent.trim();
    });

    body.addEventListener('input', (event) => {
      const cell = event.target.closest('.ann');
      if (!cell) return;
      const actions = cell.parentElement.querySelector('.ann-actions');
      if (actions) actions.hidden = false;
    });

    body.addEventListener('keydown', (event) => {
      const cell = event.target.closest('.ann');
      if (!cell) return;
      if (event.key === 'Enter' && !event.shiftKey) {
        event.preventDefault();
        cell.blur();
      }
      if (event.key === 'Escape') {
        event.preventDefault();
        cell.textContent = cell.dataset.original || '';
        cell.blur();
      }
    });

    body.addEventListener('focusout', (event) => {
      const cell = event.target.closest('.ann');
      if (!cell) return;
      commitTitle(cell);
    });
  }

  function bindExport() {
    const button = $('btnExport');
    const menu = $('exportMenu');

    function closeMenu() {
      menu.hidden = true;
      button.setAttribute('aria-expanded', 'false');
    }

    button.addEventListener('click', (event) => {
      event.stopPropagation();
      const open = menu.hidden;
      menu.hidden = !open;
      button.setAttribute('aria-expanded', String(open));
    });

    menu.addEventListener('click', (event) => {
      const item = event.target.closest('[data-export]');
      if (!item) return;
      closeMenu();
      if (!state.taskId || !state.results.length) {
        toast('Нет результатов для экспорта.', 'warn');
        return;
      }
      window.location.href = `/api/export/${encodeURIComponent(state.taskId)}?format=${item.dataset.export}`;
    });

    document.addEventListener('click', (event) => {
      if (!menu.hidden && !event.target.closest('.menu-wrap')) closeMenu();
    });
  }

  function bindDialogs() {
    $$('[data-close]').forEach((button) => {
      button.addEventListener('click', () => {
        const dialog = button.closest('dialog');
        if (dialog) dialog.close();
      });
    });

    $$('dialog').forEach((dialog) => {
      dialog.addEventListener('click', (event) => {
        if (event.target === dialog) dialog.close();
      });
    });

    $('btnSettings').addEventListener('click', () => {
      $('settingsDialog').showModal();
      if (!state.prompts) loadPrompts();
    });

    $$('#settingsDialog [data-stab]').forEach((button) => {
      button.addEventListener('click', () => {
        $$('#settingsDialog [data-stab]').forEach((other) => {
          other.classList.toggle('is-active', other === button);
        });
        $('settingsParams').hidden = button.dataset.stab !== 'params';
        $('settingsPrompts').hidden = button.dataset.stab !== 'prompts';
        if (button.dataset.stab === 'prompts' && !state.prompts) loadPrompts();
      });
    });

    ['maxAnnotationChars', 'maxReviewIterations'].forEach((id) => {
      $(id).addEventListener('input', saveParams);
    });
    $('btnSaveParams').addEventListener('click', () => {
      saveParams();
      $('paramsHint').textContent = 'Сохранено.';
      toast('Настройки сохранены.', 'success', 1800);
    });
    $('btnResetParams').addEventListener('click', () => {
      const defaults = (state.config && state.config.defaults) || {};
      $('maxAnnotationChars').value = defaults.max_annotation_chars || 800;
      $('maxReviewIterations').value = defaults.max_review_iterations || 1;
      saveParams();
      $('paramsHint').textContent = 'Сброшено к значениям по умолчанию.';
      toast('Настройки сброшены.', 'info', 1800);
    });

    $('promptSelect').addEventListener('change', () => selectPrompt($('promptSelect').value));
    $('promptText').addEventListener('input', () => {
      clearPromptError();
      refreshPromptHint();
    });
    $('btnSavePrompt').addEventListener('click', savePrompt);
    $('btnResetPrompt').addEventListener('click', resetPrompt);

    $('reviewDialog').addEventListener('close', () => {
      $('reviewReport').textContent = '';
    });
  }

  function bindBrowse() {
    $$('[data-browse]').forEach((button) => {
      button.addEventListener('click', () => openBrowse(button.dataset.browse));
    });
    $('browseUp').addEventListener('click', () => {
      if (state.browse.parent) loadBrowse(state.browse.parent);
    });
    $('browseGo').addEventListener('click', () => loadBrowse($('browsePath').value));
    $('browsePath').addEventListener('keydown', (event) => {
      if (event.key === 'Enter') loadBrowse($('browsePath').value);
    });
    $('browseList').addEventListener('click', (event) => {
      const item = event.target.closest('.browse-item');
      if (item) loadBrowse(item.dataset.path);
    });
    $('browseSelect').addEventListener('click', selectBrowseFolder);
  }

  function bindShortcuts() {
    document.addEventListener('keydown', (event) => {
      if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 'k') {
        event.preventDefault();
        $('searchInput').focus();
      }
    });
  }

  async function restoreTask() {
    const savedId = localStorage.getItem(KEY_TASK);
    if (!savedId) return;
    try {
      const snapshot = await api(`/api/tasks/${savedId}?log_from=0`);
      await resumeTask(snapshot);
    } catch (error) {
      localStorage.removeItem(KEY_TASK);
    }
  }

  async function init() {
    initTheme();
    bindCommon();
    bindTabs();
    bindRun();
    bindTask();
    bindResults();
    bindExport();
    bindDialogs();
    bindChat();
    bindBrowse();
    bindShortcuts();

    await loadConfig();
    await refreshModels(false);
    renderResults();
    await restoreTask();
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }
})();
