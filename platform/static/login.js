/* Sign-in page. */

const $ = (s) => document.querySelector(s);

async function doLogin() {
  const username = $('#loginUser').value.trim();
  const password = $('#loginPass').value;
  const err = $('#loginError');
  err.textContent = '';
  if (!username || !password) {
    err.textContent = '请填写用户名和密码';
    return;
  }
  const btn = $('#loginBtn');
  btn.disabled = true;
  btn.textContent = '登录中…';
  try {
    const res = await fetch('/api/auth/login', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ username, password }),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      err.textContent = data.error || '登录失败';
      return;
    }
    localStorage.setItem('hbToken', data.token);
    localStorage.setItem('hbUser', JSON.stringify(data.user));
    // Admin goes to the studio, a client to the front page.
    location.href = data.user && data.user.role === 'admin' ? '/' : '/client';
  } catch (e) {
    err.textContent = '连接失败，请确认服务已启动';
  } finally {
    btn.disabled = false;
    btn.textContent = '登录';
  }
}

$('#loginBtn').addEventListener('click', doLogin);
$('#loginPass').addEventListener('keydown', (e) => {
  if (e.key === 'Enter') doLogin();
});
$('#loginUser').addEventListener('keydown', (e) => {
  if (e.key === 'Enter') $('#loginPass').focus();
});
$('#loginUser').focus();
