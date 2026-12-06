// Job Hunter — save a hiring post to your Posts tab.
// • a small "💼 Save" chip appears next to Like / Comment / Repost / Send on hiring posts: one click saves that post
// • the white tab on the right edge saves the post your mouse was last over (drag the tab up / down to move it)
// • drag anything from a post (text, link, picture) onto the tab to save that post
// It only reads the post you point at. Nothing is scrolled or fetched by this script.
(() => {
  if (window.__jhSave) return; window.__jhSave = true;
  const onLI = /(^|\.)linkedin\.com$/.test(location.hostname);
  const HIRE = /hiring|we'?re looking|we are looking|looking for (?:a|an)\b|join (?:our|my) team|open (?:role|position)|opening|vacanc|send (?:your |me )?(?:cv|resume)|share (?:your )?(?:cv|resume)|drop (?:your )?(?:cv|resume)|apply|referral|immediate joiner|notice period/i;
  const URN = /urn(?::|%3A)li(?::|%3A)(?:activity|ugcPost|share)(?::|%3A)(\d{15,22})/i;
  const T = el => el ? (el.innerText || '').trim() : '';
  const label = el => ((el.getAttribute && (el.getAttribute('aria-label') || '')) + ' ' + (el.innerText || '')).trim().toLowerCase();

  // ── find posts without relying on LinkedIn's class names: every post has exactly one Repost button ──
  const repostBtns = root => [...root.querySelectorAll('button,[role="button"]')].filter(b => /\b(repost|reshare)\b/.test(label(b)) && !/undo|unrepost/.test(label(b)));
  function postOf(node) {
    let el = node && node.nodeType === 1 ? node : node && node.parentElement;
    if (!el) return null;
    if (!onLI) return el.closest('article');
    let card = null;
    for (let x = el; x && x !== document.body; x = x.parentElement) {
      const n = repostBtns(x).length;
      if (n > 1) break;                                   // went past one post into the feed list
      if (n === 1 && x.querySelector('a[href*="/in/"],a[href*="/company/"]') && T(x).length > 80) card = x;
    }
    return card;
  }
  function actionBar(card) {                               // the row that holds Repost and Send
    const rb = repostBtns(card)[0]; if (!rb) return null;
    for (let x = rb.parentElement; x && x !== card; x = x.parentElement)
      if ([...x.querySelectorAll('button,[role="button"]')].some(b => /\bsend\b/.test(label(b)))) return x;
    return rb.parentElement;
  }
  function postText(card) {                                // the post itself: text before the action bar (no comments)
    const bar = onLI ? actionBar(card) : null, out = [];
    const w = document.createTreeWalker(card, NodeFilter.SHOW_TEXT);
    for (let n = w.nextNode(); n; n = w.nextNode()) {
      if (bar && (bar.contains(n) || (bar.compareDocumentPosition(n) & Node.DOCUMENT_POSITION_FOLLOWING))) break;
      const p = n.parentElement; if (!p || p.closest('[aria-hidden="true"] ~ .visually-hidden, .visually-hidden')) continue;
      const s = n.textContent.replace(/\s+/g, ' ').trim(); if (s) out.push(s);
    }
    return out.join('\n');
  }
  const SOCIAL = /\b(likes?|liked|commented on|reposted|celebrates|loves|supports|finds .* (?:insightful|funny)|follows|is following)\b.*\bthis\b|\breposted this\b/i;
  function extract(card) {
    if (!card) return null;
    if (!onLI) {
      const link = [...card.querySelectorAll('a[href*="/status/"]')].map(a => a.href.split('?')[0]).find(h => /\/status\/\d+$/.test(h)); if (!link) return null;
      const handle = (link.match(/(?:x|twitter)\.com\/([^/]+)\/status/) || [])[1] || '';
      return { u: link.replace('twitter.com', 'x.com'), n: T(card.querySelector('[data-testid="User-Name"]')).split('\n')[0] || handle, h: '',
               a: handle ? 'https://x.com/' + handle : '', t: (T(card.querySelector('[data-testid="tweetText"]')) || T(card)).slice(0, 3500), s: 'X/Twitter', o: 'you' };
    }
    const actor = [...card.querySelectorAll('a[href*="/in/"],a[href*="/company/"]')].find(a =>     // skip "X likes this" lines
      T(a) && !SOCIAL.test(T(a.closest('div') || a).slice(0, 160)));
    const name = actor ? (T(actor).split('\n').map(s => s.trim()).filter(Boolean)[0] || '').replace(/^View\s+|’s\s+profile.*$|\s*•.*$/g, '') : '';
    const text = postText(card);
    const lines = text.split('\n').map(s => s.trim()).filter(Boolean);
    let head = '';
    const i = lines.findIndex(x => name && x.startsWith(name));
    if (i >= 0) head = lines.slice(i + 1, i + 6).find(x => x !== name && !/^[•·]|^\d+(?:st|nd|rd)\+?$|^(?:1st|2nd|3rd\+?)$|^Follow$|^Promoted$|^View my|^Book an|^Visit my|^\d+\s*(?:[smhdw]|mo|yr)\b/.test(x)) || '';
    const body = i >= 0 ? lines.slice(i + 1).filter(x => x !== head && !/^\d+\s*(?:[smhdw]|mo|yr)\b|^Follow$|^View my services$|^Book an appointment$|^…\s*more$|^more$/.test(x)).join('\n') : text;
    const id = (card.outerHTML.match(URN) || location.href.match(URN) || [])[1];
    const page = location.href.match(/^https:\/\/www\.linkedin\.com\/posts\/[^?#]+/);
    const au = actor ? actor.href.split('?')[0].replace(/\/$/, '') : '';
    let h = 0; for (const c of body.slice(0, 400)) h = (h * 31 + c.charCodeAt(0)) | 0;
    const u = id ? 'https://www.linkedin.com/feed/update/urn:li:activity:' + id + '/'
            : page ? page[0] : au ? au + '/recent-activity/all/#jh-' + (h >>> 0).toString(36)
            : 'https://www.linkedin.com/feed/#jh-' + (h >>> 0).toString(36);
    if (!u) return null;
    return { u, n: name.slice(0, 120), h: head.slice(0, 200), a: au, t: body.slice(0, 3500), s: 'LinkedIn', o: 'you' };
  }
  function expand(card) { for (const b of card.querySelectorAll('button,[role="button"]')) { const t = label(b);
    if (t.length < 30 && /(^|…|\s)(see )?more$|see more/.test(t)) { try { b.click(); } catch (e) {} } } }

  // ── saving ──
  const say = (msg, ok) => { const d = document.createElement('div'); d.textContent = msg;
    d.style.cssText = `position:fixed;z-index:2147483647;right:52px;top:${tab.getBoundingClientRect().top - 4}px;max-width:300px;background:#fff;color:#1d1d1f;` +
      `padding:9px 13px;border-radius:10px;font:13px/1.35 system-ui;border:1px solid ${ok ? '#b7e1c1' : '#f3c2bd'};box-shadow:0 6px 24px rgba(0,0,0,.18)`;
    document.documentElement.appendChild(d); setTimeout(() => d.remove(), 3800); };
  async function save(card, chip) {
    if (!card) return say('Point at a post first (move your mouse over it), or use the 💼 Save next to its Like / Comment buttons.', false);
    expand(card); await new Promise(r => setTimeout(r, 450));
    const p = extract(card);
    if (!p || !p.t) return say('Could not read this post.', false);
    if (chip) chip.textContent = '…';
    let r; try { r = await chrome.runtime.sendMessage({ type: 'jh-save', posts: [p] }); } catch (e) { r = { ok: false, error: String(e.message || e) }; }
    if (chip) { chip.textContent = r && r.ok ? '✓ Saved' : '💼 Save'; chip.style.color = r && r.ok ? '#1a7f37' : ''; }
    say(r && r.ok ? `✓ Saved${p.n ? ' — ' + p.n : ''}. It shows on your Posts tab within about 30 minutes.` : '⚠️ ' + ((r && r.error) || 'Not saved'), r && r.ok);
  }

  // ── the edge tab: white, layered, draggable up / down ──
  const tab = document.createElement('div');
  tab.title = 'Job Hunter — click: save the post your mouse was last over · drop a post here to save it · drag to move';
  tab.innerHTML = '<span style="font-size:17px;line-height:1">💼</span>';
  const y0 = Math.min(Math.max(parseFloat(localStorage.getItem('jh_tab_y')) || innerHeight * 0.52, 70), innerHeight - 60);
  tab.style.cssText = `position:fixed;z-index:2147483646;right:0;top:${y0}px;width:36px;height:40px;display:flex;align-items:center;justify-content:center;` +
    'background:#fff;border:1px solid #d0d7de;border-right:none;border-radius:12px 0 0 12px;cursor:pointer;user-select:none;' +
    'box-shadow:0 1px 2px rgba(0,0,0,.06),0 4px 14px rgba(0,0,0,.14),inset 0 -2px 0 #f0f3f6;transition:width .15s,box-shadow .15s';
  document.documentElement.appendChild(tab);
  let last = null, lastAt = 0, outline = null;
  document.addEventListener('mouseover', e => { if (tab.contains(e.target)) return; const c = postOf(e.target); if (c) { last = c; lastAt = Date.now(); } }, true);
  const mark = on => { if (outline) { outline.style.outline = outline.__o || ''; outline = null; }
    if (on && last && Date.now() - lastAt < 20000) { outline = last; outline.__o = last.style.outline; last.style.outline = '2px solid #8ab4f8'; } };
  tab.addEventListener('mouseenter', () => { tab.style.width = '42px'; mark(true); });
  tab.addEventListener('mouseleave', () => { tab.style.width = '36px'; mark(false); });
  let drag = null;
  tab.addEventListener('mousedown', e => { drag = { y: e.clientY, top: tab.getBoundingClientRect().top, moved: false }; e.preventDefault(); });
  addEventListener('mousemove', e => { if (!drag) return; const dy = e.clientY - drag.y; if (Math.abs(dy) > 4) drag.moved = true;
    if (drag.moved) tab.style.top = Math.min(Math.max(drag.top + dy, 60), innerHeight - 50) + 'px'; });
  addEventListener('mouseup', () => { if (!drag) return; const moved = drag.moved; drag = null;
    if (moved) { localStorage.setItem('jh_tab_y', parseFloat(tab.style.top)); return; }
    mark(false); save(last && Date.now() - lastAt < 20000 ? last : null); });
  // drop anything from a post onto the tab
  let dragged = null;
  document.addEventListener('dragstart', e => { dragged = postOf(e.target); }, true);
  tab.addEventListener('dragenter', e => { e.preventDefault(); tab.style.width = '56px'; tab.style.boxShadow = '0 0 0 3px #8ab4f8,0 6px 18px rgba(0,0,0,.18)'; });
  tab.addEventListener('dragover', e => { e.preventDefault(); e.dataTransfer.dropEffect = 'copy'; });
  tab.addEventListener('dragleave', () => { tab.style.width = '36px'; tab.style.boxShadow = ''; tab.style.cssText = tab.style.cssText; });
  tab.addEventListener('drop', e => { e.preventDefault(); tab.style.width = '36px'; tab.style.boxShadow = '0 1px 2px rgba(0,0,0,.06),0 4px 14px rgba(0,0,0,.14),inset 0 -2px 0 #f0f3f6';
    const c = dragged; dragged = null; save(c); });

  // ── "💼 Save" chips on hiring posts ──
  function addChips() {
    if (!onLI) {
      for (const art of document.querySelectorAll('article')) { if (art.__jh || !HIRE.test(T(art))) continue; art.__jh = 1;
        const grp = art.querySelector('[role="group"]'); if (!grp) continue; grp.appendChild(chip(art)); }
      return;
    }
    for (const rb of repostBtns(document)) {
      const card = postOf(rb); if (!card || card.__jh) continue;
      if (!HIRE.test(postText(card).slice(0, 2500))) continue;
      card.__jh = 1;
      const bar = actionBar(card); if (bar) bar.appendChild(chip(card));
    }
  }
  function chip(card) {
    const c = document.createElement('button'); c.type = 'button'; c.textContent = '💼 Save';
    c.title = 'Save this hiring post to your Job Hunter Posts tab';
    c.style.cssText = 'margin-left:6px;padding:4px 10px;border:1px solid #d0d7de;border-radius:14px;background:#fff;color:#57606a;font:600 12px system-ui;cursor:pointer;box-shadow:0 1px 3px rgba(0,0,0,.08);align-self:center;white-space:nowrap';
    c.addEventListener('click', e => { e.preventDefault(); e.stopPropagation(); save(card, c); });
    return c;
  }
  let t = null; new MutationObserver(() => { clearTimeout(t); t = setTimeout(addChips, 600); }).observe(document.body, { childList: true, subtree: true });
  setTimeout(addChips, 800);

  chrome.runtime.onMessage.addListener((m, _s, reply) => { if (m && m.type === 'jh-click') { save(last && Date.now() - lastAt < 20000 ? last : null); reply({ ok: true }); } });
})();
