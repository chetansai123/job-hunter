// Job Hunter — save a hiring post. Reads only the post you point at (click = the opened / centred post,
// drag = the post you dragged from). Nothing is scrolled or fetched by this script.
(() => {
  if (window.__jhSave) return; window.__jhSave = true;
  const onLI = /(^|\.)linkedin\.com$/.test(location.hostname);
  const URN = /urn:li:(?:activity|share|ugcPost):\d{15,22}/g;
  const T = el => el ? (el.innerText || '').trim() : '';
  const first = (el, sels) => { for (const q of sels) { const x = el.querySelector(q); if (x && T(x)) return x; } return null; };
  const BOX = onLI ? '[data-urn*="urn:li:"],[data-id*="urn:li:"],.feed-shared-update-v2,[role="article"],[data-view-name="feed-full-update"]'
                   : 'article[data-testid="tweet"],article';

  function urnsIn(el) { return new Set(((el.getAttribute('data-urn') || '') + ' ' + (el.getAttribute('data-id') || '') + ' ' +
                                        el.outerHTML.slice(0, 400000)).match(URN) || []); }
  // the post that contains this node: nearest post box, else the widest ancestor that still holds only one post
  function container(node) {
    let el = node && node.nodeType === 1 ? node : node && node.parentElement;
    const box = el && el.closest(BOX);
    if (box && (!onLI || urnsIn(box).size)) return box;
    let best = null;
    for (let x = el; x && x !== document.body; x = x.parentElement) {
      if (onLI) { const n = urnsIn(x).size; if (n > 1) break; if (n === 1 && T(x).length > 60) best = x; }
      else if (x.querySelector && x.querySelector('a[href*="/status/"]')) { best = x; break; }
    }
    return best;
  }
  function centred() {                                   // the post box closest to the middle of the screen
    const mid = innerHeight / 2; let best = null, d = 1e9;
    for (const el of document.querySelectorAll(BOX)) {
      const r = el.getBoundingClientRect(); if (r.height < 60 || r.bottom < 0 || r.top > innerHeight || T(el).length < 40) continue;
      const dd = r.top <= mid && r.bottom >= mid ? 0 : Math.min(Math.abs(r.top - mid), Math.abs(r.bottom - mid));
      if (dd < d || (dd === d && best && best.contains(el))) { d = dd; best = el; }
    }
    return best;
  }
  function expand(el) { for (const b of el.querySelectorAll('button')) { const t = (b.innerText || b.getAttribute('aria-label') || '').trim().toLowerCase();
    if (t.length < 30 && /(^|…|\s)(see )?more$|see more/.test(t)) { try { b.click(); } catch (e) {} } } }
  function extract(el) {
    if (!el) return null;
    if (onLI) {
      let urn = [...urnsIn(el)][0] || (location.href.match(URN) || [])[0];
      const page = location.href.match(/linkedin\.com\/posts\/[^?#]+/);
      const u = page && !document.querySelectorAll(BOX)[1] ? 'https://www.' + page[0] : urn ? 'https://www.linkedin.com/feed/update/' + urn + '/' : '';
      if (!u) return null;
      const text = T(first(el, ['.update-components-text', '.feed-shared-update-v2__description', '.feed-shared-inline-show-more-text',
                                '[data-view-name="feed-commentary"]', '[data-test-id="main-feed-activity-card__commentary"]'])) || T(el);
      const actor = el.querySelector('a[href*="/in/"],a[href*="/company/"]');
      let name = T(first(el, ['.update-components-actor__title span[aria-hidden="true"]', '.update-components-actor__name span[aria-hidden="true"]',
                              '.update-components-actor__title', '.update-components-actor__name'])) || (actor ? (T(actor) || actor.getAttribute('aria-label') || '') : '');
      let head = T(first(el, ['.update-components-actor__description span[aria-hidden="true"]', '.update-components-actor__description']));
      if (!head && name) { const L = T(el).split('\n').map(s => s.trim()).filter(Boolean), i = L.indexOf(name.split('\n')[0]);
        if (i >= 0) head = L.slice(i + 1).find(x => x !== name && !/^•|^\d+\s*(?:[smhdw]|mo|yr)\b|^Follow$|^Promoted$|^View/.test(x)) || ''; }
      return { u, n: name.split('\n')[0].replace(/^View\s+|’s\s+profile.*$/g, '').slice(0, 120), h: head.split('\n')[0].slice(0, 200),
               a: actor ? actor.href.split('?')[0] : '', t: text.slice(0, 3500), s: 'LinkedIn', o: 'you' };
    }
    const link = [...el.querySelectorAll('a[href*="/status/"]')].map(a => a.href.split('?')[0]).find(h => /\/status\/\d+$/.test(h))
              || (location.href.match(/https:\/\/(?:x|twitter)\.com\/[^/]+\/status\/\d+/) || [])[0];
    if (!link) return null;
    const handle = (link.match(/(?:x|twitter)\.com\/([^/]+)\/status/) || [])[1] || '';
    return { u: link.replace('twitter.com', 'x.com'), n: T(el.querySelector('[data-testid="User-Name"]')).split('\n')[0] || handle, h: '',
             a: handle ? 'https://x.com/' + handle : '', t: (T(el.querySelector('[data-testid="tweetText"]')) || T(el)).slice(0, 3500), s: 'X/Twitter', o: 'you' };
  }

  // ── the button ──
  const btn = document.createElement('div');
  btn.title = 'Job Hunter: click to save the opened / centred hiring post, or drag a post here';
  btn.textContent = '💼';
  btn.style.cssText = 'position:fixed;z-index:2147483646;right:0;top:46%;width:26px;height:30px;display:flex;align-items:center;justify-content:center;' +
    'background:#0a66c2;color:#fff;font-size:14px;border-radius:8px 0 0 8px;cursor:pointer;box-shadow:0 2px 8px rgba(0,0,0,.25);opacity:.85;transition:all .15s;user-select:none';
  btn.onmouseenter = () => btn.style.opacity = '1'; btn.onmouseleave = () => btn.style.opacity = '.85';
  document.documentElement.appendChild(btn);
  const flash = (ok, msg) => { btn.textContent = ok ? '✓' : '!'; btn.style.background = ok ? '#1a7f37' : '#b42318'; btn.title = msg;
    toast(msg); setTimeout(() => { btn.textContent = '💼'; btn.style.background = '#0a66c2'; }, 2500); };
  function toast(msg) { const d = document.createElement('div'); d.textContent = msg;
    d.style.cssText = 'position:fixed;z-index:2147483647;right:34px;top:calc(46% - 6px);max-width:300px;background:#111;color:#fff;padding:8px 12px;border-radius:8px;font:13px system-ui;box-shadow:0 4px 16px rgba(0,0,0,.35)';
    document.documentElement.appendChild(d); setTimeout(() => d.remove(), 3500); }

  async function save(el) {
    if (!el) return flash(false, 'No post found here: open the post, or put it in the middle of the screen, then click again.');
    expand(el); await new Promise(r => setTimeout(r, 400));
    const p = extract(el);
    if (!p || !p.t) return flash(false, 'Could not read this post.');
    btn.textContent = '…';
    let r; try { r = await chrome.runtime.sendMessage({ type: 'jh-save', posts: [p] }); } catch (e) { r = { ok: false, error: String(e) }; }
    flash(r && r.ok, r && r.ok ? `✓ Saved${p.n ? ' (' + p.n + ')' : ''}. It shows on your Posts tab within about 30 minutes.` : '⚠️ ' + ((r && r.error) || 'Not saved'));
  }
  btn.addEventListener('click', () => save(document.querySelectorAll(BOX).length === 1 ? document.querySelector(BOX) : centred()));

  // drag anything from a post (text, link, image) onto the button
  let dragged = null;
  document.addEventListener('dragstart', e => { dragged = container(e.target); }, true);
  btn.addEventListener('dragover', e => { e.preventDefault(); btn.style.width = '44px'; btn.style.opacity = '1'; });
  btn.addEventListener('dragleave', () => { btn.style.width = '26px'; });
  btn.addEventListener('drop', e => { e.preventDefault(); btn.style.width = '26px';
    let el = dragged;
    if (!el) { const u = e.dataTransfer.getData('text/uri-list') || e.dataTransfer.getData('text/plain');
      const m = (u || '').match(URN); if (m) el = [...document.querySelectorAll(BOX)].find(x => urnsIn(x).has(m[0])); }
    dragged = null; save(el); });

  chrome.runtime.onMessage.addListener((m, _s, reply) => { if (m && m.type === 'jh-click') { btn.click(); reply({ ok: true }); } });
})();
