/* Left sidebar: the book list, the accounts and the sharing.

   Everything in here works on the "projects" (绘本) and "users" APIs.
   Switching books reloads the page with the new project id, so the whole
   five-step workspace is rebuilt from that book's own session.
*/

const $s = (sel) => document.querySelector(sel);

function escSide(s) {
  return String(s == null ? '' : s).replace(/[&<>"']/g, (c) => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
  }[c]));
}

/* ---------------- book list ---------------- */

function renderBooks() {
  const box = $('#bookList');
  if (!box) return;
  box.innerHTML = '';
  if (!state.projects.length) {
    box.innerHTML = '<p class="hint small">还没有绘本</p>';
    return;
  }
  state.projects.forEach((p) => {
    const row = document.createElement('div');
    row.className = 'book-row' + (p.id === state.projectId ? ' active' : '');

    const name = document.createElement('button');
    name.className = 'book-name';
    name.textContent = p.name;
    name.title = '打开这本绘本';
    name.addEventListener('click', () => switchProject(p.id));

    const edit = document.createElement('button');
    edit.className = 'row-btn';
    edit.textContent = '✎';
    edit.title = '重命名';
    edit.addEventListener('click', () => renameProject(p));

    const del = document.createElement('button');
    del.className = 'row-btn danger';
    del.textContent = '🗑';
    del.title = '删除这本绘本';
    del.addEventListener('click', () => deleteProject(p));

    row.appendChild(name);
    row.appendChild(edit);
    row.appendChild(del);
    box.appendChild(row);
  });
}

async function loadProjects() {
  const data = await api('/api/projects');
  state.projects = data.projects || [];
  if (!state.projectId && state.projects.length) {
    state.projectId = state.projects[0].id;
  }
  if (state.projectId) {
    const cur = state.projects.find((p) => p.id === state.projectId);
    state.projectName = cur ? cur.name : '';
  }
  renderBooks();
  await loadShares();
  await loadConversations();
  await loadHtmlSharePages();
}

function switchProject(id) {
  if (id === state.projectId) return;
  saveSessionNow();
  location.href = '/?project=' + encodeURIComponent(id);
}

async function renameProject(p) {
  const name = prompt('新的绘本名称：', p.name);
  if (name === null) return;
  if (!name.trim()) return;
  const res = await api(`/api/projects/${p.id}/rename`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ name: name.trim() }),
  });
  p.name = res.project.name;
  if (p.id === state.projectId) state.projectName = p.name;
  renderBooks();
}

async function deleteProject(p) {
  if (!confirm(`确定删除绘本「${p.name}」吗？\n这本书的分镜脚本和分镜表会一起删掉，无法恢复。`)) {
    return;
  }
  await api(`/api/projects/${p.id}`, { method: 'DELETE' });
  state.projects = state.projects.filter((x) => x.id !== p.id);
  if (p.id === state.projectId) {
    if (state.projects.length) {
      location.href = '/?project=' + encodeURIComponent(state.projects[0].id);
    } else {
      location.reload();
    }
    return;
  }
  renderBooks();
}

/* ---------------- accounts ---------------- */

const ROLE_LABEL = { admin: '管理员', client: '前台' };

