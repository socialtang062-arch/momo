/* 绘本 AI 创作平台 - frontend */

const $ = (sel) => document.querySelector(sel);
const $$ = (sel) => Array.from(document.querySelectorAll(sel));

/* The length of a video, in seconds.

   The video model makes a video of every whole second between these two
   numbers, so the user may type any length in that range. */
const VIDEO_DURATION_MIN = 4;
const VIDEO_DURATION_MAX = 15;
const DEFAULT_VIDEO_DURATION = 8;

/* How many reference videos one job may get (the model takes at most
   three, and they cannot be combined with first/last-frame pictures). */
const VIDEO_REF_MAX_COUNT = 3;

const state = {
  pages: [],
  generated: [],
  workspaces: [],  // dynamic workspaces for both panels 2 and 4
  wsSeq: 0,       // monotonically increasing id counter (unique per workspace)
  pickerTarget: null,
  pickerScope: null,   // workspace id
  pickerSelection: new Set(),
  downloadSelection: new Set(),  // files ticked for batch download
  downloadSelectAll: false,      // "select all" toggle for the results grid
  presets: [],
  shotboard: { images: [], rows: [] },   // section 5
  shotView: 'table',                     // 'table' | 'grid'
  shotCols: 3,                           // cards per row in the grid view
  pdfCols: 1,                            // shots per row in the downloaded PDF
  pdfRows: 1,                            // rows of shots per PDF page
  pngDpi: 150,                           // sharpness of the downloaded PNGs
  shotFields: [],                        // fields shown in the grid view
  shotColumns: [],                       // the columns the script has
  storyboard: '',                        // generated storyboard markdown
  sbPrompt: '',                          // the storyboard prompt the user typed
  sbRefs: [],                            // reference images for the storyboard script
  sbModel: '',                           // the script model the user picked
  sbThinking: 'disabled',                // how much the model thinks first
  sbMaxTokens: 32000,                    // the token budget for the script
  sbSource: 'pdf',                       // 'pdf' | 'stitch' for the script
  sbStitch: '',                          // the stitched picture the script uses
  stitchSelection: [],                   // the page files picked for stitching
  stitches: [],                          // the stitched pictures that were made
  // Which workspace tab is open, per panel.  A workspace that is not
  // remembered here is simply the first one of its panel.
  activeWs: { charsheet: '', frames: '', video: '' },
  sessionReady: false,                   // guards saving before load finished
  projects: [],                          // the books in the sidebar
  projectId: '',                         // the book that is open
  projectName: '',                       // its name
  users: [],                             // the accounts (admin only)
  shares: [],                            // the accounts the open book is shared with
  htmlSharePages: [],                    // the shareable HTML pages that were made
  conversations: [],                     // the conversation log of the open book
  convId: '',                            // the conversation that is open
  convMessages: [],                      // its messages
  me: null,                              // the logged-in account
  rev: 0,                                // revision of the loaded book
  // Section 4 quick setup: the PDF pages that get a workspace each.
  framesPages: [],                       // PDF page files chosen in step 1
  framesExtraRefs: [],                   // generated images added to every workspace
  videos: [],                            // the videos of section 6
  videoModel: 'seedance-2.0',            // the model that makes the videos
  videoDuration: DEFAULT_VIDEO_DURATION,  // default length of a video
  videoSize: '16:9',                     // default size of a video
  videoResolution: '480p',                // default resolution of a video
  videoGeneral: '',                      // the general prompt of every video
  videoExtraRefs: [],                    // images added to every video workspace
};

/* ---------------- session persistence ---------------- */

/* Save the project state to the server so a refresh does not lose anything. */
let saveTimer = null;

/* All the writes to one book go one after the other.
   Two requests that run at the same time would each raise the revision
   of the book, and the second one would be refused as a conflict — which
   made the page reload itself and threw the edit away. */
let writeChain = Promise.resolve();
function queueWrite(fn) {
  const next = writeChain.then(fn, fn);
  // Keep the chain alive even when one write fails.
  writeChain = next.then(() => {}, () => {});
  return next;
}

/* Save right away (used before switching books). */
function saveSessionNow() {
  clearTimeout(saveTimer);
  saveTimer = null;
  doSaveSession();
}

function saveSession() {
  if (!state.sessionReady) return;
  clearTimeout(saveTimer);
  saveTimer = setTimeout(doSaveSession, 400);
}

function doSaveSession() {
  if (!state.sessionReady) return Promise.resolve();
  return queueWrite(() => api('/api/session', {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      project_id: state.projectId,
      rev: state.rev,
      workspaces: state.workspaces.map((w) => ({
        id: w.id,
        kind: w.kind,
        name: w.name,
        refs: w.refs,
        results: w.results,
        size: w.size,
        mode: w.mode,
        count: w.count,
        promptText: w.promptText,
        generalText: w.generalText || '',
        pageRef: w.pageRef || '',
        duration: w.duration || 5,
        shotNo: w.shotNo || '',
        shotDuration: w.shotDuration || '',
        videoRefs: Array.isArray(w.videoRefs) ? w.videoRefs : [],
        frameRefs: Array.isArray(w.frameRefs) ? w.frameRefs : [],
      })),
      ws_seq: state.wsSeq,
      active_ws: state.activeWs || {},
      frames_pages: state.framesPages,
      frames_extra_refs: state.framesExtraRefs,
      storyboard: state.storyboard,
      sb_prompt: state.sbPrompt,
      sb_refs: state.sbRefs,
      sb_model: state.sbModel,
      sb_thinking: state.sbThinking,
      sb_max_tokens: state.sbMaxTokens,
      sb_source: state.sbSource,
      sb_stitch: state.sbStitch,
      stitch_selection: state.stitchSelection,
      stitches: state.stitches,
      shotboard: state.shotboard,
      shot_view: state.shotView,
      shot_cols: state.shotCols,
      shot_fields: state.shotFields,
      shot_columns: state.shotColumns,
      pdf_cols: state.pdfCols,
      pdf_rows: state.pdfRows,
      png_dpi: state.pngDpi,
      video_model: state.videoModel,
      video_duration: state.videoDuration,
      video_size: state.videoSize,
      video_resolution: state.videoResolution,
      video_general: state.videoGeneral,
      video_extra_refs: state.videoExtraRefs,
      shot_fields_schema: SHOT_FIELDS_SCHEMA,
    }),
  }).then((out) => {
    // The server bumps the revision on every write.
    if (out && typeof out.rev === 'number') state.rev = out.rev;
    if (!state.saveFailed) return;
    state.saveFailed = false;
    const el = $('#shotboardStatus');
    if (el && el.classList.contains('err')) {
      el.className = 'status ok';
      el.textContent = '已保存';
    }
  }).catch((err) => {
    // Tell the user the change was NOT saved — otherwise the text looks
    // edited but silently disappears on the next reload.
    state.saveFailed = true;
    const el = $('#shotboardStatus');
    if (el) {
      el.className = 'status err';
      if (err && err.status === 409) {
        // The server refused the save: the page is too old, or somebody
        // else changed this book in the meantime.  The page is NOT
        // reloaded on its own — that would throw away whatever the user
        // is typing right now.  The notice explains what happened.
        el.textContent = err.message ||
          '页面版本太旧，请刷新页面后再继续编辑（当前改动仍保留在页面上）';
      } else {
        el.textContent = '保存失败：连不上服务器，改动没有存下来（' +
          (err.message || '网络错误') + '）';
      }
    }
    console.error('saveSession failed', err);
  }));
}

/* ---------------- workspace model ---------------- */

/* A workspace belongs to one panel: 'charsheet' (section 2), 'frames'
   (section 4) or 'video' (section 6). */
function newWorkspace(kind, name) {
  // Number workspaces per panel so each list reads 1, 2, 3 ...
  const n = wsByKind(kind).length + 1;
  const names = {
    charsheet: `角色工作区 ${n}`,
    frames: `工作区 ${n}`,
    video: `镜头工作区 ${n}`,
  };
  return {
    id: kind.charAt(0) + 'ws' + (++state.wsSeq),
    kind: kind,                      // 'charsheet' | 'frames' | 'video'
    name: name || names[kind],
    refs: [],
    prompts: [],
    results: [],
    size: '16:9',
    // A character sheet always uses the whole text as one prompt; only a
    // frame workspace can still generate one picture per line.
    mode: kind === 'charsheet' ? 'single' : 'multi',
    count: 1,                        // images per prompt (charsheet only)
    promptText: '',
    generalText: '',                 // the general prompt of a video
    pageRef: '',                     // the PDF page this workspace belongs to
    duration: DEFAULT_VIDEO_DURATION,     // video length in seconds
    shotNo: '',                      // the shot this video belongs to
    shotDuration: '',                // the length of the shot, as written
    // The reference videos of a video workspace: what is uploaded by
    // hand and the video of the previous shot.
    videoRefs: [],
    // The first frame (首帧) and the last frame (尾帧) of a video.
    // Every entry is {role: 'first_frame' | 'last_frame', file, url}.
    frameRefs: [],
  };
}

function wsById(id) {
  return state.workspaces.find((w) => w.id === id);
}

function wsByKind(kind) {
  return state.workspaces.filter((w) => w.kind === kind);
}

/* ---------------- utilities ---------------- */

function esc(s) {
  return String(s == null ? '' : s).replace(/[&<>"']/g, (c) => (
    { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]
  ));
}

async function api(url, options = {}) {
  const opts = Object.assign({}, options);
  opts.headers = Object.assign({}, options.headers || {});
  const token = localStorage.getItem('hbToken');
  if (token) opts.headers['Authorization'] = 'Bearer ' + token;

  // Every read about "the current book" carries the project id, so two
  // books never see each other's data.
  const method = (opts.method || 'GET').toUpperCase();
  if (method === 'GET' && state.projectId && url.startsWith('/api/')
      && !url.includes('project')) {
    url += (url.includes('?') ? '&' : '?') + 'project='
      + encodeURIComponent(state.projectId);
  }

  const res = await fetch(url, opts);
  const ct = res.headers.get('content-type') || '';
  let body = null;
  if (ct.includes('application/json')) body = await res.json();
  else body = await res.text();
  // Every write on the server bumps the revision of the book.  When the
  // answer carries the new number, the page takes it over — otherwise it
  // would keep sending an old revision and its next save would be refused
  // as a conflict, which reloads the page and throws the edit away.
  // Only a *newer* number is taken: two requests may be on their way at
  // the same time, and the older answer may arrive last.  Taking it
  // would move the revision backwards and cause the next save to fail.
  if (body && typeof body.rev === 'number' && body.rev > 0
      && body.rev > (state.rev || 0)) {
    state.rev = body.rev;
  }
  if (!res.ok) {
    // FastAPI errors come back as {"detail": "..."}; our own as {"error": "..."}.
    const msg = (body && (body.error || body.detail)) || `HTTP ${res.status}`;
    const err = new Error(typeof msg === 'string' ? msg : JSON.stringify(msg));
    err.status = res.status;
    if (res.status === 401 && !url.startsWith('/api/auth/')) {
      // The session expired: send the user to the sign-in page.
      localStorage.removeItem('hbToken');
      location.href = '/login';
    }
    throw err;
  }
  return body;
}

function setStatus(el, msg, kind) {
  if (!el) return;
  el.className = 'status' + (kind ? ' ' + kind : '');
  el.innerHTML = kind === 'busy' ? `<span class="spinner"></span>${esc(msg)}` : esc(msg);
}

function busy(btn, on, label) {
  if (!btn) return;
  btn.disabled = on;
  if (on) {
    btn.dataset.label = btn.textContent;
    btn.innerHTML = `<span class="spinner"></span>${esc(label || '处理中…')}`;
  } else if (btn.dataset.label) {
    btn.textContent = btn.dataset.label;
  }
}

/* ---------------- tabs ---------------- */

const TAB_NAMES = ['pdf', 'charsheet', 'storyboard', 'frames', 'shotboard', 'video'];

function showTab(name) {
  $$('.panel').forEach((p) => p.classList.toggle('active', p.id === 'panel-' + name));
  $$('.step').forEach((s) => s.classList.toggle('active', s.dataset.tab === name));
  if (location.hash.slice(1) !== name) {
    history.replaceState(null, '', '#' + name);
  }
}
$$('.step').forEach((s) => s.addEventListener('click', () => showTab(s.dataset.tab)));
window.addEventListener('hashchange', () => {
  const name = location.hash.slice(1);
  if (TAB_NAMES.includes(name)) showTab(name);
});

/* ---------------- config ---------------- */

async function loadConfig() {
  try {
    const c = await api('/api/config');
    $('#configLine').textContent =
      `图像模型 ${c.image_model} · 分镜脚本模型 ${c.storyboard_model} · 文本模型 ${c.text_model} · 代理 ${c.proxy || '直连'}`;
    if (!c.has_text_key) {
      $('#configLine').textContent += ' · ⚠ 未配置 DEEPSEEK_API_KEY';
    }
  } catch (e) {
    $('#configLine').textContent = '无法连接后端：' + e.message;
  }
}

/* ---------------- 1. PDF ---------------- */

/* The shape of a PDF page, written as it goes into the style.

   The pages of a book are not all the same — the cover is often
   upright and the pages inside are wide.  The real shape is used, so
   the whole page shows and nothing is cut off. */
function pageRatio(p) {
  const w = Number(p && p.width) || 1;
  const h = Number(p && p.height) || 1;
  if (!w || !h) return '3 / 4';
  return `${w} / ${h}`;
}

/* The small "🔍" button that opens a picture big, so it can be looked
   at closely.  It sits on every picture card of the app.

   The click is handled by one listener on the document, so the button
   can be written straight into the HTML of a grid. */
function zoomButtonHtml(url, name) {
  return `<button class="zoom" title="放大预览"
    data-zoom-url="${esc(url || '')}" data-zoom-name="${esc(name || '')}">🔍</button>`;
}

/* The same button, as a real element (for grids built in code). */
function zoomButton(url, name) {
  const el = document.createElement('span');
  el.innerHTML = zoomButtonHtml(url, name);
  return el.firstElementChild;
}

/* The click is caught while it travels DOWN the page, so it runs before
   the card's own click handler — otherwise picking or deleting would
   happen as well when the user only wants to look at the picture. */
document.addEventListener('click', (e) => {
  const btn = e.target.closest('[data-zoom-url]');
  if (!btn) return;
  e.stopPropagation();
  e.preventDefault();
  const url = btn.dataset.zoomUrl;
  if (url) viewerOpen(url, btn.dataset.zoomName || '');
}, true);

function renderPages() {
  const grid = $('#pageGrid');
  grid.innerHTML = '';
  $('#pageCount').textContent = state.pages.length ? `${state.pages.length} 页` : '';
  $('#rerenderBtn').disabled = !state.pages.length;
  const clear = $('#clearPagesBtn');
  if (clear) clear.disabled = !state.pages.length;
  state.pages.forEach((p) => {
    const el = document.createElement('div');
    // The page is shown in its own shape — a picture that is squashed
    // into a fixed frame is cut off, and a PDF page that is cut off
    // does not look like the book any more.
    el.className = 'item page-item';
    el.innerHTML = `<img src="${esc(p.url)}" loading="lazy"
        style="aspect-ratio:${pageRatio(p)}">
      <span class="tag">P${p.index}</span>
      <span class="pick">✓</span>
      <button class="cut" title="裁剪这一页">裁剪</button>
      <button class="split" title="把这一页切成几份">切分</button>
      <button class="del" title="删除这一页">删除</button>`;
    el.addEventListener('click', () => openPicker('pages', new Set([p.file])));
    // The buttons sit on top of the page, so they must not also open the
    // picker.
    el.querySelector('.del').addEventListener('click', async (e) => {
      e.stopPropagation();
      await deletePage(p.file);
    });
    el.querySelector('.cut').addEventListener('click', (e) => {
      e.stopPropagation();
      openCropDialog(p);
    });
    el.querySelector('.split').addEventListener('click', (e) => {
      e.stopPropagation();
      openSplitDialog(p);
    });
    // The picture can be opened big, to look at it closely.
    el.appendChild(zoomButton(p.url, `P${p.index}`));
    grid.appendChild(el);
  });
}

/* ---------------- custom crop ---------------- */

/* The dialog that cuts a page by hand: the user drags a box over the
   picture, and only that part is kept.

   The box is kept in the picture's own scale (0..1), so it stays right
   whatever size the picture is shown at. */
let cropTarget = null;
let cropBox = null;          // {left, top, right, bottom} in 0..1
let cropDrag = null;         // what the mouse is doing right now

function openCropDialog(page) {
  cropTarget = page;
  cropBox = null;
  $('#cropName').textContent = page.file;
  const img = $('#cropImage');
  // The picture must be loaded before the box can be put on it, so the
  // old picture is not shown under the new one.
  img.onload = () => {
    cropBox = { left: 0.05, top: 0.05, right: 0.95, bottom: 0.95 };
    drawCropBox();
    cropSize();
  };
  img.src = page.url;
  $('#cropSel').classList.remove('on');
  $('#cropModal').classList.add('open');
}

/* Put the box on the picture. */
function drawCropBox() {
  const sel = $('#cropSel');
  if (!cropBox) { sel.classList.remove('on'); return; }
  const img = $('#cropImage');
  const w = img.clientWidth;
  const h = img.clientHeight;
  if (!w || !h) return;
  sel.style.left = `${cropBox.left * w}px`;
  sel.style.top = `${cropBox.top * h}px`;
  sel.style.width = `${(cropBox.right - cropBox.left) * w}px`;
  sel.style.height = `${(cropBox.bottom - cropBox.top) * h}px`;
  sel.classList.add('on');
}

/* The size of the box in pixels, shown next to the picture. */
function cropSize() {
  const img = $('#cropImage');
  const info = $('#cropInfo');
  if (!cropBox || !img.naturalWidth) {
    if (info) info.textContent = '拖动框选区域';
    return;
  }
  const w = Math.round((cropBox.right - cropBox.left) * img.naturalWidth);
  const h = Math.round((cropBox.bottom - cropBox.top) * img.naturalHeight);
  if (info) info.textContent = `选区 ${w} × ${h} 像素`;
  $('#cropW').value = w;
  $('#cropH').value = h;
}

/* Where the mouse is, as a part of the picture (0..1). */
function cropPoint(e) {
  const img = $('#cropImage');
  const r = img.getBoundingClientRect();
  return {
    x: Math.max(0, Math.min(1, (e.clientX - r.left) / (r.width || 1))),
    y: Math.max(0, Math.min(1, (e.clientY - r.top) / (r.height || 1))),
  };
}

/* The mouse goes down: a new box is started, or a corner is grabbed. */
$('#cropStage').addEventListener('mousedown', (e) => {
  if (!cropTarget) return;
  const handle = e.target.closest('.crop-h');
  const p = cropPoint(e);
  if (handle) {
    // A corner: the box grows from the other corner.
    cropDrag = { mode: 'corner', handle: handle.className.split(' ')[1] };
  } else if (e.target.id === 'cropSel' || e.target.closest('#cropSel')) {
    // The middle of the box: the whole box is moved.
    cropDrag = { mode: 'move', dx: p.x - cropBox.left, dy: p.y - cropBox.top };
  } else {
    // On the picture: a brand new box is drawn.
    cropBox = { left: p.x, top: p.y, right: p.x, bottom: p.y };
    cropDrag = { mode: 'new', start: p };
  }
  e.preventDefault();
  drawCropBox();
});

/* The mouse moves: the box follows. */
window.addEventListener('mousemove', (e) => {
  if (!cropDrag || !cropBox) return;
  const p = cropPoint(e);
  if (cropDrag.mode === 'new') {
    const s = cropDrag.start;
    cropBox = {
      left: Math.min(s.x, p.x), top: Math.min(s.y, p.y),
      right: Math.max(s.x, p.x), bottom: Math.max(s.y, p.y),
    };
  } else if (cropDrag.mode === 'move') {
    const w = cropBox.right - cropBox.left;
    const h = cropBox.bottom - cropBox.top;
    let left = p.x - cropDrag.dx;
    let top = p.y - cropDrag.dy;
    // The box stays inside the picture.
    left = Math.max(0, Math.min(1 - w, left));
    top = Math.max(0, Math.min(1 - h, top));
    cropBox = { left, top, right: left + w, bottom: top + h };
  } else if (cropDrag.mode === 'corner') {
    const h = cropDrag.handle;
    if (h === 'nw' || h === 'sw') {
      cropBox.left = Math.min(p.x, cropBox.right - 0.02);
    } else {
      cropBox.right = Math.max(p.x, cropBox.left + 0.02);
    }
    if (h === 'nw' || h === 'ne') {
      cropBox.top = Math.min(p.y, cropBox.bottom - 0.02);
    } else {
      cropBox.bottom = Math.max(p.y, cropBox.top + 0.02);
    }
  }
  drawCropBox();
  cropSize();
});

/* The mouse is let go: the box is finished. */
window.addEventListener('mouseup', () => {
  if (!cropDrag) return;
  cropDrag = null;
  // A box that was only tapped on is too small — it is thrown away.
  if (cropBox && (cropBox.right - cropBox.left < 0.02
      || cropBox.bottom - cropBox.top < 0.02)) {
    cropBox = null;
    $('#cropSel').classList.remove('on');
    $('#cropInfo').textContent = '拖动框选区域';
  } else {
    drawCropBox();
    cropSize();
  }
});

/* The picture was shown at another size: the box is put on it again. */
window.addEventListener('resize', () => { drawCropBox(); cropSize(); });

$('#cropReset').addEventListener('click', () => {
  cropBox = { left: 0.05, top: 0.05, right: 0.95, bottom: 0.95 };
  drawCropBox();
  cropSize();
});

$('#cropClose').addEventListener('click', () => $('#cropModal').classList.remove('open'));
$('#cropModal').addEventListener('click', (e) => {
  if (e.target === $('#cropModal')) $('#cropModal').classList.remove('open');
});

/* Save the cropped picture. */
$('#cropDo').addEventListener('click', async () => {
  if (!cropTarget || !cropBox) { alert('请先在图上框出要保留的部分'); return; }
  const btn = $('#cropDo');
  busy(btn, true, '裁剪中…');
  try {
    const out = await api('/api/pages/crop', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        project_id: state.projectId,
        file: cropTarget.file,
        box: {
          left: cropBox.left, top: cropBox.top,
          right: cropBox.right, bottom: cropBox.bottom,
        },
      }),
    });
    state.pages = out.pages || state.pages;
    if (typeof out.rev === 'number') state.rev = out.rev;
    renderPages();
    renderWorkspaces();
    renderRefGrids();
    saveSession();
    $('#cropModal').classList.remove('open');
  } catch (e) {
    alert('裁剪失败：' + e.message);
  } finally {
    busy(btn, false);
  }
});

/* The dialog that cuts a page into two or three pieces. */
let splitTarget = null;

function openSplitDialog(page) {
  splitTarget = page;
  $('#splitName').textContent = page.file;
  const img = $('#splitPreview');
  img.src = page.url;
  $('#splitModal').classList.add('open');
}

$('#splitClose').addEventListener('click', () => $('#splitModal').classList.remove('open'));
$('#splitModal').addEventListener('click', (e) => {
  if (e.target === $('#splitModal')) $('#splitModal').classList.remove('open');
});

/* Cut the page into the chosen number of pieces. */
$('#splitDo').addEventListener('click', async () => {
  if (!splitTarget) return;
  const parts = Number($('#splitParts').value) || 2;
  const btn = $('#splitDo');
  busy(btn, true, '裁剪中…');
  try {
    const out = await api('/api/pages/split', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        project_id: state.projectId,
        file: splitTarget.file,
        parts,
      }),
    });
    state.pages = out.pages || [];
    if (typeof out.rev === 'number') state.rev = out.rev;
    renderPages();
    renderWorkspaces();
    renderRefGrids();
    saveSession();
    $('#splitModal').classList.remove('open');
  } catch (e) {
    alert('裁剪失败：' + e.message);
  } finally {
    busy(btn, false);
  }
});

/* Remove one page from the book. */
async function deletePage(file) {
  if (!confirm('确定删除这一页吗？')) return;
  try {
    const out = await api('/api/pages/' + encodeURIComponent(file)
      + '?project=' + encodeURIComponent(state.projectId || ''),
      { method: 'DELETE' });
    state.pages = out.pages || [];
    if (typeof out.rev === 'number') state.rev = out.rev;
    // The workspaces that used this page lose it too.
    state.workspaces.forEach((ws) => {
      ws.refs = (ws.refs || []).filter((f) => f !== file);
      if (ws.pageRef === file) ws.pageRef = '';
    });
    state.framesPages = (state.framesPages || []).filter((f) => f !== file);
    renderPages();
    renderWorkspaces();
    renderRefGrids();
    saveSession();
  } catch (e) {
    alert('删除失败：' + e.message);
  }
}

/* Upload pictures and use them as pages. */
$('#addPagesBtn').addEventListener('click', async () => {
  const input = $('#pageFiles');
  const files = Array.from(input.files || []);
  if (!files.length) { alert('请先选择图片'); return; }
  const btn = $('#addPagesBtn');
  const status = $('#pageStatus');
  busy(btn, true, '上传中…');
  if (status) { status.className = 'status busy'; status.textContent = '上传中…'; }
  try {
    const fd = new FormData();
    files.forEach((f) => fd.append('files', f));
    fd.append('project_id', state.projectId);
    const out = await api('/api/pages/upload', { method: 'POST', body: fd });
    state.pages = out.pages || [];
    if (typeof out.rev === 'number') state.rev = out.rev;
    renderPages();
    renderWorkspaces();
    renderRefGrids();
    saveSession();
    if (status) {
      status.className = 'status ok';
      status.textContent = `已添加 ${out.added || files.length} 张`;
    }
  } catch (e) {
    if (status) { status.className = 'status err'; status.textContent = '上传失败：' + e.message; }
    else alert('上传失败：' + e.message);
  } finally {
    busy(btn, false);
    input.value = '';
  }
});

/* Throw every page away, so a new PDF can be put in. */
$('#clearPagesBtn').addEventListener('click', async () => {
  if (!state.pages.length) return;
  if (!confirm(`确定删除全部 ${state.pages.length} 页吗？`)) return;
  const btn = $('#clearPagesBtn');
  busy(btn, true, '删除中…');
  try {
    const files = state.pages.map((p) => p.file);
    for (const file of files) {
      await api('/api/pages/' + encodeURIComponent(file)
        + '?project=' + encodeURIComponent(state.projectId || ''),
        { method: 'DELETE' });
    }
    // The workspaces lose the pages they pointed at.
    state.pages = [];
    const gone = new Set(files);
    state.workspaces.forEach((ws) => {
      ws.refs = (ws.refs || []).filter((f) => !gone.has(f));
      if (gone.has(ws.pageRef)) ws.pageRef = '';
    });
    state.framesPages = [];
    renderPages();
    renderWorkspaces();
    renderRefGrids();
    saveSession();
  } catch (e) {
    alert('删除失败：' + e.message);
  } finally {
    busy(btn, false);
  }
});

