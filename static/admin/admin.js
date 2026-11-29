(function () {
  'use strict';
  const root = document.getElementById('root');
  const LETTERS = 'ABCDEFGH';
  const esc = (s) => String(s == null ? '' : s).replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  const $ = (s, el) => (el || document).querySelector(s);
  const $$ = (s, el) => Array.from((el || document).querySelectorAll(s));
  const store = {
    get: (k) => { try { return localStorage.getItem(k); } catch (e) { return null; } },
    set: (k, v) => { try { localStorage.setItem(k, v); } catch (e) { /* ignore */ } },
    del: (k) => { try { localStorage.removeItem(k); } catch (e) { /* ignore */ } },
  };
  const A = { token: store.get('fv_admin'), settings: null };

  function toast(msg, kind) {
    const el = document.createElement('div');
    el.className = 'toast ' + (kind || '');
    el.textContent = msg;
    $('#toasts').appendChild(el);
    setTimeout(() => el.remove(), 4500);
  }

  async function api(path, opts = {}) {
    const headers = {};
    if (A.token) headers.Authorization = 'Bearer ' + A.token;
    let body;
    if (opts.form) body = opts.form;
    else if (opts.body !== undefined) { headers['Content-Type'] = 'application/json'; body = JSON.stringify(opts.body); }
    let res;
    try { res = await fetch(path, { method: opts.method || 'GET', headers, body }); }
    catch (e) { throw new Error('Cannot reach the server. Check the connection.'); }
    let data = null;
    try { data = await res.json(); } catch (e) { /* no json */ }
    if (res.status === 401 && A.token && !path.includes('/login')) { logout(true); throw new Error('Please sign in again.'); }
    if (!res.ok) {
      let msg = (data && data.detail) || 'Something went wrong.';
      if (Array.isArray(msg)) msg = 'Please check the form: ' + msg.map((m) => (m.loc || []).slice(-1)[0]).join(', ');
      throw new Error(msg);
    }
    return data;
  }
  const guard = async (fn, btn) => {
    if (btn) btn.disabled = true;
    try { return await fn(); } catch (e) { toast(e.message, 'error'); } finally { if (btn) btn.disabled = false; }
  };

  /* ---------- modal ---------- */
  function modal(html, opts = {}) {
    const scrim = document.createElement('div');
    scrim.className = 'scrim';
    scrim.innerHTML = `<div class="modal ${opts.wide ? 'wide' : ''}" role="dialog" aria-modal="true">${html}</div>`;
    document.body.appendChild(scrim);
    const close = () => { scrim.remove(); document.removeEventListener('keydown', onKey); };
    const onKey = (e) => { if (e.key === 'Escape') close(); };
    document.addEventListener('keydown', onKey);
    if (!opts.sticky) scrim.addEventListener('mousedown', (e) => { if (e.target === scrim) close(); });
    $$('[data-close]', scrim).forEach((b) => b.addEventListener('click', close));
    return { el: scrim.firstElementChild, scrim, close };
  }
  const confirmBox = (title, text, okLabel, danger) => new Promise((resolve) => {
    const m = modal(`<h2>${esc(title)}</h2><p>${esc(text)}</p><div class="actions"><button class="btn ghost" data-close>Cancel</button><button class="btn ${danger ? 'red' : ''}" id="okc">${esc(okLabel || 'Yes')}</button></div>`, { sticky: true });
    $('[data-close]', m.el).addEventListener('click', () => resolve(false));
    $('#okc', m.el).addEventListener('click', () => { m.close(); resolve(true); });
  });

  const statusChip = (s) => ({ live: '<span class="chip green">Live now</span>', scheduled: '<span class="chip">Scheduled</span>', closed: '<span class="chip grey">Closed</span>', draft: '<span class="chip amber">Hidden</span>' }[s] || '');
  const attStatus = (s) => ({ submitted: '<span class="chip green">Submitted</span>', auto_submitted: '<span class="chip red">Auto-submitted</span>', timed_out: '<span class="chip amber">Time up</span>', in_progress: '<span class="chip">Writing now</span>' }[s] || esc(s));
  const gradeChip = (g) => `<span class="chip ${g === 'A' || g === 'B' ? 'green' : g === 'C' || g === 'D' ? '' : g === 'E' ? 'amber' : 'red'}">${g}</span>`;
  const fmtN = (n) => (n == null ? '' : Number(n).toString());
  const TYPE_LABEL = { mcq: 'Multiple choice', short: 'Fill in', theory: 'Written' };

  /* ============================================================ auth */
  function logout(expired) {
    A.token = null; store.del('fv_admin');
    renderLogin(expired ? 'Your session ended. Please sign in again.' : '');
  }

  function renderLogin(msg) {
    root.innerHTML = `<main class="login"><div class="card">
      <img src="/api/logo" alt="School logo"><h1>Staff sign in</h1>
      <form id="lf"><label class="field">Username<input type="text" id="lu" autocomplete="username" autocapitalize="none" required></label>
      <label class="field">Password<input type="password" id="lp" autocomplete="current-password" required></label>
      <p class="err" id="le" role="alert">${esc(msg || '')}</p>
      <button class="btn big" type="submit">Sign in</button></form>
      <p style="margin:1.2rem 0 0;text-align:center;font-size:.88rem"><a href="/">Go to the student page</a></p></div></main>`;
    $('#lf').addEventListener('submit', async (e) => {
      e.preventDefault();
      const btn = $('button', e.target); btn.disabled = true;
      try {
        const r = await api('/api/admin/login', { method: 'POST', body: { username: $('#lu').value, password: $('#lp').value } });
        A.token = r.token; store.set('fv_admin', r.token);
        boot();
      } catch (err) { $('#le').textContent = err.message; btn.disabled = false; }
    });
  }

  /* ============================================================ shell + router */
  function shell() {
    const s = A.settings || { school_name: 'Exam platform' };
    root.innerHTML = `
      <div class="mobilebar"><button id="menuBtn" aria-label="Menu">☰ Menu</button><b>${esc(s.school_name)}</b></div>
      <div class="app">
        <aside class="side" id="side">
          <div class="brand"><img src="${esc(s.logo_url || '/api/logo')}" alt=""><b>${esc(s.school_name)}</b></div>
          <nav aria-label="Main">
            <a href="#/dashboard" data-nav="dashboard">Dashboard</a>
            <a href="#/exams" data-nav="exams">Exams and tests</a>
            <a href="#/settings" data-nav="settings">Settings</a>
          </nav>
          <div class="foot"><a href="/" target="_blank" rel="noopener">Open student page</a><button id="outBtn">Sign out</button></div>
        </aside>
        <main class="main" id="main" tabindex="-1"></main>
      </div>`;
    $('#menuBtn').onclick = () => $('#side').classList.toggle('open');
    $('#side').addEventListener('click', (e) => { if (e.target.closest('a')) $('#side').classList.remove('open'); });
    $('#outBtn').onclick = () => logout(false);
  }

  async function loadSettings() { A.settings = await api('/api/admin/settings'); return A.settings; }

  function setNav(name) {
    $$('[data-nav]').forEach((a) => { if (a.dataset.nav === name) a.setAttribute('aria-current', 'page'); else a.removeAttribute('aria-current'); });
  }

  async function route() {
    if (!A.token) return;
    const parts = (location.hash.replace(/^#\/?/, '') || 'dashboard').split('/');
    const main = $('#main');
    if (!main) return;
    main.innerHTML = '<p class="muted"><span class="spinner"></span> Loading…</p>';
    try {
      if (parts[0] === 'dashboard') { setNav('dashboard'); await pageDashboard(main); }
      else if (parts[0] === 'settings') { setNav('settings'); await pageSettings(main); }
      else if (parts[0] === 'exams' && !parts[1]) { setNav('exams'); await pageExams(main); }
      else if (parts[0] === 'exams' && parts[1] === 'new') { setNav('exams'); await pageExamNew(main); }
      else if (parts[0] === 'exams') { setNav('exams'); await pageExam(main, Number(parts[1]), parts[2] || 'questions'); }
      else location.hash = '#/dashboard';
    } catch (e) { main.innerHTML = `<div class="panel"><h2>Something went wrong</h2><p>${esc(e.message)}</p><button class="btn" onclick="location.reload()">Reload</button></div>`; }
    window.scrollTo(0, 0);
  }

  /* ============================================================ dashboard */
  async function pageDashboard(main) {
    const d = await api('/api/admin/dashboard');
    const ob = d.outbox;
    const banners = [];
    if (d.default_password) banners.push(`<div class="banner red"><b>You are still using the default password.</b> <a href="#/settings">Change it now</a></div>`);
    if (!d.ai_ready) banners.push(`<div class="banner"><b>AI is not connected.</b> Uploads will use the basic reader until you add a free key. <a href="#/settings">Set up AI</a></div>`);
    if (!d.email_ready && d.email_mode !== 'off') banners.push(`<div class="banner"><b>Email is not set up.</b> Answers cannot be sent to staff yet. <a href="#/settings">Set up email</a></div>`);
    main.innerHTML = `
      <div class="pagehead"><div><h1>Dashboard</h1><p class="sub">What is happening on the exam platform right now.</p></div><a class="btn" href="#/exams/new">New exam or test</a></div>
      ${banners.join('')}
      <div class="tiles">
        <div class="tile live"><b>${d.live}</b><span>Open for students now</span></div>
        <div class="tile"><b>${d.in_progress}</b><span>Students writing right now</span></div>
        <div class="tile"><b>${d.submitted_24h}</b><span>Finished in the last 24 hours</span></div>
        <div class="tile"><b>${ob.pending}</b><span>Emails waiting to send</span></div>
      </div>
      <div class="cols">
        <section class="panel"><h2>Open now</h2>
          <div class="list">${d.live_exams.length ? d.live_exams.map((e) => `<div class="row"><div><b>${esc(e.title)}</b><small>${esc(e.classes.join(', '))} · closes ${esc(e.end_label)}</small></div><a class="btn soft small" href="#/exams/${e.id}/results">Results</a></div>`).join('') : '<p class="empty-note">No exam is open at the moment.</p>'}</div></section>
        <section class="panel"><h2>Coming up</h2>
          <div class="list">${d.upcoming.length ? d.upcoming.map((e) => `<div class="row"><div><b>${esc(e.title)}</b><small>${esc(e.classes.join(', '))} · opens ${esc(e.start_label)}</small></div><a class="btn ghost small" href="#/exams/${e.id}">Open</a></div>`).join('') : '<p class="empty-note">Nothing scheduled.</p>'}</div></section>
      </div>
      <section class="panel"><h2>Latest finished</h2>
        ${d.recent.length ? `<div class="tablewrap"><table class="t"><thead><tr><th>Student</th><th>Class</th><th>Exam</th><th class="num">Score</th><th>Status</th></tr></thead><tbody>${d.recent.map((r) => `<tr><td class="name">${esc(r.name)}</td><td>${esc(r.class)}</td><td><a href="#/exams/${r.exam_id}/results">${esc(r.exam)}</a></td><td class="num">${fmtN(r.score)} / ${fmtN(r.total)}</td><td>${attStatus(r.status)}</td></tr>`).join('')}</tbody></table></div>` : '<p class="empty-note">Results will appear here as students finish.</p>'}
      </section>`;
  }

  /* ============================================================ exams list */
  async function pageExams(main) {
    const list = await api('/api/admin/exams');
    main.innerHTML = `
      <div class="pagehead"><div><h1>Exams and tests</h1><p class="sub">Students only see an exam between its start and end time.</p></div><a class="btn" href="#/exams/new">New exam or test</a></div>
      <section class="panel">${list.length ? `<div class="tablewrap"><table class="t"><thead><tr><th>Title</th><th>Classes</th><th>Opens</th><th>Closes</th><th class="num">Time</th><th class="num">Questions</th><th>Status</th><th></th></tr></thead><tbody>
        ${list.map((e) => `<tr><td><span class="name">${esc(e.title)}</span><small>${esc(e.exam_type)}${e.subject ? ' · ' + esc(e.subject) : ''}</small></td><td>${esc(e.classes.join(', '))}</td><td>${esc(e.start_label)}</td><td>${esc(e.end_label)}</td><td class="num">${e.duration_min} min</td><td class="num">${e.question_count}</td><td>${statusChip(e.status)}</td><td><div class="actions-cell"><a class="btn soft small" href="#/exams/${e.id}/questions">Questions</a><a class="btn ghost small" href="#/exams/${e.id}/results">Results${e.attempts ? ' (' + e.attempts + ')' : ''}</a></div></td></tr>`).join('')}
        </tbody></table></div>` : `<h2>No exams yet</h2><p class="lead">Create your first exam, then upload the questions from a Word, PDF or text file.</p><a class="btn" href="#/exams/new">Create an exam</a>`}</section>`;
  }

  /* ============================================================ exam form */
  const pad = (n) => String(n).padStart(2, '0');
  const toLocalStr = (d) => `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`;

  function examFormHtml(e, classes) {
    return `<form id="examForm" class="stack">
      <div class="grid2">
        <label class="field full">Title<input type="text" name="title" maxlength="150" required value="${esc(e.title)}" placeholder="e.g. Basic Science – First Term Exam"></label>
        <label class="field">Type<select name="exam_type">${['Exam', 'Test', 'Quiz'].map((t) => `<option ${e.exam_type === t ? 'selected' : ''}>${t}</option>`).join('')}</select></label>
        <label class="field">Subject<input type="text" name="subject" maxlength="60" value="${esc(e.subject)}" placeholder="e.g. Mathematics"></label>
        <div class="full"><span class="field" style="font-weight:500;font-size:.92rem;color:var(--ink-2)">Classes that will write it</span>
          <div class="checks">${classes.map((c) => `<label class="pill"><input type="checkbox" name="cls" value="${esc(c)}" ${e.classes.includes(c) ? 'checked' : ''}>${esc(c)}</label>`).join('')}</div></div>
      </div>
      <fieldset class="box"><legend>When can students write it?</legend>
        <div class="grid2">
          <label class="field">Starts<input type="datetime-local" name="start" required value="${esc(e.start)}"><span class="hint">Students see the exam from this date and time.</span></label>
          <label class="field">Ends<input type="datetime-local" name="end" required value="${esc(e.end)}"><span class="hint">After this, it closes, even for students still writing.</span></label>
          <label class="field">Time allowed (minutes)<input type="number" name="duration_min" min="1" max="600" required value="${e.duration_min}"><span class="hint">Each student's own countdown starts when they press Start.</span></label>
        </div></fieldset>
      <fieldset class="box"><legend>Rules</legend>
        <div class="grid2">
          <label class="field">Calculator<select name="calculator">${[['none', 'No calculator'], ['basic', 'Basic calculator'], ['scientific', 'Scientific calculator']].map(([v, l]) => `<option value="${v}" ${e.calculator === v ? 'selected' : ''}>${l}</option>`).join('')}</select></label>
          <label class="field">Auto-submit after leaving the page<input type="number" name="max_violations" min="0" max="20" value="${e.max_violations}"><span class="hint">Number of times a student may leave the exam page before the exam is submitted. 1 = first time. 0 = never submit, only record.</span></label>
          <label class="check"><input type="checkbox" name="randomize_questions" ${e.randomize_questions ? 'checked' : ''}><span>Shuffle the order of questions<small>Every student gets a different order.</small></span></label>
          <label class="check"><input type="checkbox" name="randomize_options" ${e.randomize_options ? 'checked' : ''}><span>Shuffle the answer options<small>Options like "All of the above" are left in place.</small></span></label>
          <label class="check"><input type="checkbox" name="show_result" ${e.show_result ? 'checked' : ''}><span>Show the score to the student after submitting<small>Written questions still need marking by you.</small></span></label>
          <label class="check"><input type="checkbox" name="published" ${e.published ? 'checked' : ''}><span>Visible to students<small>Untick to hide it completely, even during the exam window.</small></span></label>
        </div></fieldset>
      <div class="grid2">
        <label class="field full">Instructions shown to students (optional)<textarea name="instructions" maxlength="3000" placeholder="e.g. Answer all questions. Show your working.">${esc(e.instructions)}</textarea></label>
        <label class="field full">Send answers to these emails (optional)<input type="text" name="notify_emails" maxlength="500" value="${esc(e.notify_emails)}" placeholder="Leave blank to use the default staff emails from Settings"><span class="hint">Separate several addresses with commas.</span></label>
      </div>
      <div class="btnrow"><button class="btn big" type="submit">Save</button></div></form>`;
  }

  function readExamForm(form) {
    const f = new FormData(form);
    return {
      title: f.get('title'), exam_type: f.get('exam_type'), subject: f.get('subject') || '',
      classes: f.getAll('cls'), instructions: f.get('instructions') || '', start: f.get('start'), end: f.get('end'),
      duration_min: Number(f.get('duration_min')) || 30, calculator: f.get('calculator'),
      max_violations: Number(f.get('max_violations') || 0),
      randomize_questions: !!f.get('randomize_questions'), randomize_options: !!f.get('randomize_options'),
      show_result: !!f.get('show_result'), published: !!f.get('published'), notify_emails: f.get('notify_emails') || '',
    };
  }

  async function pageExamNew(main) {
    const s = A.settings || await loadSettings();
    const st = new Date(); st.setMinutes(0, 0, 0); st.setHours(st.getHours() + 1);
    const en = new Date(st.getTime() + 2 * 3600 * 1000);
    const blank = { title: '', exam_type: 'Exam', subject: '', classes: [], instructions: '', start: toLocalStr(st), end: toLocalStr(en), duration_min: 30, calculator: 'basic', max_violations: 3, randomize_questions: false, randomize_options: false, show_result: false, published: true, notify_emails: '' };
    main.innerHTML = `<div class="pagehead"><div><h1>New exam or test</h1><p class="sub">Set it up first. You will add the questions on the next page.</p></div></div><section class="panel">${examFormHtml(blank, s.classes)}</section>`;
    $('#examForm').addEventListener('submit', (e) => {
      e.preventDefault();
      guard(async () => {
        const r = await api('/api/admin/exams', { method: 'POST', body: readExamForm(e.target) });
        toast('Created. Now add the questions.', 'ok');
        location.hash = `#/exams/${r.id}/questions`;
      }, $('button[type=submit]', e.target));
    });
  }

  /* ============================================================ exam page */
  async function pageExam(main, id, tab) {
    const exam = await api('/api/admin/exams/' + id);
    const tabs = [['questions', 'Questions'], ['makeups', 'Make-ups'], ['results', 'Results'], ['details', 'Settings']];
    main.innerHTML = `
      <div class="pagehead"><div><h1>${esc(exam.title)}</h1>
        <p class="sub">${statusChip(exam.status)} ${esc(exam.exam_type)} · ${esc(exam.classes.join(', '))} · ${esc(exam.start_label)} to ${esc(exam.end_label)} · ${exam.duration_min} min</p></div>
        <a class="btn ghost" href="#/exams">All exams</a></div>
      <nav class="tabs" aria-label="Exam sections">${tabs.map(([k, l]) => `<a href="#/exams/${id}/${k}" ${k === tab ? 'aria-current="page"' : ''}>${l}${k === 'questions' ? ` (${exam.question_count})` : ''}${k === 'results' && exam.attempts ? ` (${exam.attempts})` : ''}</a>`).join('')}</nav>
      <div id="tabBody"></div>`;
    const body = $('#tabBody');
    if (tab === 'details') await tabDetails(body, exam);
    else if (tab === 'makeups') await tabMakeups(body, exam);
    else if (tab === 'results') await tabResults(body, exam);
    else await tabQuestions(body, exam);
  }

  async function tabDetails(body, exam) {
    const s = A.settings || await loadSettings();
    body.innerHTML = `<section class="panel">${examFormHtml(exam, s.classes)}</section>
      <section class="panel"><h2>Other actions</h2><div class="btnrow"><button class="btn ghost" id="dupBtn">Make a copy</button><button class="btn danger" id="delBtn">Delete this exam</button></div>
      <p class="lead" style="margin-top:.8rem">Deleting removes the questions, make-ups and every student's result for this exam.</p></section>`;
    $('#examForm').addEventListener('submit', (e) => {
      e.preventDefault();
      guard(async () => { await api('/api/admin/exams/' + exam.id, { method: 'PUT', body: readExamForm(e.target) }); toast('Saved', 'ok'); route(); }, $('button[type=submit]', e.target));
    });
    $('#dupBtn').onclick = () => guard(async () => { const r = await api(`/api/admin/exams/${exam.id}/duplicate`, { method: 'POST' }); toast('Copy created (hidden from students until you tick "Visible")', 'ok'); location.hash = `#/exams/${r.id}/details`; });
    $('#delBtn').onclick = async () => {
      if (await confirmBox('Delete this exam?', `"${exam.title}" and all its results will be removed for good.`, 'Delete', true))
        guard(async () => { await api('/api/admin/exams/' + exam.id, { method: 'DELETE' }); toast('Deleted', 'ok'); location.hash = '#/exams'; });
    };
  }

  /* ---------- questions ---------- */
  function qItemHtml(q, i, opts = {}) {
    const optsHtml = q.qtype === 'mcq' ? `<ul class="opts">${q.options.map((o, k) => `<li class="${q.answer === LETTERS[k] ? 'ok' : ''}">${LETTERS[k]}. ${esc(o)}</li>`).join('')}</ul>` : '';
    const ans = q.qtype === 'short' && q.answer ? `<div class="meta"><span class="chip green">Answer: ${esc(q.answer)}</span></div>` : '';
    const noKey = q.qtype !== 'theory' && !q.answer;
    return `<div class="qitem ${opts.skip ? 'skip' : ''}" data-i="${i}">
      <div class="n">${opts.keep !== undefined ? `<label class="keep"><input type="checkbox" data-keep="${i}" ${opts.keep ? 'checked' : ''} aria-label="Keep question ${i + 1}"></label>` : i + 1}</div>
      <div><div class="qt">${esc(q.text)}</div>${q.image ? `<img src="${esc(q.image)}" alt="">` : ''}${optsHtml}${ans}
        <div class="meta"><span class="chip grey">${TYPE_LABEL[q.qtype]}</span><span class="chip grey">${fmtN(q.marks)} ${q.marks === 1 ? 'mark' : 'marks'}</span>
          ${q.ai_suggested ? '<span class="chip amber">Answer guessed by AI. Please check</span>' : ''}${noKey ? '<span class="chip red">No answer set</span>' : ''}
          ${opts.pick && q.qtype === 'mcq' ? `<select data-pick="${i}" aria-label="Correct answer"><option value="">Choose answer…</option>${q.options.map((o, k) => `<option value="${LETTERS[k]}" ${q.answer === LETTERS[k] ? 'selected' : ''}>${LETTERS[k]}</option>`).join('')}</select>` : ''}</div></div>
      <div class="qa">${opts.actions || ''}</div></div>`;
  }

  async function tabQuestions(body, exam) {
    const qs = await api(`/api/admin/exams/${exam.id}/questions`);
    const dz = qs.length ? 'compact' : '';
    body.innerHTML = `
      <div class="drop ${dz}" id="drop">
        ${qs.length ? '' : '<div>'}
        ${qs.length ? '<div><b>Add more questions from a file</b><p>Word (new or old .doc), PDF, text or a photo of the paper. The AI finds the questions for you.</p></div>' : '<h3>Upload your question paper</h3><p>Drop a Word (.docx or old .doc), PDF or text file here, or a photo of the paper. The AI finds the questions, options and answers in any layout. You check them before they are added.</p>'}
        <div class="btnrow" style="${qs.length ? '' : 'justify-content:center'}">
          <label class="btn" for="fileIn">Choose a file</label><input type="file" id="fileIn" accept=".docx,.doc,.pdf,.txt,.md,.odt,.rtf,.html,.htm,.csv,.png,.jpg,.jpeg,.webp">
          <button class="btn ghost" id="addQ">Type a question</button></div>
        ${qs.length ? '' : '</div>'}
      </div>
      <label class="check" style="margin:.8rem 0 0"><input type="checkbox" id="suggest" checked><span>If the file has no answers, let the AI suggest them<small>You will see a warning on every guessed answer so you can check it.</small></span></label>
      <div class="qlist" id="qlist">${qs.map((q, i) => qItemHtml(q, i, { actions: `<button class="btn ghost small" data-up="${i}" ${i === 0 ? 'disabled' : ''} aria-label="Move up">↑</button><button class="btn ghost small" data-down="${i}" ${i === qs.length - 1 ? 'disabled' : ''} aria-label="Move down">↓</button><button class="btn soft small" data-edit="${i}">Edit</button><button class="btn danger small" data-del="${i}">Delete</button>` })).join('')}</div>`;

    const reload = () => route();
    $('#addQ').onclick = () => questionEditor(null, async (q) => { await api(`/api/admin/exams/${exam.id}/questions`, { method: 'POST', body: q }); toast('Question added', 'ok'); reload(); });
    const fileIn = $('#fileIn');
    fileIn.onchange = () => { if (fileIn.files[0]) handleUpload(fileIn.files[0], exam, qs.length, reload); };
    const dropEl = $('#drop');
    ['dragenter', 'dragover'].forEach((ev) => dropEl.addEventListener(ev, (e) => { e.preventDefault(); dropEl.classList.add('over'); }));
    ['dragleave', 'drop'].forEach((ev) => dropEl.addEventListener(ev, (e) => { e.preventDefault(); dropEl.classList.remove('over'); }));
    dropEl.addEventListener('drop', (e) => { const f = e.dataTransfer.files[0]; if (f) handleUpload(f, exam, qs.length, reload); });

    $('#qlist').addEventListener('click', async (e) => {
      const b = e.target.closest('button'); if (!b) return;
      const g = (k) => (b.dataset[k] !== undefined ? Number(b.dataset[k]) : null);
      if (g('edit') !== null) { const q = qs[g('edit')]; questionEditor(q, async (nq) => { await api('/api/admin/questions/' + q.id, { method: 'PUT', body: nq }); toast('Saved', 'ok'); reload(); }); }
      else if (g('del') !== null) {
        const q = qs[g('del')];
        if (await confirmBox('Delete this question?', q.text.slice(0, 120), 'Delete', true)) guard(async () => { await api('/api/admin/questions/' + q.id, { method: 'DELETE' }); reload(); });
      } else if (g('up') !== null || g('down') !== null) {
        const i = g('up') !== null ? g('up') : g('down'); const j = g('up') !== null ? i - 1 : i + 1;
        const ids = qs.map((q) => q.id); [ids[i], ids[j]] = [ids[j], ids[i]];
        guard(async () => { await api(`/api/admin/exams/${exam.id}/questions/reorder`, { method: 'POST', body: { ids } }); reload(); });
      }
    });
  }

  function handleUpload(file, exam, existing, reload) {
    const suggest = $('#suggest') ? $('#suggest').checked : true;
    const m = modal(`<h2>Reading your file…</h2><p><span class="spinner"></span> The AI is finding the questions in <b>${esc(file.name)}</b>. This can take up to a minute for long papers.</p>`, { sticky: true });
    const form = new FormData(); form.append('file', file); form.append('suggest_answers', suggest ? 'true' : 'false');
    api('/api/admin/import', { method: 'POST', form }).then((res) => { m.close(); res._retry = () => handleUpload(file, exam, existing, reload); reviewImport(res, exam, existing, reload); })
      .catch((e) => { m.el.innerHTML = `<h2>Could not read that file</h2><p>${esc(e.message)}</p><div class="actions"><button class="btn" data-close>OK</button></div>`; $('[data-close]', m.el).onclick = m.close; });
    const fi = $('#fileIn'); if (fi) fi.value = '';
  }

  function reviewImport(res, exam, existing, reload) {
    const items = res.questions.map((q) => ({ ...q, keep: true }));
    if (!items.length) { modal(`<h2>No questions found</h2><p>${esc((res.notes || []).join(' ') || 'We could not find any questions in that file.')}</p><div class="actions"><button class="btn" data-close>OK</button></div>`); return; }
    const m = modal('', { wide: true, sticky: true });
    const draw = () => {
      const kept = items.filter((q) => q.keep).length;
      const noKey = items.filter((q) => q.keep && q.qtype !== 'theory' && !q.answer).length;
      const guessed = items.filter((q) => q.keep && q.ai_suggested).length;
      m.el.innerHTML = `<h2>Check the ${items.length} questions we found</h2>
        ${res.ai_failed ? `<div class="banner red"><b>The AI did not read this file.</b> ${esc(res.ai_error || '')} What you see below comes from the basic reader, which only understands neatly numbered questions and can miss options or answers.<div class="btnrow" style="margin-top:.5rem"><button class="btn small" id="aiAgain">Try the AI again</button><a class="btn ghost small" href="#/settings" data-close>Check AI settings</a></div></div>` : ''}
        <p>${res.method === 'ai' ? 'Read by AI' + (res.model ? ' (' + esc(res.model) + ')' : '') + '.' : 'Read by the basic reader (no AI).'} Untick anything that is not a question, fix any mistakes with Edit, then add them.</p>
        ${(res.notes || []).map((n) => `<div class="banner">${esc(n)}</div>`).join('')}
        ${guessed ? `<div class="banner"><b>${guessed} answer${guessed > 1 ? 's were' : ' was'} guessed by the AI.</b> Please check them against your marking scheme.</div>` : ''}
        ${noKey ? `<div class="banner red"><b>${noKey} question${noKey > 1 ? 's have' : ' has'} no answer yet.</b> Pick the answers below, or students' answers to them will need marking by hand.</div>` : ''}
        <div class="qlist" style="max-height:52vh;overflow:auto;padding:.3rem">${items.map((q, i) => qItemHtml(q, i, { keep: q.keep, skip: !q.keep, pick: true, actions: `<button class="btn soft small" data-edit="${i}">Edit</button>` })).join('')}</div>
        <div class="actions"><button class="btn ghost" data-close>Cancel</button>
          ${existing && !exam.attempts ? '<button class="btn ghost" id="replBtn">Replace existing questions</button>' : ''}
          <button class="btn" id="addBtn" ${kept ? '' : 'disabled'}>Add ${kept} question${kept === 1 ? '' : 's'}</button></div>`;
      $$('[data-close]', m.el).forEach((b) => b.onclick = m.close);
      const ag = $('#aiAgain', m.el); if (ag) ag.onclick = () => { m.close(); if (res._retry) res._retry(); };
      $$('[data-keep]', m.el).forEach((c) => c.onchange = () => { items[Number(c.dataset.keep)].keep = c.checked; draw(); });
      $$('[data-pick]', m.el).forEach((s) => s.onchange = () => { const q = items[Number(s.dataset.pick)]; q.answer = s.value; q.ai_suggested = false; draw(); });
      $$('[data-edit]', m.el).forEach((b) => b.onclick = () => questionEditor(items[Number(b.dataset.edit)], async (nq) => { Object.assign(items[Number(b.dataset.edit)], nq, { ai_suggested: false }); draw(); }, true));
      const save = (mode) => guard(async () => {
        const r = await api(`/api/admin/exams/${exam.id}/questions/bulk`, { method: 'POST', body: { questions: items.filter((q) => q.keep), mode } });
        m.close(); toast(`${r.added} questions added`, 'ok'); reload();
      });
      $('#addBtn', m.el).onclick = () => save('append');
      const rb = $('#replBtn', m.el); if (rb) rb.onclick = async () => { if (await confirmBox('Replace all questions?', 'The current questions of this exam will be deleted and replaced by the ones you ticked.', 'Replace', true)) save('replace'); };
    };
    draw();
  }

  function questionEditor(q, onSave, localOnly) {
    const cur = q ? JSON.parse(JSON.stringify(q)) : { qtype: 'mcq', text: '', options: ['', '', '', ''], answer: '', marks: 1, image: '', explanation: '', ai_suggested: false };
    if (cur.qtype === 'mcq' && cur.options.length < 2) cur.options = ['', '', '', ''];
    const m = modal('', { sticky: true, wide: true });
    const draw = () => {
      m.el.innerHTML = `<h2>${q ? 'Edit question' : 'New question'}</h2>
        <div class="stack">
          <div class="grid2">
            <label class="field">Kind of question<select id="qType"><option value="mcq" ${cur.qtype === 'mcq' ? 'selected' : ''}>Multiple choice</option><option value="short" ${cur.qtype === 'short' ? 'selected' : ''}>Fill in the blank / short answer</option><option value="theory" ${cur.qtype === 'theory' ? 'selected' : ''}>Written (you mark it)</option></select></label>
            <label class="field">Marks<input type="number" id="qMarks" min="0.5" max="100" step="0.5" value="${cur.marks}"></label>
          </div>
          <label class="field">Question<textarea id="qText" rows="3">${esc(cur.text)}</textarea></label>
          <div>${cur.image ? `<img src="${esc(cur.image)}" alt="" style="max-height:120px;border-radius:10px;display:block;margin-bottom:.4rem"><button class="btn ghost small" id="rmImg">Remove picture</button>` : `<label class="btn ghost small" for="imgIn">Add a picture</label><input type="file" id="imgIn" accept="image/*" hidden>`}</div>
          ${cur.qtype === 'mcq' ? `<div><span style="font-weight:500;font-size:.92rem;color:var(--ink-2)">Options. Select the correct one.</span><div style="margin-top:.5rem">${cur.options.map((o, i) => `<div class="optrow"><input type="radio" name="corr" ${cur.answer === LETTERS[i] ? 'checked' : ''} data-r="${i}" aria-label="Option ${LETTERS[i]} is correct"><input type="text" data-o="${i}" value="${esc(o)}" placeholder="Option ${LETTERS[i]}" aria-label="Option ${LETTERS[i]}"><button class="btn ghost small" data-rm="${i}" ${cur.options.length <= 2 ? 'disabled' : ''} aria-label="Remove option ${LETTERS[i]}">✕</button></div>`).join('')}</div>${cur.options.length < 8 ? '<button class="btn ghost small" id="addOpt">Add another option</button>' : ''}</div>`
          : cur.qtype === 'short' ? `<label class="field">Correct answer<input type="text" id="qAns" value="${esc(cur.answer)}"><span class="hint">Capital letters and spaces do not matter. To accept more than one answer, separate them with | for example: Abuja | abuja city</span></label>`
          : `<label class="field">Marking guide (only you see this, optional)<textarea id="qAns" rows="2">${esc(cur.answer)}</textarea></label>`}
        </div>
        <div class="actions"><button class="btn ghost" data-close>Cancel</button><button class="btn" id="qSave">Save question</button></div>`;
      $('[data-close]', m.el).onclick = m.close;
      sync();
      $('#qType').onchange = (e) => { read(); cur.qtype = e.target.value; if (cur.qtype === 'mcq' && cur.options.length < 2) cur.options = ['', '', '', '']; cur.answer = ''; draw(); };
      $$('[data-rm]', m.el).forEach((b) => b.onclick = () => { read(); const i = Number(b.dataset.rm); cur.options.splice(i, 1); if (cur.answer) { const k = LETTERS.indexOf(cur.answer); if (k === i) cur.answer = ''; else if (k > i) cur.answer = LETTERS[k - 1]; } draw(); });
      const ao = $('#addOpt', m.el); if (ao) ao.onclick = () => { read(); cur.options.push(''); draw(); };
      const rm = $('#rmImg', m.el); if (rm) rm.onclick = () => { read(); cur.image = ''; draw(); };
      const ii = $('#imgIn', m.el); if (ii) ii.onchange = () => guard(async () => {
        read(); const f = new FormData(); f.append('file', ii.files[0]);
        const r = await api('/api/admin/upload-image', { method: 'POST', form: f }); cur.image = r.url; draw();
      });
      $('#qSave', m.el).onclick = () => {
        read();
        if (!cur.text.trim()) { toast('Please type the question.', 'error'); return; }
        if (cur.qtype === 'mcq') {
          const filled = cur.options.map((o, i) => ({ o: o.trim(), i })).filter((x) => x.o);
          if (filled.length < 2) { toast('Add at least two options.', 'error'); return; }
          const newAns = cur.answer ? filled.findIndex((x) => x.i === LETTERS.indexOf(cur.answer)) : -1;
          cur.answer = newAns >= 0 ? LETTERS[newAns] : '';
          cur.options = filled.map((x) => x.o);
        }
        const out = { qtype: cur.qtype, text: cur.text.trim(), options: cur.qtype === 'mcq' ? cur.options : [], answer: cur.answer || '', marks: Number(cur.marks) || 1, image: cur.image || '', explanation: cur.explanation || '', ai_suggested: false };
        const btn = $('#qSave', m.el); btn.disabled = true;
        Promise.resolve(onSave(out)).then(() => m.close()).catch((e) => { toast(e.message, 'error'); btn.disabled = false; });
      };
    };
    function read() {
      const t = $('#qText', m.el); if (t) cur.text = t.value;
      const mk = $('#qMarks', m.el); if (mk) cur.marks = mk.value;
      $$('[data-o]', m.el).forEach((i) => { cur.options[Number(i.dataset.o)] = i.value; });
      const r = $('[data-r]:checked', m.el); if (r) cur.answer = LETTERS[Number(r.dataset.r)];
      const a = $('#qAns', m.el); if (a) cur.answer = a.value;
    }
    function sync() { /* placeholder for future live preview */ }
    draw();
  }

  /* ---------- make-ups ---------- */
  async function tabMakeups(body, exam) {
    const [list, s] = await Promise.all([api(`/api/admin/exams/${exam.id}/makeups`), A.settings || loadSettings()]);
    const st = new Date(); st.setMinutes(0, 0, 0); const en = new Date(st.getTime() + 24 * 3600 * 1000);
    const stateChip = { open: '<span class="chip green">Open now</span>', scheduled: '<span class="chip">Scheduled</span>', taking: '<span class="chip amber">Writing now</span>', done: '<span class="chip green">Done</span>', expired: '<span class="chip grey">Missed</span>' };
    body.innerHTML = `
      <section class="panel"><h2>Give a student a make-up</h2>
        <p class="lead">For a student who missed the exam, or who was submitted by mistake. Only you can add a make-up. The student sees it by typing the same name, and only during the time you set here.</p>
        <form id="muForm" class="stack"><div class="grid2">
          <label class="field full">Student names (one per line)<textarea name="names" rows="3" required placeholder="Ada Obi&#10;Bola Ade"></textarea><span class="hint">Spell the name the way the student will type it. Capital letters do not matter.</span></label>
          <label class="field">Class (optional)<select name="cls"><option value="">Any class</option>${s.classes.map((c) => `<option>${esc(c)}</option>`).join('')}</select></label>
          <label class="field">Opens<input type="datetime-local" name="start" required value="${toLocalStr(st)}"></label>
          <label class="field">Closes<input type="datetime-local" name="end" required value="${toLocalStr(en)}"></label>
          <label class="field full">Note (optional)<input type="text" name="note" maxlength="200" placeholder="e.g. Was sick on exam day"></label></div>
          <div class="btnrow"><button class="btn" type="submit">Add make-up</button></div></form></section>
      <section class="panel"><h2>Make-ups for this exam</h2>${list.length ? `<div class="tablewrap"><table class="t"><thead><tr><th>Student</th><th>Class</th><th>Open from</th><th>Closes</th><th>Status</th><th class="num">Score</th><th></th></tr></thead><tbody>
        ${list.map((m) => `<tr><td><span class="name">${esc(m.name)}</span>${m.note ? `<small>${esc(m.note)}</small>` : ''}</td><td>${esc(m.class || 'Any')}</td><td>${esc(m.start_label)}</td><td>${esc(m.end_label)}</td><td>${stateChip[m.state] || ''}</td><td class="num">${m.score != null ? fmtN(m.score) + ' / ' + fmtN(m.total) : ''}</td><td><div class="actions-cell">${m.state === 'done' || m.state === 'taking' ? '' : `<button class="btn danger small" data-rm="${m.id}">Remove</button>`}</div></td></tr>`).join('')}</tbody></table></div>` : '<p class="empty-note">No make-ups yet.</p>'}</section>`;
    $('#muForm').addEventListener('submit', (e) => {
      e.preventDefault(); const f = new FormData(e.target);
      guard(async () => {
        const names = String(f.get('names')).split(/[\n,;]+/).map((x) => x.trim()).filter(Boolean);
        const r = await api(`/api/admin/exams/${exam.id}/makeups`, { method: 'POST', body: { names, cls: f.get('cls') || '', start: f.get('start'), end: f.get('end'), note: f.get('note') || '' } });
        toast(`${r.added} make-up${r.added > 1 ? 's' : ''} added`, 'ok'); route();
      }, $('button[type=submit]', e.target));
    });
    $$('[data-rm]', body).forEach((b) => b.onclick = () => guard(async () => { await api('/api/admin/makeups/' + b.dataset.rm, { method: 'DELETE' }); route(); }));
  }

  /* ---------- results ---------- */
  // Highest to lowest; students with the same percentage share a position (1, 2, 2, 4).
  function ranked(list) {
    const done = list.filter((r) => r.status !== 'in_progress').sort((a, b) => b.percent - a.percent || b.score - a.score || a.name.localeCompare(b.name));
    let last = null;
    done.forEach((r, i) => { r = Object.assign(r, { position: last && last.p === r.percent ? last.pos : i + 1 }); last = { p: r.percent, pos: r.position }; });
    return done.concat(list.filter((r) => r.status === 'in_progress').map((r) => Object.assign(r, { position: '' })));
  }

  async function tabResults(body, exam) {
    const data = await api(`/api/admin/exams/${exam.id}/results`);
    const s = A.settings || await loadSettings();
    let filter = '';
    const draw = () => {
      const rows = ranked(data.results.filter((r) => !filter || r.class === filter));
      const sm = data.summary;
      body.innerHTML = `
        <div class="sumbar">
          <div class="tile"><b>${sm.finished}</b><span>Finished</span></div><div class="tile"><b>${sm.in_progress}</b><span>Still writing</span></div>
          <div class="tile"><b>${sm.average}%</b><span>Average</span></div><div class="tile"><b>${sm.highest}%</b><span>Highest</span></div><div class="tile"><b>${sm.lowest}%</b><span>Lowest</span></div></div>
        <section class="panel">
          <div class="btnrow" style="margin-bottom:1rem">
            <label class="field" style="display:flex;align-items:center;gap:.5rem">Class <select id="clsF" style="width:auto;margin:0"><option value="">All classes</option>${s.classes.map((c) => `<option ${c === filter ? 'selected' : ''}>${esc(c)}</option>`).join('')}</select></label>
            <span style="flex:1"></span>
            <button class="btn ghost small" id="refB">Refresh</button>
            <button class="btn ghost small" id="regB" title="Use this after you change an answer in the questions">Re-mark after changing answers</button>
            <button class="btn soft small" id="pdfB">Save as PDF</button>
            <button class="btn soft small" id="docB">Save as Word</button>
            <button class="btn soft small" id="csvB">Excel (CSV)</button>
            <button class="btn small" id="prtB">Print result sheet</button></div>
          ${rows.length ? `<div class="tablewrap"><table class="t"><thead><tr><th class="num">Pos.</th><th>Student</th><th>Class</th><th class="num">Score</th><th class="num">%</th><th>Grade</th><th>Status</th><th class="num">Left page</th><th class="num">Minutes</th><th></th></tr></thead><tbody>
          ${rows.map((r) => `<tr><td class="num">${r.position || ''}</td><td><span class="name">${esc(r.name)}</span><small>${r.makeup ? 'Make-up · ' : ''}${esc(r.started)}</small></td><td>${esc(r.class)}</td><td class="num">${r.status === 'in_progress' ? '–' : fmtN(r.score) + ' / ' + fmtN(r.total)}${r.pending_manual ? '<small>needs marking</small>' : ''}</td><td class="num">${r.status === 'in_progress' ? '' : r.percent}</td><td>${r.status === 'in_progress' ? '' : gradeChip(r.grade)}</td><td>${attStatus(r.status)}</td><td class="num">${r.violations}</td><td class="num">${r.minutes == null ? '' : r.minutes}</td><td><div class="actions-cell"><button class="btn soft small" data-view="${r.id}">View</button></div></td></tr>`).join('')}</tbody></table></div>` : '<p class="empty-note">No results yet. They appear here as students start and finish.</p>'}
        </section>`;
      $('#clsF').onchange = (e) => { filter = e.target.value; draw(); };
      $('#refB').onclick = () => route();
      $('#csvB').onclick = () => { location.href = `/api/admin/exams/${exam.id}/results.csv?token=${encodeURIComponent(A.token)}`; };
      const dl = (ext) => { location.href = `/api/admin/exams/${exam.id}/results.${ext}?token=${encodeURIComponent(A.token)}&cls=${encodeURIComponent(filter)}`; };
      $('#pdfB').onclick = () => dl('pdf');
      $('#docB').onclick = () => dl('docx');
      $('#prtB').onclick = () => printSheet(exam, rows, filter);
      $('#regB').onclick = () => guard(async () => { const r = await api(`/api/admin/exams/${exam.id}/regrade`, { method: 'POST' }); toast(`Re-marked ${r.regraded} result${r.regraded === 1 ? '' : 's'}`, 'ok'); route(); });
      $$('[data-view]', body).forEach((b) => b.onclick = () => attemptModal(Number(b.dataset.view), () => route()));
    };
    draw();
  }

  async function attemptModal(id, refresh) {
    const d = await api('/api/admin/attempts/' + id).catch((e) => { toast(e.message, 'error'); return null; });
    if (!d) return;
    const a = d.attempt;
    const m = modal('', { wide: true });
    const draw = (d) => {
      const a = d.attempt;
      m.el.innerHTML = `<h2>${esc(a.name)}</h2>
        <p>${esc(a.class)} · ${esc(d.exam_title)} · ${attStatus(a.status)} ${gradeChip(a.grade)} <b>${fmtN(a.score)} / ${fmtN(a.total)}</b> (${a.percent}%)${a.pending_manual ? ' <span class="chip amber">needs marking</span>' : ''}</p>
        <div class="btnrow" style="margin:.4rem 0 1rem">
          ${a.status === 'in_progress' ? '<button class="btn small" id="subNow">Submit now</button>' : ''}
          ${a.locked ? '<button class="btn ghost small" id="unlock" title="Lets the student continue from a different computer">Unlock for another computer</button>' : ''}
          <button class="btn danger small" id="reset">Delete this attempt</button></div>
        <div class="qlist" style="margin-top:0">${d.items.map((it) => `<div class="qitem" style="box-shadow:none;border:1px solid var(--line)"><div class="n">${it.n}</div><div>
          <div class="qt">${esc(it.text)}</div>
          <div class="meta"><span class="chip grey">${TYPE_LABEL[it.type]}</span>
          ${it.answered ? '' : '<span class="chip grey">Not answered</span>'}
          ${it.is_correct === 1 ? '<span class="chip green">Correct</span>' : it.is_correct === 0 ? '<span class="chip red">Wrong</span>' : it.answered ? '<span class="chip amber">Needs marking</span>' : ''}</div>
          ${it.answered ? `<p style="margin:.5rem 0 0"><b>Student wrote:</b> ${esc(it.type === 'mcq' ? (LETTERS.indexOf(it.given) >= 0 ? it.given + '. ' + (it.options[LETTERS.indexOf(it.given)] || '') : it.given) : it.given)}</p>` : ''}
          ${it.correct ? `<p style="margin:.2rem 0 0;color:var(--ink-2)"><b>${it.type === 'theory' ? 'Marking guide' : 'Correct answer'}:</b> ${esc(it.type === 'mcq' ? it.correct + '. ' + (it.options[LETTERS.indexOf(it.correct)] || '') : it.correct)}</p>` : ''}</div>
          <div class="qa">${it.answered && (it.type === 'theory' || it.is_correct === null) ? `<label>Mark <input class="mark-in" type="number" min="0" max="${it.max}" step="0.5" value="${it.marks == null ? '' : it.marks}" data-q="${it.question_id}"> / ${fmtN(it.max)}</label>` : `<span class="muted">${it.marks == null ? '' : fmtN(it.marks) + ' / ' + fmtN(it.max)}</span>`}</div></div>`).join('')}</div>
        <h3 style="margin-top:1.2rem">Activity</h3><div class="ev">${d.events.map((e) => `<div>${esc(e.at)} · ${esc(({ started: 'Started the exam', resumed: 'Came back to the exam (page reloaded)', tab_hidden: 'Switched to another tab or app', window_blur: 'Clicked outside the exam window', fullscreen_exit: 'Left full screen' })[e.kind] || e.kind)}</div>`).join('')}</div>
        <div class="actions"><button class="btn" data-close>Close</button></div>`;
      $('[data-close]', m.el).onclick = () => { m.close(); refresh(); };
      $$('.mark-in', m.el).forEach((i) => i.onchange = () => { if (i.value === '') return; guard(async () => { await api(`/api/admin/attempts/${id}/marks`, { method: 'PUT', body: { question_id: Number(i.dataset.q), marks: Number(i.value) } }); toast('Mark saved', 'ok'); draw(await api('/api/admin/attempts/' + id)); }); });
      const sn = $('#subNow', m.el); if (sn) sn.onclick = () => guard(async () => { await api(`/api/admin/attempts/${id}/submit`, { method: 'POST' }); toast('Submitted', 'ok'); draw(await api('/api/admin/attempts/' + id)); });
      const ul = $('#unlock', m.el); if (ul) ul.onclick = () => guard(async () => { await api(`/api/admin/attempts/${id}/unlock`, { method: 'POST' }); toast('Unlocked. The student can continue on another computer.', 'ok'); draw(await api('/api/admin/attempts/' + id)); });
      $('#reset', m.el).onclick = async () => { if (await confirmBox('Delete this attempt?', 'The student\'s answers and score are removed and they can take the exam again (if it is still open).', 'Delete', true)) guard(async () => { await api('/api/admin/attempts/' + id, { method: 'DELETE' }); m.close(); toast('Deleted', 'ok'); refresh(); }); };
    };
    draw(d);
  }

  function printSheet(exam, rows, cls) {
    const s = A.settings || {};
    const w = window.open('', '_blank');
    if (!w) { toast('Please allow pop-ups to print.', 'error'); return; }
    const done = rows.filter((r) => r.status !== 'in_progress');
    const sorted = done;
    w.document.write(`<!doctype html><html><head><meta charset="utf-8"><title>${esc(exam.title)} results</title><style>
      body{font-family:Arial,Helvetica,sans-serif;color:#161a3d;margin:28px}
      .h{display:flex;align-items:center;gap:18px;border-bottom:3px solid #25398f;padding-bottom:12px;margin-bottom:16px}
      .h img{height:80px} h1{margin:0;font-size:24px;color:#25398f} h2{margin:4px 0 0;font-size:17px;font-weight:600} p{margin:3px 0;color:#4a5078;font-size:13px}
      table{width:100%;border-collapse:collapse;font-size:13px} th,td{border:1px solid #c9cfe6;padding:6px 8px;text-align:left} th{background:#e4e9fa} td.n{text-align:right}
      @media print{button{display:none}}</style></head><body>
      <div class="h"><img src="${esc(s.logo_url || '/api/logo')}"><div><h1>${esc(s.school_name || '')}</h1><h2>${esc(exam.title)} · result sheet</h2>
      <p>${esc(exam.exam_type)}${exam.subject ? ' · ' + esc(exam.subject) : ''}${cls ? ' · ' + esc(cls) : ''} · ${esc(exam.start_label)}</p></div></div>
      <table><thead><tr><th>Pos.</th><th>Name</th><th>Class</th><th>Score</th><th>Out of</th><th>%</th><th>Grade</th><th>Remark</th></tr></thead><tbody>
      ${sorted.map((r, i) => `<tr><td>${r.position}</td><td>${esc(r.name)}${r.makeup ? ' (make-up)' : ''}</td><td>${esc(r.class)}</td><td class="n">${fmtN(r.score)}</td><td class="n">${fmtN(r.total)}</td><td class="n">${r.percent}</td><td>${r.grade}</td><td>${r.pending_manual ? 'Marking not complete' : r.status === 'auto_submitted' ? 'Auto-submitted' : ''}</td></tr>`).join('')}
      </tbody></table><p style="margin-top:14px">Grades: A 70–100, B 60–69, C 50–59, D 45–49, E 40–44, F below 40.</p>
      <button onclick="window.print()" style="margin-top:14px;padding:10px 18px;font-size:15px">Print</button></body></html>`);
    w.document.close();
    setTimeout(() => { try { w.focus(); w.print(); } catch (e) { /* user can use the button */ } }, 600);
  }

  /* ============================================================ settings */
  async function pageSettings(main) {
    const s = await loadSettings();
    const ob = s.outbox;
    main.innerHTML = `
      <div class="pagehead"><div><h1>Settings</h1><p class="sub">School details, email, AI and your account.</p></div></div>

      <section class="panel"><h2>School</h2>
        <div class="grid2" style="align-items:start">
          <div><span style="font-weight:500;font-size:.92rem;color:var(--ink-2)">School logo</span>
            <div style="background:var(--mist);border-radius:14px;padding:1rem;margin:.4rem 0;display:grid;place-items:center"><img id="logoPrev" src="${esc(s.logo_url)}" alt="" style="max-height:130px"></div>
            <div class="btnrow"><label class="btn soft small" for="logoIn">Upload a new logo</label><input type="file" id="logoIn" accept="image/png,image/jpeg,image/webp" hidden>
            ${s.has_custom_logo ? '<button class="btn ghost small" id="logoReset">Use the original</button>' : ''}</div></div>
          <form id="schoolForm" class="stack">
            <label class="field">School name<input type="text" name="school_name" value="${esc(s.school_name)}" maxlength="80" required></label>
            <label class="field">Classes (separate with commas)<input type="text" name="classes" value="${esc(s.classes.join(', '))}"><span class="hint">These are the options students choose from.</span></label>
            <label class="field">Time zone<input type="text" name="timezone" value="${esc(s.timezone)}"><span class="hint">Exam times use this zone. Nigeria: Africa/Lagos</span></label>
            <div class="btnrow"><button class="btn" type="submit">Save school details</button></div></form></div></section>

      <section class="panel"><h2>Emailing answers to staff</h2>
        <p class="lead">Answers are sent from your own email account through its mail server. Messages are queued, so a slow mail server never slows a student down.</p>
        <form id="mailForm" class="stack">
          <fieldset class="box"><legend>When should emails be sent?</legend><div class="stack">
            <label class="check"><input type="radio" name="email_mode" value="each_answer" ${s.email_mode === 'each_answer' ? 'checked' : ''}><span>Every time a student answers a question<small>Shows correct or wrong live. A big exam can send thousands of emails; free Gmail allows about 500 a day, so use a school mail account for large groups.</small></span></label>
            <label class="check"><input type="radio" name="email_mode" value="on_submit" ${s.email_mode === 'on_submit' ? 'checked' : ''}><span>Once per student, when they finish<small>One email with every answer. Much lighter on the mail server.</small></span></label>
            <label class="check"><input type="radio" name="email_mode" value="off" ${s.email_mode === 'off' ? 'checked' : ''}><span>Do not send emails</span></label></div></fieldset>
          <label class="field">Staff emails that receive the answers<input type="text" name="notify_default" value="${esc(s.notify_default)}" placeholder="teacher@school.com, admin@school.com"><span class="hint">Separate with commas. You can set different emails for one exam in that exam's settings.</span></label>
          <label class="field">How to send<select name="mail_provider" id="mailProv">${[['brevo', 'Brevo (free, works on Render) - recommended'], ['resend', 'Resend (free, works on Render)'], ['smtp', 'Gmail / school mail server (SMTP)']].map(([v, l]) => `<option value="${v}" ${(s.mail_provider || 'smtp') === v ? 'selected' : ''}>${l}</option>`).join('')}</select><span class="hint">Free Render blocks normal SMTP email. Choose Brevo or Resend there. Use SMTP only on your own computer or a paid host.</span></label>
          <div class="grid2" id="apiBox">
            <label class="field">API key<input type="password" name="mail_api_key" autocomplete="new-password" placeholder="${s.has_mail_api_key ? 'Saved. Leave blank to keep it' : 'Paste your API key'}"></label>
            <label class="field">Sender email<input type="text" name="api_from" value="${esc(s.smtp_from)}" placeholder="you@gmail.com"><span class="hint">Brevo: the address you verified as a sender. Resend: leave blank to use its test sender (it can only email your own Resend sign-up address).</span></label></div>
          <div class="grid2" id="smtpBox">
            <label class="field">Mail server<input type="text" name="smtp_host" value="${esc(s.smtp_host)}" placeholder="smtp.gmail.com"></label>
            <label class="field">Port<input type="number" name="smtp_port" value="${s.smtp_port}"></label>
            <label class="field">Security<select name="smtp_security">${[['starttls', 'STARTTLS (port 587)'], ['ssl', 'SSL (port 465)'], ['none', 'None']].map(([v, l]) => `<option value="${v}" ${s.smtp_security === v ? 'selected' : ''}>${l}</option>`).join('')}</select></label>
            <label class="field">Sign-in email<input type="text" name="smtp_user" value="${esc(s.smtp_user)}" autocomplete="off" placeholder="you@gmail.com"></label>
            <label class="field">Password<input type="password" name="smtp_pass" autocomplete="new-password" placeholder="${s.has_smtp_pass ? 'Saved. Leave blank to keep it' : 'App password'}"><span class="hint">For Gmail use an App Password (Google Account → Security → 2-Step Verification → App passwords), not your normal password.</span></label>
            <label class="field">"From" address (optional)<input type="text" name="smtp_from" value="${esc(s.smtp_from)}" placeholder="Same as the sign-in email"></label></div>
          <div class="btnrow"><button class="btn" type="submit">Save email settings</button></div></form>
        <hr style="border:0;border-top:1px solid var(--line);margin:1.2rem 0">
        <div class="btnrow"><input type="email" id="testTo" placeholder="Send a test email to…" style="max-width:300px;margin:0" value="${esc((s.notify_default || '').split(',')[0].trim())}"><button class="btn soft" id="testMail">Send test email</button></div>
        <p class="lead" style="margin-top:.8rem">Queue: <b>${ob.pending}</b> waiting · <b>${ob.sent}</b> sent · <b>${ob.failed}</b> failed.${ob.last_error ? ` <span style="color:var(--red)">Last problem: ${esc(ob.last_error)}</span>` : ''}</p>
        <div class="btnrow">${ob.failed ? '<button class="btn ghost small" id="retryB">Try the failed ones again</button>' : ''}<button class="btn ghost small" id="clearB">Clear sent and failed</button></div></section>

      <section class="panel"><h2>AI for reading question papers</h2>
        <p class="lead">The AI reads uploaded Word, PDF, text and picture files and finds the questions. It needs a key from a free AI provider. Without one, a simpler built-in reader is used for typed files.</p>
        <form id="aiForm" class="stack"><div class="grid2">
          <label class="field">Provider<select name="ai_provider">${[['gemini', 'Google Gemini (reads pictures and scanned PDFs too)'], ['groq', 'Groq (typed files only)'], ['openai_compatible', 'Other (OpenAI-compatible)']].map(([v, l]) => `<option value="${v}" ${s.ai_provider === v ? 'selected' : ''}>${l}</option>`).join('')}</select></label>
          <label class="field">API key<input type="password" name="ai_key" autocomplete="new-password" placeholder="${s.has_ai_key ? 'Saved. Leave blank to keep it' : s.ai_key_from_env ? 'Using the key set on the server' : 'Paste your key here'}"><span class="hint">Gemini: aistudio.google.com → "Get API key". Groq: console.groq.com → API keys. Both have free plans, and limits can change.</span></label>
          <label class="field">Model name (optional)<input type="text" name="ai_model" value="${esc(s.ai_model)}" placeholder="${esc(s.ai_default_model || 'Leave blank for the default')}"><span class="hint">Change this only if the provider retires the default model.</span></label>
          <label class="field">Server address (only for "Other")<input type="text" name="ai_base_url" value="${esc(s.ai_base_url)}" placeholder="https://…/v1"></label></div>
          <div class="btnrow"><button class="btn" type="submit">Save AI settings</button><button class="btn soft" type="button" id="testAi">Test the AI</button></div></form></section>

      <section class="panel"><h2>Your account</h2>
        ${s.default_password ? '<div class="banner red"><b>You are using the default password.</b> Please change it.</div>' : ''}
        <form id="pwForm" class="stack"><div class="grid2">
          <label class="field">Username<input type="text" name="new_username" value="${esc(s.admin_user)}" autocomplete="username"></label>
          <label class="field">Current password<input type="password" name="current" autocomplete="current-password" required></label>
          <label class="field">New password (at least 6 characters)<input type="password" name="new_password" minlength="6" autocomplete="new-password" required></label></div>
          <div class="btnrow"><button class="btn" type="submit">Change password</button></div></form></section>`;

    const save = (form, extra) => (e) => {
      e.preventDefault();
      guard(async () => {
        const body = extra(new FormData(form));
        await api('/api/admin/settings', { method: 'PUT', body });
        toast('Saved', 'ok'); await loadSettings(); route();
      }, $('button[type=submit]', form));
    };
    $('#schoolForm').addEventListener('submit', save($('#schoolForm'), (f) => ({ school_name: f.get('school_name'), classes: String(f.get('classes')).split(','), timezone: f.get('timezone').trim() })));
    $('#mailForm').addEventListener('submit', save($('#mailForm'), (f) => ({ email_mode: f.get('email_mode'), notify_default: f.get('notify_default'), smtp_host: f.get('smtp_host'), smtp_port: Number(f.get('smtp_port')) || 587, smtp_security: f.get('smtp_security'), smtp_user: f.get('smtp_user'), smtp_pass: f.get('smtp_pass'), smtp_from: (f.get('mail_provider') === 'smtp' ? f.get('smtp_from') : f.get('api_from')), mail_provider: f.get('mail_provider'), mail_api_key: f.get('mail_api_key') })));
    const provSync = () => { const sm = $('#mailProv').value === 'smtp'; $('#smtpBox').hidden = !sm; $('#apiBox').hidden = sm; };
    $('#mailProv').addEventListener('change', provSync); provSync();
    $('#aiForm').addEventListener('submit', save($('#aiForm'), (f) => ({ ai_provider: f.get('ai_provider'), ai_key: f.get('ai_key'), ai_model: f.get('ai_model'), ai_base_url: f.get('ai_base_url') })));
    $('#pwForm').addEventListener('submit', (e) => {
      e.preventDefault(); const f = new FormData(e.target);
      guard(async () => {
        const r = await api('/api/admin/password', { method: 'POST', body: { current: f.get('current'), new_password: f.get('new_password'), new_username: f.get('new_username') } });
        A.token = r.token; store.set('fv_admin', r.token); toast('Password changed', 'ok'); route();
      }, $('button[type=submit]', e.target));
    });
    $('#testMail').onclick = (e) => guard(async () => { const r = await api('/api/admin/test-email', { method: 'POST', body: { to: $('#testTo').value } }); toast(r.message, 'ok'); }, e.target);
    $('#testAi').onclick = (e) => guard(async () => { const r = await api('/api/admin/test-ai', { method: 'POST' }); toast('AI works. ' + r.message, 'ok'); }, e.target);
    const rb = $('#retryB'); if (rb) rb.onclick = () => guard(async () => { await api('/api/admin/outbox/retry', { method: 'POST' }); route(); });
    $('#clearB').onclick = () => guard(async () => { await api('/api/admin/outbox/clear', { method: 'POST' }); route(); });
    $('#logoIn').onchange = (e) => { const f = e.target.files[0]; if (!f) return; guard(async () => { const fd = new FormData(); fd.append('file', f); await api('/api/admin/logo', { method: 'POST', form: fd }); toast('Logo updated', 'ok'); await loadSettings(); shell(); route(); }); };
    const lr = $('#logoReset'); if (lr) lr.onclick = () => guard(async () => { await api('/api/admin/logo', { method: 'DELETE' }); await loadSettings(); shell(); route(); });
  }

  /* ============================================================ boot */
  async function boot() {
    if (!A.token) { renderLogin(); return; }
    try { await loadSettings(); } catch (e) { return; }
    shell();
    route();
  }
  window.addEventListener('hashchange', route);
  boot();
})();