function renderUsers() {
  const box = $('#userList');
  if (!box) return;
  box.innerHTML = '';
  if (!state.users.length) {
    box.innerHTML = '<p class="hint small">还没有账号</p>';
    return;
  }
  state.users.forEach((u) => {
    const row = document.createElement('div');
    row.className = 'user-row';

    const name = document.createElement('span');
    name.className = 'user-name';
    name.textContent = u.username;

    const role = document.createElement('select');
    role.className = 'mini-select';
    role.innerHTML = `
      <option value="admin">管理员</option>
      <option value="client">前台</option>`;
    role.value = u.role;
    role.addEventListener('change', async () => {
      try {
        await api(`/api/auth/users/${u.id}/role`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ role: role.value }),
        });
        u.role = role.value;
        renderUsers();
      } catch (e) {
        alert('修改权限失败：' + e.message);
        role.value = u.role;
      }
    });

    const pass = document.createElement('button');
    pass.className = 'row-btn';
    pass.textContent = '🔑';
    pass.title = '修改密码';
    pass.addEventListener('click', () => openPassModal(u));

    const del = document.createElement('button');
    del.className = 'row-btn danger';
    del.textContent = '🗑';
    del.title = '删除账号';
    del.addEventListener('click', async () => {
      if (!confirm(`确定删除账号「${u.username}」吗？`)) return;
      try {
        await api(`/api/auth/users/${u.id}`, { method: 'DELETE' });
        state.users = state.users.filter((x) => x.id !== u.id);
        renderUsers();
        loadShares();
      } catch (e) {
        alert('删除失败：' + e.message);
      }
    });

    row.appendChild(name);
    row.appendChild(role);
    row.appendChild(pass);
    row.appendChild(del);
    box.appendChild(row);
  });
}

async function loadUsers() {
  try {
    const data = await api('/api/auth/users');
    state.users = data.users || [];
    renderUsers();
  } catch (e) {
    // Not an admin: the panel stays empty.
    state.users = [];
    renderUsers();
  }
}

/* ---------------- sharing ---------------- */

function renderShares() {
  const box = $('#shareList');
  if (!box) return;
  box.innerHTML = '';
  if (!state.shares.length) {
    box.innerHTML = '<p class="hint small">还没有分享给任何人</p>';
  } else {
    state.shares.forEach((s) => {
      const row = document.createElement('div');
      row.className = 'share-row';
      row.innerHTML = `<span class="user-name">${escSide(s.username)}</span>
        <span class="badge">${escSide(ROLE_LABEL[s.role] || s.role)}</span>`;
      const del = document.createElement('button');
      del.className = 'row-btn danger';
      del.textContent = '×';
      del.title = '取消分享';
      del.addEventListener('click', async () => {
        await api(`/api/projects/${state.projectId}/shares/${s.user_id}`,
          { method: 'DELETE' });
        loadShares();
      });
      row.appendChild(del);
      box.appendChild(row);
    });
  }
  const add = document.createElement('button');
  add.className = 'side-share-btn';
  add.textContent = '＋ 发给账号';
  add.addEventListener('click', openShareModal);
  box.appendChild(add);
}

async function loadShares() {
  if (!state.projectId) return;
  try {
    const data = await api(`/api/projects/${state.projectId}/shares`);
    state.shares = data.shares || [];
    renderShares();
  } catch (e) {
    state.shares = [];
    renderShares();
  }
}

function openShareModal() {
  const box = $('#shareUserList');
  box.innerHTML = '';
  const shared = new Set(state.shares.map((s) => s.user_id));
  if (!state.users.length) {
    box.innerHTML = '<p class="hint">还没有账号，请先添加。</p>';
  }
  state.users.forEach((u) => {
    const label = document.createElement('label');
    label.className = 'share-option';
    const cb = document.createElement('input');
    cb.type = 'checkbox';
    cb.value = u.id;
    cb.checked = shared.has(u.id);
    cb.disabled = shared.has(u.id);
    const span = document.createElement('span');
    span.textContent = `${u.username}（${ROLE_LABEL[u.role] || u.role}）`;
    label.appendChild(cb);
    label.appendChild(span);
    box.appendChild(label);
  });
  $('#shareCurrent').textContent = state.projectName
    ? `当前绘本：${state.projectName}` : '';
  openModal('#shareModal');
}

/* ---------------- HTML share pages ---------------- */

/* Make a shareable HTML page out of the storyboards of some books.

   The page is a single file with the pictures inside it, so it can be
   sent to anybody: a link to it, and the file itself to download. */