$('#uploadBtn').addEventListener('click', async () => {
  const f = $('#pdfFile').files[0];
  if (!f) { alert('请先选择 PDF 文件'); return; }
  const btn = $('#uploadBtn');
  busy(btn, true, '转换中…');
  try {
    const fd = new FormData();
    fd.append('file', f);
    fd.append('scale', $('#pdfScale').value || '2.5');
    fd.append('project_id', state.projectId);
    const out = await api('/api/pdf/upload', { method: 'POST', body: fd });
    state.pages = out.pages;
    renderPages();
    state.generated = [];
    renderGenerated();
    renderRefGrids();
  } catch (e) {
    alert('转换失败：' + e.message);
  } finally {
    busy(btn, false);
  }
});

$('#rerenderBtn').addEventListener('click', async () => {
  const btn = $('#rerenderBtn');
  busy(btn, true, '渲染中…');
  try {
    const out = await api(`/api/pages/rerender?scale=${$('#pdfScale').value || 2.5}`, { method: 'POST' });
    state.pages = out.pages;
    renderPages();
  } catch (e) {
    alert('渲染失败：' + e.message);
  } finally {
    busy(btn, false);
  }
});

/* ---------------- stitching pages into one picture ---------------- */

/* The picker is used to choose the pages that are stitched together.
   The order the pages are picked in is the order they are joined in. */
let stitchPickerMode = false;

/* Draw the list of the pictures that were stitched together. */
function renderStitches() {
  const grid = $('#stitchGrid');
  if (!grid) return;
  grid.innerHTML = '';
  $('#stitchCount').textContent = state.stitches.length
    ? `${state.stitches.length} 张` : '';
  state.stitches.forEach((s) => {
    const el = document.createElement('div');
    el.className = 'item wide';
    el.innerHTML = `<img src="${esc(s.url)}" loading="lazy">
      <span class="tag">${esc(s.count || 0)} 张</span>
      <span class="pick">✓</span>
      <button class="del" title="删除这张拼接图">删除</button>`;
    el.addEventListener('click', () => {
      // Use this picture as the source of the storyboard script.
      state.sbSource = 'stitch';
      state.sbStitch = s.file;
      $('#sbSource').value = 'stitch';
      renderSbSource();
      setStatus($('#stitchStatus'), `已选用「${esc(s.file)}」作为脚本素材`, 'ok');
      saveSession();
    });
    el.querySelector('.del').addEventListener('click', async (e) => {
      e.stopPropagation();
      await deleteStitch(s.file);
    });
    // The stitched picture can be opened big, to look at it closely.
    el.appendChild(zoomButton(s.url, s.file));
    grid.appendChild(el);
  });
}

/* Show which pages are picked for the stitching. */
function renderStitchSelection() {
  const el = $('#stitchSelection');
  const btn = $('#stitchDo');
  if (!el) return;
  const picked = state.stitchSelection;
  if (!picked.length) {
    el.textContent = '还没有选择页面。点上面的「选择要拼接的页面」开始。';
  } else {
    const names = picked.map((f) => {
      const p = state.pages.find((x) => x.file === f);
      return p ? `P${p.index}` : f;
    });
    el.textContent = `已选 ${picked.length} 张，拼接顺序：${names.join(' → ')}`;
  }
  if (btn) btn.disabled = !picked.length;
}

/* Delete one stitched picture. */
async function deleteStitch(file) {
  if (!confirm('确定删除这张拼接图吗？')) return;
  try {
    const out = await api('/api/pages/stitch/' + encodeURIComponent(file)
      + '?project=' + encodeURIComponent(state.projectId || ''),
      { method: 'DELETE' });
    state.stitches = out.stitches || [];
    if (typeof out.rev === 'number') state.rev = out.rev;
    if (state.sbStitch === file) {
      state.sbStitch = '';
      if (!state.stitches.length) state.sbSource = 'pdf';
      $('#sbSource').value = state.sbSource;
    }
    renderStitches();
    renderSbSource();
    saveSession();
  } catch (e) {
    alert('删除失败：' + e.message);
  }
}

$('#pickStitchPages').addEventListener('click', () => {
  stitchPickerMode = true;
  openPicker('pages', new Set(state.stitchSelection));
});

/* Join the picked pages into one picture. */
$('#stitchDo').addEventListener('click', async () => {
  const files = state.stitchSelection;
  if (!files.length) return;
  const btn = $('#stitchDo');
  const status = $('#stitchStatus');
  busy(btn, true, '拼接中…');
  if (status) { status.className = 'status busy'; status.textContent = '拼接中…'; }
  try {
    const out = await api('/api/pages/stitch', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        project_id: state.projectId,
        files: files,
        mode: $('#stitchMode').value || 'vertical',
      }),
    });
    if (typeof out.rev === 'number') state.rev = out.rev;
    // The new picture goes to the front, so it is the one in use.
    const item = out.stitch;
    state.stitches = [item].concat(
      (state.stitches || []).filter((s) => s.file !== item.file));
    state.sbSource = 'stitch';
    state.sbStitch = item.file;
    $('#sbSource').value = 'stitch';
    renderStitches();
    renderSbSource();
    saveSession();
    if (status) {
      status.className = 'status ok';
      status.textContent = `已拼接 ${item.count} 张 → ${item.file}`;
    }
  } catch (e) {
    if (status) { status.className = 'status err'; status.textContent = '拼接失败：' + e.message; }
    else alert('拼接失败：' + e.message);
  } finally {
    busy(btn, false);
  }
});

/* ---------------- image picker modal ---------------- */

let pickerSource = 'pages';
/* When set, the picker fills the section-4 setup instead of a workspace:
   'pages' = the PDF pages that get a workspace, 'generated' = the images
   that are added to every workspace. */
let framesPickerMode = null;
/* When set, the picker fills the storyboard sheet (section 5): the chosen
   pictures become the shots of the sheet, starting at shot 1. */
let sheetPickerMode = false;
/* When set, the picker fills the section-6 setup instead of a workspace:
   'all' = the images that are added to every video workspace. */
let videoPickerMode = null;
/* When set, the picker fills the last frame ("尾帧") of one video
   workspace: {wsId, role}. */
let framePickerMode = null;

function allImages() {
  const pages = state.pages.map((p) => ({
    file: p.file, url: p.url, label: 'P' + p.index,
    wide: p.width > p.height * 1.2, group: 'PDF 页面',
    // The real shape of the page, so nothing is cut off in the picker.
    ratio: pageRatio(p),
  }));
  const gen = state.generated.map((g) => ({
    file: g.file, url: g.url, label: '', wide: true, group: '已生成图片',
  }));
  return { pages, gen, all: pages.concat(gen) };
}

function openPicker(source, preselect = new Set()) {
  pickerSource = source;
  state.pickerSelection = new Set(preselect);
  const titles = {
    pages: '选择 PDF 页面',
    generated: '选择已生成图片',
    all: '选择全部图片（PDF 页面 + 已生成图片）',
  };
  $('#pickerTitle').textContent = sheetPickerMode
    ? '选择分镜画面（按选择的先后顺序排镜）'
    : (stitchPickerMode
      ? '选择要拼接的页面（按选择的先后顺序拼接）'
      : (framePickerMode
        ? (framePickerMode.role === 'first_frame' ? '选择首帧图片' : '选择尾帧图片')
        : (titles[source] || '选择图片')));
  renderPicker();
  $('#pickerModal').classList.add('open');
}

function renderPicker() {
  const grid = $('#pickerGrid');
  grid.innerHTML = '';
  const pool = allImages();
  const items = pickerSource === 'pages' ? pool.pages
    : pickerSource === 'generated' ? pool.gen
    : pool.all;

  // Forget the files that are not in this pool — a leftover name would
  // otherwise be confirmed and end up in a workspace.
  const available = new Set(items.map((it) => it.file));
  state.pickerSelection.forEach((f) => {
    if (!available.has(f)) state.pickerSelection.delete(f);
  });

  if (!items.length) {
    grid.innerHTML = '<p class="empty">暂无可选图片</p>';
    updatePickerCount();
    return;
  }
  items.forEach((it) => {
    const el = document.createElement('div');
    const picked = state.pickerSelection.has(it.file);
    // A PDF page keeps its own shape; the other pictures are cropped
    // into the frame they are shown in.
    const isPage = !!it.ratio;
    el.className = 'item' + (isPage ? ' page-item' : (it.wide ? ' wide' : ''))
      + (picked ? ' selected' : '');
    // In the storyboard picker the pictures become the shots, so the
    // order they were picked in is shown on the picture.  The same is
    // true for the stitching picker — the order is the join order.
    const order = picked && (sheetPickerMode || stitchPickerMode)
      ? Array.from(state.pickerSelection).indexOf(it.file) + 1
      : 0;
    el.innerHTML = `<img src="${esc(it.url)}" loading="lazy"
        ${isPage ? `style="aspect-ratio:${esc(it.ratio)}"` : ''}>
      ${it.label ? `<span class="tag">${esc(it.label)}</span>` : ''}
      ${order ? `<span class="tag order">${sheetPickerMode ? `第 ${order} 镜` : `第 ${order} 张`}</span>` : ''}
      <span class="pick">✓</span>
      ${zoomButtonHtml(it.url, it.file)}`;
    el.addEventListener('click', () => {
      if (state.pickerSelection.has(it.file)) state.pickerSelection.delete(it.file);
      else state.pickerSelection.add(it.file);
      renderPicker();
    });
    grid.appendChild(el);
  });
  updatePickerCount();
}

function updatePickerCount() {
  const sel = Array.from(state.pickerSelection);
  const pages = sel.filter((f) => state.pages.some((p) => p.file === f)).length;
  const gen = sel.length - pages;
  const bits = [];
  if (pages) bits.push(`PDF 页面 ${pages}`);
  if (gen) bits.push(`已生成 ${gen}`);
  let text = `已选 ${sel.length} 张` + (bits.length ? `（${bits.join(' + ')}）` : '');
  if (sheetPickerMode && sel.length) {
    text += `，将作为第 1 – ${sel.length} 镜`;
  }
  if (stitchPickerMode && sel.length) {
    text += `，将按这个顺序拼成一张图`;
  }
  $('#pickerCount').textContent = text;
}

$('#pickerClose').addEventListener('click', () => $('#pickerModal').classList.remove('open'));
$('#pickerModal').addEventListener('click', (e) => {
  if (e.target === $('#pickerModal')) $('#pickerModal').classList.remove('open');
});

$('#pickerConfirm').addEventListener('click', () => {
  const picked = Array.from(state.pickerSelection);

  // The stitching picker (section 1): the chosen pages are joined into
  // one picture, in the order they were picked in.
  if (stitchPickerMode) {
    stitchPickerMode = false;
    $('#pickerModal').classList.remove('open');
    state.stitchSelection = picked;
    renderStitchSelection();
    return;
  }

  // The storyboard sheet (section 5): the chosen pictures become the
  // shots of the sheet, starting at shot 1.
  if (sheetPickerMode) {
    sheetPickerMode = false;
    $('#pickerModal').classList.remove('open');
    if (!picked.length) {
      setStatus($('#shotboardStatus'), '没有选择图片', 'err');
      return;
    }
    fillSheetWithImages(picked);
    return;
  }

  // A setup picker (section 4) collects into the setup state, not a workspace.
  if (framesPickerMode) {
    if (framesPickerMode === 'pages') {
      // Only real PDF pages may become workspaces.
      const pageFiles = new Set(state.pages.map((p) => p.file));
      state.framesPages = picked.filter((f) => pageFiles.has(f));
      buildFrameWorkspaces();
      setStatus($('#batchStatus'),
        state.framesPages.length
          ? `已为 ${state.framesPages.length} 个画面创建工作区`
          : '已清空画面选择', 'ok');
    } else {
      // Picking only chooses the pictures; the "应用到所有工作区" button
      // then adds them, so the existing references stay untouched until
      // the user really wants them everywhere.
      state.framesExtraRefs = picked;
      setStatus($('#batchStatus'),
        picked.length
          ? `已选 ${picked.length} 张已生成图，点「应用到所有工作区作为参考图」生效`
          : '已清空已生成图选择', picked.length ? '' : 'ok');
    }
    framesPickerMode = null;
    $('#pickerModal').classList.remove('open');
    renderFramesSetup();
    saveSession();
    return;
  }

  // A setup picker (section 6) collects into the setup state, not a workspace.
  if (videoPickerMode) {
    videoPickerMode = null;
    $('#pickerModal').classList.remove('open');
    state.videoExtraRefs = picked;
    applyVideoExtraRefsToAll();
    setStatus($('#videoBatchStatus'),
      picked.length
        ? `已选 ${picked.length} 张图片，并追加到所有工作区的参考图里`
        : '已清空图片选择', picked.length ? 'ok' : 'ok');
    renderVideoExtraPreview();
    saveSession();
    return;
  }

  // A frame picker (section 6): the chosen picture becomes the first or
  // the last frame of one video workspace.
  if (framePickerMode) {
    const mode = framePickerMode;
    framePickerMode = null;
    $('#pickerModal').classList.remove('open');
    const ws = wsById(mode.wsId);
    if (!ws) return;
    if (!picked.length) {
      setStatus($(`#status-${ws.id}`), '没有选择图片', 'err');
      return;
    }
    // Only one picture per role is allowed, so an old one is replaced.
    addFrameRef(ws, {
      role: mode.role,
      file: picked[0],
      name: mode.role === 'first_frame' ? '所选图片（首帧）' : '所选图片（尾帧）',
      url: urlFor(picked[0]),
    });
    renderFrameRefGrids();
    saveSession();
    setStatus($(`#status-${ws.id}`),
      `已选${mode.role === 'first_frame' ? '首帧' : '尾帧'}：${picked[0]}`, 'ok');
    return;
  }

  const ws = wsById(state.pickerScope);
  if (ws) ws.refs = picked;
  $('#pickerModal').classList.remove('open');
  renderRefGrids();
  saveSession();
});

// Pickers are created dynamically, so use event delegation.
document.addEventListener('click', (e) => {
  const btn = e.target.closest('[data-pick]');
  if (!btn) return;
  state.pickerScope = btn.dataset.target;
  const ws = wsById(state.pickerScope);
  openPicker(btn.dataset.pick, new Set(ws ? ws.refs : []));
});

/* ---------------- reference grids ---------------- */

function refGridHtml(files, editable) {
  if (!files.length) return '<p class="empty">未选择参考图（可选）</p>';
  return files.map((file) => {
    const page = state.pages.find((x) => x.file === file);
    const isPage = !!page;
    const tag = isPage ? 'PDF' : 'GEN';
    // A PDF page keeps its own shape — it is not cut off.
    return `<div class="item${isPage ? ' page-item' : ' wide'} selected" data-ref="${esc(file)}">
      <img src="${esc(urlFor(file))}" loading="lazy"
        ${isPage ? `style="aspect-ratio:${esc(pageRatio(page))}"` : ''}>
      <span class="tag">${tag}</span>
      <span class="pick">✓</span>
      ${zoomButtonHtml(urlFor(file), file)}
    </div>`;
  }).join('');
}

function renderRefGrids() {
  state.workspaces.forEach((ws) => {
    const el = $(`#refGrid-${ws.id}`);
    if (el) el.innerHTML = refGridHtml(ws.refs, true);
  });
}

// Clicking a reference chip removes it (delegated).
document.addEventListener('click', (e) => {
  const chip = e.target.closest('[data-ref]');
  if (chip) {
    const file = chip.dataset.ref;
    const wsEl = chip.closest('[data-ws-id]');
    const ws = wsEl ? wsById(wsEl.dataset.wsId) : null;
    if (ws) ws.refs = ws.refs.filter((f) => f !== file);
    renderRefGrids();
    saveSession();
    return;
  }
  // Clicking a reference *video* chip removes it as well.
  const vchip = e.target.closest('[data-vref]');
  if (vchip) {
    // The video player has its own controls — clicking on it is not a
    // click on the chip.
    if (e.target.closest('video')) return;
    const ws = wsById(vchip.dataset.vref);
    const index = parseInt(vchip.dataset.vrefI, 10);
    if (ws && isFinite(index)) {
      ws.videoRefs = (ws.videoRefs || []).filter((r, i) => i !== index);
      renderVideoRefGrids();
      saveSession();
    }
    return;
  }
  // Clicking a first/last frame chip removes it as well.
  const fchip = e.target.closest('[data-fref]');
  if (fchip) {
    const ws = wsById(fchip.dataset.fref);
    const index = parseInt(fchip.dataset.frefI, 10);
    if (ws && isFinite(index)) {
      ws.frameRefs = (ws.frameRefs || []).filter((r, i) => i !== index);
      renderFrameRefGrids();
      saveSession();
    }
    return;
  }
});

/* ---------------- 4. quick setup: pages -> workspaces -> preset ----------------
   Three steps in section 4:
     1. pick the PDF pages that need a storyboard picture; every chosen page
        becomes its own workspace, whose reference is that page plus every
        image that was already generated;
     2. pick a saved prompt template — it is applied to all workspaces;
     3. run the batch.
   Each workspace stays editable afterwards. */

/* The PDF page a workspace belongs to.

   New workspaces store it in `pageRef`; older ones (made before this
   feature) can still be recognised by the PDF page in their references. */
function frameWorkspacePage(ws) {
  const key = (ws.pageRef || '').trim();
  if (key) return key;
  const refs = ws.refs || [];
  for (const file of refs) {
    if (state.pages.some((p) => p.file === file)) return file;
  }
  return '';
}

/* Build (or rebuild) one workspace per chosen PDF page. */
function buildFrameWorkspaces() {
  // Only real PDF pages become workspaces.  Older books may hold a file
  // name here that is not a page at all — that would create a bogus
  // workspace with an empty reference list.
  const pageFiles = new Set(state.pages.map((p) => p.file));
  const pages = (state.framesPages || []).filter((f) => pageFiles.has(f));
  if (pages.length !== (state.framesPages || []).length) {
    state.framesPages = pages;
  }

  // Group the current workspaces by the PDF page they belong to.  A
  // workspace may carry that page only in its references (the way older
  // books were made), so those are recognised too.
  const byPage = new Map();
  const manual = [];
  wsByKind('frames').forEach((ws) => {
    const key = frameWorkspacePage(ws);
    if (!key) { manual.push(ws); return; }
    const list = byPage.get(key) || [];
    list.push(ws);
    byPage.set(key, list);
  });

  const kept = state.workspaces.filter((ws) => ws.kind !== 'frames');
  // Workspaces without a page: keep the ones that hold something, drop the
  // empty placeholders ("工作区 A" / "工作区 B") — they would only clutter
  // the list next to the real per-page workspaces.
  manual.forEach((ws) => {
    const empty = !(ws.refs || []).length
      && !(ws.results || []).length
      && !(ws.promptText || '').trim();
    if (!empty) kept.push(ws);
  });

  // One workspace per chosen page.  When several old workspaces point at
  // the same page, the fullest one survives and absorbs the results.
  pages.forEach((file) => {
    const page = state.pages.find((p) => p.file === file);
    const label = page ? `P${page.index}` : file;
    const candidates = byPage.get(file) || [];
    let ws = candidates.find((w) => w.pageRef === file) || candidates[0];
    if (!ws) {
      ws = newWorkspace('frames', `工作区 ${label}`);
    } else {
      // Absorb the results of the other workspaces of this page.
      candidates.forEach((other) => {
        if (other === ws) return;
        ws.results = Array.from(new Set((ws.results || []).concat(other.results || [])));
      });
    }
    ws.kind = 'frames';
    ws.name = `工作区 ${label}`;
    ws.pageRef = file;
    // The reference of this workspace: its own page + the shared extras.
    // The references that were already there are kept.
    const refs = (ws.refs || []).concat([file], state.framesExtraRefs || []);
    ws.refs = Array.from(new Set(refs.filter(Boolean)));
    kept.push(ws);
  });

  state.workspaces = kept;
  renderWorkspaces();
  saveSession();
}

/* Every workspace of section 4 gets the extra reference images.

   The pictures that are already in a workspace stay there — the shared
   ones are only added. */
function applyExtraRefsToAll() {
  const extras = state.framesExtraRefs || [];
  if (!extras.length) return;
  wsByKind('frames').forEach((ws) => {
    ws.refs = Array.from(new Set((ws.refs || []).concat(extras).filter(Boolean)));
  });
  renderRefGrids();
  saveSession();
}

/* Draw the little preview of the chosen pages. */
function renderFramesSetup() {
  const box = $('#framesPagePreview');
  if (box) {
    const pages = (state.framesPages || [])
      .map((file) => state.pages.find((p) => p.file === file))
      .filter(Boolean);
    box.innerHTML = pages.length
      ? pages.map((p) => `<div class="item page-item selected" data-frame-page="${esc(p.file)}">
          <img src="${esc(p.url)}" loading="lazy" style="aspect-ratio:${esc(pageRatio(p))}">
          <span class="tag">P${esc(p.index)}</span>
          <span class="pick">✓</span>
        </div>`).join('')
      : '<p class="empty">还没有选择 PDF 页面</p>';
  }
  const countEl = $('#framesPagePickCount');
  if (countEl) {
    const n = (state.framesPages || []).length;
    countEl.textContent = n ? `${n} 个画面` : '';
  }

  // The pictures that will be added to every workspace.
  const genBox = $('#framesGenPreview');
  if (genBox) {
    const gens = (state.framesExtraRefs || [])
      .map((file) => state.generated.find((g) => g.file === file))
      .filter(Boolean);
    genBox.innerHTML = gens.length
      ? gens.map((g) => `<div class="item wide selected">
          <img src="${esc(g.url)}" loading="lazy">
          <span class="pick">✓</span>
        </div>`).join('')
      : '';
  }
  const genCount = $('#framesGenPickCount');
  if (genCount) {
    const n = (state.framesExtraRefs || []).length;
    genCount.textContent = n ? `已选 ${n} 张` : '';
  }

  const nameEl = $('#framesPresetName');
  if (nameEl) {
    const sel = $('#framesPreset');
    const p = sel ? state.presets.find((x) => x.id === sel.value) : null;
    nameEl.textContent = p ? p.name : '';
  }
}

function urlFor(file) {
  const p = state.pages.find((x) => x.file === file);
  if (p) return p.url;
  const g = state.generated.find((x) => x.file === file);
  if (g) return g.url;
  const s = state.stitches.find((x) => x.file === file);
  if (s) return s.url;
  if (file.startsWith('montage_') || file.startsWith('stitched_')) {
    const prefix = state.projectId
      ? '/files/montages/' + encodeURIComponent(state.projectId) + '/'
      : '/files/montages/';
    return prefix + encodeURIComponent(file);
  }
  return generatedUrl(file);
}

/* ---------------- saved prompts ---------------- */

async function loadPresets() {
  try {
    const out = await api('/api/prompts');
    state.presets = out.prompts || [];
  } catch (e) {
    state.presets = [];
  }
  fillPresetOptions();
}

/* Fill every preset <select>: the storyboard one plus one per workspace. */
function fillPresetOptions() {
  const selectors = [['#sbPreset', 'storyboard'], ['#framesPreset', 'frames'],
                     ['#videoPreset', 'video'], ['#videoGeneralPreset', 'video']];
  state.workspaces.forEach((ws) => {
    selectors.push([`[data-ws-preset="${ws.id}"]`, ws.kind]);
  });

  selectors.forEach(([sel, scope]) => {
    const el = $(sel);
    if (!el) return;
    const current = el.value;
    el.innerHTML = '<option value="">— 已保存的提示词 —</option>';
    state.presets
      .filter((p) => (p.scope || 'charsheet') === scope)
      .forEach((p) => {
        const o = document.createElement('option');
        o.value = p.id;
        o.textContent = p.name;
        el.appendChild(o);
      });
    el.value = current;
  });
}

function bindPresetGroup(scope, selPreset, selName, selSave, selDel, textarea) {
  $(selPreset).addEventListener('change', (e) => {
    const p = state.presets.find((x) => x.id === e.target.value);
    if (p) $(textarea).value = p.content;
  });
  $(selSave).addEventListener('click', async () => {
    const name = $(selName).value.trim();
    const content = $(textarea).value.trim();
    if (!name) { alert('请填写保存名称'); return; }
    if (!content) { alert('提示词内容为空'); return; }
    await api('/api/prompts', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ name, content, scope }),
    });
    $(selName).value = '';
    await loadPresets();
    const saved = state.presets[state.presets.length - 1];
    if (saved) $(selPreset).value = saved.id;
  });
  $(selDel).addEventListener('click', async () => {
    const id = $(selPreset).value;
    if (!id) { alert('请先选择要删除的提示词'); return; }
    await api('/api/prompts/' + id, { method: 'DELETE' });
    await loadPresets();
  });
}

bindPresetGroup('storyboard', '#sbPreset', '#sbPresetName', '#saveSbPreset', '#delSbPreset', '#sbPrompt');

/* ---------------- 2. character sheets ----------------
   Section 2 uses the same dynamic-workspace machinery as section 4;
   the handlers live in the shared workspace block below. */

/* ---------------- dynamic workspaces (shared by sections 2 and 4) ---------------- */

/* The prompt that used to live in the section-2 textarea. */
const DEFAULT_CHAR_PROMPT = '3D 角色设定图，皮克斯动画风格，高品质 3D 渲染，UE5 引擎，辛烷渲染。画面包含人物的大幅动态姿势，以及正面、侧面和背面的三视图。如果是人物则在右侧展示 6 种不同面部表情：闭嘴、说话、欢呼、紧张、骄傲、惊讶。干净的浅灰色背景，柔和的影棚灯光，色彩鲜艳，织物和毛皮的纹理丰富，杰作，8k 分辨率，细节丰富。比例 16:9。';

function splitPrompts(raw, mode) {
  return (mode === 'single')
    ? (raw.trim() ? [raw.trim()] : [])
    : raw.split('\n').map((s) => s.trim()).filter(Boolean);
}

function wsPrompt(ws) {
  const el = $(`#prompt-${ws.id}`);
  return el ? el.value : '';
}

/* The general prompt of a workspace (the part every shot shares). */
function wsGeneralPrompt(ws) {
  const el = $(`#general-${ws.id}`);
  if (el) return el.value;
  return (ws && ws.generalText) || '';
}

/* The full prompt of a workspace: the general part plus the shot part.

   The general part comes first, then the shot text (Markdown). */
function wsFullPrompt(ws) {
  const general = String(wsGeneralPrompt(ws) || '').trim();
  const shot = String(wsPrompt(ws) || '').trim();
  if (general && shot) return `${general}\n\n${shot}`;
  return general || shot;
}

