const markApi = async (path, payload, method = 'GET') => {
  const headers = { 'Content-Type': 'application/json' };
  if (S.apiWorkspaceReady && S.tenantId) headers['X-Mark-Workspace'] = String(S.tenantId);
  const response = await fetch(path, {
    method,
    credentials: 'same-origin',
    headers,
    body: payload === undefined ? undefined : JSON.stringify(payload)
  });
  const data = await response.json().catch(() => ({}));
  if (!response.ok || data.ok === false) {
    const error = data.error;
    throw new Error((error && error.message) || data.message || (typeof error === 'string' ? error : '') || `Ошибка ${response.status}`);
  }
  return data;
};

const markMapState = state => {
  const profile = state.profile || {};
  const user = state.user || {};
  const company = profile.name || 'Моя компания';
  S.companyProfile = profile;
  S.memory = state.memory || {};
  S.chatHistory = state.chat_history || [];
  S.modes = state.modes || [];
  S.images = state.images || { configured: false };
  S.channelLabel = state.channel?.label || state.channel?.id || '';
  S.postStyle = state.post_style || '';
  S.postStyleLabel = state.post_style_label || S.postStyle || 'Настроить стиль';
  S.availablePostStyles = state.post_styles || [];
  const companies = (state.workspaces || []).map(workspace => ({
    id: String(workspace.chat_id), name: workspace.name || 'Компания', full: workspace.name || 'Компания',
    industry: workspace.industry || '', description: workspace.description || '',
    initials: (workspace.name || 'К').slice(0, 2).toUpperCase()
  }));
  if (!companies.some(item => item.id === String(state.chat_id))) companies.unshift({
    id: String(state.chat_id), name: company, full: company, industry: profile.industry || '',
    description: profile.description || '', initials: company.slice(0, 2).toUpperCase()
  });
  S.tenants = companies;
  S.tenantId = String(state.chat_id);
  S.apiWorkspaceReady = !!state.owner;
  remember('mark-companies', JSON.stringify(S.tenants));
  remember('mark-active-company', S.tenantId);
  S.posts = (state.drafts || []).map(draft => ({
    id: draft.id,
    tenantId: state.chat_id,
    status: draft.status in STATUS ? draft.status : 'publication_unknown',
    version: 'v1',
    hash: String(draft.id).slice(0, 7),
    time: (draft.published_at || draft.created_at) ? new Date(draft.published_at || draft.created_at).toLocaleString('ru-RU') : '',
    rubric: draft.rubric || '',
    title: draft.title || (draft.text || '').split('\n')[0].slice(0, 80),
    platforms: ['tg'],
    image: draft.image_url || '',
    hook: 0,
    hooks: [draft.title || (draft.text || '').split('\n')[0]],
    text: { tg: draft.text || '' }, formattedText: draft.formatted_text || '', messageId: draft.message_id || '',
    facts: (draft.research_sources || []).map(source => ({ id: '', t: source.title || source.url || '' })),
    score: '—',
    added: '',
    fromServer: true
  }));
  S.scheduleTime = state.channel?.schedule || '';
  S.slots = S.scheduleTime ? [{ id: 'bot-daily-schedule', tenantId: state.chat_id, title: 'Ежедневный черновик', rubric: 'Продукт', days: [0, 1, 2, 3, 4, 5, 6], time: S.scheduleTime, platforms: ['tg'], mode: 'approve', repeat: 'weekly' }] : [];
  S.channels = { tg: !!state.channel?.id, vk: false, max: false };
  S.gpt.connected = !!state.ai?.connected;
  S.gpt.provider = state.ai?.provider === 'chatgpt' ? 'chatgpt' : (state.ai?.api_provider || '');
  S.gpt.providerLabel = state.ai?.provider || '';
  S.gpt.hasApiKey = !!state.ai?.has_api_key;
  S.gpt.hasChatGPT = !!state.ai?.has_chatgpt_account;
  S.gpt.plan = state.ai?.model || 'ИИ';
  S.paused = !!state.channel?.paused;
  S.autopost = !!S.scheduleTime;
  S.analyticsSummary = state.analytics || {};
  S.analytics = Array.isArray(state.analytics?.posts) ? state.analytics.posts : [];
  S.user = {
    uid: state.chat_id,
    name: user.display_name || user.email?.split('@')[0] || 'Пользователь',
    fullName: user.display_name || user.email?.split('@')[0] || 'Пользователь',
    initials: (user.display_name || user.email || 'П').slice(0, 1).toUpperCase(),
    email: user.email || '',
    via: 'Mark',
    avatar: ''
  };
  S.syncStatus = 'Синхронизация с Telegram-ботом включена';
};