async function loadHtmlSharePages() {
  const box = $('#htmlShareList');
  if (!box) return;
  let pages = [];
  try {
    const data = await api('/api/share-pages');
    pages = data.pages || [];
  } catch (e) {
    pages = [];
  }
  state.htmlSharePages = pages;
  box.innerHTML = '';
  if (!pages.length) {
    box.innerHTML = '<p class="hint small">还没有生成过分享页</p>';
  } else {
    pages.forEach((p) => {
      const row = document.createElement('div');
      row.className = 'share-row';
      const link = document.createElement('a');
      link.className = 'user-name';
      link.href = p.url;
      link.target = '_blank';
      link.textContent = p.title || p.id;
      link.title = p.url;
      const del = document.createElement('button');
      del.className = 'row-btn danger';
      del.textContent = '×';
      del.title = '删除这个分享页';
      del.addEventListener('click', async () => {
        if (!confirm(`确定删除分享页「${p.title || p.id}」吗？`)) return;
        try {
          await api(`/api/share-pages/${p.id}`, { method: 'DELETE' });
        } catch (e) {
          alert('删除失败：' + e.message);
        }
        loadHtmlSharePages();
      });
      row.appendChild(link);
      row.appendChild(del);
      box.appendChild(row);
    });
  }
  renderHtmlSharePageList();
}

function renderHtmlSharePageList() {
  const box = $('#htmlSharePageList');
  if (!box) return;
  const pages = state.htmlSharePages || [];
  box.innerHTML = '';
  if (!pages.length) {
    box.innerHTML = '<p class="hint small">还没有生成过分享页</p>';
    return;
  }
  pages.forEach((p) => {
    const row = document.createElement('div');
    row.className = 'html-share-page';
    const head = document.createElement('div');
    head.className = 'html-share-page-head';
    head.innerHTML = `<strong>${escSide(p.title || p.id)}</strong>
      <span class="count">${escSide(p.created_at || '')}</span>`;
    const actions = document.createElement('div');
    actions.className = 'html-share-page-actions';

    const copy = document.createElement('button');
    copy.className = 'ghost mini';
    copy.textContent = '复制链接';
    copy.addEventListener('click', async () => {
      const url = location.origin + p.url;
      try {
        await navigator.clipboard.writeText(url);
      } catch (e) {
        window.prompt('复制这个链接：', url);
      }
      copy.textContent = '已复制';
      setTimeout(() => { copy.textContent = '复制链接'; }, 1500);
    });

    const open = document.createElement('a');
    open.className = 'ghost mini';
    open.href = p.url;
    open.target = '_blank';
    open.textContent = '打开';

    const dl = document.createElement('a');
    dl.className = 'ghost mini';
    dl.href = p.download;
    dl.textContent = '下载 HTML';

    const del = document.createElement('button');
    del.className = 'link danger';
    del.textContent = '删除';
    del.addEventListener('click', async () => {
      if (!confirm(`确定删除分享页「${p.title || p.id}」吗？`)) return;
      try {
        await api(`/api/share-pages/${p.id}`, { method: 'DELETE' });
      } catch (e) {
        alert('删除失败：' + e.message);
      }
      loadHtmlSharePages();
    });

    actions.appendChild(copy);
    actions.appendChild(open);
    actions.appendChild(dl);
    actions.appendChild(del);
    row.appendChild(head);
    row.appendChild(actions);
    box.appendChild(row);
  });
}

function openHtmlShareModal() {
  const box = $('#htmlShareProjectList');
  box.innerHTML = '';
  if (!state.projects.length) {
    box.innerHTML = '<p class="hint">还没有绘本。</p>';
  }
  state.projects.forEach((p) => {
    const label = document.createElement('label');
    label.className = 'share-option';
    const cb = document.createElement('input');
    cb.type = 'checkbox';
    cb.value = p.id;
    const span = document.createElement('span');
    span.textContent = p.name;
    label.appendChild(cb);
    label.appendChild(span);
    box.appendChild(label);
  });
  $('#htmlShareTitle').value = '';
  $('#htmlShareStatus').textContent = '';
  loadHtmlSharePages();
  openModal('#htmlShareModal');
}

/* ---------------- conversations ---------------- */

/* The conversation log of the open book.  The sidebar only shows the
   list (title + a short preview); the full messages are fetched when a
   conversation is opened. */

