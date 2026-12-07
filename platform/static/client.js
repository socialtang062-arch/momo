/* Front page: the nine-grid storyboard of the books shared with the user. */

const $ = (s) => document.querySelector(s);
const $$ = (s) => Array.from(document.querySelectorAll(s));

/* The columns of the book.

   They come from the script, so a column the script made up is shown
   under its own name.  The standard columns are the fallback for a book
   whose script has no table. */
const STANDARD_FIELDS = [
  { key: 'duration', label: '时长', cls: 'g-duration' },
  { key: 'action', label: '角色微动作和运镜', cls: 'g-action' },
  { key: 'dialogue', label: '对白台词', cls: 'g-dialogue' },
  { key: 'core', label: '画面', cls: 'g-core' },
  { key: 'narration', label: '旁白（陈述语）', cls: 'g-narration' },
  { key: 'audio', label: '音效与配音', cls: 'g-audio' },
  { key: 'emotion', label: '人物情绪', cls: 'g-emotion' },
  { key: 'note', label: '备注', cls: 'g-note' },
  { key: 'page', label: '对应页数', cls: 'g-page' },
];

const KNOWN_FIELD_CLASSES = {
  duration: 'g-duration', action: 'g-action', dialogue: 'g-dialogue',
  core: 'g-core', narration: 'g-narration', audio: 'g-audio',
  emotion: 'g-emotion', note: 'g-note', page: 'g-page', no: 'g-page',
};
const EXTRA_FIELD_CLASSES = [
  'g-duration', 'g-action', 'g-dialogue', 'g-core', 'g-narration',
  'g-audio', 'g-emotion', 'g-note',
];

/* The columns of the book, with the colour of each one. */
function bookFields() {
  const cols = (state.columns && state.columns.length) ? state.columns : null;
  if (!cols) return STANDARD_FIELDS;
  const used = new Set();
  return cols.map((c) => {
    let cls = KNOWN_FIELD_CLASSES[c.key];
    if (!cls) {
      cls = EXTRA_FIELD_CLASSES.find((k) => !used.has(k)) || 'g-note';
    }
    used.add(cls);
    return { key: c.key, label: c.label, cls: cls };
  });
}

const state = {
  user: null,
  columns: [],               // the columns of the book (from the script)
  projects: [],
  projectId: null,
  shotboard: { images: [], rows: [] },
  fields: STANDARD_FIELDS.map((f) => f.key),
  cols: 3,
};

function esc(s) {
  return String(s == null ? '' : s).replace(/[&<>"']/g, (c) => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
  }[c]));
}

async function api(path, options = {}) {
  const opts = Object.assign({ headers: {} }, options);
  opts.headers = Object.assign({}, opts.headers);
  const token = localStorage.getItem('hbToken');
  if (token) opts.headers['Authorization'] = 'Bearer ' + token;
  if (opts.body && typeof opts.body !== 'string') {
    opts.headers['Content-Type'] = 'application/json';
    opts.body = JSON.stringify(opts.body);
  }
  const res = await fetch(path, opts);
  if (res.status === 401) {
    localStorage.removeItem('hbToken');
    location.href = '/login';
    throw new Error('未登录');
  }
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.error || '请求失败');
  return data;
}

function setStatus(el, text, kind) {
  if (!el) return;
  el.textContent = text;
  el.className = 'status' + (kind ? ' ' + kind : '');
}

/* ---------------- books ---------------- */

function renderBooks() {
  const box = $('#clientBooks');
  box.innerHTML = '';
  if (!state.projects.length) {
    box.innerHTML = '<p class="hint">还没有绘本分享给你。</p>';
    return;
  }
  state.projects.forEach((p) => {
    const item = document.createElement('button');
    item.className = 'book-item' + (p.id === state.projectId ? ' active' : '');
    item.innerHTML = `<span class="book-name">${esc(p.name)}</span>
      <span class="book-date">${esc(p.updated_at || p.created_at || '')}</span>`;
    item.addEventListener('click', () => openProject(p.id));
    box.appendChild(item);
  });
}

async function loadProjects() {
  const data = await api('/api/client/projects');
  state.projects = data.projects || [];
  renderBooks();
  if (!state.projectId && state.projects.length) {
    await openProject(state.projects[0].id);
  } else if (!state.projects.length) {
    $('#clientSheet').hidden = true;
    $('#clientEmpty').hidden = false;
  }
}

async function openProject(id) {
  state.projectId = id;
  renderBooks();
  try {
    const data = await api(`/api/client/projects/${id}/sheet`);
    state.shotboard = data.shotboard || { images: [], rows: [] };
    state.cols = data.shot_cols || 3;
    if (Array.isArray(data.shot_fields) && data.shot_fields.length) {
      state.fields = data.shot_fields;
    }
    // The columns of the script decide what the cards show.
    if (Array.isArray(data.fields) && data.fields.length) {
      state.columns = data.fields;
    }
    $('#clientBookName').textContent = (data.project && data.project.name) || '绘本';
    $('#clientEmpty').hidden = true;
    $('#clientSheet').hidden = false;
    renderGrid();
    setStatus($('#clientStatus'), '');
  } catch (e) {
    setStatus($('#clientStatus'), e.message, 'err');
  }
}

/* ---------------- the nine-grid ---------------- */

function rowImages(i) {
  const list = state.shotboard.images[i];
  if (!list) return [];
  return Array.isArray(list) ? list : [list];
}