/* The shots of a workspace.

   A character sheet always uses the whole text as one prompt (there is no
   "one line per character" mode any more); a frame workspace can still
   generate one picture per line. */
function wsShots(ws) {
  if (ws.kind === 'charsheet') {
    const raw = wsPrompt(ws).trim();
    return raw ? [raw] : [];
  }
  return splitPrompts(wsPrompt(ws), ws.mode);
}

/* How many images this workspace will produce. */
function wsImageCount(ws) {
  return wsShots(ws).length * (ws.kind === 'charsheet' ? (ws.count || 1) : 1);
}

/* Per-panel wording for the "line by line" hint. */
function wsWording(ws) {
  return ws.kind === 'charsheet'
    ? { unit: '角色', placeholder: '整段提示词，例如：\n雪人：白色雪人，戴红围巾，三视图 + 6 种表情；小女孩：红色羽绒服，棕色卷发，三视图 + 6 种表情；爷爷：戴毛帽的老爷爷，三视图 + 6 种表情。\n（整段文字会作为一条提示词生成）' }
    : { unit: '镜头', placeholder: '每行一个镜头的提示词，例如：\nSH01 雪人站在公交车站，黎明前的雪地，镜头缓慢推近\nSH02 小女孩抱着泰迪熊跑上坡道，动态模糊，暖色调灯光\n（空行会被忽略）' };
}

/* Render one workspace card as HTML. */
function workspaceCardHtml(ws) {
  const isChar = ws.kind === 'charsheet';
  const w = wsWording(ws);
  const n = wsImageCount(ws);
  const count = n ? `将生成 ${n} 张` : '未填写提示词';
  return `
  <div class="card" data-ws-id="${esc(ws.id)}">
    <div class="card-head">
      <div style="display:flex;gap:10px;align-items:center">
        <input class="ws-name" data-ws-name="${esc(ws.id)}" value="${esc(ws.name)}">
        <span class="count" id="count-${esc(ws.id)}">${esc(count)}</span>
      </div>
      <button class="link danger" data-ws-remove="${esc(ws.id)}">删除工作区</button>
    </div>

    <div class="picker">
      <div class="picker-head">
        <strong>参考图</strong>
        <button class="link" data-pick="pages" data-target="${esc(ws.id)}">选择 PDF 页面</button>
        <button class="link" data-pick="generated" data-target="${esc(ws.id)}">选择已生成图</button>
        <button class="link" data-pick="all" data-target="${esc(ws.id)}">全部图片</button>
        <button class="link" data-ws-clear="${esc(ws.id)}">清空</button>
      </div>
      <div id="refGrid-${esc(ws.id)}" class="grid small"></div>
    </div>

    <div class="prompt-row">
      <textarea id="prompt-${esc(ws.id)}" rows="6"
        placeholder="${esc(w.placeholder)}">${esc(ws.promptText || '')}</textarea>
    </div>

    <div class="preset-row">
      <select data-ws-preset="${esc(ws.id)}"><option value="">— 已保存的提示词 —</option></select>
      <input data-ws-preset-name="${esc(ws.id)}" placeholder="保存为…">
      <button class="ghost" data-ws-save="${esc(ws.id)}">保存提示词</button>
      <button class="link danger" data-ws-del="${esc(ws.id)}">删除</button>
    </div>

    <div class="action-row">
      <label class="inline">尺寸
        <select data-ws-size="${esc(ws.id)}">
          <option value="16:9">16:9</option>
          <option value="1536x1024">1536×1024</option>
          ${isChar ? '<option value="1024x1024">1:1</option>' : ''}
          <option value="1024x1536">竖版</option>
        </select>
      </label>
      ${isChar ? `<label class="inline">模式
        整段作为一条提示词（只生成 1 张）
      </label>` : `<label class="inline">模式
        <select data-ws-mode="${esc(ws.id)}">
          <option value="multi">每行一个${esc(w.unit)}（逐行生成）</option>
          <option value="single">整段作为一条提示词（只生成 1 张）</option>
        </select>
      </label>`}
      ${isChar ? `<label class="inline">每条生成
        <input type="number" data-ws-count="${esc(ws.id)}" value="1" min="1" max="6" style="width:64px">
      </label>` : ''}
      <button class="primary" data-ws-gen="${esc(ws.id)}">${isChar ? '生成角色设定图' : '生成分镜图'}</button>
      <span class="status" id="status-${esc(ws.id)}"></span>
    </div>

    <div class="card-head" style="margin-top:16px">
      <h2 style="font-size:13px;color:var(--muted)">生成结果</h2>
      <div class="download-bar">
        <span class="count" id="res-${esc(ws.id)}"></span>
        <button class="ghost" data-ws-download="${esc(ws.id)}">下载本工作区</button>
      </div>
    </div>
    <div id="results-${esc(ws.id)}" class="grid results"></div>
  </div>`;
}

/* ---------------- workspace tabs ---------------- */

/* The workspaces of one panel are shown as tabs, so a long list does
   not turn into a long page.  Every panel remembers the tab that was
   open last. */
function activeWsId(kind) {
  const list = wsByKind(kind);
  if (!list.length) return '';
  const wanted = (state.activeWs || {})[kind];
  // Fall back to the first one when the remembered tab is gone.
  if (wanted && list.some((w) => w.id === wanted)) return wanted;
  return list[0].id;
}

function setActiveWs(kind, id) {
  if (!state.activeWs) state.activeWs = { charsheet: '', frames: '', video: '' };
  state.activeWs[kind] = id;
}

/* The short name shown on a tab. */
function wsTabLabel(ws) {
  const name = (ws.name || '').trim();
  if (name) return name;
  if (ws.kind === 'video') return `镜头工作区 ${ws.id}`;
  return `工作区 ${ws.id}`;
}

/* The tab strip of one panel. */
function wsTabsHtml(kind) {
  const list = wsByKind(kind);
  if (!list.length) return '';
  const active = activeWsId(kind);
  return `
    <div class="ws-tabs" data-ws-tabs="${esc(kind)}" role="tablist">
      ${list.map((w) => {
        const on = w.id === active;
        const n = w.kind === 'video'
          ? (w.promptText ? '✓' : '')
          : (wsImageCount(w) || '');
        return `
          <button class="ws-tab${on ? ' active' : ''}" role="tab"
                  aria-selected="${on ? 'true' : 'false'}"
                  data-ws-tab="${esc(w.id)}" data-ws-tabkind="${esc(kind)}">
            <span class="ws-tab-name">${esc(wsTabLabel(w))}</span>
            ${n ? `<span class="ws-tab-badge">${esc(String(n))}</span>` : ''}
          </button>`;
      }).join('')}
    </div>`;
}

/* Show one workspace of a panel and hide the others. */
function applyWsTabs(kind) {
  const host = wsTabHost(kind);
  if (!host) return;
  const active = activeWsId(kind);
  // Every workspace sits in its own panel; only the open one shows.
  host.querySelectorAll('[data-ws-panel]').forEach((el) => {
    el.hidden = el.dataset.wsPanel !== active;
  });
  const strip = host.querySelector('[data-ws-tabs]');
  if (strip) {
    strip.querySelectorAll('.ws-tab').forEach((tab) => {
      const on = tab.dataset.wsTab === active;
      tab.classList.toggle('active', on);
      tab.setAttribute('aria-selected', on ? 'true' : 'false');
    });
  }
}

/* The element that holds the workspaces of one panel. */
function wsTabHost(kind) {
  return kind === 'charsheet' ? $('#charWorkspaces')
    : kind === 'video' ? $('#videoWorkspaces')
      : $('#workspaces');
}

/* Draw the workspace list of one panel as tabs. */
function renderWsPanel(kind, cardHtmlFn) {
  const host = wsTabHost(kind);
  if (!host) return;
  const list = wsByKind(kind);
  if (!list.length) {
    host.innerHTML = kind === 'video'
      ? '<p class="empty">还没有工作区。点右上角「+ 添加工作区」，或从分镜表导入。</p>'
      : '<p class="empty">还没有工作区。点「+ 添加工作区」新建一个。</p>';
    return;
  }
  const active = activeWsId(kind);
  host.innerHTML = wsTabsHtml(kind)
    + `<div class="ws-panels">${list.map((w) => {
      const on = w.id === active;
      return `<div class="ws-panel" data-ws-panel="${esc(w.id)}"${on ? '' : ' hidden'}>${cardHtmlFn(w)}</div>`;
    }).join('')}</div>`;
}

/* Re-render both workspace lists. */
function renderWorkspaces() {
  renderWsPanel('charsheet', workspaceCardHtml);
  renderWsPanel('frames', workspaceCardHtml);

  // Restore per-workspace control values.
  state.workspaces.forEach((ws) => {
    const sizeEl = $(`[data-ws-size="${ws.id}"]`);
    const modeEl = $(`[data-ws-mode="${ws.id}"]`);
    const countEl = $(`[data-ws-count="${ws.id}"]`);
    if (sizeEl) sizeEl.value = ws.size;
    if (modeEl) modeEl.value = ws.mode;
    if (countEl) countEl.value = ws.count || 1;
  });

  fillPresetOptions();
  renderRefGrids();
  renderGenerated();
  renderFramesSetup();
  renderVideos();
  updateTotalCounts();
  updateWsTabBadges();
}

/* Put the "will make N pictures" number on the tab. */
function updateWsTabBadges() {
  document.querySelectorAll('[data-ws-tab]').forEach((tab) => {
    const ws = wsById(tab.dataset.wsTab);
    if (!ws) return;
    const badge = tab.querySelector('.ws-tab-badge');
    const n = ws.kind === 'video'
      ? (ws.promptText ? '✓' : '')
      : (wsImageCount(ws) || '');
    if (!badge) {
      if (n) {
        const el = document.createElement('span');
        el.className = 'ws-tab-badge';
        el.textContent = String(n);
        tab.appendChild(el);
      }
      return;
    }
    if (n) badge.textContent = String(n);
    else badge.remove();
  });
}

function updateWsCount(ws) {
  const el = $(`#count-${ws.id}`);
  // The number is also shown on the tab of the workspace.
  updateWsTabBadges();
  if (!el) return;
  if (ws.kind === 'video') {
    el.textContent = ws.promptText ? '已填写分镜提示词' : '未填写分镜提示词';
    return;
  }
  const n = wsImageCount(ws);
  el.textContent = n ? `将生成 ${n} 张` : '未填写提示词';
}

/* Update the summary counters of both panels. */
function updateTotalCounts() {
  const chars = wsByKind('charsheet');
  const frames = wsByKind('frames');

  const cEl = $('#charTotalCount');
  if (cEl) {
    const total = chars.reduce((s, ws) => s + wsImageCount(ws), 0);
    cEl.textContent = chars.length ? `${chars.length} 个工作区 · 预计 ${total} 张` : '';
  }

  const fEl = $('#framesTotalCount');
  if (fEl) {
    const total = frames.reduce((s, ws) => s + wsImageCount(ws), 0);
    fEl.textContent = frames.length ? `${frames.length} 个工作区 · 预计 ${total} 张` : '';
  }
}

/* delegated workspace controls */
document.addEventListener('input', (e) => {
  const ta = e.target.closest('textarea[id^="prompt-"]');
  if (ta) {
    const ws = wsById(ta.id.slice('prompt-'.length));
    if (ws) {
      ws.promptText = ta.value;
      updateWsCount(ws);
      updateTotalCounts();
      if (ws.kind === 'video') updateVideoPreview(ws);
      saveSession();
    }
    return;
  }
  const ga = e.target.closest('textarea[id^="general-"]');
  if (ga) {
    const ws = wsById(ga.id.slice('general-'.length));
    if (ws) {
      ws.generalText = ga.value;
      if (ws.kind === 'video') updateVideoPreview(ws);
      saveSession();
    }
    return;
  }
  const nameEl = e.target.closest('[data-ws-name]');
  if (nameEl) {
    const ws = wsById(nameEl.dataset.wsName);
    if (ws) {
      ws.name = nameEl.value.trim() || ws.name;
      // The tab shows the name, so it is redrawn.
      const tab = document.querySelector(`[data-ws-tab="${ws.id}"] .ws-tab-name`);
      if (tab) tab.textContent = wsTabLabel(ws);
      saveSession();
    }
  }
});

document.addEventListener('change', (e) => {
  const modeEl = e.target.closest('[data-ws-mode]');
  if (modeEl) {
    const ws = wsById(modeEl.dataset.wsMode);
    if (ws) { ws.mode = modeEl.value; updateWsCount(ws); updateTotalCounts(); saveSession(); }
    return;
  }
  const sizeEl = e.target.closest('[data-ws-size]');
  if (sizeEl) {
    const ws = wsById(sizeEl.dataset.wsSize);
    if (ws) { ws.size = sizeEl.value; saveSession(); }
    return;
  }
  const countEl = e.target.closest('[data-ws-count]');
  if (countEl) {
    const ws = wsById(countEl.dataset.wsCount);
    if (ws) {
      ws.count = Math.max(1, Math.min(6, Number(countEl.value || 1)));
      updateWsCount(ws); updateTotalCounts(); saveSession();
    }
    return;
  }
  const presetEl = e.target.closest('[data-ws-preset]');
  if (presetEl) {
    const p = state.presets.find((x) => x.id === presetEl.value);
    if (p) {
      const ws = wsById(presetEl.dataset.wsPreset);
      if (!ws) return;
      if (ws.kind === 'video') {
        // For a video the template is the general part; the shot text stays.
        const ga = $(`#general-${ws.id}`);
        if (ga) { ga.value = p.content; ws.generalText = p.content; }
        updateVideoPreview(ws);
      } else {
        const ta = $(`#prompt-${ws.id}`);
        if (ta) { ta.value = p.content; ws.promptText = p.content; }
        updateWsCount(ws);
      }
      updateTotalCounts();
      saveSession();
    }
  }
});

document.addEventListener('click', (e) => {
  // A workspace tab was clicked: show that workspace.
  const tab = e.target.closest('[data-ws-tab]');
  if (tab) {
    const kind = tab.dataset.wsTabkind;
    const id = tab.dataset.wsTab;
    if (kind && id) {
      setActiveWs(kind, id);
      applyWsTabs(kind);
      saveSession();
    }
    return;
  }
  const addChar = e.target.closest('#addCharWorkspace');
  if (addChar) {
    const ws = newWorkspace('charsheet');
    state.workspaces.push(ws);
    setActiveWs('charsheet', ws.id);
    renderWorkspaces();
    saveSession();
    return;
  }
  const addFrame = e.target.closest('#addWorkspace');
  if (addFrame) {
    const ws = newWorkspace('frames');
    state.workspaces.push(ws);
    setActiveWs('frames', ws.id);
    renderWorkspaces();
    saveSession();
    return;
  }
  const rmBtn = e.target.closest('[data-ws-remove]');
  if (rmBtn) {
    const id = rmBtn.dataset.wsRemove;
    const ws = wsById(id);
    state.workspaces = state.workspaces.filter((w) => w.id !== id);
    // The tab that was open is gone, so another one takes its place.
    if (ws && (state.activeWs || {})[ws.kind] === id) {
      setActiveWs(ws.kind, '');
    }
    renderWorkspaces();
    renderVideos();
    saveSession();
    return;
  }
  const clrBtn = e.target.closest('[data-ws-clear]');
  if (clrBtn) {
    const ws = wsById(clrBtn.dataset.wsClear);
    if (ws) ws.refs = [];
    renderRefGrids();
    saveSession();
    return;
  }
  // The reference videos of a video workspace.
  const vPrevBtn = e.target.closest('[data-ws-vprev]');
  if (vPrevBtn) {
    const ws = wsById(vPrevBtn.dataset.wsVprev);
    const ref = ws ? previousVideoRef(ws) : null;
    const status = ws ? $(`#status-${ws.id}`) : null;
    if (!ref) {
      if (status) {
        setStatus(status, '上一镜还没有生成视频（或这是第一个工作区）', 'err');
      }
      return;
    }
    addVideoRef(ws, ref);
    renderVideoRefGrids();
    saveSession();
    if (status) setStatus(status, `已引用上一镜视频：${ref.name}`, 'ok');
    return;
  }
  const vClearBtn = e.target.closest('[data-ws-vclear]');
  if (vClearBtn) {
    const ws = wsById(vClearBtn.dataset.wsVclear);
    if (ws) {
      ws.videoRefs = [];
      renderVideoRefGrids();
      saveSession();
      setStatus($(`#status-${ws.id}`), '已清空参考视频', 'ok');
    }
    return;
  }
  // The first/last frame pictures of a video workspace.
  const fFrameBtn = e.target.closest('[data-ws-fframe]');
  if (fFrameBtn) {
    const ws = wsById(fFrameBtn.dataset.wsFframe);
    if (ws) usePreviousLastFrame(ws);
    return;
  }
  const fClearBtn = e.target.closest('[data-ws-fclear]');
  if (fClearBtn) {
    const ws = wsById(fClearBtn.dataset.wsFclear);
    if (ws) {
      ws.frameRefs = [];
      renderFrameRefGrids();
      saveSession();
      setStatus($(`#status-${ws.id}`), '已清空首尾帧', 'ok');
    }
    return;
  }
  // A first/last frame picture is picked from the generated images.
  const fPickBtn = e.target.closest('[data-ws-fpick]');
  if (fPickBtn) {
    const ws = wsById(fPickBtn.dataset.wsFpick);
    if (!ws) return;
    const role = fPickBtn.dataset.role === 'first_frame'
      ? 'first_frame' : 'last_frame';
    const current = wsFrameRefs(ws).find((r) => r.role === role);
    framePickerMode = { wsId: ws.id, role };
    state.pickerScope = ws.id;
    openPicker('generated', new Set(current ? [current.file] : []));
    return;
  }
  const genBtn = e.target.closest('[data-ws-gen]');
  if (genBtn) {
    const ws = wsById(genBtn.dataset.wsGen);
    // A video workspace makes a video, a picture workspace makes pictures.
    if (ws && ws.kind === 'video') runVideoWorkspace(ws);
    else runWorkspace(ws);
    return;
  }
  const wsDl = e.target.closest('[data-ws-download]');
  if (wsDl) {
    const ws = wsById(wsDl.dataset.wsDownload);
    if (ws && ws.kind === 'video') downloadWorkspaceVideos(ws);
    else downloadWorkspace(wsDl.dataset.wsDownload);
    return;
  }
  const saveBtn = e.target.closest('[data-ws-save]');
  if (saveBtn) {
    saveWsPreset(saveBtn.dataset.wsSave);
    return;
  }
  const delBtn = e.target.closest('[data-ws-del]');
  if (delBtn) {
    deleteWsPreset(delBtn.dataset.wsDel);
  }
});

function saveWsPreset(wsId) {
  const ws = wsById(wsId);
  if (!ws) return;
  const nameEl = $(`[data-ws-preset-name="${wsId}"]`);
  const name = nameEl ? nameEl.value.trim() : '';
  // For a video the template holds the general part, not the shot text.
  const content = ws.kind === 'video'
    ? wsGeneralPrompt(ws).trim()
    : wsPrompt(ws).trim();
  if (!name) { alert('请填写保存名称'); return; }
  if (!content) { alert('提示词内容为空'); return; }
  api('/api/prompts', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ name, content, scope: ws.kind }),
  }).then(loadPresets).then(() => {
    if (nameEl) nameEl.value = '';
  }).catch((err) => alert('保存失败：' + err.message));
}

function deleteWsPreset(wsId) {
  const sel = $(`[data-ws-preset="${wsId}"]`);
  const id = sel ? sel.value : '';
  if (!id) { alert('请先选择要删除的提示词'); return; }
  api('/api/prompts/' + id, { method: 'DELETE' })
    .then(loadPresets)
    .catch((err) => alert('删除失败：' + err.message));
}

/* ---------------- generation ---------------- */

/* How many picture requests may be on the way at the same time.  The
   server and the proxy are much happier with a few at a time than with
   everything at once. */
const GEN_LIMIT = 4;

let genActive = 0;
const genWaiting = [];

/* Run one job, but never more than GEN_LIMIT jobs at the same time. */
function withGenSlot(fn) {
  return new Promise((resolve, reject) => {
    const run = async () => {
      genActive += 1;
      try {
        resolve(await fn());
      } catch (err) {
        reject(err);
      } finally {
        genActive -= 1;
        const next = genWaiting.shift();
        if (next) next();
      }
    };
    if (genActive < GEN_LIMIT) run();
    else genWaiting.push(run);
  });
}

/* Reload the list of generated pictures.  Several workspaces can finish
   at the same time, so they share one reload instead of each doing its
   own. */
let genReloadPromise = null;
function reloadGenerated() {
  if (!genReloadPromise) {
    genReloadPromise = api('/api/generated')
      .then((out) => { state.generated = out.generated; })
      .finally(() => { genReloadPromise = null; });
  }
  return genReloadPromise;
}

async function runWorkspace(ws) {
  if (!ws) return;
  const prompts = wsShots(ws);
  if (!prompts.length) { alert(`「${ws.name}」还没有提示词`); return; }

  const perPrompt = ws.kind === 'charsheet' ? (ws.count || 1) : 1;
  const total = prompts.length * perPrompt;

  const btn = $(`[data-ws-gen="${ws.id}"]`);
  const status = $(`#status-${ws.id}`);
  busy(btn, true, '生成中…');

  const created = [];
  let done = 0;
  let failed = null;

  /* The shots of one workspace are sent at the same time as far as the
     limit allows — they do not depend on each other. */
  const jobs = [];
  for (let i = 0; i < prompts.length; i++) {
    for (let k = 0; k < perPrompt; k++) {
      jobs.push(async () => {
        if (failed) return;
        done += 1;
        setStatus(status, `共 ${total} 张，正在生成第 ${done} 张…`, 'busy');
        const out = await withGenSlot(() => api('/api/generate', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            project_id: state.projectId,
            prompt: prompts[i],
            refs: ws.refs,
            size: ws.size,
            count: 1,
          }),
        }));
        created.push(...out.results);
      });
    }
  }

  await Promise.all(jobs.map((job) => job().catch((err) => {
    if (!failed) failed = err;
  })));

  if (failed) {
    setStatus(status, `第 ${done}/${total} 张失败：${failed.message}`, 'err');
    busy(btn, false);
    return false;
  }

  await reloadGenerated();
  ws.results = created.map((c) => c.file);
  ws.prompts = prompts;
  renderGenerated();
  setStatus(status, `已生成 ${created.length} 张`, 'ok');
  busy(btn, false);
  saveSession();
  return true;
}

/* Batch-run every workspace of one panel.  The workspaces are run side by
   side; the limit of open requests is shared by all of them. */
async function batchGenerate(kind, skipEmpty) {
  const list = wsByKind(kind).filter((ws) => !skipEmpty || wsShots(ws).length);
  const status = $(kind === 'charsheet' ? '#charBatchStatus' : '#batchStatus');
  if (!list.length) {
    setStatus(status, skipEmpty ? '没有填提示词的工作区' : '请先添加工作区', 'err');
    return;
  }

  const total = list.reduce((s, ws) => s + wsImageCount(ws), 0);
  let done = 0;
  let failed = 0;
  let running = 0;

  await Promise.all(list.map((ws) => (async () => {
    running += 1;
    setStatus(status, `正在生成 ${running}/${list.length} 个工作区：${ws.name}…`, 'busy');
    const ok = await runWorkspace(ws);
    if (ok) done += 1; else failed += 1;
    running -= 1;
  })()));

  setStatus(
    status,
    failed
      ? `完成：${done}/${list.length} 个工作区成功，${failed} 个失败`
      : `全部完成：${list.length} 个工作区，共 ${total} 张`,
    failed ? 'err' : 'ok'
  );
}

$('#batchGenerate').addEventListener('click', () => batchGenerate('frames', false));
$('#batchGenerateEmpty').addEventListener('click', () => batchGenerate('frames', true));
$('#charBatchGenerate').addEventListener('click', () => batchGenerate('charsheet', false));
$('#charBatchGenerateEmpty').addEventListener('click', () => batchGenerate('charsheet', true));

/* ---------------- 4. quick setup buttons ---------------- */

$('#framesPickPages').addEventListener('click', () => {
  framesPickerMode = 'pages';
  state.pickerScope = null;
  openPicker('pages', new Set(state.framesPages || []));
});

$('#framesPickAllPages').addEventListener('click', () => {
  state.framesPages = state.pages.map((p) => p.file);
  buildFrameWorkspaces();
  renderFramesSetup();
  setStatus($('#batchStatus'), `已为 ${state.framesPages.length} 个画面创建工作区`, 'ok');
});

$('#framesPickGenerated').addEventListener('click', () => {
  framesPickerMode = 'generated';
  state.pickerScope = null;
  openPicker('generated', new Set(state.framesExtraRefs || []));
});

/* Add the chosen pictures to the reference images of every workspace.

   The pictures that are already there are kept — they are only added. */
$('#framesApplyGenerated').addEventListener('click', () => {
  const extras = state.framesExtraRefs || [];
  const list = wsByKind('frames');
  if (!extras.length) {
    setStatus($('#batchStatus'), '请先点「选择已生成图…」勾选图片', 'err');
    return;
  }
  if (!list.length) {
    setStatus($('#batchStatus'), '还没有工作区，请先选择 PDF 画面', 'err');
    return;
  }
  applyExtraRefsToAll();
  setStatus($('#batchStatus'),
    `已把 ${extras.length} 张已生成图追加到 ${list.length} 个工作区的参考图`, 'ok');
});

$('#framesClearSetup').addEventListener('click', () => {
  state.framesPages = [];
  state.framesExtraRefs = [];
  buildFrameWorkspaces();
  applyExtraRefsToAll();
  renderFramesSetup();
  setStatus($('#batchStatus'), '已清空选择', 'ok');
});

/* Apply the chosen template to every workspace of section 4. */
$('#framesApplyPreset').addEventListener('click', () => {
  const sel = $('#framesPreset');
  const p = state.presets.find((x) => x.id === (sel ? sel.value : ''));
  if (!p) { setStatus($('#batchStatus'), '请先选择一个提示词', 'err'); return; }
  const list = wsByKind('frames');
  if (!list.length) {
    setStatus($('#batchStatus'), '还没有工作区，请先选择 PDF 画面', 'err');
    return;
  }
  list.forEach((ws) => {
    ws.promptText = p.content;
    const ta = $(`#prompt-${ws.id}`);
    if (ta) ta.value = p.content;
    updateWsCount(ws);
  });
  updateTotalCounts();
  saveSession();
  setStatus($('#batchStatus'), `已应用到 ${list.length} 个工作区`, 'ok');
});