function renderConversations() {
  const box = $('#convList');
  if (!box) return;
  box.innerHTML = '';
  if (!state.conversations.length) {
    box.innerHTML = '<p class="hint small">还没有对话记录</p>';
    return;
  }
  state.conversations.forEach((c) => {
    const row = document.createElement('div');
    row.className = 'conv-row' + (c.id === state.convId ? ' active' : '');

    const open = document.createElement('button');
    open.className = 'conv-name';
    open.title = c.preview || '打开这条对话';
    open.innerHTML = `<span class="conv-title">${escSide(c.title)}</span>
      <span class="conv-preview">${escSide(c.preview || '（空）')}</span>`;
    open.addEventListener('click', () => openConversation(c.id));

    const count = document.createElement('span');
    count.className = 'conv-count';
    count.textContent = c.count || 0;
    count.title = `${c.count || 0} 条消息`;

    const rename = document.createElement('button');
    rename.className = 'row-btn';
    rename.textContent = '✎';
    rename.title = '重命名';
    rename.addEventListener('click', (e) => {
      e.stopPropagation();
      renameConversation(c);
    });

    const del = document.createElement('button');
    del.className = 'row-btn danger';
    del.textContent = '🗑';
    del.title = '删除这条对话';
    del.addEventListener('click', (e) => {
      e.stopPropagation();
      deleteConversation(c);
    });

    row.appendChild(open);
    row.appendChild(count);
    row.appendChild(rename);
    row.appendChild(del);
    box.appendChild(row);
  });
}

async function loadConversations() {
  if (!state.projectId) return;
  try {
    const data = await api(`/api/projects/${state.projectId}/conversations`);
    state.conversations = data.conversations || [];
  } catch (e) {
    state.conversations = [];
  }
  renderConversations();
}

async function createConversation(title) {
  if (!state.projectId) return null;
  const res = await api(`/api/projects/${state.projectId}/conversations`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ title: title || '新的对话' }),
  });
  await loadConversations();
  if (res.conversation) {
    state.convId = res.conversation.id;
    state.convMessages = res.conversation.messages || [];
    renderConversations();
    renderConversationPanel();
  }
  return res.conversation;
}

async function openConversation(id) {
  state.convId = id;
  renderConversations();
  try {
    const data = await api(
      `/api/projects/${state.projectId}/conversations/${id}`);
    state.convMessages = (data.conversation || {}).messages || [];
  } catch (e) {
    state.convMessages = [];
  }
  renderConversationPanel();
}

async function renameConversation(c) {
  const title = prompt('新的对话名称：', c.title);
  if (title === null) return;
  if (!title.trim()) return;
  await api(`/api/projects/${state.projectId}/conversations/${c.id}/rename`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ title: title.trim() }),
  });
  await loadConversations();
}

async function deleteConversation(c) {
  if (!confirm(`确定删除对话「${c.title}」吗？\n里面的 ${c.count || 0} 条消息会一起删掉。`)) {
    return;
  }
  await api(`/api/projects/${state.projectId}/conversations/${c.id}`,
    { method: 'DELETE' });
  if (state.convId === c.id) {
    state.convId = '';
    state.convMessages = [];
    renderConversationPanel();
  }
  await loadConversations();
}

/* Add one line to the open conversation. */
async function addConversationMessage(text, role, kind, ref) {
  if (!state.convId || !state.projectId) return null;
  const res = await api(
    `/api/projects/${state.projectId}/conversations/${state.convId}/messages`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ role: role || 'user', text: text, kind: kind, ref: ref }),
    });
  state.convMessages = (res.conversation || {}).messages || [];
  renderConversationPanel();
  loadConversations();
  return res;
}

/* Write something down in the conversation log.

   The work itself (generating a video, changing a prompt) is written
   down, so the log shows what was done — not only what was typed. */
async function logToConversation(text, kind, ref) {
  if (!state.projectId || !state.convId) return null;
  try {
    return await addConversationMessage(text, 'assistant', kind, ref);
  } catch (e) {
    // The log is a side note: a failure here must not break the work.
    console.error('写入对话记录失败', e);
    return null;
  }
}