function shotUrl(file) {
  if (!file) return '';
  if (file.startsWith('/') || file.startsWith('http')) return file;
  const prefix = state.projectId
    ? '/files/generated/' + encodeURIComponent(state.projectId) + '/'
    : '/files/generated/';
  return prefix + encodeURIComponent(file);
}

function renderGrid() {
  const grid = $('#clientGrid');
  grid.innerHTML = '';
  const rows = state.shotboard.rows || [];
  const images = state.shotboard.images || [];
  const n = Math.max(rows.length, images.length);
  grid.style.gridTemplateColumns = `repeat(${state.cols}, minmax(0, 1fr))`;
  $('#clientShotCount').textContent = n ? `${n} 镜` : '';

  if (!n) {
    grid.innerHTML = '<p class="empty">这本绘本还没有分镜表。</p>';
    return;
  }

  const fields = bookFields().filter((f) => state.fields.includes(f.key));

  for (let i = 0; i < n; i++) {
    const row = rows[i] || {};
    const card = document.createElement('div');
    card.className = 'g-card';

    const figure = document.createElement('div');
    figure.className = 'g-figure';
    const files = rowImages(i);
    if (files.length) {
      const pics = document.createElement('div');
      pics.className = 'g-pics';
      files.forEach((file, j) => {
        const one = document.createElement('div');
        one.className = 'g-pic';
        one.innerHTML = `<img src="${esc(shotUrl(file))}" loading="lazy" alt="镜头 ${i + 1}-${j + 1}">`;
        one.querySelector('img').addEventListener('click', () => {
          const viewUrl = state.projectId
            ? '/view/generated/' + encodeURIComponent(state.projectId) + '/'
              + encodeURIComponent(file)
            : '/view/generated/' + encodeURIComponent(file);
          window.open(viewUrl, '_blank');
        });
        pics.appendChild(one);
      });
      figure.appendChild(pics);
    } else {
      figure.innerHTML = '<div class="g-empty">无画面</div>';
    }
    figure.insertAdjacentHTML('beforeend', `<span class="g-no">${esc(row.no || String(i + 1))}</span>`);
    card.appendChild(figure);

    const body = document.createElement('div');
    body.className = 'g-body';
    fields.forEach((f) => {
      const wrap = document.createElement('div');
      wrap.className = 'g-field';
      const label = document.createElement('div');
      label.className = 'g-label ' + f.cls;
      label.textContent = f.label;
      wrap.appendChild(label);

      const val = (row[f.key] || '').trim();
      const text = document.createElement('div');
      text.className = 'g-text' + (!val || val === '无' ? ' dim' : '');
      text.textContent = val || '（空）';
      text.title = '点击编辑';
      text.style.cursor = 'text';

      const ta = document.createElement('textarea');
      ta.className = 'g-textarea';
      ta.dataset.field = f.key;
      ta.dataset.row = String(i);
      ta.value = val;
      ta.hidden = true;

      text.addEventListener('click', () => {
        text.hidden = true;
        ta.hidden = false;
        ta.focus();
        ta.setSelectionRange(ta.value.length, ta.value.length);
      });
      ta.addEventListener('blur', () => {
        const now = ta.value.trim();
        text.textContent = now || '（空）';
        text.classList.toggle('dim', !now || now === '无');
        // Keep the value in the model right away.
        if (!state.shotboard.rows[i]) state.shotboard.rows[i] = {};
        state.shotboard.rows[i][f.key] = now;
        ta.hidden = true;
        text.hidden = false;
      });
      ta.addEventListener('keydown', (e) => {
        if (e.key === 'Escape') ta.blur();
        e.stopPropagation();
      });

      wrap.appendChild(text);
      wrap.appendChild(ta);
      body.appendChild(wrap);
    });

    const foot = document.createElement('div');
    foot.className = 'g-foot';
    foot.innerHTML = `<span class="g-hint">第 ${i + 1} / ${n} 镜</span>`;
    body.appendChild(foot);
    card.appendChild(body);
    grid.appendChild(card);
  }
}

/* ---------------- save ---------------- */

async function saveSheet() {
  if (!state.projectId) return;
  setStatus($('#clientStatus'), '保存中…');
  try {
    // Only the text is sent back: the pictures belong to the admin.
    const rows = (state.shotboard.rows || []).map((row) => {
      const out = {};
      Object.keys(row).forEach((k) => {
        if (k === 'images' || k === 'no') return;
        out[k] = row[k];
      });
      return out;
    });
    await api(`/api/client/projects/${state.projectId}/sheet`, {
      method: 'PUT',
      body: { shotboard: { rows } },
    });
    setStatus($('#clientStatus'), '已保存', 'ok');
  } catch (e) {
    setStatus($('#clientStatus'), e.message, 'err');
  }
}

/* ---------------- boot ---------------- */

$('#clientSave').addEventListener('click', saveSheet);
$('#clientRefresh').addEventListener('click', () => loadProjects());
$('#clientLogout').addEventListener('click', async () => {
  try { await api('/api/auth/logout', { method: 'POST' }); } catch (e) { /* ignore */ }
  localStorage.removeItem('hbToken');
  location.href = '/login';
});

(async () => {
  try {
    const me = await api('/api/auth/me');
    if (!me.user) { location.href = '/login'; return; }
    state.user = me.user;
    $('#clientWho').textContent =
      `${me.user.username} · ${me.user.role === 'admin' ? '管理员' : '前台账号'}`;
    await loadProjects();
  } catch (e) {
    setStatus($('#clientStatus'), e.message, 'err');
  }
})();