$('#framesDelPreset').addEventListener('click', () => {
  const sel = $('#framesPreset');
  const id = sel ? sel.value : '';
  if (!id) { alert('请先选择要删除的提示词'); return; }
  api('/api/prompts/' + id, { method: 'DELETE' })
    .then(loadPresets)
    .catch((err) => alert('删除失败：' + err.message));
});

/* ---------------- download ---------------- */

/* Download every image produced by one workspace as a ZIP. */
async function downloadWorkspace(wsId) {
  const ws = wsById(wsId);
  if (!ws) return;
  const files = state.generated
    .filter((g) => ws.results.includes(g.file))
    .map((g) => g.file);
  if (!files.length) { alert(`「${ws.name}」还没有生成结果`); return; }
  try {
    const name = await downloadZip(files, ws.name);
    setStatus($('#batchStatus'), `已下载 ${files.length} 张：${name}`, 'ok');
  } catch (err) {
    setStatus($('#batchStatus'), '下载失败：' + err.message, 'err');
  }
}

/* Download every video of one workspace as a ZIP. */
async function downloadWorkspaceVideos(ws) {
  const files = state.videos
    .filter((v) => ws.results.includes(v.file))
    .map((v) => v.file);
  if (!files.length) { alert(`「${ws.name}」还没有生成视频`); return; }
  try {
    const name = await downloadVideoZip(files, ws.name);
    setStatus($('#videoBatchStatus'), `已下载 ${files.length} 个视频：${name}`, 'ok');
  } catch (err) {
    setStatus($('#videoBatchStatus'), '下载失败：' + err.message, 'err');
  }
}

/* Toggle between "everything" and "nothing" selected. */
function toggleSelectAll() {
  const all = state.generated.map((g) => g.file);
  const allSelected = all.length > 0 && all.every((f) => state.downloadSelection.has(f));
  if (allSelected) {
    state.downloadSelection.clear();
    state.downloadSelectAll = false;
  } else {
    state.downloadSelection = new Set(all);
    state.downloadSelectAll = false;
  }
  renderGenerated();
}

$('#selectAllToggle').addEventListener('click', toggleSelectAll);
$('#charSelectAllToggle').addEventListener('click', toggleSelectAll);

/* Download the ticked images (or everything when nothing specific is ticked). */
$('#downloadSelected').addEventListener('click', async () => {
  const files = Array.from(state.downloadSelection);
  if (!files.length) { alert('请先点击图片左上角的按钮勾选要下载的图片'); return; }
  try {
    const name = await downloadZip(files, 'selected');
    setStatus($('#batchStatus'), `已下载 ${files.length} 张：${name}`, 'ok');
  } catch (err) {
    setStatus($('#batchStatus'), '下载失败：' + err.message, 'err');
  }
});

/* Download everything as one ZIP. */
$('#downloadAll').addEventListener('click', async () => {
  const files = state.generated.map((g) => g.file);
  if (!files.length) { alert('还没有生成任何图片'); return; }
  try {
    const name = await downloadZip(files, 'storyboard');
    setStatus($('#batchStatus'), `已下载全部 ${files.length} 张：${name}`, 'ok');
  } catch (err) {
    setStatus($('#batchStatus'), '下载失败：' + err.message, 'err');
  }
});

/* Character-sheet result downloads. */
$('#charDownloadAll').addEventListener('click', async () => {
  const files = state.generated.map((g) => g.file);
  if (!files.length) { alert('还没有生成任何图片'); return; }
  try {
    await downloadZip(files, 'character-sheets');
  } catch (err) {
    setStatus($('#charBatchStatus'), '下载失败：' + err.message, 'err');
  }
});

$('#charDownloadSelected').addEventListener('click', async () => {
  const files = Array.from(state.downloadSelection);
  if (!files.length) { alert('请先点击图片左上角的按钮勾选要下载的图片'); return; }
  try {
    await downloadZip(files, 'selected');
  } catch (err) {
    setStatus($('#charBatchStatus'), '下载失败：' + err.message, 'err');
  }
});

/* ---------------- generated results ---------------- */

/* Save a blob response to disk under the given filename. */
function saveBlob(blob, filename) {
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = filename || 'download';
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 2000);
}

/* Parse the filename out of a Content-Disposition header. */
function filenameFromDisposition(header, fallback) {
  if (!header) return fallback;
  const star = /filename\*=UTF-8''([^;]+)/i.exec(header);
  if (star) {
    try { return decodeURIComponent(star[1]); } catch (e) { /* fall through */ }
  }
  const plain = /filename="?([^";]+)"?/i.exec(header);
  return plain ? plain[1] : fallback;
}

/* Download a single image.

   The file is fetched first so a failure can be reported in the page.
   A plain <a download> link would happily save the server's JSON error
   as a file — the user would get a "picture" that is really an error
   message. */
async function downloadOne(file) {
  const url = '/api/download/' + encodeURIComponent(file)
    + (state.projectId ? '?project=' + encodeURIComponent(state.projectId) : '');
  try {
    const res = await fetch(url);
    if (!res.ok) {
      let msg = `HTTP ${res.status}`;
      try {
        const j = await res.json();
        if (j.error || j.detail) msg = j.error || j.detail;
      } catch (e) { /* not json */ }
      throw new Error(msg);
    }
    const name = filenameFromDisposition(
      res.headers.get('content-disposition'), file);
    saveBlob(await res.blob(), name);
  } catch (err) {
    alert('下载失败：' + err.message);
  }
}

/* Download several images as one ZIP. */
async function downloadZip(files, archiveName) {
  if (!files.length) { alert('请先选择要下载的图片'); return null; }
  const res = await fetch('/api/download/zip', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      files,
      name: archiveName,
      project_id: state.projectId,
    }),
  });
  if (!res.ok) {
    let msg = `HTTP ${res.status}`;
    try {
      const j = await res.json();
      if (j.error) msg = j.error;
    } catch (e) { /* not json */ }
    throw new Error(msg);
  }
  const blob = await res.blob();
  const name = filenameFromDisposition(
    res.headers.get('content-disposition'), (archiveName || 'images') + '.zip');
  saveBlob(blob, name);
  return name;
}

/* The picked videos, packed into one ZIP. */
async function downloadVideoZip(files, archiveName) {
  if (!files.length) { alert('没有可下载的视频'); return null; }
  const res = await fetch('/api/videos/download-zip', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      files,
      name: archiveName,
      project_id: state.projectId,
    }),
  });
  if (!res.ok) {
    let msg = `HTTP ${res.status}`;
    try {
      const j = await res.json();
      if (j.error || j.detail) msg = j.error || j.detail;
    } catch (e) { /* not json */ }
    throw new Error(msg);
  }
  const blob = await res.blob();
  const name = filenameFromDisposition(
    res.headers.get('content-disposition'), (archiveName || 'videos') + '.zip');
  saveBlob(blob, name);
  return name;
}

/* Files currently ticked for download, honouring the "select all" flag. */
function selectedFiles(scope) {
  if (scope === 'all') {
    if (state.downloadSelectAll) return state.generated.map((g) => g.file);
  }
  return Array.from(state.downloadSelection);
}

function toggleDownloadSelection(file) {
  if (state.downloadSelection.has(file)) state.downloadSelection.delete(file);
  else state.downloadSelection.add(file);
  syncDownloadUI();
}

function syncDownloadUI() {
  const n = state.downloadSelection.size;
  const label = $('#downloadCount');
  if (label) {
    label.textContent = n ? `已选 ${n} 张` : (state.downloadSelectAll ? `全部 ${state.generated.length} 张` : '');
  }
  const btn = $('#downloadSelected');
  if (btn) {
    btn.disabled = n === 0 && !state.downloadSelectAll;
    btn.textContent = n ? `下载选中 (${n})` : (state.downloadSelectAll ? `下载全部 (${state.generated.length})` : '下载选中');
  }
  const charBtn = $('#charDownloadSelected');
  if (charBtn) {
    charBtn.disabled = n === 0;
    charBtn.textContent = n ? `下载选中 (${n})` : '下载选中';
  }
  document.querySelectorAll('[data-dl-check]').forEach((el) => {
    const on = state.downloadSelection.has(el.dataset.dlCheck);
    el.classList.toggle('checked', on);
    el.textContent = on ? '✓' : '';
  });
}

function buildResultCard(g, onOpen, scope) {
  const el = document.createElement('div');
  el.className = 'item wide';
  el.innerHTML = `<img src="${esc(g.url)}" loading="lazy">
    <button class="dl-check" data-dl-check="${esc(g.file)}" title="选中以批量下载"></button>
    <button class="dl-one" title="下载这张">↓</button>
    <button class="del">删除</button>`;

  const check = el.querySelector('.dl-check');
  check.addEventListener('click', (e) => {
    e.stopPropagation();
    toggleDownloadSelection(g.file);
  });

  const dl = el.querySelector('.dl-one');
  dl.addEventListener('click', (e) => {
    e.stopPropagation();
    downloadOne(g.file);
  });

  el.querySelector('.del').addEventListener('click', async (e) => {
    e.stopPropagation();
    await api('/api/generated/' + g.file, { method: 'DELETE' });
    state.generated = state.generated.filter((x) => x.file !== g.file);
    state.downloadSelection.delete(g.file);
    state.workspaces.forEach((ws) => {
      ws.results = ws.results.filter((x) => x !== g.file);
    });
    renderGenerated();
    renderRefGrids();
  });
  el.addEventListener('click', () => onOpen && onOpen(g));
  // The picture can be opened big, to look at it closely.
  el.appendChild(zoomButton(g.url, g.file));
  return el;
}

function renderGenerated() {
  // Section 2 and section 4 each get their own "all results" grid.
  [['#charResults', '#charCountOut'], ['#frameResultsAll', '#frameAllCountOut']].forEach(([gridSel, countSel]) => {
    const grid = $(gridSel);
    if (!grid) return;
    grid.innerHTML = '';
    state.generated.forEach((g) => {
      grid.appendChild(buildResultCard(g, (item) => openPicker('generated', new Set([item.file]))));
    });
    const out = $(countSel);
    if (out) out.textContent = state.generated.length ? `${state.generated.length} 张` : '';
  });

  // Per-workspace result grids: only that workspace's own output.
  state.workspaces.forEach((ws) => {
    const grid = $(`#results-${ws.id}`);
    if (!grid) return;
    grid.innerHTML = '';
    const mine = state.generated.filter((g) => ws.results.includes(g.file));
    mine.forEach((g) => {
      grid.appendChild(buildResultCard(g, (item) => openPicker('generated', new Set([item.file]))));
    });
    const out = $(`#res-${ws.id}`);
    if (out) out.textContent = mine.length ? `${mine.length} 张` : '';
    const dl = $(`[data-ws-download="${ws.id}"]`);
    if (dl) {
      dl.disabled = !mine.length;
      dl.textContent = mine.length ? `下载本工作区 (${mine.length})` : '下载本工作区';
    }
  });

  // Drop selections that no longer exist on disk.
  const live = new Set(state.generated.map((g) => g.file));
  state.downloadSelection.forEach((f) => { if (!live.has(f)) state.downloadSelection.delete(f); });
  syncDownloadUI();
}

/* Upload pictures into the result pool of the open book.

   The uploaded files land in the folder of this book, so they behave
   exactly like generated images: they can be used as reference images,
   added to a workspace, or put into the storyboard sheet. */
async function uploadToResults(input, statusSel, scope) {
  const files = input.files;
  if (!files || !files.length) return;
  const status = $(statusSel);
  setStatus(status, `正在上传 ${files.length} 张…`, 'busy');
  try {
    const fd = new FormData();
    Array.from(files).forEach((f) => fd.append('files', f));
    fd.append('project_id', state.projectId);
    const out = await api('/api/shotboard/upload', { method: 'POST', body: fd });
    const uploaded = out.images || [];

    // Merge the new files into the list of results.
    uploaded.forEach((img) => {
      if (state.generated.some((g) => g.file === img.file)) return;
      state.generated.push({
        file: img.file,
        url: img.url,
        task_id: '',
        prompt: '',
        refs: [],
        model: '',
        size: '',
        project: state.projectId,
      });
    });
    state.generated.sort((a, b) => (a.file > b.file ? 1 : -1));
    renderGenerated();
    renderRefGrids();
    setStatus(status, `已上传 ${uploaded.length} 张到结果池`, 'ok');
  } catch (err) {
    setStatus(status, '上传失败：' + err.message, 'err');
  } finally {
    input.value = '';   // allow re-uploading the same file
  }
}

$('#charUploadBtn').addEventListener('click', () => $('#charUploadInput').click());
$('#charUploadInput').addEventListener('change', (e) =>
  uploadToResults(e.target, '#charBatchStatus', 'charsheet'));

$('#frameUploadBtn').addEventListener('click', () => $('#frameUploadInput').click());
$('#frameUploadInput').addEventListener('change', (e) =>
  uploadToResults(e.target, '#batchStatus', 'frames'));

function renderMontage(m, sel = '#montageBox') {
  const box = $(sel);
  if (!box) return;
  box.innerHTML = '';
  if (!m) { box.innerHTML = '<p class="empty">尚未拼接</p>'; return; }
  const img = document.createElement('img');
  img.src = m.url;
  box.appendChild(img);
}

/* ---------------- 3. storyboard ---------------- */

/* Fill the model dropdown from the server config. */
async function loadSbModels() {
  const sel = $('#sbModel');
  if (!sel) return;
  let models = [];
  let current = '';
  let cfg = {};
  try {
    cfg = await api('/api/config');
    models = cfg.storyboard_models || [];
    current = cfg.storyboard_model || '';
  } catch (e) { /* fall back to the default below */ }
  if (!models.length) {
    models = [{ id: 'gpt-4o', label: 'gpt-4o（看图，推荐）' },
               { id: 'claude-opus-5-5', label: 'Claude Opus 5.5（看图，最强）' },
               { id: 'deepseek-chat', label: 'deepseek-chat（只看文字）' }];
    current = 'gpt-4o';
  }
  sel.innerHTML = models
    .map((m) => `<option value="${esc(m.id)}">${esc(m.label)}</option>`)
    .join('');
  const wanted = state.sbModel || current;
  if (models.some((m) => m.id === wanted)) sel.value = wanted;
  else sel.value = models[0].id;
  state.sbModel = sel.value;

  // The thinking setting and the token limit, with the server's values
  // as the starting point.
  const think = $('#sbThinking');
  if (think) {
    const wantedThink = state.sbThinking || cfg.storyboard_thinking || 'disabled';
    const ok = Array.from(think.options).some((o) => o.value === wantedThink);
    think.value = ok ? wantedThink : 'disabled';
    state.sbThinking = think.value;
  }
  const maxTok = $('#sbMaxTokens');
  if (maxTok) {
    const wantedMax = String(state.sbMaxTokens || cfg.storyboard_max_tokens || 32000);
    const ok = Array.from(maxTok.options).some((o) => o.value === wantedMax);
    maxTok.value = ok ? wantedMax : '32000';
    state.sbMaxTokens = parseInt(maxTok.value, 10) || 32000;
  }
}

$('#sbThinking') && $('#sbThinking').addEventListener('change', () => {
  state.sbThinking = $('#sbThinking').value;
  saveSession();
});

$('#sbMaxTokens') && $('#sbMaxTokens').addEventListener('change', () => {
  state.sbMaxTokens = parseInt($('#sbMaxTokens').value, 10) || 32000;
  saveSession();
});

$('#sbModel').addEventListener('change', () => {
  state.sbModel = $('#sbModel').value;
  saveSession();
});

/* --- where the script gets its pictures: the PDF or the stitched image --- */

/* Fill the list of the stitched pictures and show the right hint. */
function renderSbSource() {
  const sel = $('#sbStitch');
  const wrap = $('#sbStitchWrap');
  const hint = $('#sbSourceHint');
  if (!sel) return;
  const wanted = state.sbStitch;
  sel.innerHTML = state.stitches.length
    ? state.stitches.map((s) => `<option value="${esc(s.file)}">${esc(s.file)}（${s.count || 0} 张）</option>`).join('')
    : '<option value="">（还没有拼接图片）</option>';
  if (wanted && state.stitches.some((s) => s.file === wanted)) {
    sel.value = wanted;
  }
  const source = $('#sbSource').value || 'pdf';
  state.sbSource = source;
  const useStitch = source === 'stitch';
  if (wrap) wrap.style.display = useStitch ? '' : 'none';
  if (hint) {
    hint.innerHTML = useStitch
      ? '「按拼接的图片生成」：只把第 1 步拼好的那一张大图交给模型，'
        + '模型按页面顺序从上到下读这张图来写分镜。'
      : '「按原 PDF 生成」：把 PDF 的文字和每一页插图一起交给模型，逐页写分镜。'
        + '「按拼接的图片生成」：只把第 1 步拼好的那一张大图交给模型。';
  }
}

$('#sbSource').addEventListener('change', () => {
  state.sbSource = $('#sbSource').value;
  renderSbSource();
  saveSession();
});

$('#sbStitch').addEventListener('change', () => {
  state.sbStitch = $('#sbStitch').value;
  saveSession();
});

$('#genSbBtn').addEventListener('click', async () => {
  const btn = $('#genSbBtn');
  const status = $('#sbStatus');
  busy(btn, true, '生成中…');
  const refs = state.sbRefs.map((r) => r.file);
  const model = $('#sbModel').value || '';
  const source = $('#sbSource').value || 'pdf';
  const stitch = $('#sbStitch').value || '';
  if (source === 'stitch' && !stitch) {
    setStatus(status, '请先在第 1 步拼接一张图片，或选一张已拼接的图片', 'err');
    busy(btn, false);
    return;
  }
  const what = source === 'stitch'
    ? `正在阅读拼接好的整本图片${stitch ? `（${stitch}）` : ''}…`
    : '模型正在阅读绘本文字和插图…';
  setStatus(status, refs.length ? `${what} 和 ${refs.length} 张参考图…` : what, 'busy');
  try {
    const out = await api('/api/storyboard', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        project_id: state.projectId,
        prompt: $('#sbPrompt').value.trim(),
        refs: refs,
        model: model,
        source: source,
        stitch: source === 'stitch' ? stitch : '',
        thinking: $('#sbThinking') ? $('#sbThinking').value : '',
        max_tokens: $('#sbMaxTokens') ? parseInt($('#sbMaxTokens').value, 10) : 0,
      }),
    });
    state.storyboard = out.storyboard || '';
    state.sbPrompt = $('#sbPrompt').value.trim();
    state.sbModel = model;
    state.sbThinking = $('#sbThinking') ? $('#sbThinking').value : state.sbThinking;
    state.sbMaxTokens = $('#sbMaxTokens')
      ? parseInt($('#sbMaxTokens').value, 10) : state.sbMaxTokens;
    state.sbSource = source;
    state.sbStitch = source === 'stitch' ? stitch : '';
    renderMarkdown(out.storyboard);
    sbVersionId = null;
    refreshSbShots();
    setStatus(status, `完成（${model}，${source === 'stitch' ? '按拼接图' : '按原 PDF'}）`, 'ok');
    saveSession();
  } catch (e) {
    setStatus(status, '失败：' + e.message, 'err');
  } finally {
    busy(btn, false);
  }
});

/* --- reference images for the storyboard script --- */

/* Draw the thumbnails of the reference images. */
function renderSbRefs() {
  const grid = $('#sbRefsGrid');
  if (!grid) return;
  if (!state.sbRefs.length) {
    grid.innerHTML = '<p class="empty">未选择参考图（可选）</p>';
  } else {
    grid.innerHTML = state.sbRefs.map((r) => `
      <div class="item wide selected" data-sbref="${esc(r.file)}" title="${esc(r.name)}">
        <img src="${esc(r.url)}" loading="lazy">
        <span class="tag">REF</span>
        ${zoomButtonHtml(r.url, r.name || r.file)}
        <button class="del">移除</button>
      </div>`).join('');
  }
  const count = $('#sbRefsCount');
  if (count) count.textContent = state.sbRefs.length ? `${state.sbRefs.length} 张` : '';
}

/* Click "移除" on a reference image to drop it. */
document.addEventListener('click', (e) => {
  const rm = e.target.closest('[data-sbref] .del');
  if (!rm) return;
  e.stopPropagation();
  const file = rm.closest('[data-sbref]').dataset.sbref;
  state.sbRefs = state.sbRefs.filter((r) => r.file !== file);
  renderSbRefs();
  saveSession();
  api('/api/storyboard/refs/delete', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ file }),
  }).catch(() => { /* the picture is gone from the list either way */ });
});

$('#sbRefsUpload').addEventListener('click', () => $('#sbRefsFile').click());

$('#sbRefsFile').addEventListener('change', async () => {
  const files = Array.from($('#sbRefsFile').files || []);
  if (!files.length) return;
  const btn = $('#sbRefsUpload');
  busy(btn, true, '上传中…');
  try {
    const fd = new FormData();
    files.forEach((f) => fd.append('files', f));
    fd.append('project_id', state.projectId);
    const out = await api('/api/storyboard/refs', { method: 'POST', body: fd });
    (out.refs || []).forEach((r) => state.sbRefs.push(r));
    renderSbRefs();
    saveSession();
    setStatus($('#sbStatus'), `已添加 ${out.refs.length} 张参考图`, 'ok');
  } catch (e) {
    setStatus($('#sbStatus'), '上传失败：' + e.message, 'err');
  } finally {
    busy(btn, false);
    $('#sbRefsFile').value = '';   // allow re-uploading the same file
  }
});

$('#sbRefsClear').addEventListener('click', async () => {
  const refs = state.sbRefs.slice();
  state.sbRefs = [];
  renderSbRefs();
  saveSession();
  refs.forEach((r) => {
    api('/api/storyboard/refs/delete', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ file: r.file }),
    }).catch(() => {});
  });
  setStatus($('#sbStatus'), '已清空参考图', '');
});

/* Remember whatever the user types into the storyboard prompt. */
$('#sbPrompt').addEventListener('input', () => {
  state.sbPrompt = $('#sbPrompt').value;
  saveSession();
});

/* Upload an existing storyboard script instead of generating one. */
$('#uploadSbBtn').addEventListener('click', () => $('#sbFile').click());

$('#sbFile').addEventListener('change', async () => {
  const f = $('#sbFile').files[0];
  if (!f) return;
  const btn = $('#uploadSbBtn');
  const status = $('#sbStatus');
  busy(btn, true, '读取中…');
  setStatus(status, `正在读取 ${f.name}…`, 'busy');
  try {
    const fd = new FormData();
    fd.append('file', f);
    fd.append('project_id', state.projectId);
    const out = await api('/api/storyboard/upload', { method: 'POST', body: fd });
    state.storyboard = out.storyboard || '';
    renderMarkdown(state.storyboard);
    sbVersionId = null;
    refreshSbShots();
    saveSession();
    const shots = out.shots || 0;
    const extra = shots ? `，识别出 ${shots} 个镜头（可在第 5 部分点「按分镜脚本排版」）` : '';
    setStatus(status, `已导入 ${out.filename}${extra}`, shots ? 'ok' : '');
  } catch (e) {
    setStatus(status, '导入失败：' + e.message, 'err');
  } finally {
    busy(btn, false);
    $('#sbFile').value = '';   // allow re-uploading the same file
  }
});

/* Download the script as a Markdown file. */
$('#exportSbMd').addEventListener('click', () => {
  const text = sbVersionId ? sbViewScript : state.storyboard;
  if (!text.trim()) { alert('还没有分镜脚本'); return; }
  saveBlob(new Blob([text], { type: 'text/markdown;charset=utf-8' }), '分镜脚本.md');
});

/* Download the script as a plain text file. */
$('#exportSbTxt').addEventListener('click', () => {
  const text = sbVersionId ? sbViewScript : state.storyboard;
  if (!text.trim()) { alert('还没有分镜脚本'); return; }
  saveBlob(new Blob([text], { type: 'text/plain;charset=utf-8' }), '分镜脚本.txt');
});

/* Download the script and its shots as JSON. */
$('#exportSbJson').addEventListener('click', () => {
  const text = sbVersionId ? sbViewScript : state.storyboard;
  if (!text.trim()) { alert('还没有分镜脚本'); return; }
  const data = {
    title: '分镜脚本',
    exported: new Date().toISOString(),
    script: text,
    shots: sbShots || [],
  };
  saveBlob(new Blob([JSON.stringify(data, null, 2)],
    { type: 'application/json;charset=utf-8' }), '分镜脚本.json');
});

$('#copySb').addEventListener('click', async () => {
  const text = $('#sbOutput').innerText;
  try {
    await navigator.clipboard.writeText(text);
    $('#copySb').textContent = '已复制';
    setTimeout(() => ($('#copySb').textContent = '复制全文'), 1400);
  } catch (e) {
    alert('复制失败');
  }
});

/* very small markdown renderer */
function renderMarkdown(md) {
  if (!md) { $('#sbOutput').innerHTML = '<p class="empty">尚未生成分镜脚本</p>'; return; }
  const lines = md.split('\n');
  let html = '';
  let inCode = false;
  let inTable = false;
  let listType = null;

  const inline = (s) => esc(s)
    .replace(/`([^`]+)`/g, '<code>$1</code>')
    .replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>')
    .replace(/(^|\s)\*([^*\n]+)\*/g, '$1<em>$2</em>')
    .replace(/\[([^\]]+)\]\(([^)]+)\)/g, '<a href="$2" target="_blank" rel="noopener">$1</a>');

  const closeList = () => { if (listType) { html += `</${listType}>`; listType = null; } };
  const closeTable = () => { if (inTable) { html += '</tbody></table>'; inTable = false; } };

  for (const raw of lines) {
    const line = raw.replace(/\s+$/, '');

    if (line.trim().startsWith('```')) {
      if (inCode) { html += '</code></pre>'; inCode = false; }
      else { closeList(); closeTable(); html += '<pre><code>'; inCode = true; }
      continue;
    }
    if (inCode) { html += esc(raw) + '\n'; continue; }

    const h = line.match(/^(#{1,6})\s+(.*)$/);
    if (h) { closeList(); closeTable(); html += `<h${h[1].length}>${inline(h[2])}</h${h[1].length}>`; continue; }

    if (/^\s*([-*_])\s*\1\s*\1[\s\-*_]*$/.test(line)) { closeList(); closeTable(); html += '<hr>'; continue; }

    if (line.includes('|') && line.trim().startsWith('|')) {
      const cells = line.trim().slice(1, -1).split('|').map((c) => c.trim());
      if (/^[-: ]+$/.test(cells.join(''))) continue;
      if (!inTable) {
        closeList();
        html += '<table><thead><tr>' + cells.map((c) => `<th>${inline(c)}</th>`).join('') + '</tr></thead><tbody>';
        inTable = true;
      } else {
        html += '<tr>' + cells.map((c) => `<td>${inline(c)}</td>`).join('') + '</tr>';
      }
      continue;
    }
    closeTable();

    const ul = line.match(/^\s*[-*+]\s+(.*)$/);
    const ol = line.match(/^\s*\d+[.)]\s+(.*)$/);
    if (ul) {
      if (listType !== 'ul') { closeList(); html += '<ul>'; listType = 'ul'; }
      html += `<li>${inline(ul[1])}</li>`; continue;
    }
    if (ol) {
      if (listType !== 'ol') { closeList(); html += '<ol>'; listType = 'ol'; }
      html += `<li>${inline(ol[1])}</li>`; continue;
    }
    closeList();

    if (line.trim().startsWith('>')) {
      html += `<blockquote>${inline(line.trim().slice(1).trim())}</blockquote>`; continue;
    }
    if (!line.trim()) { continue; }
    html += `<p>${inline(line)}</p>`;
  }
  closeList(); closeTable();
  if (inCode) html += '</code></pre>';
  $('#sbOutput').innerHTML = html;
}

