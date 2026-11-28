/* Calculator widget: basic + scientific. No eval - uses its own small parser. */
(function (root) {
  'use strict';

  function evaluate(src, useDegrees) {
    const s = src.replace(/×/g, '*').replace(/÷/g, '/').replace(/−/g, '-').replace(/π/g, ' pi ').replace(/√/g, ' sqrt ');
    const tokens = [];
    const re = /\s*(\d+\.?\d*|\.\d+|[a-z]+|[-+*\/^()!%])/gy;
    let m, pos = 0;
    while (pos < s.length && (m = re.exec(s))) { tokens.push(m[1]); pos = re.lastIndex; }
    if (s.slice(pos).trim()) throw new Error('bad input');
    let i = 0;
    const peek = () => tokens[i];
    const take = () => tokens[i++];
    const isNum = (t) => t !== undefined && /^[\d.]/.test(t);
    const startsPrimary = (t) => t !== undefined && (isNum(t) || t === '(' || /^[a-z]/.test(t));
    const toRad = (x) => (useDegrees ? x * Math.PI / 180 : x);
    const fromRad = (x) => (useDegrees ? x * 180 / Math.PI : x);
    const clean = (v) => (Math.abs(v) < 1e-12 ? 0 : v);
    const fns = {
      sin: (x) => clean(Math.sin(toRad(x))), cos: (x) => clean(Math.cos(toRad(x))),
      tan: (x) => { const r = toRad(x); if (Math.abs(Math.cos(r)) < 1e-12) throw new Error('undefined'); return clean(Math.tan(r)); },
      asin: (x) => fromRad(Math.asin(x)), acos: (x) => fromRad(Math.acos(x)), atan: (x) => fromRad(Math.atan(x)),
      log: Math.log10, ln: Math.log, sqrt: Math.sqrt, cbrt: Math.cbrt, abs: Math.abs,
    };
    const consts = { pi: Math.PI, e: Math.E };
    const fact = (n) => {
      if (n < 0 || n !== Math.floor(n) || n > 170) throw new Error('bad factorial');
      let r = 1; for (let k = 2; k <= n; k++) r *= k; return r;
    };

    function expr() {
      let v = term();
      while (peek() === '+' || peek() === '-') v = take() === '+' ? v + term() : v - term();
      return v;
    }
    function term() {
      let v = unary();
      for (;;) {
        const t = peek();
        if (t === '*' || t === '/') { take(); const r = unary(); v = t === '*' ? v * r : v / r; }
        else if (startsPrimary(t)) v *= unary(); // implicit multiplication: 2(3), 2pi
        else break;
      }
      return v;
    }
    function unary() {
      if (peek() === '-') { take(); return -unary(); }
      if (peek() === '+') { take(); return unary(); }
      return power();
    }
    function power() {
      let b = postfix();
      if (peek() === '^') { take(); b = Math.pow(b, unary()); }
      return b;
    }
    function postfix() {
      let v = primary();
      while (peek() === '!' || peek() === '%') v = take() === '!' ? fact(v) : v / 100;
      return v;
    }
    function primary() {
      const t = take();
      if (t === undefined) throw new Error('incomplete');
      if (isNum(t)) return parseFloat(t);
      if (t === '(') { const v = expr(); if (peek() === ')') take(); return v; } // auto-close
      if (t in consts) return consts[t];
      if (t in fns) {
        let arg;
        if (peek() === '(') { take(); arg = expr(); if (peek() === ')') take(); } else arg = unary();
        return fns[t](arg);
      }
      throw new Error('bad input');
    }
    const out = expr();
    if (i < tokens.length) throw new Error('bad input');
    return out;
  }

  function format(n) {
    if (!isFinite(n)) throw new Error('math error');
    if (Number.isInteger(n) && Math.abs(n) < 1e15) return String(n);
    let s = Number(n.toPrecision(11)).toString();
    if (Math.abs(n) >= 1e15 || (Math.abs(n) < 1e-7 && n !== 0)) s = Number(n.toPrecision(8)).toExponential();
    return s;
  }

  function create(host, mode) {
    const sci = mode === 'scientific';
    const state = { expr: '', result: '', fresh: false, deg: true };
    host.classList.add('calc');
    host.setAttribute('tabindex', '0');
    host.setAttribute('aria-label', 'Calculator');
    const rows = [];
    if (sci) {
      rows.push([['deg', 'Deg', 'fn'], ['sin', 'sin', 'fn'], ['cos', 'cos', 'fn'], ['tan', 'tan', 'fn'], ['sqrt', '√', 'fn']]);
      rows.push([['log', 'log', 'fn'], ['ln', 'ln', 'fn'], ['pow', 'xʸ', 'fn'], ['sq', 'x²', 'fn'], ['fact', 'n!', 'fn']]);
      rows.push([['pi', 'π', 'fn'], ['open', '(', 'fn'], ['close', ')', 'fn'], ['inv', '1/x', 'fn'], ['pct', '%', 'fn']]);
    }
    rows.push([['clear', 'C', 'ctl'], ['back', '⌫', 'ctl'], ['pct2', '%', 'op'], ['÷', '÷', 'op']]);
    rows.push([['7', '7'], ['8', '8'], ['9', '9'], ['×', '×', 'op']]);
    rows.push([['4', '4'], ['5', '5'], ['6', '6'], ['−', '−', 'op']]);
    rows.push([['1', '1'], ['2', '2'], ['3', '3'], ['+', '+', 'op']]);
    rows.push([['neg', '±'], ['0', '0'], ['.', '.'], ['=', '=', 'eq']]);

    host.innerHTML = '<div class="calc-screen"><div class="calc-expr" aria-live="off"></div><div class="calc-res" aria-live="polite">0</div></div>' +
      '<div class="calc-keys' + (sci ? ' sci' : '') + '"></div>';
    const keys = host.querySelector('.calc-keys');
    const exprEl = host.querySelector('.calc-expr');
    const resEl = host.querySelector('.calc-res');
    rows.forEach((r) => r.forEach(([id, label, cls]) => {
      const b = document.createElement('button');
      b.type = 'button'; b.dataset.k = id; b.textContent = label; b.className = 'ck ' + (cls || 'num');
      if (!sci && id === 'pct2') b.dataset.k = 'pct';
      if (sci && id === 'pct2') b.dataset.k = 'pct';
      if (id === 'deg') b.classList.add('deg');
      keys.appendChild(b);
    }));

    function draw() {
      exprEl.textContent = state.expr.replace(/\*/g, '×').replace(/\//g, '÷') || ' ';
      resEl.textContent = state.result || (state.expr ? '' : '0');
      const d = keys.querySelector('.deg'); if (d) d.textContent = state.deg ? 'Deg' : 'Rad';
    }
    function push(t) {
      if (state.fresh) {
        if (/^[+\-×÷*\/^]|^!$|^%$/.test(t) && state.result && state.result !== 'Error') state.expr = state.result;
        else if (!/^[+\-×÷*\/^!%]/.test(t)) state.expr = '';
        state.fresh = false; state.result = '';
      }
      state.expr += t; state.result = ''; draw();
    }
    function equals() {
      if (!state.expr) return;
      try { state.result = format(evaluate(state.expr, state.deg)); }
      catch (e) { state.result = 'Error'; }
      state.fresh = true; draw();
    }
    function press(k) {
      if (/^\d$/.test(k)) return push(k);
      switch (k) {
        case '.': {
          const last = state.expr.split(/[^0-9.]/).pop();
          if (last.includes('.') && !state.fresh) return;
          return push('.');
        }
        case '+': case '−': case '×': case '÷': return push(k);
        case '=': return equals();
        case 'clear': state.expr = ''; state.result = ''; state.fresh = false; return draw();
        case 'back':
          if (state.fresh) { state.expr = ''; state.result = ''; state.fresh = false; return draw(); }
          state.expr = state.expr.replace(/(sqrt\(|sin\(|cos\(|tan\(|log\(|ln\(|.)$/, ''); state.result = ''; return draw();
        case 'neg': {
          if (state.fresh && state.result && state.result !== 'Error') { state.expr = '-(' + state.result + ')'; state.fresh = false; state.result = ''; return draw(); }
          const m = state.expr.match(/(\d+\.?\d*|\.\d+)$/);
          if (m) { state.expr = state.expr.slice(0, m.index) + '(-' + m[0]; return draw(); }
          return push('-');
        }
        case 'pct': return push('%');
        case 'sin': case 'cos': case 'tan': case 'log': case 'ln': return push(k + '(');
        case 'sqrt': return push('√(');
        case 'sq': return push('^2');
        case 'pow': return push('^');
        case 'fact': return push('!');
        case 'inv': return push('1÷(');
        case 'pi': return push('π');
        case 'open': return push('(');
        case 'close': return push(')');
        case 'deg': state.deg = !state.deg; return draw();
      }
    }
    keys.addEventListener('click', (e) => { const b = e.target.closest('button'); if (b) press(b.dataset.k); });
    host.addEventListener('keydown', (e) => {
      const k = e.key;
      if (/^[0-9]$/.test(k) || k === '.') press(k);
      else if (k === '+') press('+'); else if (k === '-') press('−');
      else if (k === '*' || k === 'x') press('×'); else if (k === '/') press('÷');
      else if (k === '(' ) press('open'); else if (k === ')') press('close'); else if (k === '^') press('pow');
      else if (k === '%') press('pct');
      else if (k === 'Enter' || k === '=') press('=');
      else if (k === 'Backspace') press('back');
      else if (k === 'Escape' || k === 'Delete') press('clear');
      else return;
      e.preventDefault();
    });
    draw();
    return { press, state };
  }

  const api = { create, evaluate, format };
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
  else root.FVCalc = api;
})(typeof window !== 'undefined' ? window : globalThis);