/* The panel with the messages of the open conversation. */
function renderConversationPanel() {
  const box = $('#convPanel');
  if (!box) return;
  if (!state.convId) {
    box.innerHTML = '<p class="hint small">选一条对话，或者新建一条。</p>';
    return;
  }
  const msgs = state.convMessages || [];
  if (!msgs.length) {
    box.innerHTML = '<p class="hint small">这条对话还是空的。</p>';
    return;
  }
  box.innerHTML = msgs.map((m) => {
    const cls = m.role === 'assistant' ? 'assistant' : 'user';
    const kind = m.kind ? `<span class="conv-kind">${escSide(KIND_LABEL[m.kind] || m.kind)}</span>` : '';
    return `<div class="conv-msg ${cls}">
      <div class="conv-msg-head"><span class="conv-who">${escSide(MSG_ROLE_LABEL[m.role] || m.role)}</span>${kind}<span class="conv-at">${escSide(m.at || '')}</span></div>
      <div class="conv-text">${escSide(m.text || '')}</div>
    </div>`;
  }).join('');
  box.scrollTop = box.scrollHeight;
}

/* Labels for the kinds of an entry. */
const KIND_LABEL = {
  note: '笔记', video: '视频', image: '图片', script: '脚本', shot: '分镜',
};

/* Labels for who wrote a message. */
const MSG_ROLE_LABEL = { user: '我', assistant: '助手', system: '系统' };

/* ---------------- modals ---------------- */

function openModal(sel) {
  const el = $(sel);
  if (el) el.classList.add('open');
}
function closeModal(sel) {
  const el = $(sel);
  if (el) el.classList.remove('open');
}

function openPassModal(u) {
  $('#passUserName').value = u.username;
  $('#passValue').value = '';
  $('#passModal').dataset.userId = u.id;
  openModal('#passModal');
}

/* ---------------- wiring ---------------- */