/* ---------------- 3c. script shot list + saved versions ---------------- */

/* The shots of the current script, as shown in the 镜头清单 table. */
let sbShots = [];
/* The saved version we are looking at (null = the live script). */
let sbVersionId = null;
/* The script text we are currently showing (live script or a version). */
let sbViewScript = '';

/* Columns shown in the 镜头清单 table — the columns of the script, so
   nothing the script wrote is hidden from view. */
function sbShotCols() {
  return shotColumns();
}

/* Draw the 镜头清单 table from sbShots. */
function renderSbShots() {
  const tbody = $('#sbShotRows');
  if (!tbody) return;
  // The header has the columns of the script.
  renderShotHeaders();
  tbody.innerHTML = '';
  const cols = sbShotCols();
  if (!sbShots.length) {
    tbody.innerHTML = `<tr><td colspan="${cols.length + 1}" class="none">还没有镜头</td></tr>`;
  }
  sbShots.forEach((row, i) => {
    const tr = document.createElement('tr');
    if (row._line === undefined || row._line === null) tr.classList.add('is-blank');
    cols.forEach((c) => {
      const td = document.createElement('td');
      const val = row[c.key] || '';
      if (c.key === 'no') {
        td.className = 'col-no';
        td.innerHTML = `<input value="${esc(val)}" data-sb-field="no" data-sb-row="${i}">`;
      } else {
        td.innerHTML = `<textarea data-sb-field="${esc(c.key)}" data-sb-row="${i}" rows="1">${esc(val)}</textarea>`;
      }
      tr.appendChild(td);
    });
    const act = document.createElement('td');
    act.className = 'col-actions';
    act.innerHTML = '<button title="删掉这一行镜头">×</button>';
    act.querySelector('button').addEventListener('click', () => deleteSbShot(i));
    tr.appendChild(act);
    tbody.appendChild(tr);
  });
  const count = $('#sbShotsCount');
  if (count) {
    count.textContent = sbShots.length ? `${sbShots.length} 个镜头` : '';
  }
}

/* Grow a textarea to fit its content. */
function autosizeSb(ta) {
  ta.style.height = 'auto';
  ta.style.height = Math.max(ta.scrollHeight, 24) + 'px';
}

/* Parse a script into shot rows.

   The server also sends the columns of the script, so the tables are
   rebuilt with the columns the script actually has. */
async function parseRows(md) {
  const out = await api('/api/shotboard/parse', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ storyboard: md || '' }),
  });
  if (applyShotColumns(out.fields)) {
    // The columns changed, so the tables and the chips are built again.
    buildFieldChips();
    renderSbShots();
    renderShotboard();
    saveSession();
  }
  return out.rows || [];
}

/* Reload the 镜头清单 for whatever script we are currently showing. */
async function refreshSbShots() {
  try {
    if (sbVersionId) {
      const out = await api(`/api/storyboard/versions/${sbVersionId}`);
      sbViewScript = out.version.script || '';
      if (out.fields) applyShotColumns(out.fields);
    } else {
      sbViewScript = state.storyboard || '';
    }
    sbShots = await parseRows(sbViewScript);
  } catch (e) {
    sbShots = [];
  }
  renderSbShots();
}

/* Append an empty shot row to the script. */
async function addSbShot() {
  try {
    // Through the same queue as the other writes: two writes at the same
    // time would both raise the revision of the book.
    const out = await queueWrite(() => api('/api/storyboard/rows/add', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        project_id: state.projectId,
        script: sbVersionId ? null : sbViewScript,
        version_id: sbVersionId,
      }),
    }));
    if (sbVersionId) {
      sbViewScript = out.script || '';
      loadSbVersions();
    } else {
      state.storyboard = out.script || '';
      sbViewScript = state.storyboard;
      renderMarkdown(state.storyboard);
      if (out && typeof out.rev === 'number') state.rev = out.rev;
      saveSession();
    }
    sbShots = out.rows || [];
    renderSbShots();
    setStatus($('#sbStatus'), '已添加一个空白行，可以直接填写', 'ok');
    // Put the cursor in the new row's 编号 field.
    const last = $('#sbShotRows').lastElementChild;
    if (last) {
      const input = last.querySelector('input');
      if (input) input.focus();
    }
  } catch (e) {
    setStatus($('#sbStatus'), '添加失败：' + e.message, 'err');
  }
}

/* Save one edited cell back into the script. */
async function saveSbCell(index, key, value) {
  const row = sbShots[index];
  if (!row) return;
  if (row._line === undefined || row._line === null) return;
  try {
    const out = await queueWrite(() => api('/api/storyboard/rows/update', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        project_id: state.projectId,
        script: sbVersionId ? null : sbViewScript,
        version_id: sbVersionId,
        line: row._line,
        key: key,
        value: value,
      }),
    }));
    if (sbVersionId) {
      sbViewScript = out.script || '';
      loadSbVersions();
    } else {
      state.storyboard = out.script || '';
      sbViewScript = state.storyboard;
      renderMarkdown(state.storyboard);
      // The write bumped the revision of the book; the page has to learn
      // the new number, or its next save is refused as a conflict.
      if (out && typeof out.rev === 'number') state.rev = out.rev;
      saveSession();
    }
    // Keep the local view in step (the 编号 column may have changed).
    sbShots = out.rows || [];
    renderSbShots();
  } catch (e) {
    setStatus($('#sbStatus'), '保存失败：' + e.message, 'err');
  }
}

/* Edits inside the 镜头清单 are written back to the script. */
document.addEventListener('input', (e) => {
  const cell = e.target.closest('[data-sb-field]');
  if (!cell) return;
  if (cell.tagName === 'TEXTAREA') autosizeSb(cell);
  const row = Number(cell.dataset.sbRow);
  const key = cell.dataset.sbField;
  const shot = sbShots[row];
  if (!shot) return;
  // Update locally right away so typing feels instant.
  shot[key] = cell.value;
});

/* When a cell loses focus, write the change into the script. */
document.addEventListener('change', (e) => {
  const cell = e.target.closest('[data-sb-field]');
  if (!cell) return;
  const row = Number(cell.dataset.sbRow);
  const key = cell.dataset.sbField;
  const shot = sbShots[row];
  if (!shot) return;
  saveSbCell(row, key, cell.value);
});

/* Delete one shot: remove the row from the script text too. */
async function deleteSbShot(index) {
  const row = sbShots[index];
  if (!row) return;
  const label = row.no || index + 1;
  if (!confirm(`确定删掉第 ${label} 个镜头吗？\n（会同时从脚本里删掉这一行）`)) return;
  try {
    const out = await queueWrite(() => api('/api/storyboard/rows/delete', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        project_id: state.projectId,
        script: sbVersionId ? null : sbViewScript,
        version_id: sbVersionId,
        line: row._line,
      }),
    }));
    if (sbVersionId) {
      sbViewScript = out.script || '';
      sbShots = out.rows || [];
      loadSbVersions();
    } else {
      state.storyboard = out.script || '';
      sbViewScript = state.storyboard;
      renderMarkdown(state.storyboard);
      sbShots = out.rows || [];
      if (out && typeof out.rev === 'number') state.rev = out.rev;
      saveSession();
    }
    renderSbShots();
    setStatus($('#sbStatus'), `已删掉第 ${label} 个镜头`, 'ok');
  } catch (e) {
    setStatus($('#sbStatus'), '删除失败：' + e.message, 'err');
  }
}

/* Add an empty row to the script. */
$('#sbAddShot').addEventListener('click', addSbShot);

/* Save the current script as a version. */
$('#sbSaveVersion').addEventListener('click', async () => {
  if (!sbViewScript.trim()) {
    setStatus($('#sbStatus'), '还没有分镜脚本', 'err');
    return;
  }
  const name = prompt('给这个版本起个名字：', '分镜脚本');
  if (name === null) return;
  try {
    const out = await api('/api/storyboard/versions', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        project_id: state.projectId,
        script: sbViewScript,
        name: name.trim(),
        shots: sbShots.length,
      }),
    });
    setStatus($('#sbStatus'), `已保存版本「${out.version.name}」`, 'ok');
    loadSbVersions();
  } catch (e) {
    setStatus($('#sbStatus'), '保存失败：' + e.message, 'err');
  }
});

/* --- the saved version list --- */

let sbVersions = [];

async function loadSbVersions() {
  try {
    const out = await api('/api/storyboard/versions');
    sbVersions = out.versions || [];
    renderSbVersions();
  } catch (e) { /* ignore */ }
}

function renderSbVersions() {
  const box = $('#sbVersionsList');
  if (!box) return;
  if (!sbVersions.length) {
    box.innerHTML = '<p class="empty">还没有保存过版本</p>';
    return;
  }
  box.innerHTML = sbVersions.map((v) => `
    <div class="version-row${v.confirmed ? ' confirmed' : ''}${sbVersionId === v.id ? ' viewing' : ''}" data-ver="${esc(v.id)}">
      <div class="version-main">
        <span class="version-name">${esc(v.name)}</span>
        <span class="version-meta">${esc(v.created)} · ${v.shots} 个镜头 · ${v.chars} 字</span>
        ${v.confirmed ? '<span class="version-badge">分镜表正在用这一版</span>' : ''}
        ${sbVersionId === v.id ? '<span class="version-badge viewing-badge">正在查看</span>' : ''}
      </div>
      <div class="version-actions">
        <button class="ghost" data-ver-act="open">${sbVersionId === v.id ? '返回当前脚本' : '查看'}</button>
        <button class="ghost" data-ver-act="use">用于分镜表</button>
        <button class="link danger" data-ver-act="del">删除</button>
      </div>
    </div>`).join('');
}

document.addEventListener('click', async (e) => {
  const btn = e.target.closest('[data-ver-act]');
  if (!btn) return;
  const row = btn.closest('[data-ver]');
  const id = row ? row.dataset.ver : '';
  const act = btn.dataset.verAct;
  const status = $('#sbStatus');

  if (act === 'del') {
    if (!confirm('确定删除这个版本吗？')) return;
    await api(`/api/storyboard/versions/${id}/delete`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ project_id: state.projectId }),
    });
    if (sbVersionId === id) { sbVersionId = null; await refreshSbShots(); }
    loadSbVersions();
    return;
  }

  if (act === 'open') {
    sbVersionId = (sbVersionId === id) ? null : id;
    await refreshSbShots();
    renderMarkdown(sbViewScript);
    if (sbVersionId) {
      const v = sbVersions.find((x) => x.id === id);
      setStatus(status, `正在查看版本「${v ? v.name : id}」`, '');
    } else {
      setStatus(status, '已回到当前脚本', '');
    }
    return;
  }

  if (act === 'use') {
    if (!confirm('确认用这一版来排版分镜表吗？\n（第 5 部分会按这一版重新生成）')) return;
    try {
      const out = await api(`/api/storyboard/versions/${id}/confirm`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ project_id: state.projectId }),
      });
      state.storyboard = out.script || state.storyboard;
      sbViewScript = state.storyboard;
      renderMarkdown(state.storyboard);
      if (out && typeof out.rev === 'number') state.rev = out.rev;
      // The version brings its own columns, so the tables are rebuilt.
      if (out.fields) applyShotColumns(out.fields);
      buildFieldChips();
      saveSession();
      sbVersionId = null;
      sbShots = out.rows || [];
      renderSbShots();
      loadSbVersions();
      setStatus(status, `已确认版本（第 5 部分将使用这一版，共 ${out.shots} 个镜头）`, 'ok');
    } catch (err) {
      setStatus(status, '确认失败：' + err.message, 'err');
    }
  }
});

$('#sbVersionsRefresh').addEventListener('click', loadSbVersions);

/* ---------------- 5. storyboard sheet ---------------- */

/* The columns of the sheet — the columns of the script. */
function shotFields() {
  return shotColumns();
}

/* A blank shot row with every field present. */
function emptyShotRow(no) {
  const row = { no: String(no) };
  shotFields().forEach((f) => {
    if (f.key !== 'no') row[f.key] = '';
  });
  return row;
}

/* Older sheets had separate 景别 / 镜头设计 columns; the sheet now has one
   画面 column.  Fold them into it so nothing is lost on upgrade. */
function migrateShotRow(row) {
  const size = (row.shot_size || '').trim();
  const camera = (row.camera || '').trim();
  if (size || camera) {
    const extra = [size, camera].filter(Boolean).join('，');
    const core = (row.core || '').trim();
    if (extra && !core.includes(extra)) {
      row.core = (core ? core + '（' + extra + '）' : extra);
    }
    delete row.shot_size;
    delete row.camera;
  }
  return row;
}

function shotUrl(file) {
  if (!file) return '';
  if (file.startsWith('/')) return file;
  if (file.startsWith('http')) return file;
  const gen = state.generated.find((g) => g.file === file);
  if (gen) return gen.url;
  const page = state.pages.find((p) => p.file === file);
  if (page) return page.url;
  return generatedUrl(file);
}

/* The URL of a generated picture of the book that is open. */
function generatedUrl(file) {
  const prefix = state.projectId
    ? '/files/generated/' + encodeURIComponent(state.projectId) + '/'
    : '/files/generated/';
  return prefix + encodeURIComponent(file);
}

/* Put the chosen pictures into the storyboard sheet.

   The sheet is rebuilt from scratch: the pictures become the shots, in the
   order they were picked, starting at shot 1.  The script text of the
   shots is kept when there is one (the picture order and the script rows
   usually line up), so an edit is not thrown away.

   `picked` — the picture files, in the order the user chose them. */
function fillSheetWithImages(picked) {
  const files = picked.filter(Boolean);
  if (!files.length) {
    setStatus($('#shotboardStatus'), '没有选择图片', 'err');
    return;
  }

  // The script rows the sheet already has.  They hold the text of each
  // shot, which is worth keeping.
  const oldRows = state.shotboard.rows || [];
  const oldImages = state.shotboard.images || [];

  // The new picture list: one picture per shot.
  const newImages = files.map((f) => [f]);

  // The new rows: the script text of the shot, if we have one.
  const newRows = files.map((file, i) => {
    const row = emptyShotRow(i + 1);
    const prev = oldRows[i];
    if (!prev) return row;
    shotFields().forEach((f) => {
      const mine = (prev[f.key] || '').trim();
      // "无" is the placeholder for an empty cell, not a real value.
      if (mine && mine !== '无') row[f.key] = prev[f.key];
    });
    // Keep the number the user gave the shot, if there was one.
    if (prev.no && String(prev.no).trim()) row.no = prev.no;
    else row.no = String(i + 1);
    return row;
  });

  state.shotboard.images = newImages;
  state.shotboard.rows = newRows;

  renderShotboard();
  saveSession();
  setStatus($('#shotboardStatus'),
    `已放入 ${files.length} 张图，从第 1 镜开始`, 'ok');
}

/* Upload images straight into one shot's picture cell. */
function pickImagesForRow(rowIndex) {
  const input = $('#shotboardUploadInput');
  if (!input) return;
  input.dataset.row = String(rowIndex);
  input.click();
}

/* Send the chosen files to the server and put them in the target row. */
async function uploadImagesToRow(rowIndex, files) {
  if (!files.length) return;
  const status = $('#shotboardStatus');
  setStatus(status, `正在上传 ${files.length} 张…`, 'busy');
  try {
    const fd = new FormData();
    Array.from(files).forEach((f) => fd.append('files', f));
    fd.append('project_id', state.projectId);
      const out = await api('/api/shotboard/upload', { method: 'POST', body: fd });
    const list = rowImages(rowIndex);
    (out.images || []).forEach((img) => list.push(img.file));
    setRowImages(rowIndex, list);
    renderShotboard();
    saveSession();
    setStatus(status, `已上传 ${(out.images || []).length} 张到第 ${rowIndex + 1} 镜`, 'ok');
  } catch (err) {
    setStatus(status, '上传失败：' + err.message, 'err');
  }
}

/* Fill the table rows from the storyboard script. */
async function fillSheetFromScript() {
  if (!state.storyboard.trim()) {
    setStatus($('#shotboardStatus'), '请先在第 3 部分生成分镜脚本', 'err');
    return;
  }
  try {
    const out = await api('/api/shotboard/parse', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ storyboard: state.storyboard }),
    });
    // The columns of the script decide the columns of the sheet.
    if (applyShotColumns(out.fields)) buildFieldChips();
    const rows = out.rows || [];
    if (!rows.length) {
      setStatus($('#shotboardStatus'), '没能从脚本里解析出镜头，可手动添加行', 'err');
      return;
    }
    // Copy the rows: renderShotboard pads them to match the image count and
    // we do not want that to change the number we report here.
    const parsed = rows.length;

    // Keep what the user already edited in the sheet: the script and the
    // sheet are kept in step by syncSheetToScript(), but if something was
    // edited while the server was unreachable, that edit would be lost
    // here.  Fields the user actually changed win over the script.
    const old = state.shotboard.rows || [];
    const merged = rows.map((r, i) => {
      const row = Object.assign({}, r);
      const prev = old[i];
      if (!prev) return row;
      shotFields().forEach((f) => {
        const mine = (prev[f.key] || '').trim();
        const theirs = (row[f.key] || '').trim();
        // "无" is the placeholder for an empty cell, not a real value.
        if (mine && mine !== theirs && mine !== '无') {
          row[f.key] = prev[f.key];
        }
      });
      return row;
    });

    state.shotboard.rows = merged;
    renderShotboard();
    saveSession();
    setStatus($('#shotboardStatus'), `已解析出 ${parsed} 个镜头`, 'ok');
  } catch (err) {
    setStatus($('#shotboardStatus'), '解析失败：' + err.message, 'err');
  }
}

/* --- multiple images per shot ---------------------------------------------
   `state.shotboard.images` is a list of lists: one list of image files per
   shot row.  Older sessions stored a single file per row, so those are
   upgraded on load. */

function rowImages(i) {
  const list = state.shotboard.images[i];
  if (!list) return [];
  return Array.isArray(list) ? list : [list];
}

function setRowImages(i, list) {
  while (state.shotboard.images.length <= i) state.shotboard.images.push([]);
  state.shotboard.images[i] = list;
}

/* The images of every shot, flattened. */
function allShotImages() {
  const out = [];
  state.shotboard.images.forEach((list) => {
    (Array.isArray(list) ? list : [list]).forEach((f) => {
      if (f) out.push(f);
    });
  });
  return out;
}

/* Keep the number of rows in step with the images and the script.
   Rows are never dropped: if the script has more shots than there are
   images, the extra rows stay (without a picture). */
function syncRowsWithImages() {
  const n = Math.max(state.shotboard.images.length, state.shotboard.rows.length);
  const rows = state.shotboard.rows;
  while (rows.length < n) {
    rows.push(emptyShotRow(rows.length + 1));
  }
}

/* Rebuild the header of a table so it has the columns of the script. */
function renderShotHeaders() {
  const cols = shotFields();

  // The 镜头清单 table (section 3).
  const sbHead = $('#sbShotTable thead tr');
  if (sbHead) {
    sbHead.innerHTML = '';
    cols.forEach((c) => {
      const th = document.createElement('th');
      if (c.key === 'no') th.className = 'col-no';
      th.textContent = c.label;
      sbHead.appendChild(th);
    });
    const act = document.createElement('th');
    act.className = 'col-actions';
    act.textContent = '操作';
    sbHead.appendChild(act);
  }

  // The 分镜表 table (section 5).
  const sheetHead = $('#shotboardTable thead tr');
  if (sheetHead) {
    sheetHead.innerHTML = '';
    const imgTh = document.createElement('th');
    imgTh.className = 'col-img';
    imgTh.textContent = '画面';
    sheetHead.appendChild(imgTh);
    cols.forEach((c) => {
      const th = document.createElement('th');
      if (c.key === 'no') th.className = 'col-no';
      if (c.key === 'core') th.className = 'col-core';
      th.textContent = c.label;
      sheetHead.appendChild(th);
    });
    const act = document.createElement('th');
    act.className = 'col-actions';
    sheetHead.appendChild(act);
  }
}

function renderShotboard() {
  syncRowsWithImages();
  renderShotHeaders();

  // --- image strip ---
  const strip = $('#shotboardImages');
  if (strip) {
    strip.innerHTML = '';
    const total = allShotImages().length;
    if (!total) {
      strip.innerHTML = '<p class="empty">还没有画面，点上方「从生成结果添加」或「上传图片」</p>';
    } else {
      // Group the pictures by shot, so it is clear which image belongs to
      // which row of the table below.
      state.shotboard.rows.forEach((row, i) => {
        const files = rowImages(i);
        if (!files.length) return;
        const group = document.createElement('div');
        group.className = 'shot-group';
        const label = document.createElement('span');
        label.className = 'shot-group-label';
        label.textContent = `第 ${i + 1} 镜`;
        group.appendChild(label);

        const inner = document.createElement('div');
        inner.className = 'shot-group-inner';
        files.forEach((file, j) => {
          const cell = document.createElement('div');
          cell.className = 'shot-cell';
          cell.innerHTML = `<img src="${esc(shotUrl(file))}" loading="lazy">
            <span class="idx">${i + 1}-${j + 1}</span>
            <button class="rm" title="移除这张画面">×</button>`;

          cell.querySelector('.rm').addEventListener('click', (e) => {
            e.stopPropagation();
            const list = rowImages(i);
            list.splice(j, 1);
            setRowImages(i, list);
            renderShotboard();
            saveSession();
          });
          inner.appendChild(cell);
        });
        group.appendChild(inner);
        strip.appendChild(group);
      });
    }
  }

  const imgCount = $('#shotboardImageCount');
  if (imgCount) {
    const total = allShotImages().length;
    imgCount.textContent = total ? `${total} 张` : '';
  }

  // --- script table ---
  const tbody = $('#shotboardRows');
  if (tbody) {
    tbody.innerHTML = '';
    state.shotboard.rows.forEach((row, i) => {
      const tr = document.createElement('tr');
      tr.dataset.row = String(i);

      // picture cell — every image uploaded for this shot
      const imgTd = document.createElement('td');
      imgTd.className = 'col-img';
      const files = rowImages(i);
      if (files.length) {
        const box = document.createElement('div');
        box.className = 'cell-images';
        files.forEach((file, j) => {
          const one = document.createElement('div');
          one.className = 'cell-image';
          one.innerHTML = `<img src="${esc(shotUrl(file))}" loading="lazy" alt="画面 ${j + 1}">
            <button class="rm" title="删除这张画面">×</button>`;
          one.querySelector('.rm').addEventListener('click', (e) => {
            e.stopPropagation();
            const list = rowImages(i);
            list.splice(j, 1);
            setRowImages(i, list);
            renderShotboard();
            saveSession();
          });
          one.querySelector('img').addEventListener('click', () => {
            viewerOpen(shotUrl(file));
          });
          box.appendChild(one);
        });
        imgTd.appendChild(box);
      }
      // The upload button is always there, so more images can be added.
      const addBtn = document.createElement('button');
      addBtn.className = 'cell-add';
      addBtn.title = '上传画面';
      addBtn.innerHTML = '<span class="plus">+</span>';
      addBtn.addEventListener('click', () => pickImagesForRow(i));
      imgTd.appendChild(addBtn);
      if (!files.length) {
        const none = document.createElement('div');
        none.className = 'none';
        none.textContent = '无画面';
        imgTd.insertBefore(none, addBtn);
      }
      tr.appendChild(imgTd);

      // editable cells
      shotFields().forEach((f) => {
        const td = document.createElement('td');
        if (f.key === 'no') td.className = 'col-no';
        if (f.key === 'core') td.className = 'col-core';
        const val = row[f.key] || '';
        if (f.key === 'no') {
          td.innerHTML = `<input value="${esc(val)}" data-field="no" data-row="${i}">`;
        } else {
          td.innerHTML = `<textarea data-field="${esc(f.key)}" data-row="${i}">${esc(val)}</textarea>`;
        }
        tr.appendChild(td);
      });

      // actions
      const act = document.createElement('td');
      act.className = 'col-actions';
      act.innerHTML = '<button title="删除这一行">×</button>';
      act.querySelector('button').addEventListener('click', () => {
        state.shotboard.rows.splice(i, 1);
        state.shotboard.images.splice(i, 1);
        renderShotboard();
        saveSession();
        syncSheetToScript();
      });
      tr.appendChild(act);

      tbody.appendChild(tr);
    });
  }

  const count = $('#shotboardCount');
  if (count) {
    count.textContent = state.shotboard.rows.length ? `${state.shotboard.rows.length} 个镜头` : '';
  }

  renderShotGrid();
}

/* ---------------- 5b. 3x3 storyboard grid ---------------- */

/* The columns of the storyboard sheet.

   The script decides which columns there are: whatever its table header
   says is what the shot list, the sheet and the grid show.  A script
   column we do not know ("人物/旁白音色", for example) is shown under the
   name the script gave it.

   `state.shotColumns` holds them; it is filled from the server.  When it
   is empty the standard columns are used, so the page still works before
   a script has been read. */
const STANDARD_COLUMNS = [
  { key: 'no', label: '编号' },
  { key: 'duration', label: '时长' },
  { key: 'action', label: '角色微动作和运镜' },
  { key: 'dialogue', label: '对白台词' },
  { key: 'core', label: '画面' },
  { key: 'narration', label: '旁白（陈述语）' },
  { key: 'audio', label: '音效与配音' },
  { key: 'emotion', label: '人物情绪' },
  { key: 'note', label: '备注' },
  { key: 'page', label: '对应页数' },
];

/* The columns the program always needs, wherever they sit. */
const CORE_COLUMN_KEYS = ['no', 'duration', 'page'];

/* The colour a column gets in the grid view.  The known columns have a
   colour of their own; a column of the script gets one from a small
   list, so it is still easy to tell apart. */
