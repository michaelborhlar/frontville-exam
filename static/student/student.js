(function () {
  'use strict';
  const app = document.getElementById('app');
  const LS = window.localStorage;
  const safeLS = {
    get: (k) => { try { return LS.getItem(k); } catch (e) { return null; } },
    set: (k, v) => { try { LS.setItem(k, v); } catch (e) { /* private mode */ } },
    del: (k) => { try { LS.removeItem(k); } catch (e) { /* ignore */ } },
  };
  const LETTERS = 'ABCDEFGH';

  const esc = (s) => String(s == null ? '' : s).replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  const toast = (msg, kind) => {
    const el = document.createElement('div');
    el.className = 'toast ' + (kind || '');
    el.textContent = msg;
    document.getElementById('toasts').appendChild(el);
    setTimeout(() => el.remove(), 4200);
  };

  let deviceId = safeLS.get('fv_device');
  if (!deviceId) {
    deviceId = (crypto.randomUUID ? crypto.randomUUID() : String(Math.random()).slice(2) + Date.now());
    safeLS.set('fv_device', deviceId);
  }

  const S = { cfg: null, name: '', cls: '', token: null, exam: null, qs: [], idx: 0, flags: new Set(),
              deadline: 0, offset: 0, finished: false, saving: new Map(), failed: false, calcOpen: false };

  async function api(path, opts = {}) {
    const headers = { 'Content-Type': 'application/json' };
    if (S.token) headers['X-Attempt-Token'] = S.token;
    let res;
    try {
      res = await fetch(path, { method: opts.method || 'GET', headers, body: opts.body ? JSON.stringify(opts.body) : undefined, keepalive: !!opts.keepalive });
    } catch (e) {
      return { ok: false, status: 0, error: 'Cannot reach the exam server. Check your internet and try again.' };
    }
    let data = null;
    try { data = await res.json(); } catch (e) { /* no body */ }
    if (!res.ok) {
      let msg = (data && data.detail) || 'Something went wrong.';
      if (Array.isArray(msg)) msg = 'Please check what you typed.';
      return { ok: false, status: res.status, error: msg, data };
    }
    return { ok: true, status: res.status, data };
  }

  /* ============================================================ welcome */
  function logoUrl() { return (S.cfg && S.cfg.logo_url) || '/api/logo'; }

  function renderWelcome(msg) {
    stopTimers();
    const classes = S.cfg.classes;
    app.innerHTML = `
      <main class="welcome">
        <aside class="brand-panel">
          <div class="logo-card"><img src="${esc(logoUrl())}" alt="${esc(S.cfg.school_name)} logo"></div>
          <h1>${esc(S.cfg.school_name)}</h1>
          <p>Your exams and tests are taken here.</p>
        </aside>
        <section class="entry">
          <h2>Who is taking the exam?</h2>
          <form id="entryForm" autocomplete="off" novalidate>
            <label class="field">Your full name
              <input type="text" id="nameIn" maxlength="70" placeholder="Type your name here" autocapitalize="words" spellcheck="false" value="${esc(S.name)}">
            </label>
            <fieldset>
              <legend>Your class</legend>
              <div class="steps" role="radiogroup" aria-label="Your class">
                ${classes.map((c, i) => `<button type="button" class="step" role="radio" aria-checked="${c === S.cls}" data-cls="${esc(c)}" style="--i:${Math.min(i, 5)}">${esc(c)}</button>`).join('')}
              </div>
            </fieldset>
            <p class="err" id="entryErr" role="alert">${esc(msg || '')}</p>
            <button class="btn big" type="submit">Continue</button>
          </form>
          <p class="staff-link"><a href="/admin">Teacher or admin? Sign in here</a></p>
        </section>
      </main>`;
    const steps = app.querySelectorAll('.step');
    steps.forEach((b) => b.addEventListener('click', () => {
      S.cls = b.dataset.cls;
      steps.forEach((x) => x.setAttribute('aria-checked', String(x === b)));
    }));
    document.getElementById('entryForm').addEventListener('submit', async (e) => {
      e.preventDefault();
      const name = document.getElementById('nameIn').value.replace(/\s+/g, ' ').trim();
      const err = document.getElementById('entryErr');
      if (name.length < 2) { err.textContent = 'Please type your full name.'; return; }
      if (!S.cls) { err.textContent = 'Please tap your class.'; return; }
      S.name = name;
      const btn = e.target.querySelector('button[type=submit]');
      btn.disabled = true;
      await showExams();
      btn.disabled = false;
    });
  }

  /* ============================================================ exam list */
  let listTimer = null;
  async function showExams() {
    const r = await api('/api/student/lookup', { method: 'POST', body: { name: S.name, cls: S.cls } });
    if (!r.ok) {
      if (!document.getElementById('entryErr')) renderWelcome(r.error);
      else document.getElementById('entryErr').textContent = r.error;
      return;
    }
    renderExams(r.data);
    clearInterval(listTimer);
    listTimer = setInterval(async () => {
      if (!document.querySelector('.exam-list-page')) { clearInterval(listTimer); return; }
      const r2 = await api('/api/student/lookup', { method: 'POST', body: { name: S.name, cls: S.cls } });
      if (r2.ok && document.querySelector('.exam-list-page')) renderExams(r2.data);
    }, 30000);
  }

  function renderExams(data) {
    const exams = data.exams;
    S.name = data.name;
    app.innerHTML = `
      <div class="page exam-list-page">
        <div class="top-row">
          <img src="${esc(logoUrl())}" alt="">
          <div class="who"><b>${esc(S.name)}</b><span>${esc(S.cls)}</span></div>
          <button class="btn ghost small" id="changeBtn">Not you?</button>
        </div>
        <h2>${exams.length ? 'Open for you now' : 'Nothing is open yet'}</h2>
        ${exams.length ? `<div class="cards">${exams.map(cardHtml).join('')}</div>` : `
          <div class="empty">
            <h3>No exam is open for ${esc(S.cls)} right now</h3>
            <p>Exams appear here at the time your teacher has set. Keep this page open, or tap the button when your teacher says it is time.</p>
            <button class="btn" id="refreshBtn">Check again</button>
          </div>`}
      </div>`;
    document.getElementById('changeBtn').onclick = () => { clearInterval(listTimer); renderWelcome(); };
    const rb = document.getElementById('refreshBtn');
    if (rb) rb.onclick = showExams;
    app.querySelectorAll('[data-start]').forEach((b) => b.addEventListener('click', () => {
      const ex = exams[Number(b.dataset.start)];
      clearInterval(listTimer);
      showReady(ex);
    }));
  }

  function cardHtml(e, i) {
    const label = e.state === 'in_progress' ? 'Continue' : e.state === 'done' ? 'Finished' : 'Start';
    return `<article class="exam-card ${e.is_makeup ? 'makeup' : ''}">
      <div>
        <h3>${esc(e.title)}</h3>
        <div class="meta">
          <span class="chip ${e.is_makeup ? 'red' : ''}">${e.is_makeup ? 'Make-up ' : ''}${esc(e.type)}</span>
          ${e.subject ? `<span>${esc(e.subject)}</span>` : ''}
          <span>${e.duration_min} minutes</span><span>${e.questions} questions</span>
        </div>
      </div>
      <button class="btn ${e.state === 'done' ? 'ghost' : ''}" data-start="${i}" ${e.state === 'done' ? 'disabled' : ''}>${label}</button>
      <div class="close">Closes ${esc(e.closes)}</div>
    </article>`;
  }

  /* ============================================================ ready */
  function showReady(ex) {
    S.pending = ex;
    app.innerHTML = `
      <div class="page">
        <div class="top-row">
          <img src="${esc(logoUrl())}" alt="">
          <div class="who"><b>${esc(S.name)}</b><span>${esc(S.cls)}</span></div>
        </div>
        <section class="ready">
          <span class="chip ${ex.is_makeup ? 'red' : ''}">${ex.is_makeup ? 'Make-up ' : ''}${esc(ex.type)}</span>
          <h1>${esc(ex.title)}</h1>
          ${ex.subject ? `<p>${esc(ex.subject)}</p>` : ''}
          <div class="facts">
            <div class="fact"><b>${ex.duration_min}</b><span>minutes</span></div>
            <div class="fact"><b>${ex.questions}</b><span>questions</span></div>
          </div>
          ${ex.instructions ? `<div class="admin-note"><b>From your teacher</b><br>${esc(ex.instructions)}</div>` : ''}
          <ul class="rules">
            <li><span class="ic red">!</span><div><b>Stay on this page.</b> If you open another tab, another app or leave full screen, you will get a warning.${ex.max_violations > 0 ? ` After ${ex.max_violations} ${ex.max_violations === 1 ? 'time' : 'times'}, your exam is submitted automatically.` : ' Your teacher will be told.'}</div></li>
            ${ex.calculator && ex.calculator !== 'none' ? `<li><span class="ic">÷</span><div><b>A calculator is on the screen.</b> Tap “Calculator” at the top when you need it.${ex.calculator === 'scientific' ? ' It has sin, cos, tan, log and more.' : ''}</div></li>` : ''}
            <li><span class="ic">⏱</span><div><b>Watch the timer</b> at the top. When it reaches zero, your answers are sent automatically.</div></li>
            <li><span class="ic">✓</span><div><b>Your answers save as you go.</b> You can change an answer or jump to any question before you finish.</div></li>
          </ul>
          <div class="row">
            <button class="btn big" id="goBtn">${ex.state === 'in_progress' ? 'Continue my exam' : "I'm ready, start"}</button>
            <button class="btn ghost big" id="backBtn">Go back</button>
          </div>
          <p class="err" id="startErr" role="alert" style="color:var(--red);margin-top:1rem"></p>
        </section>
      </div>`;
    document.getElementById('backBtn').onclick = showExams;
    document.getElementById('goBtn').onclick = () => beginExam(ex);
  }

  async function beginExam(ex, silent) {
    const btn = document.getElementById('goBtn');
    if (btn) { btn.disabled = true; btn.innerHTML = '<span class="spinner"></span> Starting…'; }
    // fullscreen needs a click, so ask right away
    if (!silent) requestFS();
    const r = await api('/api/student/start', { method: 'POST', body: { name: S.name, cls: S.cls, exam_id: ex.exam_id, makeup_id: ex.makeup_id, device_id: deviceId } });
    if (!r.ok) {
      safeLS.del('fv_session');
      if (silent) { renderWelcome(); return; }
      const el = document.getElementById('startErr');
      if (el) el.textContent = r.error;
      if (btn) { btn.disabled = false; btn.textContent = "I'm ready, start"; }
      exitFS();
      return;
    }
    const d = r.data;
    S.token = d.token; S.exam = d.exam; S.qs = d.questions; S.deadline = d.deadline;
    S.offset = d.server_now - Date.now() / 1000;
    S.idx = 0; S.finished = false; S.flags = new Set(); S.saving = new Map(); S.failed = false;
    safeLS.set('fv_session', JSON.stringify({ name: S.name, cls: S.cls, exam_id: ex.exam_id, makeup_id: ex.makeup_id }));
    S.violations = d.violations || 0;
    renderExam(d);
  }

  /* ============================================================ exam */
  function renderExam(d) {
    const ex = S.exam;
    const hasCalc = ex.calculator === 'basic' || ex.calculator === 'scientific';
    app.innerHTML = `
      <div class="exam-shell no-copy" id="shell">
        <header class="ex-top">
          <img class="mini" src="${esc(logoUrl())}" alt="">
          <div class="ex-title"><b>${esc(ex.title)}</b><span>${esc(S.name)} · ${esc(S.cls)}</span></div>
          <div class="ex-tools">
            ${hasCalc ? '<button class="btn soft small" id="calcBtn" aria-pressed="false">Calculator</button>' : ''}
            <button class="btn red small" id="submitTopBtn">Submit<span class="long"> exam</span></button>
            <div class="timer" id="timer" role="timer" aria-label="Time left">--:--</div>
          </div>
        </header>
        <div class="ex-body">
          <nav class="qnav" id="qnav" aria-label="Questions"></nav>
          <main class="qpane" id="qpane"></main>
          ${hasCalc ? '<aside class="calc-dock" id="calcDock" hidden><div class="dock-head"><span>Calculator</span><button class="btn ghost small" id="calcClose">Close</button></div><div id="calcHost"></div></aside>' : ''}
        </div>
        <footer class="ex-foot">
          <button class="btn ghost" id="prevBtn">Back</button>
          <div class="status" id="saveStatus">All answers saved</div>
          <button class="btn" id="nextBtn">Next</button>
        </footer>
      </div>`;
    if (hasCalc) {
      const host = document.getElementById('calcHost');
      FVCalc.create(host, ex.calculator);
      const dock = document.getElementById('calcDock');
      const toggle = (open) => {
        S.calcOpen = open; dock.hidden = !open;
        document.getElementById('calcBtn').setAttribute('aria-pressed', String(open));
        if (open) host.focus({ preventScroll: true });
      };
      document.getElementById('calcBtn').onclick = () => toggle(!S.calcOpen);
      document.getElementById('calcClose').onclick = () => toggle(false);
      if (window.innerWidth > 1000) toggle(false);
    }
    document.getElementById('submitTopBtn').onclick = () => confirmFinish();
    document.getElementById('prevBtn').onclick = () => go(S.idx - 1);
    document.getElementById('nextBtn').onclick = () => (S.idx === S.qs.length - 1 ? confirmFinish() : go(S.idx + 1));
    drawNav(); drawQuestion();
    startTimers();
    startGuard();
  }

  function drawNav() {
    const nav = document.getElementById('qnav');
    if (!nav) return;
    nav.innerHTML = S.qs.map((q, i) => {
      const cls = ['qn']; if (answered(q)) cls.push('ans'); if (i === S.idx) cls.push('cur'); if (S.flags.has(q.id)) cls.push('flag');
      return `<button class="${cls.join(' ')}" data-i="${i}" aria-label="Question ${i + 1}${answered(q) ? ', answered' : ''}${S.flags.has(q.id) ? ', marked for review' : ''}" ${i === S.idx ? 'aria-current="true"' : ''}>${i + 1}</button>`;
    }).join('');
    nav.querySelectorAll('.qn').forEach((b) => b.addEventListener('click', () => go(Number(b.dataset.i))));
    const cur = nav.querySelector('.cur'); if (cur && cur.scrollIntoView) cur.scrollIntoView({ block: 'nearest', inline: 'center' });
  }

  const answered = (q) => !!(q.answer && String(q.answer).trim());

  function drawQuestion() {
    const q = S.qs[S.idx];
    const pane = document.getElementById('qpane');
    const n = S.qs.length;
    let body = '';
    if (q.type === 'mcq') {
      body = `<div class="opts" role="radiogroup" aria-label="Choose one answer">${q.options.map((o, i) =>
        `<button class="opt" role="radio" aria-checked="${q.answer === o.key}" data-key="${o.key}"><span class="ltr">${LETTERS[i]}</span><span class="t">${esc(o.text)}</span></button>`).join('')}</div>`;
    } else if (q.type === 'short') {
      body = `<label class="field">Type your answer<input type="text" id="ansIn" maxlength="300" autocomplete="off" spellcheck="false" value="${esc(q.answer)}"></label>`;
    } else {
      body = `<label class="field">Write your answer<textarea id="ansIn" maxlength="5000" spellcheck="false">${esc(q.answer)}</textarea></label>`;
    }
    pane.innerHTML = `<div class="qcard">
      <div class="qhead">
        <span class="num">Question ${S.idx + 1} of ${n}</span>
        <span class="chip grey">${q.marks} ${q.marks === 1 ? 'mark' : 'marks'}</span>
        <button class="btn ghost small flagbtn" id="flagBtn" aria-pressed="${S.flags.has(q.id)}">${S.flags.has(q.id) ? 'Marked to check later' : 'Mark to check later'}</button>
      </div>
      ${q.image ? `<img class="qimg" src="${esc(q.image)}" alt="Picture for this question">` : ''}
      <div class="qtext">${esc(q.text)}</div>
      ${body}
    </div>`;
    pane.scrollTop = 0;
    pane.querySelectorAll('.opt').forEach((b) => b.addEventListener('click', () => {
      choose(q, q.answer === b.dataset.key ? '' : b.dataset.key);
    }));
    const inp = document.getElementById('ansIn');
    if (inp) {
      let t;
      inp.addEventListener('input', () => { q.answer = inp.value; drawNavDone(); clearTimeout(t); t = setTimeout(() => queueSave(q), 900); });
      inp.addEventListener('blur', () => { clearTimeout(t); queueSave(q); });
    }
    document.getElementById('flagBtn').onclick = () => {
      if (S.flags.has(q.id)) S.flags.delete(q.id); else S.flags.add(q.id);
      drawNav(); drawQuestion();
    };
    document.getElementById('prevBtn').disabled = S.idx === 0;
    const nb = document.getElementById('nextBtn');
    nb.textContent = S.idx === n - 1 ? 'Finish exam' : 'Next';
    nb.classList.toggle('red', S.idx === n - 1);
  }

  function drawNavDone() {
    document.querySelectorAll('.qn').forEach((b) => {
      const q = S.qs[Number(b.dataset.i)];
      b.classList.toggle('ans', answered(q));
    });
  }

  function choose(q, key) {
    q.answer = key;
    document.querySelectorAll('.opt').forEach((b) => b.setAttribute('aria-checked', String(b.dataset.key === key)));
    drawNav();
    queueSave(q);
  }

  function go(i) {
    if (i < 0 || i >= S.qs.length) return;
    const active = document.getElementById('ansIn');
    if (active) active.blur();
    S.idx = i; drawNav(); drawQuestion();
  }

  /* ---------- saving ---------- */
  function setStatus(text, bad) {
    const el = document.getElementById('saveStatus');
    if (el) { el.textContent = text; el.classList.toggle('bad', !!bad); }
  }
  function queueSave(q) {
    S.saving.set(q.id, q.answer || '');
    setStatus('Saving…');
    flush();
  }
  let flushing = false;
  async function flush() {
    if (flushing || S.finished) return;
    flushing = true;
    try {
      for (const [qid, val] of Array.from(S.saving.entries())) {
        const r = await api('/api/attempt/answer', { method: 'POST', body: { question_id: qid, answer: val } });
        if (r.ok) { if (S.saving.get(qid) === val) S.saving.delete(qid); }
        else if (r.status === 409) { await checkStatus(); return; }
        else if (r.status === 0 || r.status >= 500) { S.failed = true; setStatus('Not saved yet. Check your internet. Trying again…', true); return; }
        else if (r.status === 400) { S.saving.delete(qid); }
        else if (r.status === 401) { setStatus('Your session ended. Ask your teacher for help.', true); return; }
      }
      S.failed = false;
      setStatus(S.saving.size ? 'Saving…' : 'All answers saved');
    } finally { flushing = false; }
    if (S.saving.size && !S.failed) flush();
  }

  /* ---------- timer ---------- */
  let tickT = null, pingT = null, retryT = null, warned5 = false, warned1 = false;
  const nowSrv = () => Date.now() / 1000 + S.offset;
  function fmt(sec) {
    sec = Math.max(0, Math.ceil(sec));
    const h = Math.floor(sec / 3600), m = Math.floor((sec % 3600) / 60), s = sec % 60;
    const p = (x) => String(x).padStart(2, '0');
    return h ? `${h}:${p(m)}:${p(s)}` : `${p(m)}:${p(s)}`;
  }
  function tick() {
    const left = S.deadline - nowSrv();
    const el = document.getElementById('timer');
    if (el) {
      el.textContent = fmt(left);
      el.classList.toggle('warn', left <= 300 && left > 60);
      el.classList.toggle('urgent', left <= 60);
    }
    if (left <= 300 && !warned5 && S.exam.duration_min > 6) { warned5 = true; toast('5 minutes left'); }
    if (left <= 60 && !warned1) { warned1 = true; toast('1 minute left. Check your answers.', 'error'); }
    if (left <= 0 && !S.finished) timeUp();
  }
  function startTimers() {
    stopTimers(); warned5 = warned1 = false;
    tick(); tickT = setInterval(tick, 500);
    pingT = setInterval(ping, 20000);
    retryT = setInterval(() => { if (S.saving.size && !S.finished) flush(); }, 4000);
  }
  function stopTimers() { clearInterval(tickT); clearInterval(pingT); clearInterval(retryT); clearInterval(listTimer); }
  async function ping() {
    if (S.finished) return;
    const r = await api('/api/attempt/ping');
    if (!r.ok) return;
    S.deadline = r.data.deadline; S.offset = r.data.server_now - Date.now() / 1000;
    if (r.data.status !== 'in_progress') finish(r.data.status, r.data.result);
  }
  async function checkStatus() { await ping(); }

  async function timeUp() {
    if (S.finished) return;
    S.finished = true;
    setStatus('Time is up. Sending your answers…');
    await flushAll();
    const r = await api('/api/attempt/submit', { method: 'POST' });
    S.finished = false;
    finish('timed_out', r.ok ? r.data : null);
  }
  async function flushAll() {
    for (let i = 0; i < 3 && S.saving.size; i++) {
      for (const [qid, val] of Array.from(S.saving.entries())) {
        const r = await api('/api/attempt/answer', { method: 'POST', body: { question_id: qid, answer: val } });
        if (r.ok || r.status === 400 || r.status === 409) S.saving.delete(qid);
      }
    }
  }

  /* ---------- finishing ---------- */
  function confirmFinish() {
    const un = S.qs.map((q, i) => (answered(q) ? null : i + 1)).filter(Boolean);
    const flagged = S.qs.map((q, i) => (S.flags.has(q.id) ? i + 1 : null)).filter(Boolean);
    const scrim = document.createElement('div');
    scrim.className = 'scrim';
    scrim.innerHTML = `<div class="modal" role="dialog" aria-modal="true" aria-labelledby="fh">
      <h2 id="fh">Finish your exam?</h2>
      <p>You answered <b>${S.qs.length - un.length}</b> of <b>${S.qs.length}</b> questions.</p>
      ${un.length ? `<p style="color:var(--red)">Not answered yet: ${un.join(', ')}</p>` : ''}
      ${flagged.length ? `<p style="color:var(--amber)">Marked to check later: ${flagged.join(', ')}</p>` : ''}
      <p>After you finish, you cannot change your answers.</p>
      <div class="actions"><button class="btn ghost" id="keepBtn">Keep working</button><button class="btn red" id="subBtn">Yes, submit now</button></div></div>`;
    document.body.appendChild(scrim);
    document.getElementById('keepBtn').onclick = () => scrim.remove();
    document.getElementById('subBtn').onclick = async (e) => {
      e.target.disabled = true; e.target.innerHTML = '<span class="spinner"></span> Submitting…';
      S.finished = true;
      await flushAll();
      const r = await api('/api/attempt/submit', { method: 'POST' });
      scrim.remove();
      if (!r.ok) { S.finished = false; toast(r.error, 'error'); return; }
      S.finished = false;
      finish(r.data.status, r.data);
    };
  }

  function finish(status, result) {
    S.finished = true;
    stopTimers(); stopGuard(); exitFS();
    safeLS.del('fv_session');
    const away = document.querySelector('.away'); if (away) away.remove();
    document.querySelectorAll('.scrim').forEach((x) => x.remove());
    let title = 'Your exam has been submitted', text = 'Well done for finishing. Your teacher will share your result.', warn = false;
    if (status === 'auto_submitted') { title = 'Your exam was submitted'; text = 'It was sent automatically because you left the exam page too many times. Please speak to your teacher.'; warn = true; }
    if (status === 'timed_out') { title = 'Time is up'; text = 'Your answers were sent automatically. Your teacher will share your result.'; }
    let scoreHtml = '';
    if (result && result.show_result && result.total !== undefined) {
      scoreHtml = `<div class="score"><b>${Number(result.score).toString()}</b><span>out of ${Number(result.total).toString()} (${result.percent}%)</span></div>` +
        (result.pending ? '<p>Some questions will be marked by your teacher, so this score may go up.</p>' : '');
      text = status === 'auto_submitted' ? text : 'Well done for finishing.';
    }
    app.innerHTML = `<main class="done"><div class="box">
      <div class="tick ${warn ? 'warn' : ''}" aria-hidden="true">${warn ? '!' : '✓'}</div>
      <h1>${esc(title)}</h1><p>${esc(text)}</p>${scoreHtml}
      <button class="btn big" id="doneBtn">Back to the start</button></div></main>`;
    document.getElementById('doneBtn').onclick = () => { S.token = null; S.cls = ''; S.name = ''; S.finished = false; renderWelcome(); };
  }

  /* ============================================================ anti-cheating guard */
  const guard = { on: false, away: false, fs: false };
  function supportsFS() { return !!(document.fullscreenEnabled && document.documentElement.requestFullscreen); }
  function requestFS() {
    if (!supportsFS() || document.fullscreenElement) return;
    document.documentElement.requestFullscreen().then(() => { guard.fs = true; }).catch(() => { guard.fs = false; });
  }
  function exitFS() { guard.fs = false; if (document.fullscreenElement && document.exitFullscreen) document.exitFullscreen().catch(() => {}); }

  function onVis() { if (document.hidden) leave('tab_hidden'); }
  function onBlur() { setTimeout(() => { if (!document.hasFocus()) leave('window_blur'); }, 300); }
  function onFS() { if (guard.fs && !document.fullscreenElement) { guard.fs = false; leave('fullscreen_exit'); } }
  function block(e) { e.preventDefault(); }
  function onKey(e) {
    const k = e.key.toLowerCase();
    const ctrl = e.ctrlKey || e.metaKey;
    if (e.key === 'F12' || (ctrl && e.shiftKey && ['i', 'j', 'c'].includes(k)) || (ctrl && ['u', 's', 'p', 'c', 'v', 'x', 'a'].includes(k) && !isTyping(e.target) ) ||
        (ctrl && ['p', 's', 'u'].includes(k)) || e.key === 'PrintScreen') {
      e.preventDefault();
      return;
    }
    if (isTyping(e.target) || ctrl || e.altKey) return;
    const calc = document.getElementById('calcHost');
    if (calc && calc.contains(e.target)) return;
    const q = S.qs[S.idx];
    if (e.key === 'ArrowRight') go(S.idx + 1);
    else if (e.key === 'ArrowLeft') go(S.idx - 1);
    else if (q && q.type === 'mcq') {
      const i = LETTERS.indexOf(e.key.toUpperCase());
      const n = '1234'.indexOf(e.key);
      const idx = i >= 0 ? i : n;
      if (idx >= 0 && q.options[idx]) choose(q, q.options[idx].key);
    }
  }
  const isTyping = (el) => el && (el.tagName === 'INPUT' || el.tagName === 'TEXTAREA');
  function beforeUnload(e) { if (!S.finished) { e.preventDefault(); e.returnValue = ''; } }

  function startGuard() {
    stopGuard();
    guard.on = true; guard.away = false;
    document.addEventListener('visibilitychange', onVis);
    window.addEventListener('blur', onBlur);
    document.addEventListener('fullscreenchange', onFS);
    ['contextmenu', 'copy', 'cut', 'paste', 'dragstart'].forEach((ev) => document.addEventListener(ev, block));
    window.addEventListener('keydown', onKey, true);
    window.addEventListener('beforeunload', beforeUnload);
  }
  function stopGuard() {
    guard.on = false;
    document.removeEventListener('visibilitychange', onVis);
    window.removeEventListener('blur', onBlur);
    document.removeEventListener('fullscreenchange', onFS);
    ['contextmenu', 'copy', 'cut', 'paste', 'dragstart'].forEach((ev) => document.removeEventListener(ev, block));
    window.removeEventListener('keydown', onKey, true);
    window.removeEventListener('beforeunload', beforeUnload);
  }

  async function leave(kind) {
    if (!guard.on || guard.away || S.finished) return;
    guard.away = true;
    const ov = document.createElement('div');
    ov.className = 'away'; ov.setAttribute('role', 'alertdialog'); ov.setAttribute('aria-modal', 'true');
    ov.innerHTML = '<div class="box"><div class="bang" aria-hidden="true">!</div><h1>You left the exam page</h1><p id="awayMsg">Checking…</p><button class="btn big" id="backExam" hidden>Return to my exam</button></div>';
    document.body.appendChild(ov);
    let r = await api('/api/attempt/violation', { method: 'POST', body: { kind }, keepalive: true });
    if (!r.ok && r.status === 0) { await new Promise((res) => setTimeout(res, 1500)); r = await api('/api/attempt/violation', { method: 'POST', body: { kind } }); }
    if (r.ok && r.data.finished) { finish('auto_submitted', null); return; }
    if (!r.ok && r.status === 409) { await checkStatus(); return; }
    const msg = document.getElementById('awayMsg');
    const max = S.exam.max_violations;
    if (r.ok && max > 0) {
      const left = max - r.data.violations;
      msg.textContent = left === 1
        ? `Warning ${r.data.violations} of ${max}. If you leave again, your exam will be submitted automatically.`
        : `Warning ${r.data.violations} of ${max}. You can leave ${left - 1} more ${left - 1 === 1 ? 'time' : 'times'} before your exam is submitted automatically.`;
    } else {
      msg.textContent = 'Your teacher will be told. Please stay on this page until you finish.';
    }
    const bk = document.getElementById('backExam');
    bk.hidden = false; bk.focus();
    bk.onclick = () => { ov.remove(); guard.away = false; requestFS(); };
  }

  /* ============================================================ boot */
  async function boot() {
    app.innerHTML = '<div class="loading"><div><span class="spinner"></span><br>Loading…</div></div>';
    const r = await api('/api/config');
    if (!r.ok) { app.innerHTML = `<div class="loading"><div><h2>Cannot connect</h2><p>${esc(r.error)}</p><button class="btn" onclick="location.reload()">Try again</button></div></div>`; return; }
    S.cfg = r.data;
    document.title = S.cfg.school_name + ' · Exam portal';
    // resume an exam that was open when the page was refreshed
    let sess = null;
    try { sess = JSON.parse(safeLS.get('fv_session') || 'null'); } catch (e) { sess = null; }
    if (sess && sess.name && sess.cls) {
      S.name = sess.name; S.cls = sess.cls;
      app.innerHTML = '<div class="loading"><div><span class="spinner"></span><br>Opening your exam…</div></div>';
      await beginExam({ exam_id: sess.exam_id, makeup_id: sess.makeup_id }, true);
      if (S.token) {
        // a refresh counts as leaving the page once the exam is running again
        return;
      }
      return;
    }
    renderWelcome();
  }
  boot();
})();
