const m = document.getElementById('m');
chrome.storage.local.get(['token', 'key']).then(s => { if (s.token && s.key) m.textContent = '✅ Set up. Paste a new link only to replace it.'; });
document.getElementById('save').onclick = async () => {
  try {
    const raw = document.getElementById('link').value.trim(), u = new URL(raw);
    const d = JSON.parse(atob(decodeURIComponent(u.hash.replace(/^#setup=/, ''))));
    if (!d.t || !d.k) throw new Error('link has no token / key');
    const repo = u.hostname.split('.')[0] + '/' + (u.pathname.split('/').filter(Boolean)[0] || 'job-hunter');
    await chrome.storage.local.set({ token: d.t, key: d.k, repo });
    document.getElementById('link').value = '';
    m.textContent = `✅ Saved (repo ${repo}). Open LinkedIn: the small 💼 tab on the right edge saves posts.`;
  } catch (e) { m.textContent = '⚠️ That is not a Job Hunter setup link (' + e.message + ').'; }
};