const EXTRA_FIELD_CLASSES = [
  'g-duration', 'g-action', 'g-dialogue', 'g-core', 'g-narration',
  'g-audio', 'g-emotion', 'g-note',
];

/* The columns of the book right now. */
function shotColumns() {
  if (state.shotColumns && state.shotColumns.length) return state.shotColumns;
  return STANDARD_COLUMNS;
}

/* The colour each known column has in the grid view. */
const KNOWN_FIELD_CLASSES = {
  duration: 'g-duration',
  action: 'g-action',
  dialogue: 'g-dialogue',
  core: 'g-core',
  narration: 'g-narration',
  audio: 'g-audio',
  emotion: 'g-emotion',
  note: 'g-note',
  page: 'g-page',
  no: 'g-page',
};

/* The columns, with the colour of each one. */
function gridFields() {
  const used = new Set();
  const out = [];
  shotColumns().forEach((c) => {
    let cls = KNOWN_FIELD_CLASSES[c.key];
    if (!cls) {
      // A column of the script gets a colour of its own, so it is easy
      // to tell apart from the columns we know.
      cls = EXTRA_FIELD_CLASSES.find((k) => !used.has(k)) || 'g-note';
    }
    used.add(cls);
    out.push({ key: c.key, label: c.label, cls: cls });
  });
  return out;
}

/* The columns that are shown by default. */
function defaultGridFields() {
  return gridFields()
    .filter((f) => f.key !== 'no' && f.key !== 'page')
    .map((f) => f.key);
}

/* Which fields are currently visible in the grid view. */
function visibleGridFields() {
  return gridFields().filter((f) => state.shotFields.includes(f.key));
}

/* Take the columns the server sent and make them the ones of the book.

   The fields the user has switched off are remembered, so a new column
   of a new script does not turn the old ones back on by accident. */
function applyShotColumns(fields) {
  if (!Array.isArray(fields) || !fields.length) return false;
  const cols = fields
    .filter((f) => f && f.key && f.label)
    .map((f) => ({ key: f.key, label: f.label }));
  if (!cols.length) return false;
  const keys = cols.map((c) => c.key);
  state.shotColumns = cols;

  // Keep the choice of the user for the columns that are still there.
  const kept = state.shotFields.filter((k) => keys.includes(k));
  const next = kept.length ? kept : defaultGridFields().filter((k) => keys.includes(k));
  state.shotFields = next;
  return true;
}

/* Bumped whenever the field list changes, so a stale selection is reset
   instead of hiding fields the user never touched.
   The value must match SESSION_SCHEMA in app.py: a client that sends an
   older one is refused by the server, so a stale browser tab cannot wipe
   out changes made by a newer one. */
const SHOT_FIELDS_SCHEMA = 'v31-ws-tabs';

function renderShotGrid() {
  const grid = $('#shotboardGrid');
  if (!grid) return;

  grid.innerHTML = '';
  const n = Math.max(state.shotboard.images.length, state.shotboard.rows.length);

  // How many cards per row.
  const cols = String(state.shotCols || 3);
  grid.style.gridTemplateColumns = `repeat(${cols}, minmax(0, 1fr))`;

  // Only the fields the user left switched on.
  const fields = visibleGridFields();

  if (!n) {
    grid.innerHTML = '<p class="empty">还没有分镜图，点上方「从生成结果添加」</p>';
  } else {
    for (let i = 0; i < n; i++) {
      const row = state.shotboard.rows[i] || {};
      const files = rowImages(i);
      const card = document.createElement('div');
      card.className = 'g-card';

      // --- pictures: every image of this shot ---
      const figure = document.createElement('div');
      figure.className = 'g-figure';
      const noTag = `<span class="g-no">${esc(row.no || String(i + 1))}</span>`;
      if (files.length) {
        const pics = document.createElement('div');
        pics.className = 'g-pics';
        files.forEach((file, j) => {
          const one = document.createElement('div');
          one.className = 'g-pic';
          one.innerHTML = `<img src="${esc(shotUrl(file))}" loading="lazy" alt="镜头 ${i + 1}-${j + 1}">
            <button class="rm" title="删除这张画面">×</button>`;
          one.querySelector('.rm').addEventListener('click', (e) => {
            e.stopPropagation();
            const list = rowImages(i);
            list.splice(j, 1);
            setRowImages(i, list);
            renderShotboard();
            saveSession();
          });
          one.querySelector('img').addEventListener('click', (ev) => {
            ev.stopPropagation();
            viewerOpen(shotUrl(file));
          });
          pics.appendChild(one);
        });
        figure.appendChild(pics);
        figure.insertAdjacentHTML('beforeend', noTag);
      } else {
        figure.innerHTML = `<div class="g-empty">无画面</div>${noTag}`;
      }
      // Upload more pictures for this shot.
      const addBtn = document.createElement('button');
      addBtn.className = 'g-add';
      addBtn.title = '上传画面';
      addBtn.innerHTML = '<span class="plus">+</span>';
      addBtn.addEventListener('click', (e) => {
        e.stopPropagation();
        pickImagesForRow(i);
      });
      figure.appendChild(addBtn);
      card.appendChild(figure);

      // --- text ---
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
        if (val) {
          // Show the text, and let the user click it to edit.
          const text = document.createElement('div');
          text.className = 'g-text' + (val === '无' ? ' dim' : '');
          text.textContent = val;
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
            // Write the new text back into the label, otherwise the card
            // would go back to showing the old value.
            const now = ta.value.trim();
            text.textContent = now;
            text.classList.toggle('dim', now === '无' || now === '');
            ta.hidden = true;
            text.hidden = false;
          });
          ta.addEventListener('keydown', (e) => {
            if (e.key === 'Escape') { ta.blur(); }
            e.stopPropagation();
          });
          wrap.appendChild(text);
          wrap.appendChild(ta);
        } else {
          // Nothing to show: offer an empty field to type into.
          const ta = document.createElement('textarea');
          ta.className = 'g-textarea';
          ta.dataset.field = f.key;
          ta.dataset.row = String(i);
          ta.placeholder = '（空）';
          ta.value = '';
          ta.style.minHeight = '26px';
          wrap.appendChild(ta);
        }
        body.appendChild(wrap);
      });

      // --- footer ---
      const foot = document.createElement('div');
      foot.className = 'g-foot';
      foot.innerHTML = `<span class="g-hint">第 ${i + 1} / ${n} 镜</span>`;
      const del = document.createElement('button');
      del.textContent = '删除';
      del.title = '删除这一镜';
      del.addEventListener('click', () => {
        state.shotboard.rows.splice(i, 1);
        state.shotboard.images.splice(i, 1);
        renderShotboard();
        saveSession();
        syncSheetToScript();
      });
      foot.appendChild(del);
      body.appendChild(foot);

      card.appendChild(body);
      grid.appendChild(card);
    }
  }

  const gc = $('#shotboardGridCount');
  if (gc) gc.textContent = n ? `${n} 镜` : '';
}

/* --- image viewer -------------------------------------------------------
   A lightbox that opens on top of the app, with zoom in / zoom out /
   fit / 1:1, so a picture can be enlarged and shrunk again without
   leaving the page.

   The picture hangs from the TOP-LEFT corner: when it is enlarged you
   always see its first pixel, and the scroll area grows to the right and
   down instead of the image drifting out of sight in the middle. */

const VIEWER_PAD = 16;   // breathing room around the picture

const viewer = {
  el: null, img: null, stage: null, canvas: null, level: null, name: null,
  scale: 1, fit: true, url: '', padX: VIEWER_PAD, padY: VIEWER_PAD,
};

function viewerInit() {
  viewer.el = $('#imageViewer');
  viewer.img = $('#viewerImage');
  viewer.stage = $('#viewerStage');
  viewer.canvas = $('#viewerCanvas');
  viewer.level = $('#viewerLevel');
  viewer.name = $('#viewerName');
  if (!viewer.el) return;

  $('#viewerZoomIn').addEventListener('click', () => viewerZoom(1.25));
  $('#viewerZoomOut').addEventListener('click', () => viewerZoom(1 / 1.25));
  $('#viewerFit').addEventListener('click', () => viewerSetFit());
  $('#viewerActual').addEventListener('click', () => viewerSetActual());
  $('#viewerClose').addEventListener('click', viewerClose);
  $('#viewerDownload').addEventListener('click', () => {
    if (!viewer.url) return;
    const a = document.createElement('a');
    a.href = viewer.url;
    a.download = decodeURIComponent(viewer.url.split('/').pop() || 'image');
    document.body.appendChild(a);
    a.click();
    a.remove();
  });

  // Wheel to zoom, around the pointer so the picture grows from there.
  viewer.stage.addEventListener('wheel', (e) => {
    e.preventDefault();
    viewerZoom(e.deltaY < 0 ? 1.12 : 1 / 1.12, e.clientX, e.clientY);
  }, { passive: false });

  // Double click toggles between fit and 1:1.
  viewer.img.addEventListener('dblclick', () => {
    if (viewer.fit) viewerSetActual(); else viewerSetFit();
  });

  // Drag to pan when the picture is bigger than the window.
  let dragging = false, startX = 0, startY = 0, baseLeft = 0, baseTop = 0;
  const canPan = () => viewer.stage.scrollWidth > viewer.stage.clientWidth + 1
    || viewer.stage.scrollHeight > viewer.stage.clientHeight + 1;
  viewer.stage.addEventListener('pointerdown', (e) => {
    if (!canPan()) return;
    dragging = true;
    startX = e.clientX; startY = e.clientY;
    baseLeft = viewer.stage.scrollLeft;
    baseTop = viewer.stage.scrollTop;
    viewer.stage.classList.add('dragging');
    viewer.stage.setPointerCapture(e.pointerId);
  });
  viewer.stage.addEventListener('pointermove', (e) => {
    if (!dragging) return;
    viewer.stage.scrollLeft = baseLeft - (e.clientX - startX);
    viewer.stage.scrollTop = baseTop - (e.clientY - startY);
  });
  const endDrag = () => {
    dragging = false;
    viewer.stage.classList.remove('dragging');
  };
  viewer.stage.addEventListener('pointerup', endDrag);
  viewer.stage.addEventListener('pointercancel', endDrag);

  // Keyboard shortcuts.
  document.addEventListener('keydown', (e) => {
    if (viewer.el.hidden) return;
    if (e.key === 'Escape') { viewerClose(); return; }
    if (e.key === '+' || e.key === '=') { viewerZoom(1.25); e.preventDefault(); return; }
    if (e.key === '-' || e.key === '_') { viewerZoom(1 / 1.25); e.preventDefault(); return; }
    if (e.key === '0') { viewerSetFit(); e.preventDefault(); return; }
    if (e.key === '1') { viewerSetActual(); e.preventDefault(); return; }
  });
}

/* Show an image in the viewer. */
function viewerOpen(url, name) {
  if (!url || !viewer.el) return;
  viewer.url = url;
  viewer.img.src = url;
  viewer.name.textContent = name || decodeURIComponent(url.split('/').pop() || '');
  viewer.el.hidden = false;
  // The size is only known once the image has loaded.
  viewer.img.onload = () => viewerSetFit();
  viewerSetFit();
}

function viewerClose() {
  if (!viewer.el) return;
  viewer.el.hidden = true;
  viewer.img.src = '';
}

/* The natural size of the picture, in pixels. */
function viewerNatural() {
  const img = viewer.img;
  if (!img) return { w: 0, h: 0 };
  return { w: img.naturalWidth || img.width || 0,
           h: img.naturalHeight || img.height || 0 };
}

/* Scale the image to fit the window. */
function viewerSetFit() {
  const { w, h } = viewerNatural();
  if (!w) return;
  const box = viewer.stage.getBoundingClientRect();
  const scale = Math.min(
    (box.width - VIEWER_PAD * 2) / w,
    (box.height - VIEWER_PAD * 2) / h
  );
  viewer.scale = Math.max(0.02, Math.min(scale, 10));
  viewer.fit = true;
  viewerApply();
  // Start at the top-left corner of the picture.
  viewer.stage.scrollLeft = 0;
  viewer.stage.scrollTop = 0;
}

/* Show the picture at its real pixel size. */
function viewerSetActual() {
  viewer.scale = 1;
  viewer.fit = false;
  viewerApply();
  viewer.stage.scrollLeft = 0;
  viewer.stage.scrollTop = 0;
}

/* Zoom.

   With a pointer (mouse wheel) the picture grows from that point, so the
   pixel under the cursor stays put.

   Without one (the ＋ / − buttons, the keyboard) it grows from its
   TOP-LEFT corner and the scroll stays at the beginning: the picture is
   always seen from its top-left corner first. */
function viewerZoom(factor, clientX, clientY) {
  const { w, h } = viewerNatural();
  if (!w) return;
  const old = viewer.scale;
  const next = Math.min(10, Math.max(0.02, old * factor));
  if (next === old) return;

  const box = viewer.stage.getBoundingClientRect();
  const hasPointer = clientX !== undefined;

  if (!hasPointer) {
    // Top-left anchored: the picture only grows to the right and down.
    viewer.scale = next;
    viewer.fit = false;
    viewerApply();
    viewer.stage.scrollLeft = 0;
    viewer.stage.scrollTop = 0;
    return;
  }

  // Where the anchor sits inside the scrollable area.
  const ax = clientX - box.left + viewer.stage.scrollLeft;
  const ay = clientY - box.top + viewer.stage.scrollTop;
  // The picture starts VIEWER_PAD from the top-left of the canvas.
  const k = next / old;
  const nax = VIEWER_PAD + (ax - VIEWER_PAD) * k;
  const nay = VIEWER_PAD + (ay - VIEWER_PAD) * k;

  viewer.scale = next;
  viewer.fit = false;
  viewerApply();

  // Scroll so the anchor point stays where it was.
  viewer.stage.scrollLeft = Math.max(0, nax - (clientX - box.left));
  viewer.stage.scrollTop = Math.max(0, nay - (clientY - box.top));
}

/* Put the picture on the canvas: its top-left corner sits VIEWER_PAD from
   the top-left of the canvas, so it always starts at the top-left. */
function viewerApply() {
  if (!viewer.img) return;
  const { w, h } = viewerNatural();
  const img = viewer.img;

  img.style.position = 'absolute';
  img.style.left = VIEWER_PAD + 'px';
  img.style.top = VIEWER_PAD + 'px';
  img.style.width = w ? w + 'px' : 'auto';
  img.style.height = h ? h + 'px' : 'auto';
  img.style.transformOrigin = 'top left';
  img.style.transform = `scale(${viewer.scale})`;

  if (viewer.canvas) {
    // The canvas is as big as the scaled picture, so the scroll area
    // grows to the right and down.
    viewer.canvas.style.width = Math.ceil(w * viewer.scale + VIEWER_PAD * 2) + 'px';
    viewer.canvas.style.height = Math.ceil(h * viewer.scale + VIEWER_PAD * 2) + 'px';
  }
  if (viewer.level) {
    viewer.level.textContent = Math.round(viewer.scale * 100) + '%';
  }
}

/* Any edit inside the table updates the state and persists it. */
document.addEventListener('input', (e) => {
  const cell = e.target.closest('[data-field]');
  if (!cell) return;
  const row = Number(cell.dataset.row);
  const field = cell.dataset.field;
  const target = state.shotboard.rows[row];
  if (!target) return;
  target[field] = cell.value;
  saveSession();
  syncSheetToScript();
});

/* --- write the sheet back into the script ---------------------------------
   An edit in section 5 has to show up in the script as well, otherwise
   "按分镜脚本排版" would throw it away again.  The write is debounced so
   typing does not hammer the server. */
let sheetSyncTimer = null;
function syncSheetToScript() {
  if (!state.sessionReady) return;
  if (!state.storyboard.trim()) return;
  clearTimeout(sheetSyncTimer);
  sheetSyncTimer = setTimeout(() => {
    const rows = state.shotboard.rows.map((r) => {
      const copy = Object.assign({}, r);
      delete copy._line;
      return copy;
    });
    // It goes through the same queue as the other writes, so the two
    // never bump the revision of the book at the same time.
    queueWrite(async () => {
    try {
      const out = await api('/api/shotboard/sync-script', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          project_id: state.projectId,
          rows: rows,
          schema: SHOT_FIELDS_SCHEMA,
        }),
      });
      if (out && out.changed && out.script) {
        state.storyboard = out.script;
        saveSession();
        // Keep the script panel (section 3) in step with the sheet.
        if (typeof renderMarkdown === 'function') renderMarkdown(out.script);
        if (typeof refreshSbShots === 'function') refreshSbShots();
      }
    } catch (err) {
      console.error('syncSheetToScript failed', err);
    }
    });
  }, 900);
}

/* --- section 5 buttons --- */

/* Switch between the table view and the 3x3 grid view. */
function setShotView(view) {
  state.shotView = view === 'grid' ? 'grid' : 'table';
  $$('[data-shot-view]').forEach((b) => {
    b.classList.toggle('active', b.dataset.shotView === state.shotView);
  });
  const tableCard = $('#shotboardTableCard');
  const gridCard = $('#shotboardGridCard');
  if (tableCard) tableCard.hidden = state.shotView !== 'table';
  if (gridCard) gridCard.hidden = state.shotView !== 'grid';
  saveSession();
}

document.addEventListener('click', (e) => {
  const vt = e.target.closest('[data-shot-view]');
  if (vt) {
    setShotView(vt.dataset.shotView);
    return;
  }
});

/* "从生成结果添加" opens a picker, so the pictures can be chosen and
   their order decided before the sheet is built. */
$('#shotboardAddImages').addEventListener('click', () => {
  sheetPickerMode = true;
  openPicker('generated', new Set());
});

/* Upload images: the toolbar button fills the shots one by one, the
   per-row button fills just that shot. */
$('#shotboardUploadBtn').addEventListener('click', () => {
  const input = $('#shotboardUploadInput');
  input.dataset.row = 'auto';
  input.click();
});

$('#shotboardUploadInput').addEventListener('change', async (e) => {
  const input = e.target;
  const files = input.files;
  if (!files || !files.length) return;
  const target = input.dataset.row;

  if (target === 'auto' || target === undefined) {
    // Upload the files, then spread them over the shots: one image per
    // shot until every shot has one, then a second one, and so on.
    setStatus($('#shotboardStatus'), `正在上传 ${files.length} 张…`, 'busy');
    try {
      const fd = new FormData();
      Array.from(files).forEach((f) => fd.append('files', f));
      fd.append('project_id', state.projectId);
      const out = await api('/api/shotboard/upload', { method: 'POST', body: fd });
      const uploaded = out.images || [];

      let row = 0;
      uploaded.forEach((img) => {
        while (row < state.shotboard.rows.length && rowImages(row).length) row++;
        if (row >= state.shotboard.rows.length) {
          state.shotboard.rows.push(emptyShotRow(state.shotboard.rows.length + 1));
        }
        const list = rowImages(row);
        list.push(img.file);
        setRowImages(row, list);
      });

      renderShotboard();
      saveSession();
      setStatus($('#shotboardStatus'), `已上传 ${uploaded.length} 张`, 'ok');
    } catch (err) {
      setStatus($('#shotboardStatus'), '上传失败：' + err.message, 'err');
    }
  } else {
    await uploadImagesToRow(Number(target), files);
  }
  input.value = '';   // allow uploading the same file again
});

/* How many cards per row in the grid view. */
$('#shotboardCols').addEventListener('change', (e) => {
  state.shotCols = Number(e.target.value) || 3;
  renderShotGrid();
  saveSession();
});

/* --- field visibility chips --- */

/* Build the chips of the columns the script has.

   The chips are made here, so a column the script brought with it gets
   a chip of its own and can be switched on and off like any other. */
function buildFieldChips() {
  const box = $('#shotboardFieldToggles');
  if (!box) return;
  const fields = gridFields();
  box.innerHTML = '';
  fields.forEach((f) => {
    const chip = document.createElement('button');
    chip.className = 'ft-chip';
    chip.dataset.ftKey = f.key;
    chip.title = f.label;
    const dot = document.createElement('i');
    dot.className = `ft-dot ${f.cls}`;
    chip.appendChild(dot);
    chip.appendChild(document.createTextNode(f.label));
    box.appendChild(chip);
  });
  syncFieldChips();
}

/* Reflect the current selection on the chips. */
function syncFieldChips() {
  $$('[data-ft-key]').forEach((chip) => {
    chip.classList.toggle('active', state.shotFields.includes(chip.dataset.ftKey));
  });
}

/* Show or hide one field on every grid card. */
function toggleGridField(key, on) {
  const idx = state.shotFields.indexOf(key);
  if (on && idx === -1) {
    // Keep the chips in the order of the columns.
    const order = gridFields().map((f) => f.key);
    state.shotFields = order.filter((k) => k === key || state.shotFields.includes(k));
  } else if (!on && idx !== -1) {
    state.shotFields.splice(idx, 1);
  }
  syncFieldChips();
  renderShotGrid();
  saveSession();
}

document.addEventListener('click', (e) => {
  const chip = e.target.closest('[data-ft-key]');
  if (chip) {
    const key = chip.dataset.ftKey;
    toggleGridField(key, !state.shotFields.includes(key));
    return;
  }
});

$('#shotboardFieldsAll').addEventListener('click', () => {
  state.shotFields = gridFields().map((f) => f.key);
  syncFieldChips();
  renderShotGrid();
  saveSession();
});

$('#shotboardFieldsNone').addEventListener('click', () => {
  state.shotFields = [];
  syncFieldChips();
  renderShotGrid();
  saveSession();
});

$('#shotboardFieldsReset').addEventListener('click', () => {
  state.shotFields = defaultGridFields();
  syncFieldChips();
  renderShotGrid();
  saveSession();
});

$('#shotboardUseScript').addEventListener('click', fillSheetFromScript);

$('#shotboardClear').addEventListener('click', () => {
  if (!confirm('确定清空分镜表吗？')) return;
  state.shotboard = { images: [], rows: [] };
  renderShotboard();
  saveSession();
  setStatus($('#shotboardStatus'), '已清空', 'ok');
});

$('#shotboardAddRow').addEventListener('click', () => {
  state.shotboard.rows.push(emptyShotRow(state.shotboard.rows.length + 1));
  renderShotboard();
  saveSession();
});

/* Export the sheet as Markdown. */
function exportShotMd() {
  const header = '| 画面 | ' + shotFields().map((f) => f.label).join(' | ') + ' |';
  const sep = '| ' + new Array(shotFields().length + 1).fill('---').join(' | ') + ' |';
  const lines = state.shotboard.rows.map((row, i) => {
    const imgs = rowImages(i);
    const img = imgs.length
      ? imgs.map((f, k) => `![${i + 1}-${k + 1}](${shotUrl(f)})`).join('<br>')
      : '';
    const cells = shotFields().map((f) => String(row[f.key] || '').replace(/\|/g, '\\|').replace(/\n/g, ' '));
    return '| ' + [img].concat(cells).join(' | ') + ' |';
  });
  const md = ['# 分镜表', '', header, sep].concat(lines).join('\n');
  saveBlob(new Blob([md], { type: 'text/markdown;charset=utf-8' }), '分镜表.md');
}

/* Export the sheet as CSV (with a BOM so Excel opens it correctly). */
function exportShotCsv() {
  const esc = (v) => `"${String(v || '').replace(/"/g, '""')}"`;
  const header = ['画面'].concat(shotFields().map((f) => f.label)).map(esc).join(',');
  const lines = state.shotboard.rows.map((row, i) => {
    const imgs = rowImages(i);
    const img = imgs.length ? imgs.map((f) => shotUrl(f)).join(' | ') : '';
    const cells = shotFields().map((f) => esc(row[f.key])).join(',');
    return [esc(img), cells].join(',');
  });
  const csv = '\ufeff' + [header].concat(lines).join('\r\n');
  saveBlob(new Blob([csv], { type: 'text/csv;charset=utf-8' }), '分镜表.csv');
}

/* Export the sheet as JSON (the whole data, so it can be re-imported). */
function exportShotJson() {
  const data = {
    title: '分镜表',
    exported: new Date().toISOString(),
    fields: shotFields().map((f) => ({ key: f.key, label: f.label })),
    rows: state.shotboard.rows.map((row, i) => {
      const out = {};
      shotFields().forEach((f) => { out[f.key] = row[f.key] || ''; });
      out.images = rowImages(i);
      return out;
    }),
  };
  saveBlob(new Blob([JSON.stringify(data, null, 2)],
    { type: 'application/json;charset=utf-8' }), '分镜表.json');
}

/* Export the sheet as a plain text file — easy to paste into a chat. */
function exportShotTxt() {
  const lines = ['分镜表', ''];
  state.shotboard.rows.forEach((row, i) => {
    lines.push(`【第 ${i + 1} 镜】`);
    shotFields().forEach((f) => {
      const v = String(row[f.key] || '').trim();
      if (v) lines.push(`${f.label}：${v}`);
    });
    const imgs = rowImages(i);
    if (imgs.length) lines.push(`画面文件：${imgs.join('、')}`);
    lines.push('');
  });
  saveBlob(new Blob([lines.join('\n')],
    { type: 'text/plain;charset=utf-8' }), '分镜表.txt');
}

/* The data the export buttons send to the server.

   The shots go with the request, so the file holds exactly what is on
   screen — even when the last edit has not reached the server yet. */
function exportPayload() {
  return {
    project_id: state.projectId,
    shots: state.shotboard.rows.map((r) => {
      const copy = Object.assign({}, r);
      delete copy._line;
      return copy;
    }),
    images: state.shotboard.images,
    // The fields that are visible right now.
    fields: state.shotFields,
    // The layout of the downloaded file: how many shots next to each
    // other, and how many rows of them on one page.
    cols: state.pdfCols || 1,
    rows_per_page: state.pdfRows || 1,
  };
}

/* Download the sheet as a PDF.

   The server builds the file (PyMuPDF), so the Chinese text is drawn
   with a real font and the pictures are embedded.  Only the fields that
   are switched on in the grid view are put into the file, so the PDF
   holds exactly what is on screen. */
async function exportShotPdf() {
  const status = $('#shotboardExportStatus');
  if (!state.shotboard.rows.length) {
    setStatus(status, '分镜表还没有内容', 'err');
    return;
  }
  setStatus(status, '正在生成 PDF…', 'busy');
  try {
    const res = await fetch('/api/shotboard/pdf', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(exportPayload()),
    });
    if (!res.ok) {
      let msg = `HTTP ${res.status}`;
      try {
        const j = await res.json();
        if (j.error || j.detail) msg = j.error || j.detail;
      } catch (e) { /* not json */ }
      throw new Error(msg);
    }
    const name = filenameFromDisposition(
      res.headers.get('content-disposition'), '分镜表.pdf');
    saveBlob(await res.blob(), name);
    setStatus(status, `已下载 ${name}`, 'ok');
  } catch (err) {
    setStatus(status, '下载失败：' + err.message, 'err');
  }
}