let markSyncBusy = false;
const markSync = async (redraw = true) => {
  if (markSyncBusy) return false;
  markSyncBusy = true;
  try {
    const state = await markApi('/api/state');
    markMapState(state);
    if (redraw && S.user && !S.sheet) renderView(true);
    return true;
  } catch (error) {
    if (error.message.includes('Войдите') || error.message.includes('Сессия истекла')) {
      S.user = null;
      render();
    } else {
      S.syncStatus = `Ошибка синхронизации: ${error.message}`;
      if (S.tab === 'profile' && redraw && !S.sheet) renderView(true);
    }
    return false;
  } finally {
    markSyncBusy = false;
  }
};

const markAuthenticate = async mode => {
  const email = ($('#in-email')?.value || '').trim();
  const password = $('#in-password')?.value || '';
  const name = ($('#in-name')?.value || '').trim();
  if (!email || !password) return toast('Введите email и пароль');
  if (mode === 'register' && !name) return toast('Введите ваше имя');
  if (mode === 'register' && password.length < 12) return toast('Пароль должен содержать не менее 12 символов');
  try {
    const result = await markApi(`/api/auth/${mode}`, { email, password, name }, 'POST');
    markMapState(result.state || {});
    S.tab = 'home';
    render();
    renderSidebar();
    toast(mode === 'register' ? 'Аккаунт Mark создан' : 'Вы вошли в аккаунт Mark');
  } catch (error) {
    toast(error.message);
  }
};

