async function login() {
  const input = document.getElementById('token');
  const button = document.getElementById('login-btn');
  const msg = document.getElementById('msg');
  if (!input.value.trim()) { msg.textContent = '请输入访问令牌'; return; }
  button.disabled = true;
  msg.textContent = '';
  try {
    const response = await fetch('/api/auth', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({token: input.value.trim()}),
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.error || '登录失败');
    location.reload();
  } catch (err) {
    msg.textContent = err.message || '登录失败';
    button.disabled = false;
  }
}
document.getElementById('token').addEventListener('keydown', e => { if (e.key === 'Enter') login(); });