/* Download the sheet as PNG pictures.

   The server lays the sheet out the same way as the PDF, then renders
   every page into a picture.  All of them come back in one ZIP, so the
   whole sheet can be dropped into another program. */
async function exportShotPng() {
  const status = $('#shotboardExportStatus');
  if (!state.shotboard.rows.length) {
    setStatus(status, '分镜表还没有内容', 'err');
    return;
  }
  setStatus(status, '正在生成 PNG…', 'busy');
  try {
    const body = exportPayload();
    body.dpi = Number(state.pngDpi || 150);
    const res = await fetch('/api/shotboard/png', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    });
    if (!res.ok) {
      let msg = `HTTP ${res.status}`;
      try {
        const j = await res.json();
        if (j.error || j.detail) msg = j.error || j.detail;
      } catch (e) { /* not json */ }
      throw new Error(msg);
    }
    const name = filenameFromDisposition(
      res.headers.get('content-disposition'), '分镜表_PNG.zip');
    saveBlob(await res.blob(), name);
    setStatus(status, `已下载 ${name}`, 'ok');
  } catch (err) {
    setStatus(status, '下载失败：' + err.message, 'err');
  }
}

$('#shotboardExportPdf').addEventListener('click', exportShotPdf);
$('#shotboardExportPng').addEventListener('click', exportShotPng);
$('#shotboardExportJson').addEventListener('click', exportShotJson);
$('#shotboardExportTxt').addEventListener('click', exportShotTxt);
$('#shotboardExportMdAll').addEventListener('click', exportShotMd);
$('#shotboardExportCsvAll').addEventListener('click', exportShotCsv);

$('#shotboardExportMd').addEventListener('click', exportShotMd);
$('#shotboardExportCsv').addEventListener('click', exportShotCsv);
$('#shotboardExportMd2').addEventListener('click', exportShotMd);
$('#shotboardExportCsv2').addEventListener('click', exportShotCsv);

/* The layout of the downloaded PDF: how many shots next to each other,
   and how many rows of them on one page. */
$('#shotboardPdfCols').addEventListener('change', (e) => {
  state.pdfCols = Number(e.target.value) || 1;
  saveSession();
});
$('#shotboardPdfRows').addEventListener('change', (e) => {
  state.pdfRows = Number(e.target.value) || 1;
  saveSession();
});
/* How sharp the PNG pictures are. */
$('#shotboardPngDpi').addEventListener('change', (e) => {
  state.pngDpi = Number(e.target.value) || 150;
  saveSession();
});

/* ---------------- 6. video generation ---------------- */

/* The models the page offers for the videos.  The ids are the ones the
   gateway really knows — a wrong id is refused with "model not found". */
const VIDEO_MODELS = [
  { id: 'seedance-2.0', label: 'seedance-2.0（推荐）' },
  { id: 'seedance-2.0-fast', label: 'seedance-2.0-fast（快）' },
  { id: 'seedance-2.0-mini', label: 'seedance-2.0-mini（省）' },
  { id: 'kling-v3', label: 'kling-v3（可灵）' },
  { id: 'kling-v4', label: 'kling-v4（可灵）' },
  { id: 'viduq3-turbo', label: 'viduq3-turbo（Vidu）' },
];

/* Fill the model box. */
function fillVideoModels() {
  const sel = $('#videoModel');
  if (!sel) return;
  sel.innerHTML = '';
  VIDEO_MODELS.forEach((m) => {
    const o = document.createElement('option');
    o.value = m.id;
    o.textContent = m.label;
    sel.appendChild(o);
  });
  sel.value = state.videoModel;
  applyModelSpec();
}

/* What the model that is picked can do.

   The models are not all the same — Muse makes short videos in 720p only
   and has no first/last frame, for example.  So the controls follow the
   model: the length and the resolution are limited to what it accepts,
   and the first/last frame is hidden when it cannot do it. */
function currentModelSpec() {
  const m = VIDEO_MODELS.find((x) => x.id === state.videoModel);
  const spec = (m && m.spec) || {};
  return {
    duration_min: spec.duration_min || VIDEO_DURATION_MIN,
    duration_max: spec.duration_max || VIDEO_DURATION_MAX,
    duration_default: spec.duration_default || DEFAULT_VIDEO_DURATION,
    resolutions: spec.resolutions || ['480p', '720p', '1080p'],
    resolution_default: spec.resolution_default || '480p',
    sizes: spec.sizes || ['16:9', '9:16', '1:1', '4:3', '3:4'],
    // The picture roles the model understands — an empty list means the
    // model cannot be told the first or the last frame.
    frame_roles: spec.frame_roles || ['first_frame', 'last_frame'],
    supports_video_refs: spec.supports_video_refs !== false,
  };
}

/* True when the model can be told the first frame. */
function modelTakesFirstFrame() {
  return currentModelSpec().frame_roles.includes('first_frame');
}

/* True when the model can be told the last frame. */
function modelTakesLastFrame() {
  return currentModelSpec().frame_roles.includes('last_frame');
}

/* Make the controls match the model that is picked. */
function applyModelSpec() {
  const spec = currentModelSpec();

  // The length.
  const dur = $('#videoDuration');
  if (dur) {
    dur.min = String(spec.duration_min);
    dur.max = String(spec.duration_max);
    let value = parseInt(dur.value, 10);
    if (!isFinite(value)) value = spec.duration_default;
    if (value < spec.duration_min) value = spec.duration_min;
    if (value > spec.duration_max) value = spec.duration_max;
    dur.value = String(value);
    state.videoDuration = value;
  }

  // The resolution — only the ones the model makes.
  const res = $('#videoResolution');
  if (res) {
    const old = state.videoResolution;
    res.innerHTML = '';
    spec.resolutions.forEach((r) => {
      const o = document.createElement('option');
      o.value = r;
      o.textContent = r;
      res.appendChild(o);
    });
    res.value = spec.resolutions.includes(old) ? old : spec.resolution_default;
    state.videoResolution = res.value;
    // One resolution only — the picker is pointless then.
    res.disabled = spec.resolutions.length < 2;
  }

  // The shape.
  const size = $('#videoSize');
  if (size) {
    const old = state.videoSize;
    size.innerHTML = '';
    spec.sizes.forEach((s) => {
      const o = document.createElement('option');
      o.value = s;
      o.textContent = s;
      size.appendChild(o);
    });
    size.value = spec.sizes.includes(old) ? old : spec.sizes[0];
    state.videoSize = size.value;
  }

  // The first/last frame — some models cannot do it.  The first frame
  // and the last frame are hidden separately, because a model may take
  // one but not the other.
  document.querySelectorAll('[data-ws-fframe],[data-ws-fpick][data-role="first_frame"]')
    .forEach((el) => {
      el.style.display = spec.frame_roles.includes('first_frame') ? '' : 'none';
    });
  document.querySelectorAll('[data-ws-fpick][data-role="last_frame"]')
    .forEach((el) => {
      el.style.display = spec.frame_roles.includes('last_frame') ? '' : 'none';
    });
  // The reference video — some models cannot take one either.
  document.querySelectorAll('[data-ws-vupload],[data-ws-vprev]').forEach((el) => {
    el.style.display = spec.supports_video_refs ? '' : 'none';
  });
  const frameNote = $('#videoFrameNote');
  if (frameNote) {
    let note = '';
    if (!spec.frame_roles.includes('first_frame') &&
        !spec.frame_roles.includes('last_frame')) {
      note = '当前模型不支持首尾帧，已自动忽略。';
    } else if (!spec.frame_roles.includes('last_frame')) {
      note = '当前模型只支持首帧，尾帧会被自动忽略。';
    } else if (!spec.frame_roles.includes('first_frame')) {
      note = '当前模型只支持尾帧，首帧会被自动忽略。';
    }
    frameNote.textContent = note;
    frameNote.style.display = note ? '' : 'none';
  }
}

/* The list of models comes from the server, so it is always the same
   list the backend would use. */
async function loadVideoModels() {
  try {
    const out = await api('/api/videos/models');
    if (out.models && out.models.length) {
      VIDEO_MODELS.length = 0;
      out.models.forEach((m) => VIDEO_MODELS.push(m));
      fillVideoModels();
    }
  } catch (e) {
    fillVideoModels();
  }
}

/* One video workspace card. */
function videoWorkspaceHtml(ws) {
  return `
  <div class="card" data-ws-id="${esc(ws.id)}">
    <div class="card-head">
      <div style="display:flex;gap:10px;align-items:center">
        <input class="ws-name" data-ws-name="${esc(ws.id)}" value="${esc(ws.name)}">
        ${ws.shotNo ? `<span class="count">第 ${esc(ws.shotNo)} 镜</span>` : ''}
        <span class="count" id="count-${esc(ws.id)}">${ws.promptText ? '已填写分镜提示词' : '未填写分镜提示词'}</span>
      </div>
      <button class="link danger" data-ws-remove="${esc(ws.id)}">删除工作区</button>
    </div>

    <div class="picker">
      <div class="picker-head">
        <strong>参考图</strong>
        <button class="link" data-pick="pages" data-target="${esc(ws.id)}">选择 PDF 页面</button>
        <button class="link" data-pick="generated" data-target="${esc(ws.id)}">选择已生成图</button>
        <button class="link" data-pick="all" data-target="${esc(ws.id)}">全部图片</button>
        <button class="link" data-ws-clear="${esc(ws.id)}">清空</button>
      </div>
      <div id="refGrid-${esc(ws.id)}" class="grid small"></div>
    </div>

    <div class="picker">
      <div class="picker-head">
        <strong>参考视频</strong>
        <label class="link file-label">
          上传视频
          <input type="file" accept="video/mp4,video/quicktime,video/webm,.mp4,.mov,.webm"
                 data-ws-vupload="${esc(ws.id)}" hidden>
        </label>
        <button class="link" data-ws-vprev="${esc(ws.id)}">引用上一镜视频</button>
        <button class="link danger" data-ws-vclear="${esc(ws.id)}">清空</button>
        <span class="count" id="vref-${esc(ws.id)}"></span>
      </div>
      <div id="vrefGrid-${esc(ws.id)}" class="grid small"></div>
      <p class="count" style="margin:8px 0 0">
        参考视频会和提示词一起交给模型（最多 3 个，每个 50MB 以内）。
      </p>
    </div>

    <div class="picker">
      <div class="picker-head">
        <strong>首帧 / 尾帧</strong>
        <button class="link" data-ws-fframe="${esc(ws.id)}">取上一镜的最后一帧</button>
        <button class="link" data-ws-fpick="${esc(ws.id)}" data-role="first_frame">选首帧图片</button>
        <button class="link" data-ws-fpick="${esc(ws.id)}" data-role="last_frame">选尾帧图片</button>
        <label class="link file-label">
          上传尾帧
          <input type="file" accept="image/png,image/jpeg,image/webp,.png,.jpg,.jpeg,.webp"
                 data-ws-lframe="${esc(ws.id)}" hidden>
        </label>
        <button class="link danger" data-ws-fclear="${esc(ws.id)}">清空</button>
        <span class="count" id="fref-${esc(ws.id)}"></span>
      </div>
      <div id="frefGrid-${esc(ws.id)}" class="grid small"></div>
      <p class="count" style="margin:8px 0 0">
        首帧用上一镜视频的最后一帧（ffmpeg 截取），也可以从已生成图里选；
        尾帧可以自己上传或从已生成图里选。
        首尾帧和参考图、参考视频<strong>不能同时</strong>使用，首尾帧优先。
      </p>
    </div>

    <div class="prompt-row">
      <label class="inline" style="display:block;margin-bottom:4px">
        <strong>通用提示词</strong>（本镜专属，可覆盖）
      </label>
      <textarea id="general-${esc(ws.id)}" rows="3"
        placeholder="这一段视频的通用提示词，例如：&#10;延续参考图的绘本风格，柔和自然光，保留原画笔触">${esc(ws.generalText || '')}</textarea>
    </div>

    <div class="prompt-row">
      <label class="inline" style="display:block;margin-bottom:4px">
        <strong>分镜提示词</strong>（Markdown，由分镜表自动带入）
      </label>
      <textarea id="prompt-${esc(ws.id)}" rows="8"
        placeholder="### 第 1 镜&#10;- **画面**：…&#10;- **动作与运镜**：…&#10;- **对白台词**：…">${esc(ws.promptText || '')}</textarea>
    </div>

    <details class="prompt-preview">
      <summary>预览最终提示词（通用 + 分镜）</summary>
      <pre id="preview-${esc(ws.id)}" class="prompt-preview-body"></pre>
    </details>

    <div class="preset-row">
      <select data-ws-preset="${esc(ws.id)}"><option value="">— 通用提示词模板 —</option></select>
      <input data-ws-preset-name="${esc(ws.id)}" placeholder="保存为…">
      <button class="ghost" data-ws-save="${esc(ws.id)}">保存通用提示词</button>
      <button class="link danger" data-ws-del="${esc(ws.id)}">删除</button>
    </div>

    <div class="action-row">
      <label class="inline">时长
        <input type="number" data-ws-duration="${esc(ws.id)}"
               min="4" max="15" step="1" value="8" style="width:70px">
        秒
      </label>
      ${ws.shotDuration ? `<span class="count">分镜时长 ${esc(ws.shotDuration)}</span>` : ''}
      <label class="inline">尺寸
        <select data-ws-size="${esc(ws.id)}">
          ${currentModelSpec().sizes.map((s) => (
            `<option value="${esc(s)}">${esc(s)}</option>`)).join('')}
        </select>
      </label>
      <button class="primary" data-ws-gen="${esc(ws.id)}">生成视频</button>
      <span class="status" id="status-${esc(ws.id)}"></span>
    </div>

    <div class="card-head" style="margin-top:16px">
      <h2 style="font-size:13px;color:var(--muted)">生成的视频</h2>
      <div class="download-bar">
        <span class="count" id="res-${esc(ws.id)}"></span>
        <button class="ghost" data-ws-download="${esc(ws.id)}">下载本工作区</button>
      </div>
    </div>
    <div id="results-${esc(ws.id)}" class="grid results"></div>
  </div>`;
}

/* Show the prompt that will really go to the model: general + shot. */
function updateVideoPreview(ws) {
  const el = $(`#preview-${ws.id}`);
  if (!el) return;
  el.textContent = wsFullPrompt(ws);
}

/* ---------------- reference videos of a video workspace ---------------- */

/* The reference videos of one workspace.

   Every entry is an object: {type, file, name, url}.
   type 'upload' — a video that was uploaded by hand.
   type 'prev'   — the video of the previous shot of this book. */
function wsVideoRefs(ws) {
  if (!ws) return [];
  return (ws.videoRefs || []).filter((r) => r && r.file);
}

/* The address a reference video is shown at.

   The uploaded ones live in their own folder; the ones of the previous
   shot live with the other videos of the book. */
function videoRefUrl(ref) {
  if (!ref) return '';
  if (ref.url) return ref.url;
  if (ref.type === 'prev') {
    const v = (state.videos || []).find((x) => x.file === ref.file);
    if (v && v.url) return v.url;
    return state.projectId
      ? `/files/videos/${encodeURIComponent(state.projectId)}/${encodeURIComponent(ref.file)}`
      : `/files/videos/${encodeURIComponent(ref.file)}`;
  }
  return state.projectId
    ? `/files/video_refs/${encodeURIComponent(state.projectId)}/${encodeURIComponent(ref.file)}`
    : `/files/video_refs/${encodeURIComponent(ref.file)}`;
}

/* Draw the reference videos of every video workspace. */
function renderVideoRefGrids() {
  wsByKind('video').forEach((ws) => {
    const grid = $(`#vrefGrid-${ws.id}`);
    const count = $(`#vref-${ws.id}`);
    const refs = wsVideoRefs(ws);
    if (count) {
      count.textContent = refs.length ? `${refs.length} 个` : '（无）';
    }
    if (!grid) return;
    if (!refs.length) {
      grid.innerHTML = '<p class="empty">没有参考视频（可选）</p>';
      return;
    }
    grid.innerHTML = refs.map((ref, i) => `
      <div class="item wide selected" data-vref="${esc(ws.id)}" data-vref-i="${i}">
        <video src="${esc(videoRefUrl(ref))}" controls preload="metadata"
               style="width:100%;border-radius:8px;background:#000"></video>
        <span class="tag">${ref.type === 'prev' ? '上一镜' : '上传'}</span>
        <span class="pick">✓</span>
      </div>`).join('');
  });
}

/* Add a reference video to a workspace (without saving it yet). */
function addVideoRef(ws, ref) {
  if (!ws || !ref || !ref.file) return;
  ws.videoRefs = ws.videoRefs || [];
  // The same video is only added once.
  if (ws.videoRefs.some((r) => r.file === ref.file && r.type === ref.type)) return;
  ws.videoRefs.push(ref);
  // The model takes at most three reference videos.
  if (ws.videoRefs.length > VIDEO_REF_MAX_COUNT) {
    ws.videoRefs = ws.videoRefs.slice(-VIDEO_REF_MAX_COUNT);
  }
}

/* The video of the shot before this one.

   The workspaces are ordered the way the shots are, so the video of the
   previous workspace is the one of the previous shot. */
function previousVideoRef(ws) {
  const list = wsByKind('video');
  const index = list.findIndex((w) => w.id === ws.id);
  if (index <= 0) return null;
  const prev = list[index - 1];
  const files = (prev.results || []).filter(Boolean);
  if (!files.length) return null;
  const file = files[files.length - 1];
  return { type: 'prev', file, name: `第 ${prev.shotNo || index} 镜的视频` };
}

/* Upload a reference video and put it into the workspace. */
async function uploadVideoRef(ws, file) {
  if (!ws || !file) return;
  const status = $(`#status-${ws.id}`);
  setStatus(status, '正在上传参考视频…', 'busy');
  try {
    const fd = new FormData();
    fd.append('file', file);
    fd.append('project_id', state.projectId);
    const out = await api('/api/videos/upload-ref', { method: 'POST', body: fd });
    addVideoRef(ws, {
      type: 'upload',
      file: out.file,
      name: out.name || file.name,
      url: out.url,
    });
    renderVideoRefGrids();
    saveSession();
    setStatus(status, `已上传参考视频 ${out.name || file.name}`, 'ok');
  } catch (err) {
    setStatus(status, '上传失败：' + err.message, 'err');
  }
}

/* ---------------- first frame / last frame of a video workspace ---------------- */

/* The first/last frame pictures of one workspace.

   Every entry is an object: {role, file, name, url}.
     role 'first_frame' — the first picture of the video (首帧).
     role 'last_frame'  — the last picture of the video (尾帧). */
function wsFrameRefs(ws) {
  if (!ws) return [];
  return (ws.frameRefs || []).filter((r) => r && r.file);
}

/* The first frame of a workspace (there is only one). */
function wsFirstFrame(ws) {
  return wsFrameRefs(ws).find((r) => r.role === 'first_frame') || null;
}

/* The last frame of a workspace (there is only one). */
function wsLastFrame(ws) {
  return wsFrameRefs(ws).find((r) => r.role === 'last_frame') || null;
}

/* The address a first/last frame picture is shown at. */
function frameRefUrl(ref) {
  if (!ref) return '';
  if (ref.url) return ref.url;
  return state.projectId
    ? `/files/video_frames/${encodeURIComponent(state.projectId)}/${encodeURIComponent(ref.file)}`
    : `/files/video_frames/${encodeURIComponent(ref.file)}`;
}

/* Draw the first/last frame pictures of every video workspace. */
function renderFrameRefGrids() {
  wsByKind('video').forEach((ws) => {
    const grid = $(`#frefGrid-${ws.id}`);
    const count = $(`#fref-${ws.id}`);
    const refs = wsFrameRefs(ws);
    if (count) {
      count.textContent = refs.length ? `${refs.length} 个` : '（无）';
    }
    if (!grid) return;
    if (!refs.length) {
      grid.innerHTML = '<p class="empty">没有首尾帧（可选）</p>';
      return;
    }
    grid.innerHTML = refs.map((ref, i) => `
      <div class="item wide selected" data-fref="${esc(ws.id)}" data-fref-i="${i}">
        <img src="${esc(frameRefUrl(ref))}" loading="lazy">
        <span class="tag">${ref.role === 'first_frame' ? '首帧' : '尾帧'}</span>
        <span class="pick">✓</span>
        ${zoomButtonHtml(frameRefUrl(ref), ref.name || ref.file)}
      </div>`).join('');
  });
}

/* Add a first/last frame picture to a workspace (without saving it yet). */
function addFrameRef(ws, ref) {
  if (!ws || !ref || !ref.file) return;
  ws.frameRefs = ws.frameRefs || [];
  // Only one picture per role is allowed, so an old one is replaced.
  ws.frameRefs = ws.frameRefs.filter((r) => r.role !== ref.role);
  ws.frameRefs.push(ref);
}

/* Cut the last frame out of the video of the previous shot and use it as
  the first frame of this workspace. */
async function usePreviousLastFrame(ws) {
  if (!ws) return;
  const status = $(`#status-${ws.id}`);
  // The frame has to come from the video of the previous shot — that is
  // the picture this shot starts from.  Without it the newest video of
  // the book would be used, which is the same for every shot.
  const ref = previousVideoRef(ws);
  if (!ref) {
    setStatus(status, '上一镜还没有生成视频（或这是第一个工作区）', 'err');
    return;
  }
  setStatus(status, '正在截取上一镜的最后一帧…', 'busy');
  try {
    const out = await api('/api/videos/first-frame', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        project_id: state.projectId,
        source: ref.file,
        exclude: (ws.results || [])[0] || '',
      }),
    });
    addFrameRef(ws, {
      role: 'first_frame',
      file: out.file,
      name: out.name || '上一镜的最后一帧',
      url: out.url,
    });
    renderFrameRefGrids();
    saveSession();
    setStatus(status, `已取到首帧：${out.name || out.file}`, 'ok');
  } catch (err) {
    setStatus(status, '截取首帧失败：' + err.message, 'err');
  }
}

/* Upload the last frame ("尾帧") of a video. */
async function uploadLastFrame(ws, file) {
  if (!ws || !file) return;
  const status = $(`#status-${ws.id}`);
  setStatus(status, '正在上传尾帧…', 'busy');
  try {
    const fd = new FormData();
    fd.append('file', file);
    fd.append('project_id', state.projectId);
    fd.append('role', 'last_frame');
    const out = await api('/api/videos/upload-frame', { method: 'POST', body: fd });
    addFrameRef(ws, {
      role: 'last_frame',
      file: out.file,
      name: out.name || file.name,
      url: out.url,
    });
    renderFrameRefGrids();
    saveSession();
    setStatus(status, `已上传尾帧 ${out.name || file.name}`, 'ok');
  } catch (err) {
    setStatus(status, '上传尾帧失败：' + err.message, 'err');
  }
}

/* Draw the video workspaces and the list of finished videos. */
function renderVideos() {
  const host = $('#videoWorkspaces');
  if (!host) return;
  const list = wsByKind('video');
  const spec = currentModelSpec();
  renderWsPanel('video', videoWorkspaceHtml);

  list.forEach((ws) => {
    // The length of a shot follows the model that is picked.
    ws.duration = clampVideoDuration(ws.duration || state.videoDuration);
    const dur = $(`[data-ws-duration="${ws.id}"]`);
    if (dur) {
      dur.min = String(spec.duration_min);
      dur.max = String(spec.duration_max);
      dur.value = String(ws.duration);
    }
    const size = $(`[data-ws-size="${ws.id}"]`);
    if (size) {
      // The shape has to be one the model makes.
      if (!spec.sizes.includes(ws.size)) ws.size = spec.sizes[0];
      size.value = ws.size;
    }
    updateVideoPreview(ws);
  });

  // The reference pictures of every video workspace.
  renderRefGrids();

  // The reference videos of every video workspace.
  renderVideoRefGrids();

  // The first/last frame pictures of every video workspace.
  renderFrameRefGrids();

  // The videos of this book.
  const grid = $('#videoResults');
  if (grid) {
    grid.innerHTML = '';
    state.videos.forEach((v) => grid.appendChild(buildVideoCard(v)));
  }
  const all = $('#videoAllCount');
  if (all) all.textContent = state.videos.length ? `${state.videos.length} 个` : '';

  const count = $('#videoTotalCount');
  if (count) {
    count.textContent = list.length ? `${list.length} 个工作区` : '';
  }
  const imp = $('#videoImportCount');
  if (imp) imp.textContent = state.shotboard.rows.length
    ? `分镜表 ${state.shotboard.rows.length} 镜` : '';

  // The pictures that every video workspace gets as a reference.
  renderVideoExtraPreview();
}

/* One finished video. */
function buildVideoCard(v) {
  const el = document.createElement('div');
  el.className = 'item wide';
  el.innerHTML = `<video src="${esc(v.url)}" controls preload="metadata"
      style="width:100%;border-radius:8px;background:#000"></video>
    <button class="dl-one" title="下载这个视频">↓</button>
    <button class="del">删除</button>`;
  el.querySelector('.dl-one').addEventListener('click', (e) => {
    e.stopPropagation();
    downloadVideo(v.file);
  });
  el.querySelector('.del').addEventListener('click', async (e) => {
    e.stopPropagation();
    await api('/api/videos/delete', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ project_id: state.projectId, file: v.file }),
    });
    state.videos = state.videos.filter((x) => x.file !== v.file);
    wsByKind('video').forEach((ws) => {
      ws.results = ws.results.filter((x) => x !== v.file);
    });
    renderVideos();
    saveSession();
  });
  return el;
}

/* Download one video. */
async function downloadVideo(file) {
  const url = '/api/videos/download?file=' + encodeURIComponent(file)
    + (state.projectId ? '&project=' + encodeURIComponent(state.projectId) : '');
  try {
    const res = await fetch(url);
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const name = filenameFromDisposition(
      res.headers.get('content-disposition'), file);
    saveBlob(await res.blob(), name);
  } catch (err) {
    alert('下载失败：' + err.message);
  }
}

/* Load the videos of this book from the server. */
async function loadVideos() {
  try {
    const out = await api('/api/videos');
    state.videos = out.videos || [];
  } catch (e) {
    state.videos = [];
  }
  renderVideos();
}