A.login = () => markAuthenticate('login');
A.register = () => markAuthenticate('register');
A['forgot-password'] = () => toast('Сброс пароля пока выполняется через поддержку');
A['login-tg'] = () => markAuthenticate('login');
A.logout = async () => {
  try { await markApi('/api/auth/logout', {}, 'POST'); } catch (_) {}
  S.user = null;
  S.authMode = 'login';
  render();
};
A['reset-password'] = () => toast('Сброс пароля пока выполняется через поддержку');
A['open-wizard'] = () => openSheet('company-edit');
A['add-company'] = () => openSheet('company-new');
A['create-company'] = async () => {
  const name = ($('#new-company-name')?.value || '').trim();
  if (!name) return toast('Введите название компании');
  try {
    const result = await markApi('/api/workspaces/create', { name, industry: ($('#new-company-industry')?.value || '').trim() }, 'POST');
    if (result.state) markMapState(result.state);
    S.filter = 'all'; S.tab = 'home'; closeSheet(); render();
    toast(`Рабочее пространство «${name}» создано`);
  } catch (error) { toast(error.message); }
};
A['switch-tenant'] = async element => {
  const id = String(element.dataset.id || '');
  if (!id || id === S.tenantId) return;
  S.tenantId = id; S.filter = 'all'; remember('mark-active-company', id);
  S.syncStatus = 'Открываю компанию…';
  if (S.sheet === 'company' || S.sheet === 'company-summary') closeSheet();
  try {
    const state = await markApi('/api/state');
    markMapState(state); render();
    toast(`Компания: ${tenant().name}`);
  } catch (error) { toast(error.message); }
};
A['sync-companies'] = async () => {
  const synced = await markSync(false);
  if (synced) {
    toast('Данные компании обновлены из Telegram-бота');
    renderView(true);
  } else if (S.user) {
    toast(S.syncStatus || 'Не удалось обновить данные');
    renderView(true);
  }
};
A.sheet = element => {
  if (element.dataset.sheet === 'newpost') S.npTopic = '';
  openSheet(element.dataset.sheet);
};
A['api-provider-change'] = element => {
  $('#api-base-url')?.classList.toggle('hidden', element.value !== 'custom');
};
A['connect-api'] = async element => {
  const provider = $('#api-provider')?.value || 'openai';
  const api_key = ($('#api-key')?.value || '').trim();
  if (!api_key) return toast('Введите API-ключ');
  element.disabled = true;
  try {
    const result = await markApi('/api/ai/api-key', {
      provider, api_key,
      model: ($('#api-model')?.value || '').trim(),
      base_url: ($('#api-base-url')?.value || '').trim()
    }, 'POST');
    $('#api-key').value = '';
    if (result.state) markMapState(result.state); else await markSync(false);
    refreshSheet();
    toast(result.message || 'API подключён');
  } catch (error) { toast(error.message); }
  finally { element.disabled = false; }
};
A['gpt-code'] = async () => {
  const popup = window.open('about:blank', '_blank');
  if (popup) popup.opener = null;
  S.gptFlow = 'waiting';
  refreshSheet();
  try {
    const result = await markApi('/api/ai/chatgpt/start', {}, 'POST');
    if (popup) popup.location = result.url;
    else window.location.href = result.url;
    toast('Заверши вход в ChatGPT во вкладке авторизации');
    clearInterval(S.gptPoll);
    const startedAt = Date.now();
    S.gptPoll = setInterval(async () => {
      try {
        const status = await markApi('/api/ai/chatgpt/status');
        if (status.connected) {
          clearInterval(S.gptPoll); S.gptFlow = 'idle';
          await markSync(false); refreshSheet();
          toast('ChatGPT подключён');
        } else if (status.state === 'error' || Date.now() - startedAt > 10 * 60 * 1000) {
          clearInterval(S.gptPoll); S.gptFlow = 'idle'; refreshSheet();
          if (status.state === 'error') toast('Не удалось подключить ChatGPT. Проверьте сообщение во вкладке авторизации.');
        }
      } catch (_) {}
    }, 3000);
  } catch (error) {
    if (popup) popup.close();
    S.gptFlow = 'idle'; refreshSheet(); toast(error.message);
  }
};
A['gpt-finish'] = () => { closeSheet(); renderView(true); };
A['gpt-disconnect'] = async () => {
  const kind = S.gpt.provider === 'chatgpt' ? 'chatgpt' : 'api';
  try {
    const result = await markApi('/api/ai/disconnect', { kind }, 'POST');
    if (result.state) markMapState(result.state); else await markSync(false);
    refreshSheet(); renderView(true); toast(result.message || 'AI-подключение отключено');
  } catch (error) { toast(error.message); }
};
A['disconnect-ai-kind'] = async element => {
  const kind = element.dataset.kind;
  try {
    const result = await markApi('/api/ai/disconnect', { kind }, 'POST');
    if (result.state) markMapState(result.state); else await markSync(false);
    refreshSheet(); renderView(true); toast(result.message || 'Подключение отключено');
  } catch (error) { toast(error.message); }
};
A['save-company'] = async () => {
  const name = ($('#company-name')?.value || '').trim();
  if (!name) return toast('Укажите название компании');
  const facts = ($('#company-facts')?.value || '').split(/\r?\n/).map(value => value.trim()).filter(Boolean);
  const payload = {
    name, industry: ($('#company-industry')?.value || '').trim(),
    description: ($('#company-description')?.value || '').trim(),
    tone: ($('#company-tone')?.value || '').trim(), rules: ($('#company-rules')?.value || '').trim(), facts,
    channel: ($('#company-channel')?.value || '').trim()
  };
  try {
    const result = await markApi('/api/profile', payload, 'POST');
    if (result.state) markMapState(result.state); else await markSync(false);
    closeSheet(); renderView(true); toast('Профиль компании сохранён для сайта и бота');
  } catch (error) { toast(error.message); }
};
A['style-example'] = async element => {
  try {
    const result = await markApi('/api/profile', { post_style: element.dataset.v }, 'POST');
    if (result.state) markMapState(result.state); else await markSync(false);
    S.npTopic = '';
    openSheet('newpost');
    toast(`Стиль «${S.postStyleLabel}» сохранён`);
  } catch (error) { toast(error.message); }
};
A['save-memory'] = async () => {
  const name = ($('#memory-name')?.value || '').trim();
  const value = ($('#memory-value')?.value || '').trim();
  if (!name || !value) return toast('Заполните название и значение факта');
  try {
    const result = await markApi('/api/memory', { name, value }, 'POST');
    if (result.state) markMapState(result.state); else await markSync(false);
    openSheet('memory'); toast('Факт сохранён в общей памяти');
  } catch (error) { toast(error.message); }
};
A['delete-memory'] = async element => {
  try {
    const result = await markApi('/api/memory', { name: element.dataset.name, value: '' }, 'POST');
    if (result.state) markMapState(result.state); else await markSync(false);
    openSheet('memory'); toast('Факт удалён');
  } catch (error) { toast(error.message); }
};
A['choose-post-style'] = async () => {
  try {
    const styles = S.availablePostStyles || [];
    if (!styles.length) return toast('Стили публикаций не настроены в боте');
    const current = S.postStyle;
    const options = styles.map(style => `${style.id}: ${style.label}`).join('\n');
    const selected = prompt(`Введите ID стиля:\n${options}`, current);
    if (!selected) return;
    const found = styles.find(style => style.id === selected.trim());
    if (!found) return toast('Неизвестный ID стиля');
    const result = await markApi('/api/profile', { post_style: found.id }, 'POST');
    if (result.state) markMapState(result.state); else await markSync(false);
    renderView(true); toast(`Стиль публикаций: ${found.label}`);
  } catch (error) { toast(error.message); }
};
A['send-chat'] = async element => {
  const text = ($('#chat-prompt')?.value || '').trim();
  if (!text) return toast('Напишите сообщение');
  const mode = $('#chat-mode')?.value || 'chat';
  const with_image = !!$('#chat-with-image')?.checked;
  const request_id = `web_${Date.now()}_${Math.random().toString(36).slice(2, 8)}`;
  element.disabled = true;
  S.chatBusy = true;
  S.chatMode = mode; S.chatProgress = 'Подключаюсь к Mark…'; renderView(true);
  const poll = setInterval(async () => {
    try {
      const status = await markApi(`/api/chat/progress?request_id=${encodeURIComponent(request_id)}`);
      S.chatProgress = status.progress?.message || '';
      S.chatStage = status.progress?.stage || '';
      const target = $('#chat-progress');
      if (target) {
        target.innerHTML = `<span class="chat-activity-dot"></span><span><b>${esc(S.chatProgress || 'Mark работает')}</b><small>${esc(S.chatStage || 'выполняю запрос')}</small></span>`;
      }
    } catch (_) {}
  }, 1500);
  try {
    const result = await markApi('/api/chat', { text, mode, with_image, request_id }, 'POST');
    if (result.state) markMapState(result.state); else await markSync(false);
    S.chatProgress = '';
    renderView(true);
    if (result.draft_id) {
      toast(result.image_error ? `Черновик создан без картинки: ${result.image_error}` : 'Черновик готов — он прикреплён к ответу Mark');
    }
  } catch (error) { S.chatProgress = ''; toast(error.message); await markSync(false); renderView(true); }
  finally { clearInterval(poll); S.chatBusy = false; const button = $('[data-action="send-chat"]'); if (button) button.disabled = false; }
};
A['show-published-edit'] = () => {
  $('#edit-box')?.classList.add('hidden');
  $('#published-edit-box')?.classList.toggle('hidden');
  const sh = $('#sheet'); sh.scrollTo({ top: sh.scrollHeight, behavior: 'smooth' });
};
A['format-post'] = element => {
  const editor = $('#post-content');
  if (!editor) return;
  editor.focus();
  document.execCommand(element.dataset.command, false, null);
};
A['clear-chat'] = async () => {
  try {
    const result = await markApi('/api/chat/clear', {}, 'POST');
    if (result.state) markMapState(result.state); else await markSync(false);
    renderView(); toast('История чата очищена');
  } catch (error) { toast(error.message); }
};
A.ping = async () => {
  try {
    const result = await markApi('/api/ai/check', {}, 'POST');
    toast(result.message || `Подключение работает · ${S.gpt.plan}`);
  } catch (error) { toast(error.message); }
};

