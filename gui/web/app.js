/* The view is deliberately a small local application: all business actions go
   through two explicit pywebview methods. No DOM text is interpreted as HTML,
   and a visual progress animation never changes a task's completion state. */
(() => {
  'use strict';
  const $ = (id) => document.getElementById(id);
  const typingWindow = document.documentElement.classList.contains('typing-window');
  const supportDialog = $('support-dialog');
  let supportShown = false;
  const pageNames = { courses: '我的课程', live: '实时课堂', tasks: '任务队列', activity: '运行记录', browser: '浏览器', tools: '其他功能' };
  const stateNames = { pending: '等待处理', running: '进行中', completed: '服务器已确认', manual: '人工处理', locked: '尚未开放', needs_adapter: '待适配', failed: '需要重试' };
  const typeNames = { video: '视频观看', article: '图文阅读', slides: 'PPT / 课件', homework: '作业提交', exam: '测试 / 考试', quiz: '测验', manual: '其他任务' };
  const ui = { page: 'courses', courseFilter: 'all', courseSearch: '', taskSearch: '', taskType: 'all', unfinishedOnly: true, activityTab: 'logs', pending: false, windowPending: false, connected: false, snapshot: null, modalReturnFocus: null, navigationToken: 0, confirmedTarget: '', typingTarget: '', typingSpeedDirty: false };
  const courseNodes = new Map();
  const taskNodes = new Map();
  const selectedTasks = new Set();
  let taskGroup = 'automatic', taskAccountScope = '', taskFiltersDirty = false;
  const taskAutomatic = (t) => t.execution_group ? t.execution_group === 'automatic' : ['video', 'article', 'slides'].includes(t.type) && !['manual', 'needs_adapter'].includes(t.status);
  const taskSelectable = (t) => t.selectable ?? (taskAutomatic(t) && ['pending', 'failed'].includes(t.status));
  const taskHidden = (t) => t.hidden_until_open === true || (t.status === 'locked' && (t.type === 'homework' || /作业/.test(t.type_label || '')));
  const taskUnfinished = (t) => t.status !== 'completed';
  const queueTasks = (s) => s.tasks.filter(t => !taskHidden(t));
  const fingerprints = { courses: '', tasks: '', activity: '', history: '', assessment: '', chat: '', review: '' };
  const liveView = { key: '', following: true, selected: 0, images: new Map(), fromClassroom: false, settingDraft: null, exportStatus: '' };
  let liveCountdownTimer;
  const liveEvents = new Map([
    ['attendance', ['签到提示', 'user']],
    ['start', ['开课', 'live']], ['pick', ['点名', 'user']], ['question', ['随堂练习', 'file']],
    ['notice', ['公告', 'bell']], ['slide', ['课件', 'slides']], ['end', ['下课', 'stop']],
  ]);
  const liveEventTime = new Intl.DateTimeFormat('zh-CN', { month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hourCycle: 'h23' });
  let assessmentTab = 'chat', assessmentKeySettings = false;
  let assessmentFeedback = '';
  let activeReviewId = '';
  let collapsedReviewId = '', assessmentConsoleInitialized = false;
  let previousReply;
  const assessmentEfforts = ['none', 'low', 'high', 'max'];
  const assessmentEffortLabels = ['快速', '低', '高', '最大'];
  const assessmentReviewStatus = new Map([
    ['filled', '已填入'], ['saved', '已保存'], ['withheld', '复核未通过'],
    ['failed', '填写失败'], ['missing', '未作答'], ['manual', '需手动处理'],
  ]);
  const assessmentSubmissionStatus = new Map([
    ['awaiting_review', '等待你交卷'], ['submitted', '已确认交卷'], ['blocked', '待处理'],
  ]);
  const assessmentOperationStatus = new Map([
    ['agent', '正在运行'], ['retry', '正在重试'], ['locate', '正在定位'],
    ['summary', '正在汇总'], ['capture', '正在读取'], ['review', '正在复核'],
  ]);
  const assessmentNeedsReview = item => !['filled', 'saved'].includes(item.status);
  let pollTimer = null, pollRunning = false, snapshotPromise = null, pollGeneration = 0, toastTimer = null, errorsInRow = 0, filtersInitialized = false;
  let browserRect, browserLayoutFrame = 0, browserLayoutCall = Promise.resolve();
  const reduceMotion = window.matchMedia('(prefers-reduced-motion: reduce)');
  let overviewProgress = 0, overviewTarget = 0, overviewFrame = 0;
  const asText = (value) => value === null || value === undefined ? '' : String(value);
  const number = (value, fallback = 0) => Number.isFinite(Number(value)) ? Number(value) : fallback;
  const clamp = (value, min = 0, max = 100) => Math.min(max, Math.max(min, number(value)));
  const fingerprint = (value) => JSON.stringify(value);
  const setText = (id, value) => { const node = $(id); if (node && node.textContent !== asText(value)) node.textContent = asText(value); };
  const make = (tag, className, text) => { const node = document.createElement(tag); if (className) node.className = className; if (text !== undefined) node.textContent = asText(text); return node; };
  const icon = (name) => { const node = document.createElementNS('http://www.w3.org/2000/svg', 'svg'); node.setAttribute('class', 'icon'); node.setAttribute('aria-hidden', 'true'); const use = document.createElementNS('http://www.w3.org/2000/svg', 'use'); use.setAttribute('href', '#i-' + name); node.appendChild(use); return node; };
  const actionButton = (label, action, symbol) => { const node = make('button', 'glass-button compact-button'); node.type = 'button'; node.dataset.action = action; if (symbol) node.appendChild(icon(symbol)); node.appendChild(make('span', '', label)); return node; };
  const hasAPI = () => Boolean(window.pywebview && window.pywebview.api && typeof window.pywebview.api.snapshot === 'function' && typeof window.pywebview.api.action === 'function');
  const locked = () => ui.pending || Boolean(ui.snapshot && (ui.snapshot.state.selection_locked ?? ui.snapshot.state.busy));
  const loginGate = () => !ui.snapshot || ui.snapshot.state.login_gate === true;

  function normalize(raw) {
    raw = raw && typeof raw === 'object' ? raw : {};
    const list = (key) => Array.isArray(raw[key]) ? raw[key] : [];
    return { ...raw, version: asText(raw.version), site: raw.site || {}, account: raw.account || {},
      state: { phase: 'idle', busy: false, message: '', primary: { label: '连接学习账号', action: 'load_courses', enabled: false }, ...(raw.state || {}) },
      counts: { courses: list('courses').length, selected: list('courses').filter((c) => c.selected).length, tasks: list('tasks').length, completed: 0, pending: 0, errors: list('scan_errors').length, ...(raw.counts || {}) },
      progress: raw.progress || {}, courses: list('courses'), tasks: list('tasks'), logs: list('logs'), scan_errors: list('scan_errors'), current: raw.current || {}, filters: raw.filters || {}, empty: raw.empty || {},
      typing: { phase: 'idle', available: false, sent: 0, total: 0, speed: 20, message: '', ...(raw.typing || {}) },
      window: { maximized: false, native_controls: false, ...(raw.window || {}) } };
  }

  function applySnapshot(raw) {
    const snapshot = normalize(raw);
    ui.snapshot = snapshot;
    ui.connected = true;
    errorsInRow = 0;
    if (typingWindow) { renderTools(); renderWindowFrame(); return; }
    $('typing-launcher').hidden = !snapshot.separate_typing;
    $('typing-editor').hidden = Boolean(snapshot.separate_typing);
    if (!filtersInitialized) {
      ui.taskType = snapshot.filters.task_type || 'all';
      ui.unfinishedOnly = snapshot.filters.unfinished_only !== false;
      $('task-type').value = ui.taskType;
      $('unfinished-only').checked = ui.unfinishedOnly;
      filtersInitialized = true;
    }
    renderLogin();
    renderBrowser();
    renderHeader();
    renderCourses();
    renderTasks();
    renderActivity();
    if (!snapshot.separate_typing) renderTools();
    renderWindowFrame();
    syncDisabled();
    if (snapshot.show_support && !supportShown) {
      supportShown = true;
      const image = $('support-image').querySelector('img');
      if (image.dataset.src) {
        image.onerror = () => supportDialog.close();
        image.src = image.dataset.src;
        supportDialog.showModal();
      }
    }
  }

  async function dismissSupport(permanent) {
    if (supportDialog.getAttribute('aria-busy') === 'true') return;
    supportDialog.setAttribute('aria-busy', 'true');
    $('support-error').hidden = true;
    try {
      const reply = await window.pywebview.api.action('dismiss_support', {permanent});
      if (!reply?.ok && permanent) throw new Error(reply?.message || '无法保存偏好，请重试。');
      supportDialog.close();
    } catch (error) {
      if (!permanent) supportDialog.close();
      else {
        setText('support-error', error.message || '无法保存偏好，请重试或选择“下次再说”。');
        $('support-error').hidden = false;
      }
    } finally {
      supportDialog.removeAttribute('aria-busy');
    }
  }

  $('support-done').addEventListener('click', () => dismissSupport(true));
  $('support-later').addEventListener('click', () => dismissSupport(false));
  supportDialog.addEventListener('cancel', event => {
    event.preventDefault();
    dismissSupport(false);
  });
  $('support-image').addEventListener('click', event => {
    const button = event.currentTarget;
    const zoom = button.getAttribute('aria-pressed') !== 'true';
    button.setAttribute('aria-pressed', String(zoom));
    button.title = zoom ? '点击查看完整图片' : '点击放大赞赏码';
  });

  function liveLessons(live) { return Array.isArray(live.lessons) ? live.lessons : []; }
  function liveSlides(live) { return Array.isArray(live.slides) ? live.slides : []; }
  function liveTimestamp(value) {
    const seconds = Number(value);
    if (!(seconds > 0)) return null;
    const date = new Date(seconds * 1000);
    return Number.isFinite(date.getTime()) ? date : null;
  }

  let quiz = null, quizKey = '', autoDraft = null;

  function resetQuiz(message) {
    quiz = null;
    $('live-stem').hidden = $('live-confirm').hidden = $('live-edit').hidden = true;
    $('live-fields').replaceChildren();
    setText('live-stem', '');
    setText('live-read', '读取当前题');
    setText('live-quiz-status', message);
  }

  function syncQuiz(live, busy) {
    const auto = live.auto || {}, on = Boolean(auto.enabled);
    const key = fingerprint([liveView.key, live.question_id || '', on]);
    if (quizKey !== key) {
      quizKey = key;
      resetQuiz('打开课堂并展开题目后，读取题干与选项。');
    }
    $('live-quiz').hidden = !live.enabled;
    $('live-auto').checked = autoDraft ?? on;
    $('live-auto').disabled = busy || (!on && !live.open_lesson);
    setText('live-auto-course', live.open_lesson ? (live.title || '当前课堂') : '请先在学习浏览器打开课堂');
    $('live-read').hidden = $('live-quiz-status').hidden = on;
    $('live-auto-status').hidden = !on;
    setText('live-auto-status', auto.message || '准备监听随堂题…');
    const history = auto.history || [], list = $('live-auto-list');
    $('live-receipts').hidden = !history.length;
    const digest = fingerprint(history);
    if (list._renderKey !== digest) {
      list.replaceChildren(...history.map(entry => {
        const row = make('li');
        const time = entry.time ? liveEventTime.format(new Date(entry.time * 1000)) + ' · ' : '';
        row.append(make('strong','',entry.title), make('p','',time + entry.message));
        return row;
      }));
      list._renderKey = digest;
    }
    $('live-read').disabled = busy || !live.scope;
    $('live-confirm').disabled = busy;
    $('live-edit').disabled = busy;
  }

  function quizLate() {
    const deadline = liveTimestamp(ui.snapshot?.live?.deadline);
    return quiz?.mode === 'late' || (deadline && deadline.getTime() <= Date.now());
  }

  function reviewQuiz(reviewing) {
    const nodes = [...$('live-fields').querySelectorAll('input,textarea')];
    const answers = quiz.type === 'text' ? nodes.map(node => node.value) :
        nodes.flatMap((node,i) => node.checked ? [i] : []);
    if (reviewing && (!answers.length || answers.some(x => typeof x==='string' && !x.trim()))) {
      setText('live-quiz-status', '请先完成作答。'); return;
    }
    quiz.answers = reviewing ? answers : null;
    nodes.forEach(node => {node.disabled = reviewing;});
    $('live-edit').hidden = !reviewing;
    setText('live-confirm', reviewing ? (quizLate() ? '确认延时提交' : '确认提交') : '核对答案');
    setText('live-quiz-status', reviewing ? '请核对答案，确认后将通过课堂网页提交。' : '本次答案只保留在当前窗口。');
  }

  async function readQuiz() {
    const key = quizKey;
    resetQuiz('正在读取课堂题目…');
    const result = await sendAction('live_question', {scope:ui.snapshot.live.scope});
    if (key !== quizKey) return;
    if (!result?.question) {
      resetQuiz(result?.message || '没有识别到题目，请打开课堂检查。'); return;
    }
    quiz = result.question;
    const kind = {single:'单选', multiple:'多选', text:'文字作答'}[quiz.type];
    setText('live-stem', kind + ' · ' + (quiz.title || '请对照当前课件作答'));
    $('live-stem').hidden = $('live-confirm').hidden = false;
    setText('live-read', '重新读取');
    quiz.labels.forEach((label,i) => {
      if (quiz.type === 'text') {
        const box = make('textarea');
        box.maxLength = 4000;
        box.placeholder = label || '答案 ' + (i+1);
        box.setAttribute('aria-label', box.placeholder);
        $('live-fields').append(box);
      } else {
        const row = make('label'), option = make('input');
        option.name = 'live-choice';
        option.type = quiz.type === 'single' ? 'radio' : 'checkbox';
        row.append(option,make('span','',label));
        $('live-fields').append(row);
      }
    });
    reviewQuiz(false);
  }

  async function submitQuiz() {
    if (!quiz || ui.pending) return;
    if (!quiz.answers) return reviewQuiz(true);
    const current = quiz;
    setText('live-quiz-status', '正在核对网页并等待回执…');
    const result = await sendAction('live_submit', {scope:ui.snapshot.live.scope, token:current.token,
      answers:current.answers, confirmed:true});
    if (quiz === current) resetQuiz(result?.message || '未收到回执，请核对官方课堂。');
  }

  function renderLive() {
    const s = ui.snapshot, live = s?.live || {}, ai = live.ai || {};
    const enabled = Boolean(live.enabled), lessons = liveLessons(live);
    const liveNav = document.querySelector('.navigation [data-page="live"]');
    liveNav.hidden = !s?.live;
    $('nav-live-indicator').hidden = !enabled;
    if (enabled) liveNav.setAttribute('aria-description', '课堂监测已开启');
    else liveNav.removeAttribute('aria-description');
    $('browser-return-live').hidden = ui.page !== 'browser' || !liveView.fromClassroom || !s?.live || loginGate();
    const key = fingerprint([s?.site?.url, s?.account?.name, live.scope]);
    if (liveView.key !== key) {
      resetQuiz('');
      liveView.key = key;
      liveView.following = true;
      liveView.selected = 0;
      liveView.images.clear();
      liveView.exportStatus = '';
      $('live-slide-image').removeAttribute('src');
      $('live-thumbnails').replaceChildren();
      $('live-thumbnails')._renderKey = '';
      $('live-thumbnails')._activeThumb = null;
      $('live-question').value = '';
      $('live-ai-scope').value = 'current';
      if ($('live-zoom-dialog').open) $('live-zoom-dialog').close();
    }
    if (ui.page !== 'live') return;
    const busy = ui.pending || !s?.live || loginGate();
    syncQuiz(live, busy);
    const monitor = $('live-monitor');
    const notify = $('live-notify'), sound = $('live-sound');
    monitor.disabled = notify.disabled = busy || live.available === false;
    const settings = liveView.settingDraft || live;
    notify.checked = Boolean(settings.notify);
    sound.checked = Boolean(settings.sound);
    sound.disabled = notify.disabled || !notify.checked;
    monitor.setAttribute('aria-checked', String(Boolean(settings.enabled)));
    monitor.classList.toggle('is-monitoring', Boolean(settings.enabled));
    monitor.querySelector('use').setAttribute('href', settings.enabled ? '#i-stop' : '#i-play');
    setText('live-monitor-label', settings.enabled ? '停止监测' : '开启监测');
    setText('live-status', live.message || (live.available === false ? '请先连接学习浏览器。' : enabled ? '正在等待学习浏览器中的课堂' : '开启后接收课件与课堂动态。'));
    $('live-open-browser').disabled = busy || !s?.browser?.enabled;
    renderLiveLessons(lessons, busy, enabled);
    const slides = liveSlides(live);
    renderLiveSlides(live, slides, busy);
    const events = Array.isArray(live.events) ? live.events : [];
    renderLiveEvents(events);
    renderLiveCountdown();
    const context = Boolean(slides.length || events.length), aiBusy = Boolean(ai.busy);
    const canAsk = Boolean(live.scope && context && ai.available !== false && ai.has_key !== false);
    const questionScope = $('live-ai-scope');
    if (questionScope.options[0].disabled && liveView.selected) questionScope.value = 'current';
    questionScope.options[0].disabled = !liveView.selected;
    if (!liveView.selected) questionScope.value = 'all';
    for (const id of ['live-question', 'live-ai-scope', 'live-ask', 'live-notes']) $(id).disabled = busy || aiBusy || !canAsk;
    $('live-ai-answer').hidden = !ai.answer;
    setText('live-ai-answer', ai.answer);
    const aiHint = aiBusy ? '正在整理课堂内容…' : ai.error || (ai.has_key === false ? '请先在学习浏览器的 AI 密钥设置中保存密钥。' : !context ? '同步课堂内容后可以生成笔记或提问。' : '');
    $('live-ai-hint').hidden = !aiHint;
    $('live-ai-hint').classList.toggle('is-error', Boolean(ai.error) && !aiBusy);
    setText('live-ai-hint', aiHint);
  }

  function renderLiveLessons(lessons, busy, enabled) {
    const list = $('live-lessons'), key = fingerprint(lessons);
    list.hidden = !lessons.length;
    $('live-lessons-empty').hidden = !list.hidden;
    setText('live-lessons-empty-title', enabled ? '尚未同步到课堂' : '课堂监测已关闭');
    setText('live-lessons-empty-text', enabled ? '在学习浏览器进入雨课堂后，这里会显示已同步的课堂。' : '开启监测后，在学习浏览器中打开课堂页面。');
    if (list._renderKey !== key) {
      const fragment = document.createDocumentFragment();
      for (const lesson of lessons) {
        const row = make('li', 'live-lesson');
        const glyph = make('span', 'live-lesson-icon');
        glyph.append(icon('video'));
        const label = make('div', 'live-lesson-copy');
        label.append(make('strong', '', lesson.name || '课堂'));
        if (lesson.class_name) label.append(make('small', '', lesson.class_name));
        const open = actionButton(lesson.can_open ? '打开课堂' : '去学习浏览器', lesson.can_open ? 'live_open' : 'live_open_browser', 'arrow');
        open.dataset.id = asText(lesson.id);
        open.setAttribute('aria-label', `${lesson.can_open ? '打开课堂' : '在学习浏览器中查看'} ${lesson.name || ''}`.trim());
        row.append(glyph, label, open);
        fragment.append(row);
      }
      list.replaceChildren(fragment);
      list._renderKey = key;
    }
    list.querySelectorAll('button').forEach(button => { button.disabled = busy || !ui.snapshot?.browser?.enabled; });
  }

  function renderLiveEvents(events) {
    const list = $('live-events'), key = fingerprint(events);
    $('live-timeline-empty').hidden = Boolean(events.length);
    list.hidden = !events.length;
    if (list._renderKey === key) return;
    const rows = events.map(event => {
      const [label, symbol] = liveEvents.get(event.kind) || ['课堂动态', 'activity'];
      const item = make('li', 'live-event');
      const marker = make('span', 'live-event-icon');
      marker.dataset.kind = event.kind;
      marker.append(icon(symbol));
      const copy = make('div', 'live-event-copy');
      copy.append(make('strong', '', event.title || label));
      const date = liveTimestamp(event.time);
      if (date) {
        const time = make('time', '', liveEventTime.format(date));
        time.dateTime = date.toISOString();
        copy.append(time);
      }
      item.append(marker, copy);
      return item;
    });
    list.replaceChildren(...rows);
    list._renderKey = key;
  }

  function renderLiveCountdown() {
    clearTimeout(liveCountdownTimer);
    if (ui.page !== 'live') return;
    const date = liveTimestamp(ui.snapshot?.live?.deadline);
    if (quiz?.answers) setText('live-confirm', quizLate() ? '确认延时提交' : '确认提交');
    $('live-countdown').hidden = !date;
    if (!date) return;
    const seconds = Math.max(0, Math.ceil((date.getTime() - Date.now()) / 1000));
    $('live-countdown').classList.toggle('is-urgent', seconds > 0 && seconds <= 30);
    setText('live-countdown-title', seconds ? '随堂练习倒计时' : '倒计时结束 · 补交以课堂页面为准');
    $('live-countdown-time').dateTime = date.toISOString();
    setText('live-countdown-time', `${String(Math.floor(seconds / 60)).padStart(2, '0')}:${String(seconds % 60).padStart(2, '0')}`);
    if (seconds > 0 && !document.hidden) liveCountdownTimer = setTimeout(renderLiveCountdown, Math.max(25, (date.getTime() - Date.now()) % 1000 + 10));
  }

  function renderLiveSlides(live, slides, busy) {
    const teacherPage = Number(live.current);
    const followingPage = slides.find(slide => slide.index === teacherPage);
    if (liveView.following || !slides.some(slide => slide.index === liveView.selected)) {
      liveView.selected = (followingPage || slides.at(-1))?.index || 0;
    }
    const position = slides.findIndex(slide => slide.index === liveView.selected);
    const selected = slides[position];
    $('live-slide-empty').hidden = Boolean(selected);
    $('live-slide-gallery').hidden = !selected;
    $('live-follow').disabled = !slides.length;
    $('live-follow').setAttribute('aria-pressed', String(liveView.following));
    const previewText = asText(selected?.text).trim();
    $('live-slide-text').hidden = !previewText;
    setText('live-slide-text', previewText);
    setText('live-deck-title', live.title || '');
    if (!selected) { $('live-slide-image').removeAttribute('src'); renderLiveThumbnails(slides); return; }
    $('live-slide-prev').disabled = position <= 0;
    $('live-slide-next').disabled = position >= slides.length - 1;
    setText('live-slide-position', `${selected.index} / ${slides.at(-1).index}`);
    const exportDisabled = busy || !live.scope;
    $('live-save-image').disabled = $('live-save-page').disabled = $('live-save-all').disabled = exportDisabled;
    $('live-export-status').hidden = !liveView.exportStatus;
    setText('live-export-status', liveView.exportStatus);

    const image = liveView.images.get(selected.index);
    const img = $('live-slide-image');
    img.hidden = !image?.src;
    if (image?.src) {
      if (img.getAttribute('src') !== image.src) img.src = image.src;
      img.alt = `第 ${selected.index} 页课件`;
    } else {
      img.removeAttribute('src');
      img.alt = '';
    }
    $('live-slide-zoom').disabled = !image?.src;
    $('live-slide-preview-message').hidden = Boolean(image?.src);
    $('live-slide-stage').setAttribute('aria-busy', String(Boolean(image?.loading)));
    $('live-image-retry').hidden = !image?.error || !hasAPI();
    setText('live-image-status', image?.error || (hasAPI() && live.scope ? '正在读取课件预览…' : '当前没有可用的课件图片。'));
    renderLiveThumbnails(slides);
    if (!image && live.scope && hasAPI()) requestLiveImage(live.scope, selected.index);
  }

  function renderLiveThumbnails(slides) {
    const list = $('live-thumbnails'), key = fingerprint(slides.map(slide => slide.index));
    if (list._renderKey !== key) {
      const activePage = document.activeElement?.dataset?.liveIndex;
      const items = slides.map(slide => {
        const row = make('li');
        const button = make('button', 'live-thumb');
        button.type = 'button';
        button.dataset.action = 'live_page';
        button.dataset.liveIndex = String(slide.index);
        const tile = make('span', 'live-thumb-preview');
        const img = make('img');
        img.alt = '';
        img.hidden = true;
        tile.append(icon('slides'), img);
        button.append(tile, make('span', '', slide.index));
        button.setAttribute('aria-label', `查看第 ${slide.index} 页`);
        row.append(button);
        return row;
      });
      list.replaceChildren(...items);
      list._renderKey = key;
      if (activePage) Array.from(list.querySelectorAll('button')).find(button => button.dataset.liveIndex === activePage)?.focus({ preventScroll: true });
    }
    let activeThumb;
    list.querySelectorAll('button').forEach(button => {
      const index = Number(button.dataset.liveIndex), active = liveView.selected === index;
      button.setAttribute('aria-current', String(active));
      if (active) activeThumb = button;
      const img = button.querySelector('img'), src = liveView.images.get(index)?.src;
      img.hidden = !src;
      if (src && img.getAttribute('src') !== src) img.src = src;
      else if (!src) img.removeAttribute('src');
    });
    if (activeThumb && list.clientWidth && list._activeThumb !== activeThumb) {
      const thumb = activeThumb.getBoundingClientRect(), strip = list.getBoundingClientRect();
      if (thumb.left < strip.left) list.scrollLeft += thumb.left - strip.left - 4;
      else if (thumb.right > strip.right) list.scrollLeft += thumb.right - strip.right + 4;
      list._activeThumb = activeThumb;
    }
  }

  async function requestLiveImage(scope, index) {
    const images = liveView.images, key = liveView.key, entry = { loading: true };
    images.delete(index);
    images.set(index, entry);
    if (images.size > 8) images.delete(images.keys().next().value);
    $('live-slide-stage').setAttribute('aria-busy', 'true');
    try {
      const result = await window.pywebview.api.action('live_image', { scope, index });
      if (result?.ok && /^data:image\/jpeg;base64,[A-Za-z0-9+/=]+$/.test(result.image)) entry.src = result.image;
      else entry.error = result?.message || '当前课件页的图片暂不可用。';
    } catch (error) {
      entry.error = '暂未能读取课件图片，请重试。';
    }
    if (liveView.key !== key || images.get(index) !== entry) return;
    entry.loading = false;
    renderLive();
  }

  async function saveLiveSettings(changes) {
    const live = ui.snapshot?.live;
    if (!live || ui.pending) return;
    const settings = { enabled: Boolean(live.enabled), notify: Boolean(live.notify), sound: Boolean(live.sound), ...changes };
    liveView.settingDraft = settings;
    try { return await sendAction('live_settings', settings); }
    finally { liveView.settingDraft = null; renderLive(); }
  }

  async function handleLiveAction(action, target) {
    const live = ui.snapshot?.live;
    if (!live) return;
    if (action === 'live_question') return readQuiz();
    if (action === 'live_confirm') return submitQuiz();
    if (action === 'live_edit' && quiz) return reviewQuiz(false);
    if (action === 'live_toggle') return saveLiveSettings({ enabled: !live.enabled });
    if (action === 'live_open' || action === 'live_open_browser') {
      liveView.fromClassroom = true;
      const result = action === 'live_open'
        ? await sendAction('live_open', { scope: live.scope, id: target.dataset.id })
        : await sendAction('open_browser');
      if (result?.ok) navigate('browser', true);
      else { liveView.fromClassroom = false; renderLive(); }
      return;
    }
    const { scope } = live, index = liveView.selected;
    if (action === 'live_follow') {
      liveView.following = !liveView.following;
      renderLive();
    } else if (['live_prev', 'live_next', 'live_page'].includes(action)) {
      const slides = liveSlides(live), position = slides.findIndex(slide => slide.index === index);
      const nextIndex = action === 'live_page' ? Number(target.dataset.liveIndex) : slides[position + (action === 'live_prev' ? -1 : 1)]?.index;
      if (slides.some(slide => slide.index === nextIndex)) {
        liveView.selected = nextIndex;
        liveView.following = false;
        renderLive();
      }
    } else if (scope && action === 'live_notes') {
      await sendAction('live_ask', { scope, index: 0, question: '请根据已同步的课堂课件整理一份中文课堂笔记，列出主题、关键概念、需要复习的问题，以及材料中未说明的内容。' });
    } else if (scope && index && action === 'live_retry_image' && hasAPI()) {
      requestLiveImage(scope, index);
      renderLive();
    } else if (action === 'live_zoom') {
      const src = liveView.images.get(index)?.src;
      const dialog = $('live-zoom-dialog');
      if (src && !dialog.open) {
        setText('live-zoom-title', `课件预览 · 第 ${index} 页`);
        $('live-zoom-image').alt = `第 ${index} 页课件`;
        $('live-zoom-image').src = src;
        dialog.showModal();
      }
    } else if (scope && index && action.startsWith('live_export_')) {
      const key = liveView.key;
      liveView.exportStatus = '正在导出课件…';
      const result = await sendAction('live_export', { scope, index: action === 'live_export_all' ? 0 : index, format: action === 'live_export_jpg' ? 'jpg' : 'pdf' });
      if (liveView.key === key) {
        liveView.exportStatus = result?.message || (result?.ok ? '已导出课件。' : '导出未完成，请重试。');
        renderLive();
      }
    }
  }

  function renderBrowser() {
    const s = ui.snapshot, b = s?.browser || {};
    document.querySelector('[data-page="browser"]').hidden = !b.enabled;
    const login = Boolean(b.enabled && loginGate() && b.login_surface);
    const host = $('login-browser-host'), panel = $('browser-panel');
    const container = login ? host : $('page-browser');
    if (panel.parentElement !== container) {
      container.appendChild(panel);
      requestBrowserLayout();
    }
    host.hidden = !login;
    if (login) $('login-screen').hidden = true;
    const browserStatus = b.message || '点击登录后连接';
    setText('browser-status', browserStatus);
    $('browser-status').title = browserStatus;
    const address = $('browser-address');
    if (document.activeElement !== address) address.value = b.url || s?.site.url || '';
    const canBrowse = !ui.pending && b.can_navigate && ['ready', 'loading', 'navigation_error'].includes(b.phase);
    address.disabled = $('browser-go').disabled = !canBrowse;
    document.querySelectorAll('[data-browser-command]').forEach(button => {
      const cmd = button.dataset.browserCommand;
      button.disabled = !canBrowse || (cmd === 'back' && !b.back) || (cmd === 'forward' && !b.forward) || (cmd === 'stop' && b.phase !== 'loading');
    });
    setText('browser-mute', b.muted === false ? '静音' : '解除静音');
    $('browser-pause').hidden = !b.can_pause;
    $('browser-pause').disabled = ui.pending;
    $('browser-recover').hidden = b.phase !== 'error' && s?.state.phase !== 'error' && s?.state.login_status !== 'error';
    $('browser-typing-tools').hidden = login || !(s?.separate_typing || s?.typing.target);
    renderAssessment();
    const m = b.media || {};
    const time = seconds => Number.isFinite(seconds) ? `${Math.floor(seconds / 60)}:${String(Math.floor(seconds % 60)).padStart(2, '0')}` : '—';
    setText('browser-media', m.state ? `${m.state} · ${time(m.time)} / ${time(m.duration)} · ${m.rate}×` : '未检测到视频');
    if (!b.enabled) browserRect = undefined;
    else if (browserRect === undefined) requestBrowserLayout();
  }

  function renderAssessment() {
    const s = ui.snapshot, a = s?.assessment || {};
    const button = $('browser-assessment-tools'), panel = $('assessment-panel');
    button.hidden = loginGate() || liveView.fromClassroom && ui.page === 'browser' || !s?.browser?.enabled || !s.assessment;
    if (button.hidden) {
      panel.hidden = true;
      setAssessmentEffortOpen(false);
      button.setAttribute('aria-expanded', 'false');
      $('assessment-key').value = '';
      return;
    }
    const scanning = ['queued', 'running'].includes(a.phase);
    const opening = ['queued', 'opening'].includes(a.entry?.phase);
    const busy = ui.pending || Boolean(a.operation);
    const browserBusy = busy || s.state.busy || !a.available;
    const inventoryOpen = assessmentTab === 'tasks' && Boolean(a.tasks?.length);
    const keyOpen = assessmentKeySettings || (!a.has_key && !inventoryOpen);
    const receipt = a.review_receipt;
    const reviewId = Array.isArray(receipt?.items) ? asText(receipt.receipt_id) : '';
    if (activeReviewId !== reviewId) {
      if (reviewId && assessmentTab === 'chat' && !panel.hidden && !keyOpen &&
          document.activeElement !== $('assessment-chat-input')) assessmentTab = 'review';
      activeReviewId = reviewId;
    }
    if (!reviewId && assessmentTab === 'review') assessmentTab = 'chat';
    renderAssessmentLaunch(button, panel.hidden, a, reviewId ? receipt : null, opening, scanning);
    const chatting = !keyOpen && assessmentTab === 'chat';
    const tasksOpen = !keyOpen && assessmentTab === 'tasks';
    const reviewing = !keyOpen && assessmentTab === 'review';
    $('assessment-reconnect').hidden = Boolean(a.available);
    $('assessment-reconnect').querySelector('button').disabled = ui.pending;
    $('assessment-key-form').hidden = !keyOpen;
    $('assessment-key-settings').disabled = busy || (!a.has_key && keyOpen);
    $('assessment-key-settings').setAttribute('aria-expanded', String(keyOpen));
    $('assessment-clear-key').hidden = !a.has_key;
    $('assessment-key').disabled = $('assessment-save-key').disabled = $('assessment-clear-key').disabled = busy;
    $('assessment-agent-controls').hidden = keyOpen;
    $('assessment-chat-view').hidden = !chatting;
    $('assessment-task-view').hidden = !tasksOpen;
    $('assessment-review-tab').hidden = !reviewId;
    $('assessment-review-view').hidden = !reviewing;
    $('assessment-dock').hidden = keyOpen;
    $('assessment-chat-form').hidden = $('assessment-read-toggle').hidden = $('assessment-send').hidden = !chatting;
    document.querySelectorAll('.assessment-nav button').forEach(item => {
      const active = item.dataset.action === 'assessment_tab_' + assessmentTab;
      item.classList.toggle('is-active', active);
      item.setAttribute('aria-pressed', String(active));
    });
    $('assessment-model').disabled = $('assessment-model-toggle').disabled = $('assessment-effort').disabled = $('assessment-effort-toggle').disabled = busy;
    const shownModel = a.active_model || $('assessment-model').value;
    const modelLabel = shownModel === 'deepseek-v4-pro' ? 'V4 Pro' : 'Flash';
    setText('assessment-model-current', modelLabel);
    $('assessment-model-toggle').setAttribute('aria-label', (a.active_model ? '本轮模型：' : '选择模型：') + modelLabel);
    if (busy || keyOpen || panel.hidden) { setAssessmentEffortOpen(false); setAssessmentModelOpen(false); }
    $('assessment-web').disabled = busy || $('assessment-model').value !== 'deepseek-v4-pro';
    $('assessment-cancel').hidden = !scanning && !opening && !a.operation;
    $('assessment-cancel').disabled = ui.pending;
    $('assessment-scan').disabled = browserBusy || !a.has_key;
    const meter = $('assessment-usage');
    meter.hidden = !a.usage?.reported && !a.usage?.missing;
    if (!meter.hidden) {
      const { label, detail } = tokenUsage(a.usage);
      setText('assessment-usage', '累计 ' + label);
      meter.title = '本次对话累计 · ' + detail;
      meter.setAttribute('aria-label', meter.title);
    }
    $('assessment-review').disabled = a.exercise_wait ? ui.pending : browserBusy || !a.has_key || s.browser.phase !== 'ready';
    $('assessment-read-started').hidden = !chatting;
    $('assessment-preview').hidden = !chatting;
    $('assessment-preview').disabled = browserBusy || s.browser.phase !== 'ready';
    setText('assessment-preview', a.operation === 'preview' ? '识别中…' : '识别题目');
    const courseExercise = /\/ai-workspace\/lms-graph\/\d+\/exercise\/\d+(?:[/?#]|$)/.test(s.browser.url || '');
    const runLabel = a.exercise_wait ? '已验证，继续' : courseExercise ? '处理当前作业' : '填写当前题页';
    setText('assessment-run-label', runLabel);
    setText('assessment-review', runLabel);
    $('assessment-read-started').title = $('assessment-review').title = courseExercise ?
      '逐题练习复核后自动逐题提交。普通作业由你提交。开放型对话使用 DeepSeek V4 Pro 逐轮发送' : '填写并复核，交卷前由你检查';
    $('assessment-read-started').disabled = $('assessment-review').disabled;
    if (a.exercise_wait) {
      $('assessment-read-started').title = $('assessment-review').title = '确认已手动完成验证，核对未提交的本题后继续';
    }
    $('assessment-read-page').disabled = browserBusy;
    if (!a.available) $('assessment-read-page').checked = false;
    $('assessment-chat-input').disabled = $('assessment-send').disabled = busy || !a.has_key;
    $('assessment-clear-chat').disabled = busy || keyOpen || !a.history?.length;
    if (panel.hidden) return;

    renderAssessmentReview(reviewId ? receipt : null, browserBusy || s.browser.phase !== 'ready', a.operation);
    const stats = a.stats || {}, failed = a.failed || [];
    const tasks = (a.tasks || []).filter(task => task.state !== 'completed');
    const types = tasks.reduce((counts, task) => counts.set(task.kind, (counts.get(task.kind) || 0) + 1), new Map());
    const breakdown = [['homework', '作业'], ['quiz', '测验'], ['exam', '考试']]
      .filter(([kind]) => types.has(kind)).map(([kind, label]) => `${label} ${types.get(kind)}`);
    const progress = scanning ? `正在扫描 ${stats['已扫描课程'] || 0} / ${stats['课程数'] || '…'} 门课程` :
      tasks.length ? [`${tasks.length} 项未完成`, ...breakdown].join(' · ') : '';
    setText('assessment-progress', progress);
    $('assessment-progress').hidden = !progress;
    const summary = a.operation === 'summary' ? 'DeepSeek 正在汇总…' : a.summary || a.scan_message;
    $('assessment-summary-details').hidden = !summary && !failed.length;
    setText('assessment-summary-title', failed.length ? `扫描详情 · ${failed.length} 门课程读取失败` : '扫描详情');
    setText('assessment-summary', summary);
    $('assessment-summary').hidden = !summary;
    $('assessment-failed-courses').hidden = !failed.length;
    $('assessment-task-count').hidden = !tasks.length;
    setText('assessment-task-count', tasks.length);
    setText('assessment-message', a.exercise_wait || assessmentFeedback || a.message ||
      (a.operation === 'agent' && chatting ? '' : a.entry?.message || ''));

    $('assessment-tasks').hidden = !tasks.length;
    $('assessment-task-empty').hidden = Boolean(tasks.length);
    if (!tasks.length) {
      const empty = scanning ? ['正在扫描课程', '发现未完成的任务后会显示在这里。', 'refresh'] :
        a.phase === 'done' && !failed.length ? ['没有待办任务', '当前已扫描的课程中没有未完成任务。', 'check'] :
        failed.length || a.phase === 'error' ? ['暂未找到待办任务', '可查看扫描详情，或重新扫描课程。', 'list'] :
        a.phase === 'cancelled' ? ['扫描已停止', '再次扫描以查找未完成的任务。', 'list'] :
        ['还没有扫描任务', '点击「扫描任务」查看当前账号的待办。', 'list'];
      setText('assessment-empty-title', empty[0]);
      setText('assessment-empty-note', empty[1]);
      $('assessment-empty-icon').setAttribute('href', '#i-' + empty[2]);
    }

    const hash = fingerprint([tasks, failed, browserBusy, a.has_key]);
    if (fingerprints.assessment !== hash) {
      fingerprints.assessment = hash;
      $('assessment-failed-courses').replaceChildren(...failed.map(name => make('li', '', name)));
      const list = document.createDocumentFragment();
      const groups = new Map();
      const previous = new Map(Array.from($('assessment-tasks').querySelectorAll('details'), el => [el.dataset.course, el.open]));
      for (const task of tasks) {
        const course = task.course || '未标注学科';
        if (!groups.has(course)) groups.set(course, []);
        groups.get(course).push(task);
      }
      for (const [course, rows] of groups) {
        const section = make('li', 'assessment-course');
        const details = make('details');
        details.dataset.course = course;
        details.open = previous.get(course) ?? course === groups.keys().next().value;
        const heading = make('summary');
        heading.append(make('strong', '', course), make('small', '', rows.length + ' 项'));
        const items = make('ul', 'assessment-list');
        details.append(heading, items);
        section.append(details);
        list.append(section);
        rows.forEach(t => {
          const item = make('li', 'assessment-task');
          item.dataset.id = asText(t.id);
          const mark = make('span', 'assessment-mark');
          mark.append(icon(t.requires_file ? 'file' : t.kind === 'exam' ? 'book' : 'list'));
          const copy = make('div');
          const state = ({ locked: '未开放', manual: '可核对', unknown: '进度未知' })[t.state] || t.state;
          const status = make('span', 'assessment-task-status', state);
          if (t.state === 'manual') status.classList.add('is-manual');
          const meta = make('p', 'assessment-task-meta');
          meta.append(make('span', '', t.requires_file ? '手动提交文件' : t.open_work ? '开放型作业 · V4 Pro' : typeNames[t.kind] || t.kind), status);
          copy.append(make('strong', '', t.title), meta);
          const groupName = t.class_name || ('班级 ' + asText(t.id).split(':')[0]);
          const classLine = make('p', 'assessment-class', groupName);
          classLine.title = groupName;
          const due = t.task_deadline ? new Date(t.task_deadline * 1000).toLocaleString('zh-CN', {
            timeZone: 'Asia/Shanghai', year:'numeric', month:'2-digit', day:'2-digit', hour:'2-digit', minute:'2-digit', hour12:false
          }) : t.no_deadline ? '无' : '未公布';
          copy.append(classLine, make('p', 'assessment-task-meta', '截止 ' + due + ' · ' + (t.time_limit || '限时未公布')));
          item.append(mark, copy);
          if (t.state !== 'locked' && !t.requires_file) {
            const open = actionButton('交给 Agent', 'assessment_select_task');
            open.title = '自动进入此任务，可能立即开始计时';
            open.dataset.id = t.id;
            open.disabled = browserBusy || !a.has_key;
            item.append(open);
          }
          items.append(item);
        });
      }
      $('assessment-tasks').replaceChildren(list);
    }
    renderAssessmentChat(a.history || [], a.operation === 'agent' ? (a.steps || []).at(-1) || '正在请求模型' : '', a.fill_receipt);
  }

  function renderAssessmentLaunch(button, collapsed, assessment, receipt, opening, scanning) {
    const status = $('assessment-launch-state');
    const step = assessment.operation === 'agent' ? assessment.steps?.at(-1) : '';
    const operation = step || assessmentOperationStatus.get(assessment.operation) || (opening ? '正在进入任务' : scanning ? '正在扫描' : '');
    const pending = receipt?.items.filter(assessmentNeedsReview).length || 0;
    const review = receipt?.stale ? '请重新读取' : pending ? `${pending} 题待处理` :
      receipt?.submission?.state === 'awaiting_review' ? '待核对' : receipt?.submission?.state === 'blocked' ? '待处理' : '';
    const label = collapsed ? [operation, review].filter(Boolean).join(' · ') : '';
    status.hidden = !label;
    status.classList.toggle('needs-review', Boolean(review) && !operation);
    setText('assessment-launch-label', label ? '答题工作台' : '自动答题(实验性)');
    setText(status.id, label);
    button.title = label;
  }

  function renderAssessmentReview(receipt, disabled, operation) {
    const list = $('assessment-review-list');
    const feed = $('assessment-review-feed');
    const receiptId = asText(receipt?.receipt_id);
    const hash = fingerprint([receiptId, receipt?.items, receipt?.page_save, receipt?.submission, receipt?.warnings]);
    if (fingerprints.review !== hash) {
      fingerprints.review = hash;
      const sameReceipt = receiptId === list.dataset.receiptId;
      const focused = sameReceipt && list.contains(document.activeElement) ? document.activeElement : null;
      const selectedDetails = sameReceipt ? list.querySelector('details[open]') : null;
      const selected = selectedDetails?.dataset.questionId;
      const scrollTop = sameReceipt ? feed.scrollTop : 0;
      const feedBounds = feed.getBoundingClientRect();
      const previousBounds = selectedDetails?.firstElementChild.getBoundingClientRect();
      const selectedVisible = previousBounds && previousBounds.top < feedBounds.bottom && previousBounds.bottom > feedBounds.top;
      list.dataset.receiptId = receiptId;

      const items = receipt?.items || [];
      const exceptions = items.filter(assessmentNeedsReview);
      const completed = items.filter(item => !assessmentNeedsReview(item));
      const count = $('assessment-review-count');
      count.hidden = !exceptions.length;
      setText(count.id, exceptions.length);
      $('assessment-review-tab').setAttribute('aria-label', exceptions.length ? `逐题核对，${exceptions.length} 题待处理` : '逐题核对');
      setText('assessment-review-summary', items.length ? `共 ${items.length} 题 · ${completed.length} 题已填 · ${exceptions.length} 题待处理` : '本次未读到可核对的题目');
      const pageSave = $('assessment-review-save');
      setText(pageSave.id, receipt?.page_save?.state === 'confirmed' ? '已确认保存' : '未确认保存');
      pageSave.title = asText(receipt?.page_save?.message);

      const submission = receipt?.submission;
      setText('assessment-review-submission', assessmentSubmissionStatus.get(submission?.state) || '待确认');
      const note = $('assessment-review-note');
      const notes = [submission?.message, ...(receipt?.warnings || [])].filter(Boolean);
      setText(note.id, notes.join('\n'));
      note.hidden = !notes.length;

      const rows = [...exceptions, ...completed].map(item => {
        const id = asText(item.id);
        const entry = make('li', 'assessment-review-item');
        if (assessmentNeedsReview(item)) entry.classList.add('needs-review');
        const details = make('details');
        details.dataset.questionId = id;
        details.name = 'assessment-review-questions';
        details.open = selected === id;
        const label = item.label || `第 ${id} 题`;
        const status = assessmentReviewStatus.get(item.status) || '状态待确认';
        const summary = make('summary');
        summary.append(make('strong', '', label), make('span', 'assessment-review-status', status), icon('chevron'));
        const body = make('div', 'assessment-review-detail');
        if (item.stem) body.append(make('p', 'assessment-review-stem', item.stem));
        if (item.answer_preview) {
          const answer = make('p', 'assessment-review-answer');
          answer.append(make('strong', '', '已填答案'), make('span', '', item.answer_preview));
          body.append(answer);
        }
        if (item.message) body.append(make('p', '', item.message));
        const controls = make('div', 'assessment-review-actions');
        for (const [offered, action, buttonLabel, symbol] of [
          [item.can_locate, 'assessment_locate_question', '定位题目', 'target'],
          [item.can_retry, 'assessment_retry_question', '仅重试此题', 'refresh'],
        ]) {
          if (offered !== true) continue;
          const button = actionButton(buttonLabel, action, symbol);
          button.setAttribute('aria-label', `${buttonLabel} · ${label}`);
          button.dataset.id = id;
          button.dataset.receiptId = receiptId;
          controls.append(button);
        }
        if (controls.childElementCount) body.append(controls);
        if (!body.childElementCount) body.append(make('p', '', '暂无补充说明'));
        const operationNote = make('p', 'assessment-review-operation');
        operationNote.hidden = true;
        operationNote.setAttribute('role', 'status');
        body.append(operationNote);
        details.append(summary, body);
        entry.append(details);
        return entry;
      });
      list.replaceChildren(...rows);
      feed.scrollTop = scrollTop;
      const summary = list.querySelector('details[open] > summary');
      if (summary && selectedVisible) feed.scrollTop += summary.getBoundingClientRect().top - previousBounds.top;
      if (summary && focused) summary.focus({preventScroll: true});
    }
    list.querySelectorAll('details').forEach(row => {
      row.querySelectorAll('button').forEach(button => { button.disabled = disabled; });
      const status = row.querySelector('.assessment-review-operation');
      const active = row.dataset.questionId === asText(receipt?.active_question_id);
      const message = active && operation === 'retry' ? '正在重试此题…' : active && operation === 'locate' ? '正在定位此题…' : '';
      if (status.textContent !== message) status.textContent = message;
      status.hidden = !message;
    });
  }

  function assessmentReceipt(result) {
    if (!result || (!Array.isArray(result.filled) && !result.error)) return null;
    const card = make('div', 'assessment-receipt');
    card.append(make('strong', '', result.filled ? `填写回执 · 已写入 ${result.filled.length} 题` : '填写回执 · 未能写入'));
    if (result.error) card.append(make('p', '', result.error));
    if (result.submission) {
      const state = result.submission.state;
      const label = state === 'awaiting_review' ? '待你检查' : state === 'submitted' ? '已确认提交' : state === 'blocked' ? '未提交' : '提交结果待确认';
      card.append(make('p', 'assessment-submission', `${label} · ${result.submission.message || ''}`));
    }
    const notes = make('ul');
    Object.entries(result.review_notes || {}).forEach(([id, reason]) => {
      notes.append(make('li', '', `第 ${id} 题 · 未通过复核 · ${reason}`));
    });
    Object.entries(result.errors || {}).forEach(([id, reason]) => {
      notes.append(make('li', '', `第 ${id} 题 · 未写入 · ${reason}`));
    });
    if (result.corrected?.length) {
      notes.append(make('li', '', `按两轮复核结果修正并写入 · 第 ${result.corrected.join('、')} 题`));
    }
    if (notes.childElementCount) card.append(notes);
    return card;
  }

  function formatAssessmentResponse(text) {
    const response = make('div', 'assessment-response');
    const appendInline = (node, line) => {
      line.split(/(\*\*[^*\n]+\*\*)/).forEach((part, index) => {
        node.append(index % 2 ? make('strong', '', part.slice(2, -2)) : part);
      });
    };
    let block;
    for (const line of asText(text).split(/\r?\n/)) {
      if (block?.localName === 'pre') {
        block.append('\n' + line);
        if (/^\s*```\s*$/.test(line)) block = null;
        continue;
      }
      if (/^\s*```/.test(line)) {
        block = make('pre', '', line);
        response.append(block);
        continue;
      }
      if (!line.trim()) {
        block = null;
        continue;
      }
      const heading = line.match(/^#{1,6}[ \t]+(.+)$/);
      if (heading) {
        const title = make('h4');
        appendInline(title, heading[1]);
        response.append(title);
        block = null;
        continue;
      }
      const item = line.match(/^(?:[-*+]|(\d{1,9})\.)[ \t]+(.+)$/);
      const tag = item ? (item[1] ? 'ol' : 'ul') : 'p';
      if (block?.localName !== tag) {
        block = make(tag);
        if (tag === 'ol') block.start = Number(item[1]);
        response.append(block);
      } else if (!item) {
        block.append('\n');
      }
      if (item) {
        const row = make('li');
        appendInline(row, item[2]);
        block.append(row);
      } else {
        appendInline(block, line);
      }
    }
    return response;
  }

  function tokenUsage(usage) {
    const format = n => n.toLocaleString('zh-CN');
    if (!usage.reported) return { label: 'Tokens —', detail: '接口未返回 Token 用量' };
    const label = (usage.missing ? '≥ ' : '') + format(usage.total) + ' tokens';
    const split = usage.split === usage.reported ? ' · 输入 ' + format(usage.input) + ' / 输出 ' + format(usage.output) : '';
    return { label, detail: label + split + (usage.missing ? ' · 部分请求未返回用量' : '') };
  }

  function renderAssessmentChat(history, liveStep, receipt) {
    const hash = fingerprint([history, receipt]);
    const log = $('assessment-chat');
    if (fingerprints.chat === hash) {
      const live = log.querySelector('.assessment-live');
      if (!liveStep) live?.remove();
      else if (!live) log.append(make('p', 'assessment-live', liveStep));
      else if (live.textContent !== liveStep) live.textContent = liveStep;
      return;
    }
    fingerprints.chat = hash;
    const messages = document.createDocumentFragment();
    const top = log.scrollTop;
    const nearBottom = log.scrollHeight - top - log.clientHeight < 55;
    const openDetails = new Set([...log.querySelectorAll('details[open]')].map(node => node.dataset.messageKey));
    const tail = history.at(-1);
    const newReply = tail && (tail.role !== previousReply?.role || tail.text !== previousReply?.text);
    previousReply = tail;
    if (!history.length) {
      const welcome = make('div', 'assessment-welcome');
      const ask = make('button', 'assessment-start-choice');
      ask.type = 'button';
      ask.append(icon('file'), make('span', '', '输入问题'), icon('arrow'));
      ask.addEventListener('click', () => $('assessment-chat-input').focus());
      const tasks = actionButton('查看任务待办', 'assessment_tab_tasks', 'list');
      tasks.className = 'assessment-start-choice';
      tasks.append(icon('arrow'));
      welcome.append(make('h4', '', '新对话'),
        make('p', '', '分析当前页面时，勾选「读网页」。'),
        ask, tasks);
      messages.append(welcome);
    }
    history.forEach((item, index) => {
      const user = item.role === 'user';
      const entry = make('article', user ? 'assessment-message assessment-user' : 'assessment-message');
      if (index === history.length - 1 && newReply) entry.classList.add('is-arriving');
      entry.setAttribute('aria-label', user ? '你' : 'DeepSeek');
      if (!user) {
        const label = make('div', 'assessment-assistant-label');
        const mark = make('span', 'assessment-assistant-mark');
        mark.append(icon('sparkles'));
        label.append(mark, make('span', '', item.local_preview ? '本机读题' : 'DeepSeek'));
        entry.append(label);
      }
      if (item.reasoning || item.steps?.length) {
        const details = make('details', 'assessment-reasoning');
        details.dataset.messageKey = `${index}:${asText(item.text).slice(0, 100)}`;
        details.open = openDetails.has(details.dataset.messageKey);
        const detailTitle = make('summary', '', item.reasoning ? '推理与工具步骤' : '工具步骤');
        if (item.steps?.length) detailTitle.append(make('span', 'assessment-step-count', String(item.steps.length)));
        details.append(detailTitle);
        if (item.steps?.length) {
          const steps = make('ol', 'assessment-steps');
          item.steps.forEach(step => steps.append(make('li', '', step)));
          details.append(steps);
        }
        if (item.reasoning) details.append(make('p', 'assessment-chat-text', item.reasoning));
        entry.append(details);
      }
      entry.append(user || item.local_preview ? make('p', 'assessment-chat-text', item.text) : formatAssessmentResponse(item.text));
      const sources = make('div', 'assessment-sources');
      (item.sources || []).forEach(source => {
        const link = make('a', 'assessment-source', source.title || source.url);
        try {
          const url = new URL(source.url);
          if (url.protocol !== 'https:' && url.protocol !== 'http:') return;
          link.href = url.href; link.target = '_blank'; link.rel = 'noopener noreferrer';
          sources.append(link);
        } catch { /* omit invalid source */ }
      });
      if (sources.childElementCount) entry.append(sources);
      const toolResult = assessmentReceipt(item.receipt);
      if (toolResult) entry.append(toolResult);
      if (!user && item.text) {
        const copy = make('button', 'assessment-copy', item.local_preview ? '复制题目' : '复制回复');
        copy.type = 'button';
        copy.addEventListener('click', () => copyAssessmentReply(item.text));
        const footer = make('div', 'assessment-reply-footer');
        footer.append(copy);
        if (item.usage) {
          const usage = tokenUsage(item.usage);
          const count = make('small', 'assessment-usage', usage.label);
          count.title = '本轮 · ' + usage.detail;
          count.setAttribute('aria-label', count.title);
          count.tabIndex = 0;
          footer.append(count);
        }
        entry.append(footer);
      }
      messages.append(entry);
    });
    const toolResult = assessmentReceipt(receipt);
    if (toolResult) messages.append(toolResult);
    if (liveStep) messages.append(make('p', 'assessment-live', liveStep));
    log.replaceChildren(messages);
    log.scrollTop = nearBottom || history.at(-1)?.role === 'user' ? log.scrollHeight : top;
  }

  async function copyAssessmentReply(text) {
    try {
      await navigator.clipboard.writeText(text);
    } catch {
      const field = make('textarea', 'assessment-copy-buffer');
      field.value = text;
      field.readOnly = true;
      const focused = document.activeElement;
      document.body.append(field);
      let copied = false;
      try {
        field.select();
        copied = document.execCommand('copy');
      } catch {
        copied = false;
      } finally {
        field.remove();
        focused?.focus({ preventScroll: true });
      }
      if (!copied) {
        showToast('复制未成功，可选中回复正文手动复制。', true);
        return;
      }
    }
    showToast('已复制回复。');
  }

  function setAssessmentEffortOpen(open, restoreFocus = false) {
    const toggle = $('assessment-effort-toggle');
    const popover = $('assessment-effort-popover');
    if (popover.hidden === !open) return;
    popover.hidden = !open;
    toggle.setAttribute('aria-expanded', String(open));
    if (open) { setAssessmentModelOpen(false); $('assessment-effort').focus(); }
    if (restoreFocus) toggle.focus();
  }

  function setAssessmentModelOpen(open, restoreFocus = false) {
    const toggle = $('assessment-model-toggle');
    if (open && toggle.disabled) return;
    $('assessment-model-menu').hidden = !open;
    toggle.setAttribute('aria-expanded', String(open));
    if (open) {
      setAssessmentEffortOpen(false);
      $('assessment-model-menu').querySelector('[aria-checked=true]').focus();
    }
    if (restoreFocus) toggle.focus();
  }

  function assessmentOptions() {
    const model = $('assessment-model').value;
    return { model, effort: assessmentEfforts[$('assessment-effort').valueAsNumber], web_search: model === 'deepseek-v4-pro' && $('assessment-web').checked };
  }

  function syncBrowserLayout() {
    if (!hasAPI() || !ui.snapshot?.browser?.enabled) return Promise.resolve();
    const el = $('browser-viewport');
    const visible = (loginGate() ? !$('login-browser-host').hidden : ui.page === 'browser') && $('settings-overlay').hidden;
    const r = el.getBoundingClientRect();
    const x = Math.max(0, r.left), y = Math.max(0, r.top);
    const w = Math.min(innerWidth, r.right) - x, h = Math.min(innerHeight, r.bottom) - y;
    const rect = visible && w > 0 && h > 0 ? [x / innerWidth, y / innerHeight, w / innerWidth, h / innerHeight] : null;
    const next = JSON.stringify(rect);
    if (browserRect === next) return browserLayoutCall;
    browserRect = next;
    browserLayoutCall = browserLayoutCall.then(async () => {
      const result = await window.pywebview.api.action('browser_layout', { rect });
      if (!result?.ok && browserRect === next) browserRect = undefined;
    }).catch(() => { if (browserRect === next) browserRect = undefined; });
    return browserLayoutCall;
  }

  function requestBrowserLayout() {
    if (!browserLayoutFrame) browserLayoutFrame = requestAnimationFrame(() => {
      browserLayoutFrame = 0;
      syncBrowserLayout();
    });
  }

  function renderLogin() {
    const gated = loginGate(), s = ui.snapshot;
    const previouslyGated = document.body.classList.contains('login-page-active');
    document.body.classList.toggle('login-page-active', gated);
    $('login-screen').hidden = !gated;
    document.querySelector('.app-shell').hidden = gated;
    if (!gated) {
      if (previouslyGated && ui.page !== 'courses') navigate('courses');
      return;
    }
    closeMenu();
    closeCatalogMenu();
    if (!s) return;
    const status = s.state.login_status || 'idle';
    setText('login-destination-name', s.site.label || '雨课堂');
    setText('login-destination-url', s.site.url || '请选择你学校使用的雨课堂站点');
    setText('login-version', s.version ? 'v' + s.version.replace(/^v/, '') + (s.development ? ' · 开发版' : '') : '');
    setText('login-panel-title', status === 'waiting' ? '在浏览器中完成登录' : status === 'error' ? '重新连接账号' : '账号登录');
    const defaults = { idle: '通过 Edge 登录，已有登录状态会自动复用。', connecting: '正在打开 Edge 并检查已有登录状态…', waiting: '请在 Edge 中完成登录，这里会自动同步。', error: '暂时未能连接，请重新登录或检查站点地址。' };
    const message = s.state.login_message || defaults[status] || defaults.idle;
    setText('login-status', s.browser?.enabled ? message.replace(/ ?Edge(?: 窗口)?/g, '内置浏览器') : message);
    $('login-status').classList.toggle('is-error', status === 'error');
    syncLoginControls();
  }

  function syncLoginControls() {
    const s = ui.snapshot, status = s ? s.state.login_status || 'idle' : 'connecting';
    const busy = ui.pending || !s || status === 'connecting' || ['switching', 'closing'].includes(s.state.phase);
    $('login-button').disabled = !ui.connected || busy;
    $('login-button').setAttribute('aria-busy', String(busy));
    setText('login-button-label', ui.pending ? '正在连接…' : status === 'connecting' ? '正在连接…' : status === 'waiting' ? '返回登录窗口' : status === 'error' ? '重新登录' : '登录');
    $('login-button').classList.toggle('is-connecting', Boolean(busy));
    $('login-button').querySelector('use').setAttribute('href', '#i-' + (status === 'connecting' || ui.pending ? 'refresh' : status === 'waiting' ? 'globe' : 'user'));
    const openBrowser = $('settings-overlay').querySelector('[data-action="open_browser"]');
    openBrowser.hidden = loginGate();
  }

  function windowControlsAvailable() { return Boolean(hasAPI() && ui.snapshot && ui.snapshot.window.native_controls); }
  function renderWindowFrame() {
    const available = windowControlsAvailable(), maximized = Boolean(ui.snapshot && ui.snapshot.window.maximized);
    const closing = ui.snapshot && ui.snapshot.state.phase === 'closing';
    $('live-background').disabled = !available || closing || ui.windowPending;
    document.body.classList.toggle('window-is-maximized', maximized);
    document.body.classList.toggle('window-controls-connected', available);
    const desktopGlass = Boolean(available && ui.snapshot.window.desktop_glass);
    document.documentElement.classList.toggle('desktop-glass', desktopGlass || typingWindow);
    if (typingWindow) document.documentElement.classList.toggle('typing-opaque', !desktopGlass);
    $('window-maximize').querySelector('path').setAttribute('d', maximized ? 'M2 4h6v6H2zM4 4V2h6v6H8' : 'M3 1H1v2M9 1h2v2M1 9v2h2M11 9v2H9');
    const windowName = typingWindow ? '打字窗口' : '工作台';
    const labels = { 'window-close': '关闭' + windowName, 'window-minimize': '最小化' + windowName, 'window-maximize': maximized ? '还原窗口' : '最大化' + windowName };
    for (const [id, label] of Object.entries(labels)) {
      const control = $(id);
      control.disabled = !available || ui.windowPending || Boolean(closing);
      control.setAttribute('aria-label', label);
      control.title = available ? label : '窗口控制仅在桌面程序中可用';
    }
    setText('window-caption', typingWindow ? '输入工具' : available ? '桌面工作台' : window.__RAIN_DEMO__ || ui.snapshot && ui.snapshot.demo ? '浏览器演示' : '窗口控件未连接');
    $('window-drag-region').title = available ? '拖动移动窗口，双击最大化或还原' : '窗口拖动仅在桌面程序中可用';
  }
  async function sendWindowAction(name, payload = {}) {
    if (!windowControlsAvailable() || ui.windowPending) return;
    // Native window controls stay independent of learning/typing requests, so
    // a running scan cannot block Minimize or the graceful Close action.
    ui.windowPending = true; renderWindowFrame();
    try {
      const result = await window.pywebview.api.action(name, payload);
      if (result && result.ok === false) showToast(result.message || '窗口操作暂未完成。', true);
      if (name !== 'window_close') await refreshSnapshot(true);
    } catch (error) {
      if (name !== 'window_close') showToast('窗口操作暂未完成，请稍后重试。', true);
    } finally { ui.windowPending = false; renderWindowFrame(); }
  }

  function taskOverviewSweepPath(percent) {
    if (percent === 0) return '';
    const radius = 42;
    const halfWidth = Math.min(6.5, percent * 5);
    const outer = radius + halfWidth;
    const inner = radius - halfWidth;
    if (percent === 100) {
      return [outer, inner].map(r =>
        `M50 ${50 - r} A${r} ${r} 0 0 1 50 ${50 + r} A${r} ${r} 0 0 1 50 ${50 - r} Z`
      ).join(' ');
    }
    // Keep the caps apart near completion. The remaining gap shrinks to zero
    // together with the rounded ends, then the 100% path joins into one ring.
    const cap = halfWidth * Math.min(1, (100 - percent) / 5);
    const capAngle = Math.atan(cap / Math.sqrt(outer * inner));
    const compensation = clamp((percent - 82) / 12, 0, 1);
    const easedCompensation = compensation * compensation * (3 - 2 * compensation);
    const angle = percent * Math.PI / 50 - 2 * capAngle * easedCompensation;
    const degrees = angle * 180 / Math.PI;
    const large = angle > Math.PI ? 1 : 0;
    const point = r => `${50 + r * Math.sin(angle)} ${50 - r * Math.cos(angle)}`;
    return `M50 ${50 - outer} A${outer} ${outer} 0 ${large} 1 ${point(outer)}
      A${cap} ${halfWidth} ${degrees} 0 1 ${point(inner)}
      A${inner} ${inner} 0 ${large} 0 50 ${50 - inner}
      A${cap} ${halfWidth} 0 0 1 50 ${50 - outer} Z`;
  }

  function paintTaskOverviewProgress(percent) {
    overviewProgress = percent;
    $('task-overview-sweep-path').setAttribute('d', taskOverviewSweepPath(percent));
    const arc = $('task-overview-arc');
    arc.style.setProperty('--overview-progress', percent + '%');
    arc.classList.toggle('has-progress', percent > 0);
  }

  function animateTaskOverviewProgress(target) {
    if (target === overviewTarget && (!reduceMotion.matches || !overviewFrame)) return;
    cancelAnimationFrame(overviewFrame);
    overviewTarget = target;
    const from = overviewProgress;
    if (reduceMotion.matches || target === from) {
      overviewFrame = 0;
      paintTaskOverviewProgress(target);
      return;
    }
    const start = performance.now();
    const duration = 260 + Math.abs(target - from) * 4.2;
    function step(now) {
      const time = Math.max(0, Math.min(1, (now - start) / duration));
      const eased = time * time * (3 - 2 * time);
      paintTaskOverviewProgress(time === 1 ? target : from + (target - from) * eased);
      overviewFrame = time < 1 ? requestAnimationFrame(step) : 0;
    }
    overviewFrame = requestAnimationFrame(step);
  }

  reduceMotion.addEventListener('change', () => animateTaskOverviewProgress(overviewTarget));

  function renderTaskOverview(s) {
    const tasks = queueTasks(s);
    const unfinished = tasks.filter(taskUnfinished);
    const automatic = unfinished.filter(taskAutomatic).length;
    const percent = tasks.length ? (tasks.length - unfinished.length) * 100 / tasks.length : 0;
    const percentValue = tasks.length ? String(Math.floor(percent)) : '—';
    const percentUnit = tasks.length ? '%' : '';
    animateTaskOverviewProgress(percent);
    setText('task-overview-percent-value', percentValue);
    setText('task-overview-percent-unit', percentUnit);
    setText('task-overview-remaining', unfinished.length);
    setText('task-overview-automatic-count', automatic);
    setText('task-overview-manual-count', unfinished.length - automatic);
    setText('nav-task-count', tasks.length);
    setText('metric-selected', s.counts.selected);
    setText('metric-courses', ' / ' + s.counts.courses);
    setText('metric-tasks', tasks.length);
    for (const [group, count, description] of [
      ['all', unfinished.length, '全部未完成任务'],
      ['automatic', automatic, '可自动完成的未完成任务'],
      ['manual', unfinished.length - automatic, '需手动完成的未完成任务']
    ]) {
      const button = $('task-overview-' + group);
      button.disabled = !count;
      button.setAttribute('aria-label', (count ? '查看' : '') + description + '，' + count + ' 项' +
        (group === 'all' && tasks.length ? '，完成率 ' + percentValue + percentUnit : ''));
    }
  }

  function renderHeader() {
    const s = ui.snapshot, phase = s.state.phase, primary = s.state.primary || {}, counts = s.counts;
    document.querySelector('.hero').dataset.phase = phase;
    const titles = { running: '任务执行中', scanning: '扫描任务', loading_courses: '读取课程', login_required: '需要登录', paused: '任务已暂停', pausing: '保存进度', switching: '切换站点', closing: '保存并退出', error: '任务需要处理' };
    const queuePage = ui.page === 'tasks';
    setText('hero-title', titles[phase] || (queuePage ? '任务队列' : '我的课程'));
    const description = s.state.message || '选择需要处理的课程，工作台会自动扫描并安排任务。';
    const courseHint = counts.selected ? `已选 ${counts.selected} 门课程，开始后自动扫描任务。` : '勾选课程，或用「批量选择」选中所有进行中的课程。';
    setText('hero-description', phase === 'idle' ? (queuePage ? '切换自动或手动分类，查看任务和处理进度。' : courseHint) : description);
    setText('footer-status', description);
    setText('site-label', s.site.label || '雨课堂');
    $('site-button').title = asText(s.site.url);
    setText('account-name', s.account.name || '尚未登录');
    setText('account-sub', s.demo || window.__RAIN_DEMO__ ? '演示模式 · 虚构数据' : '登录状态保存在本机');
    const avatar = $('account-avatar');
    const initial = s.account.logged_in && s.account.name ? String(s.account.name).trim().slice(0, 1) : '';
    if (avatar.dataset.initial !== initial) { avatar.replaceChildren(initial ? document.createTextNode(initial) : icon('user')); avatar.dataset.initial = initial; }
    setText('version-label', s.version ? 'v' + s.version.replace(/^v/, '') + (s.development ? ' · 开发版' : '') : '');
    setText('nav-course-count', counts.courses);
    renderTaskOverview(s);
    renderCourseReminders();
    $('nav-error-dot').hidden = !counts.errors;
    setText('error-count', counts.errors);
    setText('primary-label', primary.label || '开始学习');
    const pause = primary.action === 'pause' || ['running', 'scanning', 'loading_courses', 'login_required'].includes(phase);
    const primarySymbol = pause ? 'pause' : primary.action === 'recover' ? 'refresh' : 'play';
    $('primary-icon').firstElementChild.setAttribute('href', '#i-' + primarySymbol);
    $('primary-button').classList.toggle('is-pause', pause);
    $('primary-button').setAttribute('aria-label', primary.label || '开始学习');
    $('primary-button').dataset.testid = 'primary-action';
    const busy = ['running', 'scanning', 'loading_courses', 'switching', 'pausing', 'closing'].includes(phase);
    const dot = $('connection-dot');
    dot.classList.toggle('is-working', busy);
    dot.classList.toggle('is-ready', !busy && s.account.logged_in);
    setText('connection-title', phase === 'error' ? '工作台需要恢复' : busy ? '任务正在推进' : s.account.logged_in ? '学习账号已连接' : '等待学习账号登录');
    setText('connection-sub', busy ? '进度自动保存，可随时暂停' : s.site.label ? '当前站点 · ' + s.site.label : '登录后将自动读取课程');
    setText('footer-hint', s.demo || window.__RAIN_DEMO__ ? '演示模式 · 数据均为虚构' : '');
    const progressVisible = busy || (phase === 'paused' && counts.tasks > 0);
    $('workflow-progress').hidden = !progressVisible;
    document.querySelector('.hero').classList.toggle('has-progress', progressVisible);
    const p = s.progress;
    const currentDetails = s.current.title ? `${s.current.course || ''} · ${s.current.title}${s.current.phase ? ' · ' + s.current.phase : ''}` : '';
    setText('progress-label', currentDetails || p.label || (busy ? '正在处理…' : '已暂停'));
    const percent = clamp(p.percent);
    setText('progress-percent', p.indeterminate ? '准备中' : `${number(p.current)}/${number(p.total)} · ${Math.round(percent)}%`);
    $('progress-fill').style.width = percent + '%';
    $('workflow-progress').classList.toggle('is-indeterminate', Boolean(p.indeterminate || phase === 'switching' || phase === 'pausing' || phase === 'closing'));
    $('workflow-progress').setAttribute('role', 'progressbar');
    $('workflow-progress').setAttribute('aria-label', p.label || '任务进度');
    $('workflow-progress').setAttribute('aria-valuemin', '0');
    $('workflow-progress').setAttribute('aria-valuemax', '100');
    if (p.indeterminate) $('workflow-progress').removeAttribute('aria-valuenow'); else $('workflow-progress').setAttribute('aria-valuenow', String(Math.round(percent)));
  }

  function createCourseNode(course) {
    const node = make('article', 'course-card glass');
    node.dataset.id = asText(course.id); node.dataset.testid = 'course-card';
    const check = make('button', 'course-check');
    check.type = 'button';
    check.setAttribute('role', 'checkbox');
    check.appendChild(icon('check'));
    const header = make('div', 'course-card-heading');
    const title = make('h3', 'course-name');
    const status = make('span', 'pill');
    header.append(title, status);
    const meta = make('div', 'course-card-meta');
    const group = make('small', 'course-class');
    const start = make('time', 'course-date'), end = make('time', 'course-date course-end');
    const dates = make('span', 'course-dates');
    const separator = document.createTextNode(' – ');
    dates.append(icon('clock'), start, separator, end);
    meta.append(dates, group);
    const preview = make('div', 'course-task-preview');
    const caption = make('div', 'course-task-caption');
    const dueLabel = make('span', 'course-task-date', '截止日');
    caption.append(make('h4', 'course-task-heading', '最近的任务'), dueLabel);
    const tasks = make('ul', 'course-recent-tasks');
    const empty = make('p', 'course-task-empty');
    preview.append(caption, tasks, empty);
    title.id = `course-name-${course.id}`;
    status.id = `course-status-${course.id}`;
    meta.id = `course-meta-${course.id}`;
    preview.id = `course-preview-${course.id}`;
    check.setAttribute('aria-labelledby', title.id);
    check.setAttribute('aria-describedby', `${status.id} ${meta.id} ${preview.id}`);
    node.append(header, meta, preview, check);
    node._parts = { title, group, start, end, separator, status, tasks, empty, dueLabel, check };
    return node;
  }

  const courseTaskDate = new Intl.DateTimeFormat('zh-CN', {timeZone: 'Asia/Shanghai', month: '2-digit', day: '2-digit'});
  const courseTaskDateTime = new Intl.DateTimeFormat('zh-CN', {timeZone: 'Asia/Shanghai', year: 'numeric',
    month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hourCycle: 'h23'});
  const courseTaskMessages = {
    scanning: '正在扫描任务…',
    empty: '暂无未完成任务',
    unknown: '任务暂未同步',
  };

  function renderCourseTasks({tasks: list, empty, dueLabel}, course) {
    const tasks = Array.isArray(course.recent_tasks) ? course.recent_tasks.slice(0, 5) : [];
    const key = fingerprint([tasks, course.recent_tasks_status]);
    if (list._tasksKey === key) return;
    list._tasksKey = key;
    list.replaceChildren(...tasks.map(task => {
      const row = make('li', 'course-recent-task');
      const title = asText(task.title);
      const deadline = new Date(number(task.deadline) * 1000);
      const hasDeadline = Number.isFinite(deadline.getTime()) && deadline.getTime() > 0;
      const due = hasDeadline ? '截止 ' + courseTaskDateTime.format(deadline) : '未提供截止日期';
      const date = make(hasDeadline ? 'time' : 'span', 'course-task-date', hasDeadline ? courseTaskDate.format(deadline) : '未公布');
      if (hasDeadline) date.dateTime = deadline.toISOString();
      date.setAttribute('aria-label', due);
      row.title = `${title} · ${due}`;
      row.append(make('span', 'course-task-title', title), date);
      return row;
    }));
    list.hidden = !tasks.length;
    dueLabel.hidden = !tasks.length;
    empty.hidden = Boolean(tasks.length);
    if (!tasks.length) empty.textContent = courseTaskMessages[course.recent_tasks_status] || '任务尚未扫描';
  }

  const dateShort = (text) => { const value = asText(text); return !value || /未提供|未知/.test(value) ? '时间未提供' : value.slice(0, 10); };
  const openingYear = course => asText(course.start_date).match(/^\d{4}/)?.[0] || 'unknown';
  const yearLabel = year => year === 'unknown' ? '日期未提供' : year || '全部年份';
  let selectedYear = '', yearOptionsKey;
  const reminderLimit = 3, reminderDays = 7 * 24 * 60 * 60;
  const reminderTime = new Intl.DateTimeFormat('zh-CN', {timeZone: 'Asia/Shanghai', month: '2-digit',
    day: '2-digit', hour: '2-digit', minute: '2-digit', hourCycle: 'h23'});
  let reminderScope = '', reminderFingerprint = '', remindersExpanded = false;

  function courseReminders(snapshot) {
    if (!snapshot.account.logged_in || loginGate() || ['switching', 'closing'].includes(snapshot.state.phase)) return [];
    const now = Date.now() / 1000, assessment = snapshot.assessment;
    const inventory = snapshot.browser?.enabled && Array.isArray(assessment?.tasks) ? assessment.tasks : [];
    const receipt = assessment?.review_receipt;
    const reviewId = snapshot.browser?.enabled && assessment?.has_key && !receipt?.stale &&
      receipt?.receipt_id && Array.isArray(receipt.items) && receipt.items.length &&
      ['awaiting_review', 'blocked'].includes(receipt.submission?.state) ? asText(receipt.task_id) : '';
    const byId = new Map();
    for (const task of snapshot.tasks) {
      const id = `${asText(task.course_id)}:${asText(task.leaf_id)}`;
      if (/^\d+:\d+$/.test(id) && asText(task.id)) byId.set(id, {queue: task});
    }
    for (const task of inventory) {
      const id = asText(task.id);
      if (/^\d+:\d+$/.test(id)) byId.set(id, {...byId.get(id), inventory: task});
    }
    const classes = new Map(snapshot.courses.map(course => [asText(course.id), course]));
    const terminal = ['completed', 'locked', 'expired', 'unopened'];
    const rows = [];
    for (const [id, {queue, inventory: task}] of byId) {
      const course = classes.get(id.split(':')[0]);
      if (['未开课', '已结束'].includes(course?.status) || (queue && taskHidden(queue))) continue;
      const records = [queue, task].filter(Boolean);
      if (records.some(record => terminal.includes(record.status || record.state) ||
        (number(record.deadline) > 0 && number(record.deadline) <= now) || number(record.available_from) > now)) continue;
      const due = [queue?.deadline, task?.task_deadline].map(value => number(value)).filter(value => value > 0);
      const deadline = due.length ? Math.min(...due) : 0;
      if (deadline && deadline <= now) continue;
      const title = asText(queue?.title || task?.title);
      if (!title) continue;
      const nearing = deadline > 0 && deadline - now <= reminderDays;
      const upload = task?.requires_file === true || queue?.requires_file === true;
      const review = id === reviewId;
      if (!(nearing || upload || review)) continue;
      const courseName = asText(course?.name || queue?.course_name || task?.course);
      const className = asText(course?.class_name || task?.class_name);
      rows.push({id, title, detail: [...new Set([courseName, className].filter(Boolean))].join(' · '),
        deadline: nearing ? deadline : 0, upload, review, queueId: asText(queue?.id), inInventory: Boolean(task)});
    }
    return rows.sort((a, b) => (a.deadline || Infinity) - (b.deadline || Infinity) ||
      Number(b.review) - Number(a.review) || a.title.localeCompare(b.title, 'zh-CN') || a.id.localeCompare(b.id));
  }

  function renderCourseReminders() {
    const s = ui.snapshot, section = $('course-reminders'), list = $('course-reminders-list');
    if (ui.page !== 'courses') { section.hidden = true; return; }
    const scope = fingerprint([s.site.url, s.account]);
    if (scope !== reminderScope) { remindersExpanded = false; reminderScope = scope; }
    const reminders = courseReminders(s);
    section.hidden = !reminders.length;
    if (!reminders.length) remindersExpanded = false;
    const hash = fingerprint([reminders, remindersExpanded, scope]);
    if (hash === reminderFingerprint) return;
    reminderFingerprint = hash;
    const toggle = $('course-reminders-toggle');
    const additional = Math.max(0, reminders.length - reminderLimit);
    toggle.hidden = !additional;
    toggle.setAttribute('aria-expanded', String(remindersExpanded && Boolean(additional)));
    toggle.textContent = remindersExpanded ? '收起' : `展开其余 ${additional} 项`;
    const focused = list.contains(document.activeElement) ? document.activeElement.dataset.id : '';
    const visible = remindersExpanded ? reminders : reminders.slice(0, reminderLimit);
    list.replaceChildren(...visible.map(item => {
      const row = make('li');
      const button = make('button', 'course-reminder');
      button.type = 'button'; button.dataset.action = 'focus_course_reminder'; button.dataset.id = item.id;
      const copy = make('span', 'course-reminder-copy');
      const title = make('strong', '', item.title);
      title.title = item.title;
      copy.append(title);
      if (item.detail) {
        const detail = make('small', '', item.detail);
        detail.title = item.detail;
        copy.append(detail);
      }
      const reasons = make('span', 'course-reminder-reasons');
      if (item.deadline) {
        const date = new Date(item.deadline * 1000);
        const due = make('time', '', reminderTime.format(date) + ' 截止'); due.dateTime = date.toISOString();
        reasons.append(due);
      }
      if (item.upload) reasons.append(make('span', '', '需上传文件'));
      if (item.review) reasons.append(make('span', '', '待核对'));
      button.append(copy, reasons, icon('chevron'));
      row.append(button);
      return row;
    }));
    if (focused) Array.from(list.querySelectorAll('button')).find(button => button.dataset.id === focused)?.focus();
  }

  function focusCourseReminder(id) {
    const s = ui.snapshot, reminder = courseReminders(s).find(row => row.id === id);
    if (!reminder) return;
    let destination;
    if (reminder.review || (reminder.inInventory && (reminder.upload || !reminder.queueId))) {
      navigate('browser', true);
      assessmentKeySettings = false;
      assessmentTab = reminder.review ? 'review' : 'tasks';
      $('assessment-panel').hidden = false;
      $('browser-assessment-tools').setAttribute('aria-expanded', 'true');
      renderAssessment();
      requestBrowserLayout();
      if (reminder.review) destination = $('assessment-review-tab');
      else {
        destination = Array.from($('assessment-tasks').querySelectorAll('.assessment-task')).find(row => row.dataset.id === id);
        const group = destination?.closest('details');
        if (group) group.open = true;
      }
    } else {
      const task = s.tasks.find(row => asText(row.id) === reminder.queueId);
      if (!task) return;
      const changed = selectTaskGroup(taskAutomatic(task) ? 'automatic' : 'manual');
      ui.taskSearch = '';
      $('task-search').value = '';
      navigate('tasks', true);
      renderTasks(true);
      destination = taskNodes.get(reminder.queueId);
      if (changed) saveTaskFilters();
    }
    if (!destination) return;
    if (!destination.matches('button')) destination.tabIndex = -1;
    destination.focus({preventScroll: true});
    destination.scrollIntoView({block: 'nearest'});
  }

  function renderCourseYear(courses) {
    const years = new Set(courses.map(openingYear));
    if (selectedYear && !years.has(selectedYear)) selectedYear = '';
    const yearIds = ['', ...Array.from(years).filter(id => id !== 'unknown').sort().reverse()];
    if (years.has('unknown')) yearIds.push('unknown');
    const yearKey = fingerprint(yearIds);
    const menu = $('course-year-menu');
    let previousFocus;
    if (yearKey !== yearOptionsKey) {
      yearOptionsKey = yearKey;
      previousFocus = menu.contains(document.activeElement) ? document.activeElement.dataset.courseYear : undefined;
      menu.replaceChildren(...yearIds.map(year => {
        const option = make('button');
        option.type = 'button';
        option.tabIndex = -1;
        option.dataset.courseYear = year;
        option.setAttribute('role', 'menuitemradio');
        option.setAttribute('aria-checked', 'false');
        option.append(make('span', '', yearLabel(year)), icon('check'));
        return option;
      }));
    }
    const options = Array.from(menu.children);
    const checked = menu.querySelector('[aria-checked="true"]');
    const selected = options.find(option => option.dataset.courseYear === selectedYear);
    if (selected !== checked) {
      checked?.setAttribute('aria-checked', 'false');
      selected.setAttribute('aria-checked', 'true');
    }
    if (previousFocus !== undefined && !menu.hidden) {
      (options.find(option => option.dataset.courseYear === previousFocus) || selected).focus({preventScroll: true});
    }
    setText('course-year-label', yearLabel(selectedYear));
    const label = '开课年份：' + yearLabel(selectedYear);
    if ($('course-year').getAttribute('aria-label') !== label) $('course-year').setAttribute('aria-label', label);
    positionCatalogMenu();
  }

  function renderCourses(force = false) {
    const s = ui.snapshot; if (!s || (ui.page !== 'courses' && !force)) return;
    renderCourseYear(s.courses);
    const matchesYear = course => !selectedYear || openingYear(course) === selectedYear;
    const query = ui.courseSearch.trim().toLocaleLowerCase();
    const matches = s.courses.filter(c => matchesYear(c) &&
      [c.name, c.class_name].some(value => asText(value).toLocaleLowerCase().includes(query)));
    setText('course-all-count', matches.length);
    setText('course-current-count', matches.filter(c => c.current || c.status === '进行中').length);
    setText('course-selected-count', matches.filter(c => c.selected).length);
    const courses = matches.filter(c =>
      (ui.courseFilter === 'all' || (ui.courseFilter === 'current' && (c.current || c.status === '进行中')) || (ui.courseFilter === 'selected' && c.selected)));
    const selectionLocked = Boolean(s.state.selection_locked ?? s.state.busy);
    const selectionDisabled = selectionLocked || ui.pending;
    const hash = fingerprint([courses, selectionLocked, selectionDisabled, ui.courseFilter, ui.courseSearch, s.empty.courses, s.account.logged_in]);
    if (!force && fingerprints.courses === hash) return;
    fingerprints.courses = hash;
    setText('course-visible-count', courses.length + ' 门');
    const container = $('course-list'), validIds = new Set(s.courses.map((c) => asText(c.id)));
    for (const [key, node] of courseNodes) if (!validIds.has(key)) { node.remove(); courseNodes.delete(key); }
    const displayedIds = new Set(courses.map((c) => asText(c.id)));
    for (const child of Array.from(container.children)) if (!displayedIds.has(child.dataset.id)) child.remove();
    courses.forEach((course, index) => {
      const key = asText(course.id);
      let node = courseNodes.get(key);
      if (!node) { node = createCourseNode(course); courseNodes.set(key, node); }
      const parts = node._parts;
      node.classList.toggle('is-selected', Boolean(course.selected));
      node.classList.toggle('is-disabled', selectionDisabled);
      parts.check.disabled = selectionLocked;
      parts.check.setAttribute('aria-disabled', String(selectionDisabled));
      parts.check.setAttribute('aria-checked', String(Boolean(course.selected)));
      node.title = `${asText(course.name)}\n开课：${asText(course.start_date || '未提供')}\n结课：${asText(course.end_date || '未提供')}${course.class_name ? '\n' + course.class_name : ''}${course.message ? '\n' + course.message : ''}`;
      parts.title.textContent = asText(course.name || '未命名课程');
      parts.group.textContent = asText(course.class_name);
      parts.group.hidden = !parts.group.textContent;
      parts.start.textContent = dateShort(course.start_date);
      parts.end.textContent = dateShort(course.end_date);
      const hasStart = parts.start.textContent !== '时间未提供';
      const hasEnd = parts.end.textContent !== '时间未提供';
      parts.end.hidden = !hasEnd;
      parts.separator.textContent = hasStart && hasEnd ? ' – ' : '';
      if (!hasStart || !hasEnd) {
        parts.start.textContent = hasStart ? parts.start.textContent + ' 开课' : hasEnd ? '截至' : '未公布起止时间';
        if (!hasEnd) parts.end.textContent = '';
      }
      parts.status.className = 'pill' + (course.current || course.status === '进行中' ? ' current' : course.status === '未开课' ? ' future' : '');
      parts.status.textContent = asText(course.status || '时间未知');
      renderCourseTasks(parts, course);
      // Move only rows whose position actually changed. Unchanged snapshots do
      // not replace focused checkbox nodes or restart their selection animation.
      if (container.children[index] !== node) container.insertBefore(node, container.children[index] || null);
    });
    $('course-empty').hidden = Boolean(courses.length);
    if (!courses.length) {
      const filtered = s.courses.length > 0;
      renderEmpty('course-empty', filtered ? 'search' : 'book', filtered ? '没有找到匹配课程' : s.account.logged_in ? '暂无可选课程' : '账号登录', filtered ? '试试其他关键词，或切换课程筛选条件。' : asText(s.empty.courses) || '点击连接账号，在独立 Edge 窗口登录后，课程会自动出现。', filtered ? null : ['刷新课程', 'load_courses', 'arrow']);
    }
  }

  function createTaskNode(task) {
    const node = make('article', 'task-row glass'); node.dataset.id = asText(task.id); node.dataset.testid = 'task-row';
    const symbol = make('span', 'task-symbol');
    const pick = make('input', 'task-pick'); pick.type = 'checkbox';
    pick.addEventListener('change', () => {
      if (locked()) { renderTasks(true); return; }
      pick.checked ? selectedTasks.add(asText(task.id)) : selectedTasks.delete(asText(task.id));
      renderTasks(true);
    });
    const order = make('span', 'task-order');
    const selection = make('div', 'task-selection'); selection.append(pick, symbol, order);
    const info = make('div', 'task-info'); info.append(make('h3'), make('p'));
    const type = make('span', 'task-type');
    const status = make('div', 'task-status'); status.append(make('span', 'pill'));
    const retry = make('button', 'task-retry', '重试'); retry.type = 'button'; retry.dataset.action = 'retry_task'; retry.dataset.id = asText(task.id); status.appendChild(retry);
    const run = make('button', 'task-retry', '单独执行'); run.type = 'button'; run.dataset.action = 'run_task'; run.dataset.id = asText(task.id); status.appendChild(run);
    const progress = make('div', 'task-progress'); progress.appendChild(make('strong'));
    const track = make('div', 'progress-track'), fill = make('div', 'progress-fill'); track.append(fill); progress.appendChild(track);
    node.append(selection, info, type, status, progress);
    node._parts = { symbol, pick, order, run, title: info.firstChild, description: info.lastChild, type, status: status.firstChild, retry, progress: progress.firstChild, fill };
    return node;
  }

  function matchesTaskType(task) {
    const kind = asText(task.type), label = asText(task.type_label);
    if (ui.taskType === 'all') return true;
    if (ui.taskType === 'homework') return kind === 'homework' || /作业|homework/i.test(label);
    if (['exam', 'quiz'].includes(ui.taskType)) return ['exam', 'quiz'].includes(kind) || /测验|测试|考试|习题|quiz|exam/i.test(label);
    if (ui.taskType === 'failed' || ui.taskType === 'needs_adapter') return task.status === ui.taskType;
    return kind === ui.taskType;
  }

  function selectTaskGroup(group) {
    taskGroup = group;
    const changed = ui.taskType !== 'all';
    ui.taskType = 'all';
    $('task-type').value = 'all';
    return changed;
  }

  function openUnfinishedTasks(group) {
    if (loginGate()) return;
    const changedType = selectTaskGroup(group);
    const changedStatus = !ui.unfinishedOnly;
    ui.taskSearch = '';
    $('task-search').value = '';
    ui.unfinishedOnly = true;
    $('unfinished-only').checked = true;
    if (ui.page === 'tasks' && !$('page-tasks').hidden) renderTasks(true);
    else navigate('tasks', true);
    const heading = $('tasks-title');
    heading.focus({preventScroll: true});
    heading.scrollIntoView({block: 'start'});
    if (changedType || changedStatus) saveTaskFilters();
  }

  function matchesTaskFilters(task, query) {
    return (taskGroup === 'all' || (taskAutomatic(task) ? 'automatic' : 'manual') === taskGroup) &&
      (!ui.unfinishedOnly || taskUnfinished(task)) && matchesTaskType(task) &&
      `${asText(task.title)} ${asText(task.course_name)}`.toLocaleLowerCase().includes(query);
  }

  function renderTasks(force = false) {
    const s = ui.snapshot; if (!s || (ui.page !== 'tasks' && !force)) return;
    const accountScope = fingerprint([s.site.url, s.account, s.courses.filter(c => c.selected).map(c => c.id).sort()]);
    if (accountScope !== taskAccountScope) { selectedTasks.clear(); taskAccountScope = accountScope; }
    const visible = queueTasks(s);
    const eligible = new Set(visible.filter(taskSelectable).map(t => asText(t.id)));
    if (!locked()) for (const key of selectedTasks) if (!eligible.has(key)) selectedTasks.delete(key);
    const query = ui.taskSearch.toLocaleLowerCase();
    const filteredByStatus = ui.unfinishedOnly ? visible.filter(taskUnfinished) : visible;
    const automaticCount = filteredByStatus.filter(taskAutomatic).length;
    const tasks = filteredByStatus.filter(t => matchesTaskFilters(t, query));
    const hash = fingerprint([tasks, locked(), ui.taskType, ui.taskSearch, ui.unfinishedOnly, s.empty.tasks, taskGroup, [...selectedTasks], filteredByStatus.length, automaticCount]);
    if (!force && fingerprints.tasks === hash) return;
    fingerprints.tasks = hash;
    setText('task-visible-count', tasks.length + ' 项');
    setText('task-all-count', filteredByStatus.length);
    setText('task-auto-count', automaticCount);
    setText('task-manual-count', filteredByStatus.length - automaticCount);
    setText('task-selection-count', `已勾选 ${selectedTasks.size} 项 · 按勾选顺序执行`);
    $('task-selection-bar').hidden = taskGroup === 'manual';
    $('run-selected').disabled = locked() || !selectedTasks.size;
    $('task-select-visible').disabled = locked() || !tasks.some(taskSelectable);
    $('task-clear-selected').disabled = locked() || !selectedTasks.size;
    document.querySelectorAll('[data-task-group]').forEach(b => {
      const active = b.dataset.taskGroup === taskGroup;
      b.classList.toggle('is-active', active);
      b.setAttribute('aria-selected', String(active));
      b.tabIndex = active ? 0 : -1;
    });
    const container = $('task-list'), validIds = new Set(s.tasks.map((t) => asText(t.id))), displayedIds = new Set(tasks.map((t) => asText(t.id)));
    container.setAttribute('aria-labelledby', 'task-tab-' + taskGroup);
    for (const [key, node] of taskNodes) if (!validIds.has(key)) { node.remove(); taskNodes.delete(key); }
    for (const child of Array.from(container.children)) if (!displayedIds.has(child.dataset.id)) child.remove();
    tasks.forEach((task, index) => {
      const key = asText(task.id); let node = taskNodes.get(key);
      if (!node) { node = createTaskNode(task); taskNodes.set(key, node); }
      const p = node._parts, symbol = task.type === 'video' ? 'video' : task.type === 'slides' ? 'slides' : 'file';
      const selectable = taskSelectable(task);
      p.pick.hidden = !taskAutomatic(task); p.pick.disabled = locked() || !selectable;
      p.pick.checked = selectedTasks.has(key); p.pick.setAttribute('aria-label', '选择任务：' + asText(task.title));
      p.order.textContent = selectedTasks.has(key) ? String([...selectedTasks].indexOf(key) + 1) : '';
      p.run.hidden = !selectable; p.run.disabled = locked();
      node.classList.toggle('is-selected', selectedTasks.has(key));
      if (p.symbol.dataset.symbol !== symbol) { p.symbol.replaceChildren(icon(symbol)); p.symbol.dataset.symbol = symbol; }
      p.symbol.className = 'task-symbol ' + (task.type === 'video' ? 'blue' : task.type === 'slides' ? 'violet' : ['exam', 'homework', 'manual'].includes(task.type) ? 'amber' : 'green');
      p.title.textContent = asText(task.title || '未命名任务');
      p.description.textContent = asText(task.course_name) + (task.message ? ' · ' + asText(task.message) : '');
      p.type.textContent = asText(task.type_label || typeNames[task.type] || '其他任务');
      p.status.className = 'pill ' + asText(task.status).replace(/[^a-z_]/g, '');
      p.status.textContent = asText(task.status_label || stateNames[task.status] || task.status);
      p.retry.hidden = task.status !== 'failed'; p.retry.disabled = locked();
      p.retry.setAttribute('aria-label', '重试任务：' + asText(task.title));
      const unknown = task.progress === null || task.progress === undefined;
      const percent = unknown ? 0 : clamp(number(task.progress) * 100);
      p.progress.textContent = unknown ? '未知' : `${Math.round(percent)}%`;
      p.fill.style.width = percent + '%';
      node.classList.toggle('is-running', task.status === 'running');
      node.title = `${asText(task.title)}\n${asText(task.course_name)} · ${asText(task.type_label || typeNames[task.type] || task.type)}\n${asText(task.message || task.status_label || stateNames[task.status] || '')}`;
      if (container.children[index] !== node) container.insertBefore(node, container.children[index] || null);
    });
    $('task-empty').hidden = Boolean(tasks.length);
    if (!tasks.length) {
      const filtered = s.tasks.length > 0, selected = s.counts.selected > 0;
      renderEmpty('task-empty', filtered ? 'search' : 'list', filtered ? '当前筛选没有匹配任务' : selected ? '尚无待处理任务' : '尚未选择课程', filtered ? '尝试更换任务类型、关键词，或关闭“仅看未完成”。' : asText(s.empty.tasks) || '直接点击开始，工作台会扫描所选课程并安排可处理的任务。', filtered ? null : selected ? ['开始学习', 'primary', 'play'] : ['选择课程', 'navigate_courses', 'arrow']);
    }
  }

  function renderActivity(force = false) {
    const s = ui.snapshot; if (!s || (ui.page !== 'activity' && !force)) return;
    const rows = ui.activityTab === 'errors' ? s.scan_errors : s.logs;
    const hash = fingerprint([rows, ui.activityTab]);
    if (!force && fingerprints.activity === hash) return;
    fingerprints.activity = hash;
    const container = $('activity-list');
    // Logs have no interactive controls. Only changed log snapshots replace
    // these small rows; the course/task lists keep their keyed DOM identities.
    const fragment = document.createDocumentFragment();
    rows.forEach((entry) => {
      const row = make('div', 'activity-row');
      row.appendChild(make('time', 'activity-time', entry.time || '扫描异常'));
      const level = /失败|异常|error|failed/i.test(asText(entry.level)) || ui.activityTab === 'errors' ? 'error' : /警告|warning/i.test(asText(entry.level)) ? 'warning' : '';
      row.appendChild(make('span', 'activity-level ' + level));
      const content = make('div', 'activity-content');
      const title = [entry.course || entry.course_name, entry.task].filter(Boolean).join(' / ');
      if (title) content.appendChild(make('strong', '', title));
      content.appendChild(make('p', '', [entry.level, entry.message].filter(Boolean).join(' · ') || '状态已更新'));
      row.appendChild(content); fragment.appendChild(row);
    });
    container.replaceChildren(fragment); container.hidden = !rows.length;
    $('activity-empty').hidden = Boolean(rows.length);
    if (!rows.length) renderEmpty('activity-empty', ui.activityTab === 'errors' ? 'shield' : 'activity', ui.activityTab === 'errors' ? '暂时没有扫描异常' : '从这里，看到每一步进展', ui.activityTab === 'errors' ? '扫描中出现的加载或适配问题会显示在这里。' : '开始处理任务后，运行记录会自动出现在这里。');
  }

  function renderEmpty(id, symbol, title, description, action) {
    const container = $(id), hash = fingerprint([symbol, title, description, action]);
    if (container.dataset.fingerprint === hash) return;
    const emblem = make('div', 'empty-icon'); emblem.appendChild(icon(symbol));
    const children = [emblem, make('h3', '', title), make('p', '', description)];
    if (action) children.push(actionButton(...action));
    container.replaceChildren(...children); container.dataset.fingerprint = hash;
  }

  const typingActive = () => Boolean(ui.snapshot && ['selecting', 'running', 'paused'].includes(ui.snapshot.typing.phase));
  const learningBusy = () => Boolean(ui.snapshot && (ui.snapshot.typing.learning_busy ?? ['running', 'scanning', 'loading_courses', 'login_required', 'switching', 'pausing', 'closing'].includes(ui.snapshot.state.phase)));
  const sourceLength = () => Array.from($('typing-source').value).length;
  function typingTargetMultiline(target) {
    if (!target) return true;
    if (typeof target.multiline === 'boolean') return target.multiline;
    return target.tag !== 'input' && !['text', 'search', 'email', 'url', 'tel', 'number', 'password', 'input'].includes(target.type);
  }
  function updateTypingSource() {
    const total = sourceLength();
    setText('typing-character-count', `${total.toLocaleString()} / 50,000 字符`);
    const target = ui.snapshot ? ui.snapshot.typing.target : null;
    const warning = total > 50000 ? '文字超过 50,000 字符，请缩短原文后再开始。' : target && !typingTargetMultiline(target) && /[\r\n]/.test($('typing-source').value) ? '当前目标为单行文本框，请先去除文字中的换行。' : '';
    $('typing-multiline-notice').hidden = !warning;
    setText('typing-multiline-notice', warning);
    syncTypingControls();
  }
  function updateTypingSpeed() {
    setText('typing-speed-value', $('typing-speed').value);
    document.querySelectorAll('[data-typing-speed]').forEach((button) => button.classList.toggle('is-active', button.dataset.typingSpeed === $('typing-speed').value));
  }
  function renderTools() {
    const s = ui.snapshot; if (!s) return;
    const t = s.typing, phase = t.phase, target = t.target && typeof t.target === 'object' ? t.target : null;
    const token = target ? asText(target.token) : '';
    // Confirmation belongs to a single browser/frame/DOM target. A newer
    // target or an interrupted run can never inherit earlier consent.
    if (token !== ui.typingTarget || ['idle', 'selecting', 'stopped', 'error'].includes(phase)) ui.confirmedTarget = '';
    ui.typingTarget = token;
    const confirmed = Boolean(token && ui.confirmedTarget === token);
    const labels = { idle: '等待选择目标', selecting: '请在网页中选择', ready: confirmed ? '目标已确认' : '请确认目标', running: '正在输出', paused: '输出已暂停', completed: '输出完成', stopped: '输出已停止', error: '需要重新选择' };
    setText('typing-state-label', labels[phase] || '等待选择目标');
    $('typing-state-label').className = 'typing-state-pill' + (phase === 'running' ? ' is-running' : phase === 'error' ? ' is-error' : phase === 'completed' ? ' is-completed' : '');
    const tag = target ? asText(target.tag || '') : '', type = target ? asText(target.type || '') : '';
    const kind = !target ? '先选择，再确认' : target.multiline === true || tag === 'textarea' || type === 'textarea' ? '多行文本框' : type === 'contenteditable' || tag === 'contenteditable' ? '富文本编辑框' : typingTargetMultiline(target) ? '网页编辑框' : '单行文本框';
    setText('typing-target-title', target ? target.label || '已选网页文本框' : '尚未指定文本框');
    setText('typing-target-kind', kind);
    setText('typing-target-page', target ? target.page_title || target.host || target.url || '当前学习网页' : '');
    setText('typing-target-url', target ? target.url || target.host || '网页地址未提供' : '');
    setText('typing-target-description', target ? [target.description || target.label || '已选文本框', target.frame ? '框架：' + asText(target.frame) : '', Number.isFinite(Number(target.characters)) ? `已有 ${number(target.characters)} 字符，将从末尾追加` : '将从末尾追加'].filter(Boolean).join(' · ') : '');
    $('typing-target-details').hidden = !target;
    $('typing-target-confirmed').hidden = !confirmed;
    $('typing-target-card').classList.toggle('is-confirmed', confirmed);
    const guidance = phase === 'selecting' ? '请切换到学习浏览器，点击指定文本框。选中后回来核对目标，也可以取消。' : phase === 'running' ? '正在向此文本框追加文字。可以调整速度、暂停或停止。' : phase === 'paused' ? '输出已暂停，继续时会核对同一个文本框和已输入内容。' : target ? confirmed ? '目标已锁定。核对原文和速度后，点击“开始输出”。' : '请核对网页地址和文本框名称，再点击“确认这个文本框”。' : ['stopped', 'error', 'completed'].includes(phase) ? '重新选择网页文本框，确认后才能再次输出。' : '点击“选择网页文本框”，然后在学习浏览器中点击你要输入的那个框。';
    setText('typing-target-guidance', guidance);
    const sent = Math.max(0, number(t.sent)), total = Math.max(0, number(t.total)), percent = total ? clamp(sent / total * 100) : 0;
    setText('typing-progress-count', `${sent.toLocaleString()} / ${total.toLocaleString()} 字符`);
    const remaining = Number.isFinite(Number(t.remaining_seconds)) ? Math.ceil(number(t.remaining_seconds)) : Math.ceil(Math.max(0, total - sent) / Math.max(1, number(t.speed, 20)));
    setText('typing-progress-remaining', phase === 'running' ? `约剩 ${remaining} 秒` : phase === 'paused' ? '已暂停 · 可继续' : phase === 'completed' ? '已完成 · 请在网页核对' : phase === 'selecting' ? '等待选择' : '等待开始');
    $('typing-progress-fill').style.width = percent + '%';
    $('typing-output-progress').setAttribute('role', 'progressbar');
    $('typing-output-progress').setAttribute('aria-valuemin', '0'); $('typing-output-progress').setAttribute('aria-valuemax', '100');
    $('typing-output-progress').setAttribute('aria-valuenow', String(Math.round(percent)));
    const defaultMessage = !t.available ? '打开学习浏览器并登录后，即可使用此工具。' : '选择并确认目标后，即可开始。';
    setText('typing-message', t.message || defaultMessage);
    const error = asText(t.error || (phase === 'error' ? t.message : ''));
    $('typing-error').hidden = !error; setText('typing-error', error);
    $('typing-busy-notice').hidden = !learningBusy();
    if (!ui.typingSpeedDirty && document.activeElement !== $('typing-speed')) { $('typing-speed').value = String(clamp(t.speed, 1, 60)); updateTypingSpeed(); }
    $('typing-step-pick').classList.toggle('is-active', !target);
    $('typing-step-pick').classList.toggle('is-done', Boolean(target));
    $('typing-step-confirm').classList.toggle('is-active', Boolean(target && !confirmed && ['ready', 'completed'].includes(phase)));
    $('typing-step-confirm').classList.toggle('is-done', confirmed || ['running', 'paused'].includes(phase));
    $('typing-step-start').classList.toggle('is-active', confirmed || ['running', 'paused'].includes(phase));
    updateTypingSource();
  }
  function syncTypingControls() {
    const s = ui.snapshot, t = s ? s.typing : { phase: 'idle', available: false }, phase = t.phase;
    const target = t.target, token = target ? asText(target.token) : '', confirmed = Boolean(token && ui.confirmedTarget === token);
    const active = ['running', 'paused'].includes(phase), selecting = phase === 'selecting', blocked = learningBusy() || ui.pending || !ui.connected;
    const canSelect = t.can_select ?? (t.available && !active && !selecting);
    const sourceOK = sourceLength() > 0 && sourceLength() <= 50000 && (!target || typingTargetMultiline(target) || !/[\r\n]/.test($('typing-source').value));
    $('typing-pick').hidden = selecting || active;
    $('typing-pick').disabled = blocked || !canSelect;
    $('typing-pick').lastChild.textContent = target ? '重新选择文本框' : '选择网页文本框';
    $('typing-cancel-pick').hidden = !selecting; $('typing-cancel-pick').disabled = ui.pending;
    $('typing-confirm').hidden = !['ready', 'completed'].includes(phase) || !token || confirmed; $('typing-confirm').disabled = blocked;
    $('typing-start').hidden = active || selecting;
    $('typing-start').disabled = blocked || !t.available || !['ready', 'completed'].includes(phase) || !confirmed || !sourceOK || t.can_start === false;
    $('typing-start').lastChild.textContent = phase === 'completed' ? '输入下一段' : '开始输入';
    $('typing-pause').hidden = phase !== 'running'; $('typing-pause').disabled = ui.pending || t.can_pause === false;
    $('typing-resume').hidden = phase !== 'paused'; $('typing-resume').disabled = ui.pending || !token || t.can_resume === false;
    $('typing-stop').hidden = !active && !token; $('typing-stop').disabled = ui.pending || t.can_stop === false;
    $('typing-stop').lastChild.textContent = active ? '停止输入' : '解除锁定';
    $('typing-source').readOnly = active;
    $('typing-clear-source').disabled = active || !sourceLength();
    $('typing-speed').disabled = !t.available || selecting || ui.pending;
    document.querySelectorAll('[data-typing-speed]').forEach((button) => { button.disabled = $('typing-speed').disabled; });
    document.querySelector('[data-action="typing_pause_learning"]').disabled = ui.pending || !s || ['pausing', 'switching', 'closing'].includes(s.state.phase);
  }

  async function handleTypingAction(action) {
    const t = ui.snapshot ? ui.snapshot.typing : {}, target = t.target || {}, token = asText(target.token);
    if (action === 'typing_clear_source') { if (!['running', 'paused'].includes(t.phase)) { $('typing-source').value = ''; updateTypingSource(); } return; }
    if (action === 'typing_confirm') { if (['ready', 'completed'].includes(t.phase) && token && !learningBusy()) { ui.confirmedTarget = token; renderTools(); } return; }
    if (action === 'typing_pause_learning') { await sendAction(typingWindow ? 'pause' : 'primary'); return; }
    if (action === 'typing_pick') { ui.confirmedTarget = ''; await showTypingBrowser(); await sendAction('typing_select'); return; }
    if (action === 'typing_cancel_pick') { ui.confirmedTarget = ''; await sendAction('typing_cancel'); return; }
    if (action === 'typing_start') {
      if (!['ready', 'completed'].includes(t.phase) || !token || ui.confirmedTarget !== token || learningBusy()) { showToast('请先选择并确认指定文本框。', true); return; }
      const text = $('typing-source').value;
      if (!text || sourceLength() > 50000) { showToast('请输入 1–50,000 字符的文字。', true); return; }
      if (!typingTargetMultiline(target) && /[\r\n]/.test(text)) { showToast('单行文本框不支持换行，请修改原文。', true); return; }
      ui.typingSpeedDirty = false;
      await showTypingBrowser();
      await sendAction('typing_start', { token, text, speed: number($('typing-speed').value, 20), confirmed: true }); return;
    }
    if (action === 'typing_resume') { if (t.phase === 'paused' && token) { await showTypingBrowser(); await sendAction('typing_resume', { token }); } return; }
    if (action === 'typing_stop') { ui.confirmedTarget = ''; await sendAction('typing_stop'); return; }
    if (action === 'typing_pause') await sendAction('typing_pause');
  }

  async function showTypingBrowser() {
    if (ui.snapshot?.browser?.enabled) {
      navigate('browser', true);
      await syncBrowserLayout();
    }
  }

  function syncDisabled() {
    if (typingWindow) { syncTypingControls(); return; }
    renderAssessment();
    renderLive();
    const s = ui.snapshot, busy = locked();
    $('primary-button').disabled = ui.pending || !s || !s.state.primary || !s.state.primary.enabled;
    $('primary-button').setAttribute('aria-busy', String(ui.pending));
    // Local navigation, searching, and logs remain available while the worker
    // runs. Commands that mutate its scope are guarded both here and in Python.
    const blocked = new Set(['load_courses', 'scan', 'retry_all', 'retry_task', 'select_current', 'select_all', 'select_clear']);
    document.querySelectorAll('[data-action]').forEach((button) => {
      if (button.tagName !== 'BUTTON') return;
      const action = button.dataset.action;
      if (blocked.has(action)) button.disabled = busy;
      else if (['open_browser', 'open_logs'].includes(action)) button.disabled = ui.pending || !ui.connected;
      else if (action === 'primary') button.disabled = $('primary-button').disabled;
    });
    $('site-submit').disabled = busy || !ui.connected;
    $('site-url').disabled = busy;
    document.querySelectorAll('.site-history button').forEach((button) => { button.disabled = busy; });
    const siteBusyMessage = '请先暂停任务，等待当前操作停止后切换站点。';
    if (!$('settings-overlay').hidden && s && (s.state.selection_locked ?? s.state.busy)) setText('site-error', siteBusyMessage);
    else if ($('site-error').textContent === siteBusyMessage) setText('site-error', '');
    if (typingActive()) $('primary-button').disabled = true;
    if (!s?.separate_typing) syncTypingControls();
    syncLoginControls();
    renderUpdate();
  }

  function renderUpdate() {
    const s = ui.snapshot, update = s && s.update || {}, phase = update.phase || 'idle';
    const working = ['checking', 'downloading', 'installing'].includes(phase);
    setText('update-current', s && s.version ? '当前 v' + s.version : '正在读取版本');
    setText('update-latest', update.latest ? '正式版 v' + update.latest : 'GitHub 正式版');
    setText('update-status', update.message || '点击检查更新，查看最新正式版');
    setText('update-notes', update.notes || '');
    $('update-details').hidden = !update.notes;
    $('update-check').disabled = ui.pending || !ui.connected || working;
    setText('update-check', phase === 'checking' ? '正在检查…' : '检查更新');
    $('update-download').hidden = !update.can_download;
    $('update-download').disabled = ui.pending || working;
    $('update-cancel').hidden = !['checking', 'downloading'].includes(phase);
    $('update-cancel').disabled = ui.pending;
    $('update-install').hidden = phase !== 'ready';
    $('update-install').disabled = ui.pending || !update.install_supported || !update.can_install;
    $('update-release').disabled = ui.pending || !ui.connected || phase === 'installing';
    $('update-progress-area').hidden = phase !== 'downloading';
    const total = Number(update.total) || 0, downloaded = Number(update.downloaded) || 0;
    $('update-progress').value = total ? Math.min(100, downloaded * 100 / total) : 0;
    const size = (bytes) => (bytes / 1048576).toFixed(1) + ' MB';
    setText('update-progress-label', size(downloaded) + ' / ' + size(total));
    const hint = phase === 'ready' && !update.install_supported
      ? '源码 / 演示模式不执行覆盖安装；请在 Windows 安装版中使用。'
      : phase === 'ready' && !update.can_install
        ? '请先暂停学习并结束手动打字，等待当前操作停止后安装。'
        : '安装前保存进度并退出工作台，覆盖当前目录；保留登录状态、配置与任务记录。';
    setText('update-hint', hint);
  }

  function navigate(page, immediate = false) {
    if (loginGate()) return;
    if (!pageNames[page] || page === 'live' && !ui.snapshot?.live) return;
    const nextPage = $('page-' + page);
    if (page === ui.page && (!immediate || !nextPage.hidden)) return;
    closeCatalogMenu();
    const oldPage = $('page-' + ui.page), token = ++ui.navigationToken;
    ui.page = page;
    if (page !== 'live') {
      clearTimeout(liveCountdownTimer);
      if ($('live-zoom-dialog').open) $('live-zoom-dialog').close();
    }
    if (page !== 'browser') liveView.fromClassroom = false;
    if (ui.snapshot) renderHeader();
    // Hidden pages do not consume DOM work for every background snapshot.
    // Materialize their latest display data only when the user opens them.
    if (page === 'courses') renderCourses();
    else if (page === 'tasks') renderTasks();
    else if (page === 'activity') renderActivity();
    else if (!ui.snapshot?.separate_typing && page === 'tools') renderTools();
    document.body.classList.toggle('tools-page-active', page === 'tools');
    document.body.classList.toggle('browser-page-active', page === 'browser');
    document.body.classList.toggle('live-page-active', page === 'live');
    syncDisabled();
    document.querySelectorAll('.navigation [data-page]').forEach((button) => { const active = button.dataset.page === page; button.classList.toggle('is-active', active); if (active) button.setAttribute('aria-current', 'page'); else button.removeAttribute('aria-current'); });
    setText('page-breadcrumb', pageNames[page]);
    closeMenu();
    oldPage.classList.add('is-leaving');
    const showPage = () => {
      if (token !== ui.navigationToken) return;
      document.querySelectorAll('.page-panel').forEach((panel) => { panel.hidden = panel !== nextPage; panel.classList.remove('is-leaving', 'is-active'); });
      nextPage.classList.add('is-active');
      if (page === 'browser' || page === 'live') document.querySelector('.main-content').scrollTop = 0;
      requestBrowserLayout();
    };
    if (immediate || page === 'browser' || oldPage.id === 'page-browser') showPage();
    else window.setTimeout(showPage, reduceMotion.matches ? 0 : 140);
  }

  function showToast(message, error = false) {
    if (!message) return;
    const toast = $('toast'); setText('toast-text', message);
    toast.classList.toggle('is-error', error); toast.firstElementChild.firstElementChild.setAttribute('href', '#i-' + (error ? 'alert' : 'check'));
    toast.hidden = false; clearTimeout(toastTimer); toastTimer = setTimeout(() => { toast.hidden = true; }, error ? 6500 : 3300);
  }
  function closeMenu() { $('more-menu').hidden = true; $('more-trigger').setAttribute('aria-expanded', 'false'); }
  function openSettings() {
    closeMenu(); closeCatalogMenu(); ui.modalReturnFocus = document.activeElement;
    $('site-url').value = ui.snapshot ? ui.snapshot.site.url || '' : '';
    setText('site-error', ''); renderHistory(); $('settings-overlay').hidden = false; syncDisabled();
    setTimeout(() => { if (!$('site-url').disabled) $('site-url').focus(); else $('settings-overlay').querySelector('[data-action="close_settings"]').focus(); }, 80);
  }
  function closeSettings() { $('settings-overlay').hidden = true; if (ui.modalReturnFocus && ui.modalReturnFocus.isConnected) ui.modalReturnFocus.focus(); }
  function renderHistory() {
    const site = ui.snapshot ? ui.snapshot.site : {}, history = Array.isArray(site.history) ? site.history : [];
    const hash = fingerprint([site.url, history]); if (fingerprints.history === hash) return; fingerprints.history = hash;
    const fragment = document.createDocumentFragment();
    history.forEach((entry) => {
      const url = typeof entry === 'string' ? entry : entry.url, label = typeof entry === 'string' ? entry : entry.label || entry.url;
      const button = make('button', ''); button.type = 'button'; button.textContent = asText(label); button.dataset.siteUrl = asText(url); button.title = asText(url);
      button.classList.toggle('is-active', url === site.url); fragment.appendChild(button);
    });
    $('site-history').replaceChildren(fragment);
  }

  async function sendAction(name, payload = {}) {
    if (ui.pending) return;
    if (!ui.connected) { showToast('正在连接桌面工作台，请稍候。', true); return; }
    ui.pending = true; syncDisabled();
    if (!typingWindow) { renderCourses(); renderTasks(); }
    const startTime = performance.now();
    try {
      const result = hasAPI() ? await window.pywebview.api.action(name, payload) : window.__RAIN_DEMO__ ? await demoAction(name, payload) : { ok: false, message: '桌面连接暂不可用，请重新打开程序。' };
      if (result && result.navigate) navigate(result.navigate);
      if (name === 'switch_site' && result && result.ok) closeSettings();
      if (result && result.message && name !== 'live_export') showToast(result.message, result.ok === false);
      if (result && result.ok === false && name === 'switch_site') setText('site-error', result.message || '站点切换未成功');
      await refreshSnapshot(true);
      return result;
    } catch (error) {
      showToast('操作暂未成功，请稍后重试；详细信息可查看运行记录。', true);
    } finally {
      // A short double-click guard outlives fast local commands, while business
      // state in the next snapshot determines whether pause is immediately usable.
      const remaining = Math.max(0, 280 - (performance.now() - startTime));
      if (remaining) await new Promise((resolve) => setTimeout(resolve, remaining));
      ui.pending = false; syncDisabled();
      if (!typingWindow) { renderCourses(); renderTasks(); flushTaskFilters(); }
    }
  }

  async function handleAction(action, target) {
    if (action.startsWith('live_')) { await handleLiveAction(action, target); return; }
    if (action === 'open_unfinished_tasks') { openUnfinishedTasks(target.dataset.overviewGroup); return; }
    if (action === 'focus_course_reminder') { focusCourseReminder(target.dataset.id); return; }
    if (action === 'assessment_toggle') {
      const panel = $('assessment-panel');
      const launch = $('browser-assessment-tools');
      panel.hidden = !panel.hidden;
      launch.setAttribute('aria-expanded', String(!panel.hidden));
      if (panel.hidden) {
        collapsedReviewId = activeReviewId;
        $('assessment-key').value = '';
        launch.focus();
      } else if (activeReviewId && activeReviewId !== collapsedReviewId) {
        assessmentTab = 'review';
      }
      renderAssessment();
      requestBrowserLayout();
      if (!panel.hidden && !assessmentConsoleInitialized) {
        assessmentConsoleInitialized = Boolean((await sendAction('assessment_console'))?.ok);
      }
      return;
    }
    if (action === 'assessment_key_settings') {
      assessmentKeySettings = !assessmentKeySettings;
      renderAssessment();
      if (!$('assessment-key-form').hidden) $('assessment-key').focus();
      return;
    }
    if (['assessment_tab_chat', 'assessment_tab_tasks', 'assessment_tab_review'].includes(action)) {
      assessmentTab = action.slice('assessment_tab_'.length);
      renderAssessment();
      return;
    }
    if (action === 'assessment_locate_question' || action === 'assessment_retry_question') {
      const retrying = action === 'assessment_retry_question';
      const scope = { id: target.dataset.id, receipt_id: target.dataset.receiptId };
      const result = await sendAction(action, retrying ? { ...scope, ...assessmentOptions() } : scope);
      assessmentFeedback = result?.ok ? '' : result?.message || (retrying ? '未能重试这道题。' : '未能定位这道题。');
      renderAssessment();
      return;
    }
    if (action === 'assessment_select_task') {
      const previousReviewId = activeReviewId;
      assessmentFeedback = '正在进入所选任务…';
      renderAssessment();
      const result = await sendAction(action, { ...assessmentOptions(), id: target.dataset.id });
      assessmentFeedback = result?.ok ? '' : result?.message || '任务未能启动，请稍后重试。';
      if (result?.ok) assessmentTab = activeReviewId && activeReviewId !== previousReviewId ? 'review' : 'chat';
      renderAssessment();
      return;
    }
    if (action === 'assessment_preview') {
      const result = await sendAction(action, {});
      assessmentFeedback = result?.ok ? '' : result?.message || '读题失败，请检查当前网页。';
      renderAssessment();
      return;
    }
    if (action === 'assessment_run_current') {
      if (ui.snapshot?.assessment?.exercise_wait) {
        const result = await sendAction('assessment_resume_exercise', {});
        assessmentFeedback = result?.ok ? '' : result?.message || '请检查当前题状态。';
        return;
      }
      const previousReviewId = activeReviewId;
      const result = await sendAction(action, assessmentOptions());
      assessmentFeedback = result?.ok ? '' : result?.message || '操作未能启动，请重试。';
      if (result?.ok) {
        assessmentTab = activeReviewId && activeReviewId !== previousReviewId ? 'review' : 'chat';
      }
      renderAssessment();
      return;
    }
    if (action === 'browser_typing_tools') {
      if (ui.snapshot?.separate_typing) await sendAction('open_typing_window');
      else navigate('tools');
      return;
    }
    if (['run_selected', 'run_task', 'task_select_visible', 'task_clear_selected'].includes(action)) {
      if (locked() || !ui.snapshot) return;
      if (action === 'task_clear_selected') { selectedTasks.clear(); renderTasks(true); return; }
      if (action === 'task_select_visible') {
        const query = ui.taskSearch.toLocaleLowerCase();
        queueTasks(ui.snapshot).filter(t => taskSelectable(t) && matchesTaskFilters(t, query))
          .forEach(t => selectedTasks.add(asText(t.id)));
        renderTasks(true); return;
      }
      await sendAction('start_tasks', { ids: action === 'run_task' ? [target.dataset.id] : [...selectedTasks] }); return;
    }
    if (action.startsWith('window_')) { await sendWindowAction(action); return; }
    if (action.startsWith('typing_')) { await handleTypingAction(action); return; }
    if (action === 'settings') { openSettings(); return; }
    if (action === 'close_settings') { closeSettings(); return; }
    if (action === 'navigate_courses') { navigate('courses'); return; }
    closeMenu();
    const names = { select_current: ['select_courses', { mode: 'current' }], select_all: ['select_courses', { mode: 'all' }], select_clear: ['select_courses', { mode: 'clear' }], retry_task: ['retry_tasks', { ids: [target.dataset.id] }], retry_all: ['retry_tasks', { ids: ui.snapshot ? ui.snapshot.tasks.filter((task) => task.status === 'failed').map((task) => asText(task.id)) : [] }] };
    if (action === 'retry_all' && !names.retry_all[1].ids.length) { showToast('当前没有需要重试的失败任务。'); return; }
    const command = names[action] || [action, {}]; await sendAction(...command);
  }

  // A short tap can finish between paints. Start release feedback on activation
  // so mouse, touch and keyboard get the same spring without delaying actions.
  document.addEventListener('click', event => {
    const card = event.target.closest?.('.course-card');
    const button = card ? (locked() ? null : card) : event.target.closest?.('button:not(:disabled,.window-control)');
    if (!button || reduceMotion.matches || !event.isTrusted) return;
    button.getAnimations().filter(a => a.id === 'button-release').forEach(a => a.cancel());
    button.animate([
      { scale: '.97 .92' }, { scale: '1.025 1.06', offset: .40 },
      { scale: '.994 .985', offset: .68 }, { scale: '1' }
    ], { id: 'button-release', duration: 340, easing: 'ease-out' });
  }, true);
  document.addEventListener('click', (event) => {
    const tab = event.target.closest('[data-task-group]');
    if (tab) { activateTaskTab(tab); return; }
    const speedPreset = event.target.closest('[data-typing-speed]');
    if (speedPreset && !speedPreset.disabled) { $('typing-speed').value = speedPreset.dataset.typingSpeed; ui.typingSpeedDirty = true; updateTypingSpeed(); if (ui.snapshot && ['running', 'paused'].includes(ui.snapshot.typing.phase)) sendAction('typing_speed', { speed: number($('typing-speed').value, 20) }); return; }
    const course = event.target.closest('.course-card');
    if (course) {
      if (!locked() && ui.snapshot) {
        const entry = ui.snapshot.courses.find(c => asText(c.id) === course.dataset.id);
        if (entry) {
          course._parts.check.focus({preventScroll: true});
          sendAction('select_course', {id: course.dataset.id, selected: !entry.selected});
        }
      }
      return;
    }
    const page = event.target.closest('[data-page]'); if (page) { navigate(page.dataset.page); return; }
    const action = event.target.closest('[data-action]'); if (action && !action.disabled) { handleAction(action.dataset.action, action); return; }
    const courseFilter = event.target.closest('[data-course-filter]');
    if (courseFilter) {
      ui.courseFilter = courseFilter.dataset.courseFilter;
      document.querySelectorAll('[data-course-filter]').forEach(node => {
        const active = node === courseFilter;
        node.classList.toggle('is-active', active);
        node.setAttribute('aria-pressed', String(active));
      });
      renderCourses();
      return;
    }
    const activity = event.target.closest('[data-activity-tab]');
    if (activity) { ui.activityTab = activity.dataset.activityTab; document.querySelectorAll('[data-activity-tab]').forEach((node) => node.classList.toggle('is-active', node === activity)); renderActivity(); return; }
    const history = event.target.closest('[data-site-url]'); if (history && !history.disabled) { $('site-url').value = history.dataset.siteUrl; setText('site-error', ''); $('site-url').focus(); return; }
    if (event.target === $('settings-overlay')) closeSettings();
    if (!event.target.closest('.hero-actions')) closeMenu();
  });
  const catalogScroll = document.querySelector('.main-content');
  let activeCatalogMenu = null;

  function closeCatalogMenu(restoreFocus = false) {
    if (!activeCatalogMenu) return false;
    const {trigger, menu} = activeCatalogMenu;
    activeCatalogMenu = null;
    trigger.setAttribute('aria-expanded', 'false');
    menu.hidden = true;
    if (restoreFocus) trigger.focus({preventScroll: true});
    return true;
  }

  function positionCatalogMenu() {
    if (!activeCatalogMenu) return;
    const {trigger, menu} = activeCatalogMenu;
    const viewport = catalogScroll.getBoundingClientRect();
    const anchor = trigger.getBoundingClientRect();
    if (anchor.bottom <= viewport.top || anchor.top >= viewport.bottom) {
      closeCatalogMenu();
      return;
    }
    const spaceBelow = viewport.bottom - anchor.bottom - 8;
    const spaceAbove = anchor.top - viewport.top - 8;
    const above = spaceBelow < Math.min(menu.scrollHeight + 2, 240) && spaceAbove > spaceBelow;
    menu.toggleAttribute('data-above', above);
    menu.style.setProperty('--catalog-popover-space', Math.floor(above ? spaceAbove : spaceBelow) + 'px');
  }

  document.querySelectorAll('.catalog-control').forEach(control => {
    const trigger = control.querySelector('.catalog-trigger');
    const menu = control.querySelector('.catalog-popover');
    const items = () => Array.from(menu.querySelectorAll('button:not(:disabled)'));
    const open = (last = false) => {
      closeCatalogMenu();
      closeMenu();
      activeCatalogMenu = {trigger, menu};
      menu.hidden = false;
      trigger.setAttribute('aria-expanded', 'true');
      positionCatalogMenu();
      if (menu.hidden) return;
      const options = items();
      const target = last ? options.at(-1) : menu.querySelector('[aria-checked="true"]') || options[0];
      (target || menu).focus({preventScroll: true});
      target?.scrollIntoView({block: 'nearest'});
    };
    trigger.addEventListener('click', () => {
      if (menu.hidden) open();
      else closeCatalogMenu(true);
    });
    control.addEventListener('keydown', event => {
      if (event.key === 'Tab' && !menu.hidden) closeCatalogMenu(true);
      if (!['ArrowDown', 'ArrowUp', 'Home', 'End'].includes(event.key)) return;
      if (menu.hidden && !['ArrowDown', 'ArrowUp'].includes(event.key)) return;
      event.preventDefault();
      if (menu.hidden) { open(event.key === 'ArrowUp'); return; }
      const options = items(), index = options.indexOf(document.activeElement);
      if (!options.length) return;
      const step = event.key === 'ArrowDown' ? 1 : -1;
      const start = index < 0 && step < 0 ? 0 : index;
      const next = event.key === 'Home' ? 0 : event.key === 'End' ? options.length - 1 :
        (start + step + options.length) % options.length;
      options[next].focus();
    });
    menu.addEventListener('click', event => {
      const option = event.target.closest('button:not(:disabled)');
      if (!option) return;
      closeCatalogMenu(true);
      if (option.hasAttribute('data-course-year')) {
        selectedYear = option.dataset.courseYear;
        renderCourses();
      }
    });
  });
  catalogScroll.addEventListener('scroll', positionCatalogMenu, {passive: true});
  window.addEventListener('resize', positionCatalogMenu);
  document.addEventListener('pointerdown', event => {
    if (activeCatalogMenu && !activeCatalogMenu.trigger.parentElement.contains(event.target)) closeCatalogMenu();
  });
  document.addEventListener('focusin', event => {
    if (activeCatalogMenu && !activeCatalogMenu.trigger.parentElement.contains(event.target)) closeCatalogMenu();
  });
  $('course-reminders-toggle').addEventListener('click', () => {
    remindersExpanded = !remindersExpanded;
    renderCourseReminders();
  });
  $('primary-button').addEventListener('click', () => sendAction('primary'));
  $('live-auto').addEventListener('change', async event => {
    const live = ui.snapshot?.live;
    if (!live) return;
    const enabled = event.target.checked;
    autoDraft = enabled;
    try {
      await sendAction('live_auto', enabled ?
          {enabled,scope:live.scope,lesson:live.open_lesson} : {enabled});
    } finally {
      autoDraft = null;
      renderLive();
    }
  });
  $('live-notify').addEventListener('change', event => saveLiveSettings({ notify: event.target.checked }));
  $('live-sound').addEventListener('change', event => saveLiveSettings({ sound: event.target.checked }));
  $('live-ask-form').addEventListener('submit', async event => {
    event.preventDefault();
    const input = $('live-question'), question = input.value.trim();
    const scope = ui.snapshot?.live?.scope;
    if (!scope || !question || $('live-ask').disabled) return;
    const index = $('live-ai-scope').value === 'current' ? liveView.selected : 0;
    const result = await sendAction('live_ask', { scope, question, index });
    if (result?.ok && ui.snapshot?.live?.scope === scope && input.value.trim() === question) input.value = '';
  });
  $('live-zoom-dialog').addEventListener('close', () => $('live-zoom-image').removeAttribute('src'));
  $('browser-address-form').addEventListener('submit', event => {
    event.preventDefault();
    if (!$('browser-go').disabled) sendAction('browser_command', { command: 'go', url: $('browser-address').value.trim() });
  });
  $('assessment-key-form').addEventListener('submit', async event => {
    event.preventDefault();
    if ($('assessment-save-key').disabled) return;
    const field = $('assessment-key'), api_key = field.value.trim();
    if (!api_key) { field.focus(); return; }
    field.value = '';
    if ((await sendAction('assessment_save_key', { api_key }))?.ok) {
      assessmentKeySettings = false;
      renderAssessment();
      $('assessment-chat-input').focus();
    }
  });
  $('assessment-chat-form').addEventListener('submit', async event => {
    event.preventDefault();
    const input = $('assessment-chat-input'), text = input.value.trim();
    if (!text || $('assessment-send').disabled) return;
    const readPage = $('assessment-read-page');
    const result = await sendAction('assessment_chat', { ...assessmentOptions(), text, read_page: readPage.checked && !readPage.disabled });
    if (result?.ok) input.value = '';
  });
  $('assessment-chat-input').addEventListener('keydown', event => {
    if (event.key === 'Enter' && !event.shiftKey && !event.isComposing) {
      event.preventDefault();
      $('assessment-chat-form').requestSubmit();
    }
  });
  const modelControl = $('assessment-model-control');
  const modelItems = [...modelControl.querySelectorAll('[data-assessment-model]')];
  $('assessment-model-toggle').addEventListener('click', () => {
    setAssessmentModelOpen($('assessment-model-menu').hidden);
  });
  modelItems.forEach(item => item.addEventListener('click', () => {
    if ($('assessment-model-toggle').disabled) return;
    $('assessment-model').value = item.dataset.assessmentModel;
    const label = item.querySelector('strong').textContent;
    setText('assessment-model-current', label);
    $('assessment-model-toggle').setAttribute('aria-label', '选择模型：' + label);
    modelItems.forEach(option => option.setAttribute('aria-checked', String(option === item)));
    if ($('assessment-model').value !== 'deepseek-v4-pro') $('assessment-web').checked = false;
    setAssessmentModelOpen(false, true);
    renderAssessment();
  }));
  modelControl.addEventListener('keydown', event => {
    const open = !$('assessment-model-menu').hidden;
    if (event.key === 'Escape' && open) {
      event.preventDefault(); event.stopPropagation(); setAssessmentModelOpen(false, true);
    } else if (['ArrowDown', 'ArrowUp', 'Home', 'End'].includes(event.key)) {
      event.preventDefault();
      if (!open) { setAssessmentModelOpen(true); return; }
      const index = modelItems.indexOf(document.activeElement);
      const next = event.key === 'Home' ? 0 : event.key === 'End' ? modelItems.length - 1 :
        (index + (event.key === 'ArrowDown' ? 1 : -1) + modelItems.length) % modelItems.length;
      modelItems[next].focus();
    } else if (event.key === 'Tab' && open) {
      setAssessmentModelOpen(false, true);
    }
  });
  modelControl.addEventListener('focusout', event => {
    if (!modelControl.contains(event.relatedTarget)) setAssessmentModelOpen(false);
  });
  document.addEventListener('pointerdown', event => {
    if (!modelControl.contains(event.target)) setAssessmentModelOpen(false);
  });
  const effortControl = $('assessment-effort-control');
  $('assessment-effort-toggle').addEventListener('click', () => {
    setAssessmentEffortOpen($('assessment-effort-popover').hidden);
  });
  $('assessment-effort').addEventListener('input', event => {
    const label = assessmentEffortLabels[event.target.valueAsNumber];
    setText('assessment-effort-current', label);
    setText('assessment-effort-name', label);
    setText('assessment-effort-note', ['快速回应，适合简单对话', '轻量分析，兼顾响应速度', '复杂问题，深入核对', '投入更多推理，响应可能更慢'][event.target.valueAsNumber]);
    $('assessment-effort-popover').style.setProperty('--effort-fill', `${event.target.valueAsNumber / 3 * 100}%`);
    $('assessment-effort-popover').classList.toggle('is-max', event.target.valueAsNumber === 3);
    event.target.setAttribute('aria-valuetext', label);
    $('assessment-effort-toggle').setAttribute('aria-label', '推理强度：' + label);
  });
  effortControl.addEventListener('keydown', event => {
    if (event.key !== 'Escape' || $('assessment-effort-popover').hidden) return;
    event.preventDefault();
    event.stopPropagation();
    setAssessmentEffortOpen(false, true);
  });
  effortControl.addEventListener('focusout', event => {
    if (!effortControl.contains(event.relatedTarget)) setAssessmentEffortOpen(false);
  });
  document.addEventListener('pointerdown', event => {
    if (!effortControl.contains(event.target)) setAssessmentEffortOpen(false);
  });
  document.querySelectorAll('[data-browser-command]').forEach(button => button.addEventListener('click', () => {
    if (!button.disabled) sendAction('browser_command', { command: button.dataset.browserCommand });
  }));
  new ResizeObserver(requestBrowserLayout).observe($('browser-viewport'));
  new MutationObserver(requestBrowserLayout).observe($('settings-overlay'), { attributes: true, attributeFilter: ['hidden'] });
  window.addEventListener('resize', requestBrowserLayout);
  document.addEventListener('scroll', event => {
    if (!event.target.closest?.('#assessment-panel')) requestBrowserLayout();
  }, true);
  $('window-titlebar').addEventListener('dblclick', (event) => {
    if (event.target.closest('button,input,textarea,select,a,[contenteditable]')) return;
    if (event.target.closest('.pywebview-drag-region')) { event.preventDefault(); sendWindowAction('window_toggle_maximize'); }
  });
  document.addEventListener('mousedown', (event) => {
    const edge = event.target.closest('[data-window-resize]');
    if (!edge || event.button !== 0 || !windowControlsAvailable() || ui.snapshot.window.maximized) return;
    event.preventDefault(); sendWindowAction('window_resize', { edge: edge.dataset.windowResize });
  });
  $('more-trigger').addEventListener('click', () => { const open = $('more-menu').hidden; $('more-menu').hidden = !open; $('more-trigger').setAttribute('aria-expanded', String(open)); });
  document.querySelector('.brand').addEventListener('click', (event) => { event.preventDefault(); navigate('courses'); });
  $('course-search').addEventListener('input', (event) => { ui.courseSearch = event.target.value; renderCourses(); });
  $('task-search').addEventListener('input', (event) => { ui.taskSearch = event.target.value; renderTasks(); });
  $('typing-source').addEventListener('input', updateTypingSource);
  $('typing-speed').addEventListener('input', () => { ui.typingSpeedDirty = true; updateTypingSpeed(); });
  $('typing-speed').addEventListener('change', () => { if (ui.snapshot && ['running', 'paused'].includes(ui.snapshot.typing.phase)) sendAction('typing_speed', { speed: number($('typing-speed').value, 20) }); });
  function flushTaskFilters() {
    if (!taskFiltersDirty || !ui.connected || ui.pending) return;
    taskFiltersDirty = false;
    sendAction('task_filter', { type: ui.taskType, unfinished_only: ui.unfinishedOnly });
  }
  function saveTaskFilters() {
    taskFiltersDirty = true;
    flushTaskFilters();
  }
  function activateTaskTab(tab) {
    const changed = selectTaskGroup(tab.dataset.taskGroup);
    renderTasks(true);
    if (changed) saveTaskFilters();
  }
  function taskFilterChanged() {
    ui.taskType = $('task-type').value;
    ui.unfinishedOnly = $('unfinished-only').checked;
    renderTasks();
    saveTaskFilters();
  }
  $('task-type').addEventListener('change', taskFilterChanged); $('unfinished-only').addEventListener('change', taskFilterChanged);
  document.querySelector('.task-tabs').addEventListener('keydown', (event) => {
    if (!['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) return;
    const tabs = [...event.currentTarget.querySelectorAll('[data-task-group]')];
    const current = tabs.indexOf(event.target);
    if (current === -1) return;
    event.preventDefault();
    const next = event.key === 'Home' ? 0 : event.key === 'End' ? tabs.length - 1 :
      (current + (event.key === 'ArrowRight' ? 1 : -1) + tabs.length) % tabs.length;
    activateTaskTab(tabs[next]);
    tabs[next].focus();
  });
  $('site-form').addEventListener('submit', (event) => { event.preventDefault(); if (locked()) return; const url = $('site-url').value.trim(); if (!url) { setText('site-error', '请输入学校使用的雨课堂主页地址。'); return; } sendAction('switch_site', { url }); });
  document.addEventListener('keydown', (event) => {
    if (supportDialog.open) return;
    if (event.key === 'Escape') {
      // Close a foreground layer first. Escape never edits or clears the local
      // draft, and only active typing operations receive the stop shortcut.
      if ($('live-zoom-dialog').open) return;
      if (!$('settings-overlay').hidden) { event.preventDefault(); closeSettings(); return; }
      if (closeCatalogMenu(true)) { event.preventDefault(); return; }
      if (!$('more-menu').hidden) { event.preventDefault(); closeMenu(); return; }
      if ((typingWindow || ui.page === 'tools') && ui.snapshot) {
        const phase = ui.snapshot.typing.phase;
        if (phase === 'selecting') { event.preventDefault(); handleTypingAction('typing_cancel_pick'); return; }
        if (['running', 'paused'].includes(phase)) { event.preventDefault(); handleTypingAction('typing_stop'); return; }
      }
    }
    if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 'f' && !loginGate()) { event.preventDefault(); if (ui.page === 'courses') $('course-search').focus(); else if (ui.page === 'tasks') $('task-search').focus(); }
    // Keep modal keyboard navigation inside its dialog; restore focus on close.
    if (event.key === 'Tab' && !$('settings-overlay').hidden) {
      const items = Array.from($('settings-overlay').querySelectorAll('button:not(:disabled), input:not(:disabled), summary, [tabindex="0"]')).filter((node) => node.getClientRects().length);
      if (!items.length) return;
      if (event.shiftKey && document.activeElement === items[0]) { event.preventDefault(); items[items.length - 1].focus(); }
      else if (!event.shiftKey && document.activeElement === items[items.length - 1]) { event.preventDefault(); items[0].focus(); }
    }
  });

  async function refreshSnapshot(fresh = false) {
    // A command waits for any earlier read to finish, then requests a new read.
    // This prevents an old in-flight snapshot from undoing a freshly saved
    // course selection or briefly making a running Start button usable again.
    if (pollRunning) { if (snapshotPromise) await snapshotPromise; if (!fresh) return; }
    pollRunning = true;
    const operation = (async () => {
      try {
        if (hasAPI()) applySnapshot(await window.pywebview.api.snapshot());
        else if (window.__RAIN_DEMO__) applySnapshot(typeof window.__RAIN_DEMO__ === 'object' ? window.__RAIN_DEMO__ : demoSnapshot());
        else if (!ui.connected && !typingWindow) { setText('hero-title', '正在连接桌面工作台。'); setText('hero-description', '连接完成后，可选择课程并开始处理任务。'); }
      } catch (error) {
        errorsInRow += 1;
        if (errorsInRow >= 3) { setText('connection-title', '桌面连接暂时中断'); setText('connection-sub', '正在重新连接，已保存的进度保留'); setText('footer-status', '正在重新连接工作台…'); $('connection-dot').classList.remove('is-ready', 'is-working'); }
      }
    })();
    snapshotPromise = operation;
    try { await operation; } finally { pollRunning = false; snapshotPromise = null; }
  }
  async function poll() { const generation = ++pollGeneration; clearTimeout(pollTimer); await refreshSnapshot(); if (generation === pollGeneration) pollTimer = setTimeout(poll, document.hidden ? 8000 : 1200); }
  window.addEventListener('pywebviewready', () => { poll(); });
  document.addEventListener('visibilitychange', () => { document.body.classList.toggle('is-background', document.hidden); if (!document.hidden) poll(); });

  /* Explicit fixture injection is the only standalone demo path. Production
     never invents an account or courses when its backend is unavailable. */
  function demoSnapshot() {
    const courses = [
      { id: 'demo-c1', name: '普通物理（二）', start_date: '2026-09-01 08:00', end_date: '2027-01-12 18:00', status: '进行中', current: true, selected: true },
      { id: 'demo-c2', name: '大学英语（三）', start_date: '2026-09-01 08:00', end_date: '2027-01-10 18:00', status: '进行中', current: true, selected: true },
      { id: 'demo-c3', name: '高等数学（下）', start_date: '2026-09-01 08:00', end_date: '2027-01-15 18:00', status: '进行中', current: true, selected: false },
      { id: 'demo-c4', name: '计算机基础与 Python 程序设计', start_date: '2026-09-03 08:00', end_date: '2027-01-18 18:00', status: '进行中', current: true, selected: false },
      { id: 'demo-c5', name: '艺术鉴赏与生活美学', start_date: '2026-09-08 08:00', end_date: '2027-01-08 18:00', status: '进行中', current: true, selected: true },
      { id: 'demo-c6', name: '微积分入门', start_date: '2026-03-01 08:00', end_date: '2026-07-01 18:00', status: '已结束', current: false, selected: false },
    ];
    const tasks = [
      { id: 'demo-t1', course_name: '普通物理（二）', title: '光的干涉 · 双缝实验', type: 'video', type_label: '视频观看', status: 'running', status_label: '播放中', progress: .42 },
      { id: 'demo-t2', course_name: '普通物理（二）', title: '第九章 · 光学基础课件', type: 'slides', type_label: 'PPT 阅读', status: 'pending', status_label: '等待处理', progress: .3 },
      { id: 'demo-t3', course_name: '大学英语（三）', title: 'Unit 3 · Reading and Reflection', type: 'article', type_label: '图文阅读', status: 'pending', status_label: '等待处理', progress: 0 },
      { id: 'demo-t4', course_name: '艺术鉴赏与生活美学', title: '如何欣赏一幅画', type: 'video', type_label: '视频观看', status: 'completed', status_label: '服务器已确认', progress: 1 },
      { id: 'demo-t5', course_name: '大学英语（三）', title: 'Unit 3 · 课堂作业', type: 'manual', type_label: '作业提交', status: 'manual', status_label: '人工处理', progress: null },
    ];
    return { demo: true, version: '0.8.7', site: { label: '长江雨课堂', url: 'https://changjiang.yuketang.cn/web', history: [{ label: '雨课堂', url: 'https://www.yuketang.cn/v2/web' }, { label: '长江雨课堂', url: 'https://changjiang.yuketang.cn/web' }] }, account: { name: '演示同学', logged_in: true }, state: { phase: 'idle', busy: false, selection_locked: false, message: '课程选择已保存。直接点击开始，自动扫描并安排学习任务。', primary: { label: '开始学习', action: 'start', enabled: true } }, counts: { courses: courses.length, selected: 3, tasks: tasks.length, completed: 1, pending: 3, errors: 0 }, courses, tasks, logs: [{ time: '10-13 15:24:12', level: '服务器已确认', course: '艺术鉴赏与生活美学', task: '如何欣赏一幅画', message: '任务完成状态已同步。' }, { time: '10-13 15:23:48', level: '扫描完成', message: '所选课程任务已加入队列。' }], scan_errors: [], progress: { current: 1, total: 5, percent: 20, label: '学习进度' }, filters: { task_type: 'all', unfinished_only: true } };
  }
  async function demoAction(name, payload) {
    if (name.startsWith('typing_')) return { ok: false, message: '演示工具不会向网页输出。请在正式程序中选择真实目标。' };
    const s = normalize(ui.snapshot || demoSnapshot());
    if (name === 'select_course') s.courses = s.courses.map((course) => asText(course.id) === payload.id ? { ...course, selected: payload.selected } : course);
    if (name === 'select_courses') s.courses = s.courses.map((course) => ({ ...course, selected: payload.mode === 'all' || payload.mode === 'current' && course.current }));
    s.counts.selected = s.courses.filter((course) => course.selected).length;
    if (name === 'primary') {
      if (!s.counts.selected) return { ok: true, message: '请先选择课程', navigate: 'courses' };
      const paused = s.state.phase === 'running';
      s.state = { phase: paused ? 'paused' : 'running', busy: !paused, selection_locked: !paused, message: paused ? '已暂停，点击继续即可恢复。' : '演示运行中 · 不连接真实学习账号。', primary: { label: paused ? '继续学习' : '暂停学习', action: paused ? 'start' : 'pause', enabled: true } };
    }
    if (name === 'switch_site') { s.site = { ...s.site, url: payload.url, label: payload.url.includes('changjiang.') ? '长江雨课堂' : '雨课堂' }; }
    if (name === 'task_filter') s.filters = { task_type: payload.type, unfinished_only: payload.unfinished_only };
    window.__RAIN_DEMO__ = s; applySnapshot(s); return { ok: true, message: '演示操作已更新' };
  }
  // A narrow UI-only hook assists offline visual/interaction regression checks.
  // It exposes the already-public display snapshot, never the business Store.
  window.RainUI = Object.freeze({ applySnapshot, getState: () => ({ page: ui.page, courseFilter: ui.courseFilter, taskType: ui.taskType, unfinishedOnly: ui.unfinishedOnly, pending: ui.pending, snapshot: ui.snapshot }), navigate, demoSnapshot });
  $('primary-button').dataset.testid = 'primary-action';
  if (typingWindow) {
    ui.page = 'tools';
    document.querySelector('.app-shell').hidden = false;
    $('page-courses').hidden = true;
    $('page-tools').hidden = false;
    $('page-tools').classList.add('is-active');
    $('login-screen').hidden = true;
    const dock = make('footer', 'typing-window-dock');
    dock.append(document.querySelector('.typing-bottom-note'), document.querySelector('.typing-run-actions'));
    document.querySelector('.app-shell').appendChild(dock);
    syncTypingControls();
  }
  renderWindowFrame();
  poll();
})();