/* Make one video. */
async function runVideoWorkspace(ws) {
  if (!ws) return;
  const prompt = wsFullPrompt(ws).trim();
  if (!prompt) { alert(`「${ws.name}」还没有提示词`); return; }

  const btn = $(`[data-ws-gen="${ws.id}"]`);
  const status = $(`#status-${ws.id}`);
  busy(btn, true, '生成中…');
  setStatus(status, '正在生成视频，这可能要几分钟…', 'busy');

  try {
    const out = await api('/api/videos/generate', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        project_id: state.projectId,
        prompt,
        general: wsGeneralPrompt(ws).trim(),
        shot_md: wsPrompt(ws).trim(),
        refs: ws.refs,
        // The reference videos are handed to the model as `video_urls`.
        video_refs: wsVideoRefs(ws).map((r) => ({
          file: r.file,
          type: r.type || 'upload',
        })),
        // The first and the last frame are handed to the model as
        // `image_with_roles`.  They cannot be combined with the
        // reference images or the reference videos — the model refuses
        // that, so the frames win over both of them.
        frame_refs: wsFrameRefs(ws).map((r) => ({
          role: r.role,
          file: r.file,
        })),
        model: state.videoModel,
        duration: ws.duration || DEFAULT_VIDEO_DURATION,
        size: ws.size || '16:9',
        resolution: state.videoResolution || '480p',
      }),
    });
    const made = out.results || [];
    await loadVideos();
    ws.results = made.map((v) => v.file);
    setStatus(status, `已生成 ${made.length} 个视频`, 'ok');
    saveSession();
    // The new video is written down in the conversation log.
    logToConversation(`生成了「${ws.name}」的视频`, 'video',
                      made.length ? made[0].file : '');
    return true;
  } catch (err) {
    setStatus(status, '生成失败：' + err.message, 'err');
    return false;
  } finally {
    busy(btn, false);
  }
}

/* Make the videos of every workspace of the section. */
async function batchGenerateVideos(skipEmpty) {
  const list = wsByKind('video').filter((ws) => !skipEmpty || wsFullPrompt(ws).trim());
  const status = $('#videoBatchStatus');
  if (!list.length) {
    setStatus(status, skipEmpty ? '没有填提示词的工作区' : '请先添加工作区', 'err');
    return;
  }
  let done = 0;
  let failed = 0;
  for (let i = 0; i < list.length; i++) {
    setStatus(status, `工作区 ${i + 1}/${list.length}：${list[i].name}…`, 'busy');
    const ok = await runVideoWorkspace(list[i]);
    if (ok) done += 1; else failed += 1;
  }
  setStatus(status, failed
    ? `完成：${done}/${list.length} 个工作区成功，${failed} 个失败`
    : `全部完成：${list.length} 个工作区，共 ${done} 个视频`,
  failed ? 'err' : 'ok');
}

/* Build the "分镜提示词" of one shot, as a Markdown block.

   It is the text of the shot in the storyboard sheet, written as a
   Markdown block, so it can be handed to the video model as it is. */
function shotVideoPrompt(row, index) {
  const no = String((row && row.no) || index || 1);
  const lines = [`### 第 ${no} 镜`];
  const put = (label, value) => {
    const v = String(value || '').trim();
    if (v) lines.push(`- **${label}**：${v}`);
  };
  put('时长', row.duration);
  put('画面', row.core);
  put('动作与运镜', row.action);
  put('对白台词', row.dialogue);
  put('旁白', row.narration);
  put('音效与配音', row.audio);
  put('人物情绪', row.emotion);
  put('备注', row.note);
  put('对应页数', row.page);
  return lines.join('\n');
}

/* The length of a video from the length of its shot.

   The storyboard sheet writes the length of a shot like "3.5s".  The shot
   is rounded up to the next whole second that fits; a shot shorter than
   the minimum becomes a video of the minimum. */

/* Keep a length inside the range the model accepts. */
function clampVideoDuration(seconds, fallback) {
  // The range belongs to the model that is picked — Muse makes shorter
  // videos than the Seedance models.
  const spec = currentModelSpec();
  const def = fallback === undefined ? spec.duration_default : fallback;
  let value = parseFloat(seconds);
  if (!isFinite(value)) value = def;
  value = Math.round(value);
  if (value < spec.duration_min) return spec.duration_min;
  if (value > spec.duration_max) return spec.duration_max;
  return value;
}

function shotVideoDuration(row) {
  const raw = String((row && row.duration) || '').trim();
  // Take the first number of the text ("3.5s", "3.5 秒", "3.5").
  const m = raw.match(/([0-9]+(?:\.[0-9]+)?)/);
  let seconds = m ? parseFloat(m[1]) : 0;
  if (!isFinite(seconds) || seconds <= 0) {
    return clampVideoDuration(state.videoDuration);
  }
  // Round up to the next whole second that fits.
  return clampVideoDuration(Math.ceil(seconds));
}

/* The general prompt (the same for every shot) and the shot prompt of one
   workspace, joined into the text that goes to the model. */
function videoFullPrompt(ws) {
  const general = String((ws && ws.generalText) || '').trim();
  const shot = String((ws && ws.promptText) || '').trim();
  if (general && shot) return `${general}\n\n${shot}`;
  return general || shot;
}

/* Make one workspace per shot of the storyboard sheet.

   The reference pictures of a shot become the reference pictures of the
   workspace, the shot text becomes its "分镜提示词" (in Markdown) and the
   length of the shot becomes the length of the video. */
function importSheetToVideos() {
  const rows = state.shotboard.rows || [];
  if (!rows.length) {
    setStatus($('#videoBatchStatus'), '分镜表还没有内容', 'err');
    return;
  }
  // Replace the video workspaces, but keep the other panels.
  state.workspaces = state.workspaces.filter((w) => w.kind !== 'video');
  rows.forEach((row, i) => {
    const ws = newWorkspace('video', `第 ${row.no || i + 1} 镜`);
    ws.shotNo = row.no || String(i + 1);
    ws.promptText = shotVideoPrompt(row, i + 1);
    ws.generalText = state.videoGeneral;
    // The length comes from the shot: a shot shorter than the minimum
    // becomes a video of the minimum.
    ws.duration = shotVideoDuration(row);
    ws.shotDuration = String(row.duration || '').trim();
    ws.size = state.videoSize;
    // The pictures of this shot, plus the ones shared by every workspace.
    ws.refs = Array.from(new Set(
      (rowImages(i) || []).concat(state.videoExtraRefs || []).filter(Boolean)));
    state.workspaces.push(ws);
  });
  // The first imported workspace is the one that is shown.
  setActiveWs('video', state.workspaces.length ? state.workspaces[state.workspaces.length - rows.length].id : '');
  renderVideos();
  saveSession();
  setStatus($('#videoBatchStatus'),
    `已从分镜表导入 ${rows.length} 个工作区`, 'ok');
}

/* Put the general prompt of the shot into every video workspace. */
function applyGeneralToVideos() {
  const list = wsByKind('video');
  if (!list.length) {
    setStatus($('#videoBatchStatus'), '还没有视频工作区', 'err');
    return;
  }
  list.forEach((ws) => { ws.generalText = state.videoGeneral; });
  renderVideos();
  saveSession();
  setStatus($('#videoBatchStatus'),
    `通用提示词已应用到 ${list.length} 个工作区`, 'ok');
}

/* Every video workspace gets the shared reference images.

   The pictures that are already in a workspace stay there — the shared
   ones are only added, nothing is overwritten. */
function applyVideoExtraRefsToAll() {
  const extras = (state.videoExtraRefs || []).filter(Boolean);
  if (!extras.length) return;
  wsByKind('video').forEach((ws) => {
    ws.refs = Array.from(new Set((ws.refs || []).concat(extras).filter(Boolean)));
  });
  renderRefGrids();
  saveSession();
}

/* Draw the little preview of the pictures that go to every workspace. */
function renderVideoExtraPreview() {
  const box = $('#videoExtraPreview');
  if (!box) return;
  const files = state.videoExtraRefs || [];
  box.innerHTML = files.length
    ? files.map((file) => `<div class="item wide selected">
        <img src="${esc(urlFor(file))}" loading="lazy">
        <span class="tag">${state.pages.some((p) => p.file === file) ? 'PDF' : 'GEN'}</span>
        ${zoomButtonHtml(urlFor(file), file)}
      </div>`).join('')
    : '<p class="empty">还没有选择图片</p>';
  const countEl = $('#videoExtraCount');
  if (countEl) countEl.textContent = files.length ? `${files.length} 张` : '';
}

/* Make one workspace per generated picture. */
function importGeneratedToVideos() {
  const pics = state.generated || [];
  if (!pics.length) {
    setStatus($('#videoBatchStatus'), '还没有已生成的图片', 'err');
    return;
  }
  state.workspaces = state.workspaces.filter((w) => w.kind !== 'video');
  pics.forEach((g) => {
    const ws = newWorkspace('video', g.file.slice(0, 8));
    ws.refs = [g.file];
    ws.promptText = g.prompt || '';
    ws.generalText = state.videoGeneral;
    ws.duration = state.videoDuration;
    ws.size = state.videoSize;
    state.workspaces.push(ws);
  });
  renderVideos();
  saveSession();
  setStatus($('#videoBatchStatus'),
    `已从已生成图导入 ${pics.length} 个工作区`, 'ok');
}

/* Download every video of this book as one ZIP. */
async function downloadAllVideos() {
  const status = $('#videoBatchStatus');
  if (!state.videos.length) {
    setStatus(status, '还没有视频', 'err');
    return;
  }
  setStatus(status, '正在打包…', 'busy');
  try {
    const res = await fetch('/api/videos/download-all'
      + (state.projectId ? '?project=' + encodeURIComponent(state.projectId) : ''));
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const name = filenameFromDisposition(
      res.headers.get('content-disposition'), '视频.zip');
    saveBlob(await res.blob(), name);
    setStatus(status, `已下载 ${name}`, 'ok');
  } catch (err) {
    setStatus(status, '下载失败：' + err.message, 'err');
  }
}

/* ---------------- video panel wiring ---------------- */

$('#addVideoWorkspace').addEventListener('click', () => {
  const ws = newWorkspace('video');
  // A new workspace starts with the length that is set in step 3.
  ws.duration = clampVideoDuration(state.videoDuration);
  state.workspaces.push(ws);
  setActiveWs('video', ws.id);
  renderVideos();
  saveSession();
});
$('#videoBatchGenerate').addEventListener('click', () => batchGenerateVideos(false));
$('#videoBatchGenerateEmpty').addEventListener('click', () => batchGenerateVideos(true));
$('#videoImportSheet').addEventListener('click', importSheetToVideos);
$('#videoImportShots').addEventListener('click', importGeneratedToVideos);
$('#videoClearSetup').addEventListener('click', () => {
  state.workspaces = state.workspaces.filter((w) => w.kind !== 'video');
  renderVideos();
  saveSession();
  setStatus($('#videoBatchStatus'), '已清空视频工作区', 'ok');
});
$('#videoDownloadAll').addEventListener('click', downloadAllVideos);

/* The pictures that every video workspace gets as a reference.

   They are only added — the references a workspace already has stay. */
$('#videoPickAllImages').addEventListener('click', () => {
  videoPickerMode = 'all';
  state.pickerScope = null;
  openPicker('all', new Set(state.videoExtraRefs || []));
});
$('#videoSelectEveryImage').addEventListener('click', () => {
  const all = allImages().all.map((it) => it.file);
  if (!all.length) {
    setStatus($('#videoBatchStatus'), '还没有可用的图片', 'err');
    return;
  }
  state.videoExtraRefs = all;
  applyVideoExtraRefsToAll();
  renderVideoExtraPreview();
  setStatus($('#videoBatchStatus'),
    `已把 ${all.length} 张图片应用到所有工作区`, 'ok');
});
$('#videoApplyExtraRefs').addEventListener('click', () => {
  const extras = state.videoExtraRefs || [];
  if (!extras.length) {
    setStatus($('#videoBatchStatus'), '请先选择图片', 'err');
    return;
  }
  const list = wsByKind('video');
  if (!list.length) {
    setStatus($('#videoBatchStatus'), '还没有视频工作区', 'err');
    return;
  }
  applyVideoExtraRefsToAll();
  setStatus($('#videoBatchStatus'),
    `已把 ${extras.length} 张图片追加到 ${list.length} 个工作区`, 'ok');
});
$('#videoClearExtraRefs').addEventListener('click', () => {
  state.videoExtraRefs = [];
  renderVideoExtraPreview();
  saveSession();
  setStatus($('#videoBatchStatus'), '已清空图片选择', 'ok');
});

/* The general prompt: the part that is the same for every shot. */
$('#videoGeneral').addEventListener('input', (e) => {
  state.videoGeneral = e.target.value;
  saveSession();
});
$('#videoApplyGeneral').addEventListener('click', applyGeneralToVideos);
$('#videoGeneralPreset').addEventListener('change', (e) => {
  const p = state.presets.find((x) => x.id === e.target.value);
  if (!p) return;
  state.videoGeneral = p.content;
  $('#videoGeneral').value = p.content;
  saveSession();
});
$('#videoSaveGeneralPreset').addEventListener('click', async () => {
  const name = $('#videoGeneralPresetName').value.trim();
  const content = state.videoGeneral.trim();
  if (!name) { alert('请填写保存名称'); return; }
  if (!content) { alert('通用提示词为空'); return; }
  await api('/api/prompts', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ name, content, scope: 'video' }),
  });
  $('#videoGeneralPresetName').value = '';
  await loadPresets();
  const saved = state.presets[state.presets.length - 1];
  if (saved) $('#videoGeneralPreset').value = saved.id;
});
$('#videoDelGeneralPreset').addEventListener('click', async () => {
  const id = $('#videoGeneralPreset').value;
  if (!id) { alert('请先选择要删除的提示词'); return; }
  await api('/api/prompts/' + id, { method: 'DELETE' });
  await loadPresets();
});
$('#videoModel').addEventListener('change', (e) => {
  state.videoModel = e.target.value;
  // The controls follow the model: what it can do.
  applyModelSpec();
  // The video workspaces have their own size and length — they follow
  // the model too, so they are drawn again.
  renderVideos();
  saveSession();
});
/* Read the length out of a number field and keep it in range. */
function readDurationField(el) {
  const seconds = clampVideoDuration(el.value);
  el.value = String(seconds);
  return seconds;
}

$('#videoDuration').addEventListener('change', (e) => {
  state.videoDuration = readDurationField(e.target);
  saveSession();
});
$('#videoDuration').addEventListener('input', (e) => {
  // While typing, the value is only kept when it already makes sense.
  const value = parseInt(e.target.value, 10);
  if (isFinite(value) && value >= VIDEO_DURATION_MIN && value <= VIDEO_DURATION_MAX) {
    state.videoDuration = value;
    saveSession();
  }
});
$('#videoSize').addEventListener('change', (e) => {
  state.videoSize = e.target.value;
  saveSession();
});
$('#videoResolution').addEventListener('change', (e) => {
  state.videoResolution = e.target.value;
  saveSession();
});
$('#videoApplyPreset').addEventListener('click', () => {
  const id = $('#videoPreset').value;
  const preset = state.presets.find((p) => p.id === id);
  if (!preset) { alert('请先选择一个提示词模板'); return; }
  // The template is the general part, so the shot text is kept.
  state.videoGeneral = preset.content;
  const box = $('#videoGeneral');
  if (box) box.value = preset.content;
  applyGeneralToVideos();
});
$('#videoDelPreset').addEventListener('click', async () => {
  const id = $('#videoPreset').value;
  if (!id) { alert('请先选择要删除的提示词'); return; }
  await api('/api/prompts/' + id, { method: 'DELETE' });
  await loadPresets();
});

/* The video workspaces need their own controls, so they are handled
   separately from the picture workspaces. */
document.addEventListener('change', (e) => {
  const durEl = e.target.closest('[data-ws-duration]');
  if (durEl) {
    const ws = wsById(durEl.dataset.wsDuration);
    if (ws) { ws.duration = readDurationField(durEl); saveSession(); }
  }
  // A reference video was picked for a workspace.
  const upEl = e.target.closest('[data-ws-vupload]');
  if (upEl) {
    const ws = wsById(upEl.dataset.wsVupload);
    const file = upEl.files && upEl.files[0];
    // The field is cleared, so the same file can be picked again.
    upEl.value = '';
    if (ws && file) uploadVideoRef(ws, file);
    return;
  }
  // A last frame ("尾帧") was picked for a workspace.
  const lfEl = e.target.closest('[data-ws-lframe]');
  if (lfEl) {
    const ws = wsById(lfEl.dataset.wsLframe);
    const file = lfEl.files && lfEl.files[0];
    // The field is cleared, so the same file can be picked again.
    lfEl.value = '';
    if (ws && file) uploadLastFrame(ws, file);
    return;
  }
});

/* While a length is being typed, it is only kept when it already makes
   sense — the field is corrected when the value is left. */
document.addEventListener('input', (e) => {
  const durEl = e.target.closest('[data-ws-duration]');
  if (!durEl) return;
  const value = parseInt(durEl.value, 10);
  if (!isFinite(value)) return;
  if (value < VIDEO_DURATION_MIN || value > VIDEO_DURATION_MAX) return;
  const ws = wsById(durEl.dataset.wsDuration);
  if (ws) { ws.duration = value; saveSession(); }
});

/* ---------------- boot ---------------- */

/* The book that is opened: ?project=<id>, else the first one. */
function projectFromUrl() {
  const m = new URLSearchParams(location.search).get('project');
  return m || '';
}

(async function init() {
  viewerInit();
  initSidebar();

  // Who am I?  A client account has no studio, so send it to the front page.
  try {
    const me = await api('/api/auth/me');
    if (!me || !me.user) {
      location.href = '/login';
      return;
    }
    state.me = me.user;
    const box = $('#meBox');
    if (box) {
      box.innerHTML = `<span class="me-name">${esc(me.user.username)}</span>
        <span class="me-role">${me.user.role === 'admin' ? '管理员' : '前台'}</span>`;
    }
    if (me.user.role !== 'admin') {
      location.href = '/client';
      return;
    }
  } catch (e) {
    location.href = '/login';
    return;
  }

  state.projectId = projectFromUrl();
  await loadProjects();
  await loadUsers();
  await loadHtmlSharePages();

  await loadConfig();
  await loadPresets();
  renderPages();
  renderGenerated();
  renderRefGrids();
  try {
    const out = await api('/api/pages');
    state.pages = out.pages || [];
    renderPages();
  } catch (e) { /* fresh start */ }
  try {
    const out = await api('/api/generated');
    state.generated = out.generated || [];
    renderGenerated();
    renderRefGrids();
  } catch (e) { /* ignore */ }
  try {
    const out = await api('/api/montages');
    // Montages are no longer surfaced in the UI; keep the endpoint for API use.
  } catch (e) { /* ignore */ }
  try {
    const out = await api('/api/pages/stitch?project='
      + encodeURIComponent(state.projectId || ''));
    state.stitches = out.stitches || [];
    renderStitches();
  } catch (e) { /* ignore */ }

  // Restore the persisted project session (workspaces, script, shotboard).
  let restored = false;
  try {
    const s = await api('/api/session?project=' + encodeURIComponent(state.projectId));
    state.rev = Number(s.rev) || 0;
    if (s && Array.isArray(s.workspaces) && s.workspaces.length) {
      state.workspaces = s.workspaces.map((w) => {
        const kind = ['charsheet', 'frames', 'video'].includes(w.kind)
          ? w.kind : 'frames';
        return {
          id: w.id || ('rws' + Math.random().toString(36).slice(2, 7)),
          kind,
          name: w.name || '工作区',
          refs: Array.isArray(w.refs) ? w.refs : [],
          prompts: [],
          results: Array.isArray(w.results) ? w.results : [],
          size: w.size || '16:9',
          // A character sheet always uses the whole text as one prompt.
          mode: kind === 'charsheet' ? 'single' : (w.mode || 'multi'),
          count: Number(w.count) || 1,
          promptText: w.promptText || '',
          generalText: w.generalText || '',
          pageRef: w.pageRef || '',
          duration: clampVideoDuration(w.duration),
          shotNo: w.shotNo || '',
          shotDuration: w.shotDuration || '',
          videoRefs: Array.isArray(w.videoRefs) ? w.videoRefs : [],
          frameRefs: Array.isArray(w.frameRefs) ? w.frameRefs : [],
        };
      });
      state.wsSeq = Number(s.ws_seq) || state.workspaces.length;
      // Which workspace tab was open in each panel.
      const aw = s.active_ws || {};
      state.activeWs = {
        charsheet: aw.charsheet || '',
        frames: aw.frames || '',
        video: aw.video || '',
      };
      restored = true;
    }
    // The section-4 quick setup.
    // Only files that really are PDF pages may end up in the page list.
    const pageFiles = new Set(state.pages.map((p) => p.file));
    state.framesPages = (Array.isArray(s.frames_pages) ? s.frames_pages : [])
      .filter((f) => pageFiles.has(f));
    state.framesExtraRefs = Array.isArray(s.frames_extra_refs)
      ? s.frames_extra_refs : [];
    state.storyboard = s.storyboard || '';
    state.sbPrompt = s.sb_prompt || '';
    state.sbModel = s.sb_model || '';
    state.sbThinking = s.sb_thinking || 'disabled';
    state.sbMaxTokens = parseInt(s.sb_max_tokens, 10) || 32000;
    // The stitched pictures and the source of the script.
    state.stitches = (Array.isArray(s.stitches) ? s.stitches : [])
      .filter((x) => x && x.file && x.url);
    state.stitchSelection = Array.isArray(s.stitch_selection)
      ? s.stitch_selection : [];
    state.sbSource = s.sb_source === 'stitch' ? 'stitch' : 'pdf';
    state.sbStitch = s.sb_stitch || '';
    // Reference images: keep only the ones that are still on disk.
    state.sbRefs = (Array.isArray(s.sb_refs) ? s.sb_refs : []).filter(
      (r) => r && r.file && r.url
    );
    renderSbRefs();
    state.shotView = s.shot_view === 'grid' ? 'grid' : 'table';
    state.shotCols = Number(s.shot_cols) || 3;
    // The columns of the book: they come from the script.
    if (Array.isArray(s.shot_columns) && s.shot_columns.length) {
      applyShotColumns(s.shot_columns);
    }
    if (Array.isArray(s.shot_fields) && s.shot_fields_schema === SHOT_FIELDS_SCHEMA) {
      // Only keep the fields that the columns still have.
      const known = gridFields().map((f) => f.key);
      state.shotFields = known.filter((k) => s.shot_fields.includes(k));
    } else {
      // The field list changed since this session was saved: start fresh.
      state.shotFields = defaultGridFields();
    }
    buildFieldChips();
    const colsSel = $('#shotboardCols');
    if (colsSel) colsSel.value = String(state.shotCols);
    // The layout of the downloaded PDF.
    state.pdfCols = Number(s.pdf_cols) || 1;
    state.pdfRows = Number(s.pdf_rows) || 1;
    const pdfColsSel = $('#shotboardPdfCols');
    if (pdfColsSel) pdfColsSel.value = String(state.pdfCols);
    const pdfRowsSel = $('#shotboardPdfRows');
    if (pdfRowsSel) pdfRowsSel.value = String(state.pdfRows);
    // How sharp the downloaded PNGs are.
    state.pngDpi = Number(s.png_dpi) || 150;
    const pngDpiSel = $('#shotboardPngDpi');
    if (pngDpiSel) pngDpiSel.value = String(state.pngDpi);
    // Section 6 (the videos).
    state.videoModel = s.video_model || state.videoModel;
    state.videoDuration = clampVideoDuration(s.video_duration);
    state.videoSize = s.video_size || '16:9';
    state.videoResolution = s.video_resolution || '480p';
    state.videoGeneral = s.video_general || '';
    state.videoExtraRefs = Array.isArray(s.video_extra_refs)
      ? s.video_extra_refs : [];
    if (s.shotboard) {
      state.shotboard = {
        images: Array.isArray(s.shotboard.images) ? s.shotboard.images : [],
        rows: Array.isArray(s.shotboard.rows) ? s.shotboard.rows : [],
      };
      // Older sessions stored one file per shot; now every shot holds a
      // list of images.
      state.shotboard.images = state.shotboard.images.map((entry) =>
        (Array.isArray(entry) ? entry : (entry ? [entry] : []))
      );
      // Older rows may be missing fields that were added later; fill them in
      // so every row has the same shape.  Legacy 景别 / 镜头设计 values are
      // folded into the 画面 column.
      state.shotboard.rows = state.shotboard.rows.map((row, i) =>
        migrateShotRow(Object.assign(emptyShotRow(i + 1), row))
      );
    }
  } catch (e) { /* fresh start */ }

  // Seed both panels with a blank workspace only when there is nothing saved.
  if (!restored) {
    const charWs = newWorkspace('charsheet', '角色工作区 1');
    charWs.promptText = DEFAULT_CHAR_PROMPT;
    charWs.size = '16:9';
    state.workspaces.push(charWs);
    state.workspaces.push(newWorkspace('frames', '工作区 A'));
    state.workspaces.push(newWorkspace('frames', '工作区 B'));
  }
  renderWorkspaces();
  renderFramesSetup();

  // Restore the storyboard script panel.
  if (state.storyboard) {
    renderMarkdown(state.storyboard);
    setStatus($('#sbStatus'), '已恢复上次的分镜脚本', 'ok');
  }
  if (state.sbPrompt) $('#sbPrompt').value = state.sbPrompt;
  await loadSbModels();
  // The source of the script (the PDF pages or the stitched picture).
  const sbSourceSel = $('#sbSource');
  if (sbSourceSel) sbSourceSel.value = state.sbSource || 'pdf';
  renderSbSource();
  renderStitches();
  renderStitchSelection();
  await refreshSbShots();
  loadSbVersions();
  buildFieldChips();
  renderShotboard();
  setShotView(state.shotView);

  // Section 6 (the videos).
  await loadVideoModels();
  state.videoModel = state.videoModel || VIDEO_MODELS[0].id;
  const videoModelSel = $('#videoModel');
  if (videoModelSel) videoModelSel.value = state.videoModel;
  const videoDurSel = $('#videoDuration');
  if (videoDurSel) videoDurSel.value = String(state.videoDuration);
  const videoSizeSel = $('#videoSize');
  if (videoSizeSel) videoSizeSel.value = state.videoSize || '16:9';
  const videoResSel = $('#videoResolution');
  if (videoResSel) videoResSel.value = state.videoResolution || '480p';
  const videoGeneralBox = $('#videoGeneral');
  if (videoGeneralBox) videoGeneralBox.value = state.videoGeneral || '';
  await loadVideos();

  // From now on every change is persisted.
  state.sessionReady = true;

  // Show the notice left behind by the auto-reload (stale page detected).
  try {
    const notice = sessionStorage.getItem('hbReloadNotice');
    if (notice) {
      sessionStorage.removeItem('hbReloadNotice');
      setStatus($('#shotboardStatus'), notice, 'ok');
    }
  } catch (e) { /* ignore */ }

  // Restore the tab from the URL hash.
  const hash = location.hash.slice(1);
  if (TAB_NAMES.includes(hash)) showTab(hash);
})();