A['create-post'] = async element => {
  const topic = ($('#np-topic')?.value || '').trim();
  if (!topic) return toast('Опишите тему поста');
  const rubric = ($('#np-rubric .on') || {}).dataset?.v || 'Продукт';
  element.disabled = true;
  element.innerHTML = '<span class="spinner"></span> Генерирую пост и картинку…';
  try {
    const with_image = $('#np-with-image')?.checked ?? true;
    const result = await markApi('/api/posts/generate', { topic, platform: 'Telegram', rubric, with_image }, 'POST');
    if (result.state) markMapState(result.state);
    else await markSync(false);
    S.npTopic = '';
    closeSheet();
    if (result.draft_id) openPost(result.draft_id);
    renderView(true);
    toast(result.image_error ? `Черновик готов без картинки: ${result.image_error}` : 'Черновик готов. Проверьте и одобрите его.');
  } catch (error) {
    toast(error.message);
  } finally {
    element.disabled = false;
    element.innerHTML = `${ic('sparkles')} Создать черновик`;
    icons();
  }
};

A['approve-post'] = async () => {
  const draftId = S.current;
  try {
    const result = await markApi('/api/drafts/action', { draft_id: draftId, action: 'approve' }, 'POST');
    if (result.state) markMapState(result.state);
    else await markSync(false);
    closeSheet();
    renderView(true);
    toast(result.message || 'Опубликовано в Telegram');
  } catch (error) { toast(error.message); }
};

