// Job Hunter — encrypts saved posts with your compose key and hands them to the "Dashboard sync" workflow,
// which queues them for the next scan (same path the dashboard uses). Token + key stay in this browser.
const b64 = u => { let s = ''; for (let i = 0; i < u.length; i += 0x8000) s += String.fromCharCode.apply(null, u.subarray(i, i + 0x8000)); return btoa(s); };
async function gz(s) { return b64(new Uint8Array(await new Response(new Blob([s]).stream().pipeThrough(new CompressionStream('gzip'))).arrayBuffer())); }
async function enc(obj, pass) {                           // same format as the dashboard's ckEnc (PBKDF2-SHA256 → AES-GCM)
  const salt = crypto.getRandomValues(new Uint8Array(16)), iv = crypto.getRandomValues(new Uint8Array(12)), iter = 100000;
  const base = await crypto.subtle.importKey('raw', new TextEncoder().encode(pass), 'PBKDF2', false, ['deriveKey']);
  const k = await crypto.subtle.deriveKey({ name: 'PBKDF2', salt, iterations: iter, hash: 'SHA-256' }, base, { name: 'AES-GCM', length: 256 }, false, ['encrypt']);
  const ct = new Uint8Array(await crypto.subtle.encrypt({ name: 'AES-GCM', iv }, k, new TextEncoder().encode(JSON.stringify(obj))));
  return JSON.stringify({ v: 1, iter, salt: b64(salt), iv: b64(iv), ct: b64(ct) });
}
async function send(posts) {
  const { token, key, repo } = await chrome.storage.local.get(['token', 'key', 'repo']);
  if (!token || !key) { chrome.runtime.openOptionsPage(); return { ok: false, error: 'Set up the extension first (the page that just opened).' }; }
  const payload = await enc({ z: await gz(JSON.stringify({ v: 1, posts })) }, key);
  const req = ('ext-' + Date.now().toString(36) + '-' + Math.random().toString(36).slice(2, 8)).toLowerCase();
  const r = await fetch(`https://api.github.com/repos/${repo || 'chetansai123/job-hunter'}/actions/workflows/sync.yml/dispatches`, {
    method: 'POST', headers: { Authorization: 'Bearer ' + token, Accept: 'application/vnd.github+json', 'X-GitHub-Api-Version': '2022-11-28',
                               'Content-Type': 'application/json' }, body: JSON.stringify({ ref: 'main', inputs: { req, payload } }) });
  if (r.status === 204) return { ok: true };
  return { ok: false, error: r.status === 401 ? 'GitHub token rejected: paste a new setup link in the extension options.'
                           : r.status === 403 ? 'The token needs Actions: Read and write.' : 'GitHub answered ' + r.status };
}
chrome.runtime.onMessage.addListener((m, _s, reply) => { if (m && m.type === 'jh-save') { send(m.posts).then(reply, e => reply({ ok: false, error: String(e) })); return true; } });
chrome.action.onClicked.addListener(tab => { chrome.tabs.sendMessage(tab.id, { type: 'jh-click' }).catch(() => {}); });