function initSidebar() {
  const addBook = $('#addBookBtn');
  if (addBook) {
    addBook.addEventListener('click', () => {
      $('#bookName').value = '';
      openModal('#bookModal');
    });
  }
  const bookCreate = $('#bookCreate');
  if (bookCreate) {
    bookCreate.addEventListener('click', async () => {
      const name = $('#bookName').value.trim();
      if (!name) { $('#bookName').focus(); return; }
      try {
        const res = await api('/api/projects', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ name }),
        });
        closeModal('#bookModal');
        location.href = '/?project=' + encodeURIComponent(res.project.id);
      } catch (e) {
        alert('创建失败：' + e.message);
      }
    });
  }
  const bookClose = $('#bookModalClose');
  if (bookClose) bookClose.addEventListener('click', () => closeModal('#bookModal'));

  const addUser = $('#addUserBtn');
  if (addUser) {
    addUser.addEventListener('click', () => {
      $('#userName').value = '';
      $('#userPass').value = '';
      $('#userRole').value = 'client';
      openModal('#userModal');
    });
  }
  const userCreate = $('#userCreate');
  if (userCreate) {
    userCreate.addEventListener('click', async () => {
      const username = $('#userName').value.trim();
      const password = $('#userPass').value;
      const role = $('#userRole').value;
      if (!username || !password) return;
      try {
        await api('/api/auth/users', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ username, password, role }),
        });
        closeModal('#userModal');
        await loadUsers();
        loadShares();
      } catch (e) {
        alert('创建失败：' + e.message);
      }
    });
  }
  const userClose = $('#userModalClose');
  if (userClose) userClose.addEventListener('click', () => closeModal('#userModal'));

  const shareClose = $('#shareModalClose');
  if (shareClose) shareClose.addEventListener('click', () => closeModal('#shareModal'));
  const shareConfirm = $('#shareConfirm');
  if (shareConfirm) {
    shareConfirm.addEventListener('click', async () => {
      const picked = Array.from(
        document.querySelectorAll('#shareUserList input:checked')
      ).map((i) => i.value);
      if (!picked.length) { alert('请先选择账号'); return; }
      try {
        for (const userId of picked) {
          await api(`/api/projects/${state.projectId}/shares`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ user_id: userId }),
          });
        }
        closeModal('#shareModal');
        await loadShares();
      } catch (e) {
        alert('分享失败：' + e.message);
      }
    });
  }

  const passClose = $('#passModalClose');
  if (passClose) passClose.addEventListener('click', () => closeModal('#passModal'));
  const passSave = $('#passSave');
  if (passSave) {
    passSave.addEventListener('click', async () => {
      const userId = $('#passModal').dataset.userId;
      const password = $('#passValue').value;
      if (!password) return;
      try {
        await api(`/api/auth/users/${userId}/password`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ password }),
        });
        closeModal('#passModal');
      } catch (e) {
        alert('修改失败：' + e.message);
      }
    });
  }

  const refreshShares = $('#refreshSharesBtn');
  if (refreshShares) {
    refreshShares.addEventListener('click', () => { loadUsers(); loadShares(); });
  }

  const openHtmlShare = $('#openHtmlShareBtn');
  if (openHtmlShare) {
    openHtmlShare.addEventListener('click', openHtmlShareModal);
  }
  const refreshHtmlShares = $('#refreshHtmlSharesBtn');
  if (refreshHtmlShares) {
    refreshHtmlShares.addEventListener('click', loadHtmlSharePages);
  }
  const htmlShareClose = $('#htmlShareModalClose');
  if (htmlShareClose) {
    htmlShareClose.addEventListener('click', () => closeModal('#htmlShareModal'));
  }
  const htmlShareCreate = $('#htmlShareCreate');
  if (htmlShareCreate) {
    htmlShareCreate.addEventListener('click', async () => {
      const picked = Array.from(
        document.querySelectorAll('#htmlShareProjectList input:checked')
      ).map((i) => i.value);
      if (!picked.length) { alert('请先选择至少一本绘本'); return; }
      const status = $('#htmlShareStatus');
      const btn = htmlShareCreate;
      btn.disabled = true;
      status.textContent = '正在生成…（图片较多，可能要等一会儿）';
      try {
        const res = await api('/api/share-pages', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            project_ids: picked,
            title: $('#htmlShareTitle').value.trim(),
          }),
        });
        const page = res.page || {};
        status.textContent = '已生成：' + (page.title || page.id);
        await loadHtmlSharePages();
      } catch (e) {
        status.textContent = '';
        alert('生成失败：' + e.message);
      } finally {
        btn.disabled = false;
      }
    });
  }

  const addConv = $('#addConvBtn');
  if (addConv) {
    addConv.addEventListener('click', async () => {
      const title = prompt('新对话的名称：', '新的对话');
      if (title === null) return;
      try {
        await createConversation(title.trim() || '新的对话');
      } catch (e) {
        alert('创建失败：' + e.message);
      }
    });
  }

  const convSend = $('#convSend');
  if (convSend) {
    convSend.addEventListener('click', async () => {
      const input = $('#convInput');
      if (!input) return;
      const text = input.value.trim();
      if (!text) return;
      if (!state.convId) {
        // No conversation open yet: start one and put the text in it.
        try {
          await createConversation('新的对话');
        } catch (e) {
          alert('创建失败：' + e.message);
          return;
        }
      }
      input.value = '';
      try {
        await addConversationMessage(text, 'user');
      } catch (e) {
        alert('保存失败：' + e.message);
      }
    });
  }

  const convInput = $('#convInput');
  if (convInput) {
    convInput.addEventListener('keydown', (e) => {
      if (e.key === 'Enter' && !e.shiftKey) {
        e.preventDefault();
        if (convSend) convSend.click();
      }
    });
  }

  const logout = $('#logoutBtn');
  if (logout) {
    logout.addEventListener('click', async () => {
      try { await api('/api/auth/logout', { method: 'POST' }); } catch (e) { /* ignore */ }
      localStorage.removeItem('hbToken');
      location.href = '/login';
    });
  }
}