A['reject-post'] = async () => {
  try {
    const result = await markApi('/api/drafts/action', { draft_id: S.current, action: 'reject' }, 'POST');
    if (result.state) markMapState(result.state);
    else await markSync(false);
    closeSheet();
    renderView(true);
    toast('Черновик отклонён');
  } catch (error) { toast(error.message); }
};

A['save-post-text'] = async () => {
  const editor = $('#post-content');
  const formatted_text = editor?.innerHTML || '';
  const text = editor?.innerText?.trim() || '';
  if (!text) return toast('Текст публикации не может быть пустым');
  try {
    const result = await markApi('/api/drafts/action', { draft_id: S.current, action: 'update', formatted_text }, 'POST');
    if (result.state) markMapState(result.state); else await markSync(false);
    renderView(true); openPost(S.current); toast('Текст черновика сохранён в боте');
  } catch (error) { toast(error.message); }
};
A['edit-published-post'] = async element => {
  const instruction = ($('#published-edit-instruction')?.value || '').trim();
  if (!instruction) return toast('Напишите, что нужно изменить');
  element.disabled = true; element.textContent = 'Редактирую публикацию…';
  try {
    const result = await markApi('/api/posts/edit-published', { draft_id: S.current, instruction }, 'POST');
    if (result.state) markMapState(result.state); else await markSync(false);
    closeSheet(); renderView(true); toast(result.message || 'Пост изменён в Telegram');
  } catch (error) { toast(error.message); }
  finally { element.disabled = false; element.innerHTML = `${ic('check')} Изменить пост в Telegram`; icons(); }
};

A['set-image'] = async element => {
  const source = element.dataset.source;
  const instruction = source === 'web' ? prompt('Что должно быть на фото?', '') || '' : '';
  if (source === 'web' && !instruction.trim()) return;
  element.disabled = true;
  try {
    const result = await markApi('/api/posts/image', { draft_id: S.current, source, instruction }, 'POST');
    if (result.state) markMapState(result.state); else await markSync(false);
    renderView(true); openPost(S.current); toast(source === 'web' ? 'Фото добавлено' : 'Изображение создано');
  } catch (error) { toast(error.message); }
  finally { element.disabled = false; }
};

A['remove-post-image'] = async () => {
  try {
    const result = await markApi('/api/drafts/action', { draft_id: S.current, action: 'remove_image' }, 'POST');
    if (result.state) markMapState(result.state); else await markSync(false);
    renderView(true); openPost(S.current); toast('Картинка удалена из черновика');
  } catch (error) { toast(error.message); }
};

A['upload-post-image'] = element => {
  const file = element.files?.[0];
  if (!file) return;
  if (!['image/png', 'image/jpeg'].includes(file.type) || file.size > 10 * 1024 * 1024) return toast('Выберите PNG или JPEG до 10 МБ');
  const reader = new FileReader();
  reader.onload = async () => {
    try {
      const image = String(reader.result).split(',')[1] || '';
      const result = await markApi('/api/posts/upload-image', { draft_id: S.current, image }, 'POST');
      if (result.state) markMapState(result.state); else await markSync(false);
      renderView(true); openPost(S.current); toast('Фото добавлено к черновику');
    } catch (error) { toast(error.message); }
  };
  reader.readAsDataURL(file);
};

