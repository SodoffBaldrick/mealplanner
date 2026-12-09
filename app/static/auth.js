'use strict';

/* Login page and the password block inside Settings. One small file. */

async function authApi(method, path, body) {
  const options = { method, headers: {} };
  if (body !== undefined) {
    options.headers['Content-Type'] = 'application/json';
    options.body = JSON.stringify(body);
  }
  const response = await fetch(path, options);
  const text = await response.text();
  let data = null;
  try { data = text ? JSON.parse(text) : null; } catch { /* not json */ }
  if (!response.ok) throw new Error((data && data.error) || `${response.status} ${response.statusText}`);
  return data;
}

const byId = (id) => document.getElementById(id);

/* ---------------------------------------------------------------- login */

const loginForm = byId('login-form');
if (loginForm) {
  loginForm.addEventListener('submit', async (event) => {
    event.preventDefault();
    const message = byId('message');
    const button = loginForm.querySelector('button[type="submit"]');
    message.textContent = '';
    button.disabled = true;
    try {
      await authApi('POST', '/api/auth/login', { password: byId('password').value });
      const next = new URLSearchParams(location.search).get('next');
      location.replace(next || '/');
    } catch (err) {
      message.textContent = err.message;
      byId('password').select();
      button.disabled = false;
    }
  });
}

/* ------------------------------------------------------------- password */

const passwordForm = byId('password-form');
if (passwordForm) {
  let enabled = false;

  function applyState(state) {
    enabled = Boolean(state.enabled);
    byId('state-note').textContent = enabled
      ? 'A password is required to open the planner.'
      : 'No password set. Anyone who can reach this page can use the planner.';
    byId('current-field').hidden = !enabled;
    byId('remove').hidden = !enabled;
    const signOut = byId('logout');
    if (signOut) signOut.hidden = !enabled;
  }

  async function refreshState() {
    const state = await authApi('GET', '/api/auth/status');
    if (!state.authenticated) {
      location.replace('/login');
      return null;
    }
    applyState(state);
    return state;
  }

  passwordForm.addEventListener('submit', async (event) => {
    event.preventDefault();
    const message = byId('message');
    const next = byId('new').value;
    const again = byId('repeat').value;
    message.textContent = '';

    if (next.length < 4) { message.textContent = 'Use at least 4 characters.'; return; }
    if (next !== again) { message.textContent = 'The new passwords do not match.'; return; }

    const button = passwordForm.querySelector('button[type="submit"]');
    button.disabled = true;
    try {
      await authApi('POST', '/api/auth/password', {
        current_password: enabled ? byId('current').value : undefined,
        new_password: next,
      });
      passwordForm.reset();
      await refreshState();
      message.textContent = 'Saved. You are signed in on this device.';
    } catch (err) {
      message.textContent = err.message;
    } finally {
      button.disabled = false;
    }
  });

  byId('remove').addEventListener('click', async () => {
    const message = byId('message');
    message.textContent = '';
    if (!confirm('Remove the password? Anyone on your network could then open the planner.')) return;
    try {
      await authApi('POST', '/api/auth/password/clear', { current_password: byId('current').value });
      passwordForm.reset();
      await refreshState();
      message.textContent = 'Password removed.';
    } catch (err) {
      message.textContent = err.message;
    }
  });

  const signOut = byId('logout');
  if (signOut) {
    signOut.addEventListener('click', async () => {
      await authApi('POST', '/api/auth/logout');
      location.replace('/login');
    });
  }

  refreshState().catch((err) => {
    byId('state-note').textContent = err.message;
  });
}