A['approve-all'] = async () => {
  const ids = S.posts.filter(post => post.status === 'pending').map(post => post.id);
  if (!ids.length) return toast('Нет постов на согласовании');
  try {
    let result;
    for (const draft_id of ids) result = await markApi('/api/drafts/action', { draft_id, action: 'approve' }, 'POST');
    if (result?.state) markMapState(result.state);
    else await markSync(false);
    renderView(true);
    toast(`Опубликовано в Telegram: ${ids.length}`);
  } catch (error) {
    await markSync(false);
    renderView(true);
    toast(error.message);
  }
};

A['apply-edit'] = async () => {
  const instruction = ($('#edit-text')?.value || '').trim();
  if (!instruction) return toast('Опишите, что изменить');
  try {
    const result = await markApi('/api/posts/revise', { draft_id: S.current, instruction }, 'POST');
    if (result.state) markMapState(result.state);
    else await markSync(false);
    closeSheet();
    renderView(true);
    if (result.draft_id) openPost(result.draft_id);
    toast('Новая версия создана и отправлена на согласование');
  } catch (error) { toast(error.message); }
};

A['test-channel'] = async () => {
  try {
    const result = await markApi('/api/channel/check', {}, 'POST');
    toast(result.message || 'Telegram-канал подключён');
    if (result.state) markMapState(result.state);
    else await markSync(false);
    renderView(true);
  } catch (error) { toast(error.message); }
};

A['new-slot'] = async () => {
  const value = prompt('Время ежедневного черновика (ЧЧ:ММ) или off для отключения', S.scheduleTime || '09:00');
  if (value == null) return;
  const schedule = value.trim().toLowerCase() === 'off' ? '' : value.trim();
  if (schedule && !/^(?:[01]\d|2[0-3]):[0-5]\d$/.test(schedule)) return toast('Введите время в формате ЧЧ:ММ, например 09:00');
  try {
    const result = await markApi('/api/profile', { schedule }, 'POST');
    if (result.state) markMapState(result.state);
    else await markSync(false);
    renderView(true);
    toast(schedule ? `Ежедневный черновик будет готов в ${schedule}` : 'Расписание отключено');
  } catch (error) { toast(error.message); }
};

A['toggle-autopost'] = async () => {
  if (S.scheduleTime) {
    const result = await markApi('/api/profile', { schedule: '' }, 'POST');
    if (result.state) markMapState(result.state);
    else await markSync(false);
    renderView(true);
    return toast('Расписание отключено');
  }
  A['new-slot']();
};

A['toggle-pause'] = async element => {
  try {
    const result = await markApi('/api/profile', { paused: !element.checked }, 'POST');
    if (result.state) markMapState(result.state);
    else await markSync(false);
    renderView(true);
  } catch (error) { toast(error.message); }
};

A.kill = async () => {
  try {
    const result = await markApi('/api/profile', { paused: !S.paused }, 'POST');
    if (result.state) markMapState(result.state);
    else await markSync(false);
    renderView(true);
    toast(S.paused ? 'Все публикации остановлены' : 'Работа агента возобновлена');
  } catch (error) { toast(error.message); }
};

A['save-profile'] = async () => {
  const name = ($('#profile-name')?.value || '').trim();
  if (!name) return toast('Введите имя');
  try {
    const result = await markApi('/api/profile', { display_name: name }, 'POST');
    if (result.state) markMapState(result.state);
    else await markSync(false);
    closeSheet();
    renderView(true);
    toast('Имя профиля обновлено');
  } catch (error) { toast(error.message); }
};

markApi('/api/state').then(state => {
  markMapState(state);
  render();
  renderSidebar();
}).catch(() => {});

setInterval(() => {
  if (S.user && !document.hidden) markSync(false).then(synced => {
    const active = document.activeElement;
    const editing = active && /^(INPUT|TEXTAREA|SELECT)$/.test(active.tagName);
    if (synced && S.user && !S.sheet && !editing && !S.chatBusy) renderView(true);
  });
}, 7000);
