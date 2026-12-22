/**
 * Stock DB — portfolio.js
 * The /portfolio page: the holdings, kept in this browser's localStorage, weighed by their amounts and set beside the
 * alternatives of GET /api/portfolio (which is sent the tickers only). Exposes window.Portfolio.
 */
(function () {
  'use strict';

  var KEY = 'stockdb.portfolio';
  var UNKNOWN = 'Not in the database';

  function valid(h) {
    return !!h && typeof h.ticker === 'string' && /^[A-Z0-9][A-Z0-9.\-]{0,14}$/.test(h.ticker)
      && typeof h.amount === 'number' && isFinite(h.amount) && h.amount > 0;
  }
  function list() {
    try {
      var stored = JSON.parse(localStorage.getItem(KEY));
      return Array.isArray(stored) ? stored.filter(valid) : [];
    } catch (e) { return []; }
  }
  function save(holdings) { try { localStorage.setItem(KEY, JSON.stringify(holdings)); } catch (e) { /* storage unavailable */ } }

  /** Add a holding, or change the amount of one held. False when the ticker or the amount can't be read. */
  function add(ticker, amount) {
    var text = String(amount).replace(/[,\s$%]/g, '');
    var h = { ticker: String(ticker).trim().toUpperCase(), amount: text === '' ? NaN : Number(text) };
    if (!valid(h)) return false;
    var holdings = list(), at = holdings.findIndex(function (x) { return x.ticker === h.ticker; });
    if (at === -1) holdings.push(h); else holdings[at] = h;
    save(holdings);
    return true;
  }
  function remove(ticker) { save(list().filter(function (h) { return h.ticker !== ticker; })); }

  function weights() {
    var holdings = list(), out = {};
    var total = holdings.reduce(function (sum, h) { return sum + h.amount; }, 0);
    holdings.forEach(function (h) { out[h.ticker] = h.amount / total; });
    return out;
  }

  /** [[sector, weight], ...], the largest first; what the database lacks under its own name, last. */
  function sectors(rows) {
    var w = weights(), sums = {};
    rows.forEach(function (r) {
      var name = !r.known ? UNKNOWN : (r.sector || 'No sector');
      sums[name] = (sums[name] || 0) + (w[r.ticker] || 0);
    });
    return Object.keys(sums).map(function (name) { return [name, sums[name]]; }).sort(function (a, b) {
      return (a[0] === UNKNOWN) - (b[0] === UNKNOWN) || b[1] - a[1];
    });
  }

  function esc(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  }
  function num(v, digits) { return v == null ? '—' : Number(v).toLocaleString('en-US', { minimumFractionDigits: digits, maximumFractionDigits: digits }); }
  function pct(v) { return v == null ? '—' : (v * 100).toFixed(1) + '%'; }
  function upside(v) {
    return v == null ? '—' : '<span class="' + (v >= 0 ? 'up' : 'down') + '">' + (v > 0 ? '+' : '') + pct(v) + '</span>';
  }
  function link(ticker, name) {
    return '<a class="mono" href="/stocks/' + encodeURIComponent(ticker) + '" title="' + esc(name) + '">' + esc(ticker) + '</a>';
  }

  function alternatives(r) {
    if (!r.alternatives.length) return '<span class="text-muted">' + esc(r.note) + '</span>';
    return r.alternatives.map(function (a) {
      return '<div>' + link(a.ticker, a.company_name) + ' <span class="text-muted">' + esc(a.industry || a.company_name)
        + '</span> · quality ' + num(a.quality, 0) + ' · ' + upside(a.upside) + '</div>';
    }).join('');
  }
  function table(rows) {
    var w = weights();
    return '<div class="table-wrap"><table class="data-table"><thead><tr><th>Holding</th><th class="num">Weight</th>'
      + '<th class="num">Price</th><th class="num">Fair value</th><th class="num">Upside</th><th class="num">Quality</th>'
      + '<th>Better placed in its group</th><th></th></tr></thead><tbody>'
      + rows.map(function (r) {
        var signs = r.severe_signs || [];
        return '<tr><td class="row-label">' + (r.known ? link(r.data_ticker || r.ticker, r.company_name) : esc(r.ticker))
          + (r.known ? '<div class="text-muted text-sm">' + esc(r.company_name) + '</div>' : '')
          + (signs.length ? '<div class="down text-sm" title="' + esc(signs.join('; ')) + '">' + signs.length
            + ' severe warning sign' + (signs.length > 1 ? 's' : '') + '</div>' : '')
          + '</td><td class="num">' + pct(w[r.ticker]) + '</td><td class="num">' + num(r.price, 2)
          + '</td><td class="num">' + num(r.fair_value, 2) + '</td><td class="num">' + upside(r.upside)
          + '</td><td class="num">' + num(r.quality, 0) + '</td><td>' + alternatives(r)
          + '</td><td><button class="btn btn-sm" type="button" data-remove="' + esc(r.ticker) + '" aria-label="Remove '
          + esc(r.ticker) + '">✕</button></td></tr>';
      }).join('') + '</tbody></table></div>';
  }

  window.Portfolio = { list: list, add: add, remove: remove, weights: weights, sectors: sectors, table: table };

  var form = document.getElementById('portfolio-form');
  if (!form) return;
  var out = document.getElementById('portfolio-table'), split = document.getElementById('portfolio-sectors');
  var error = document.getElementById('portfolio-error');
  var tickerBox = document.getElementById('portfolio-ticker'), amountBox = document.getElementById('portfolio-amount');
  var latest = 0; // the newest draw: an older answer that lands after it is dropped

  function draw() {
    var turn = ++latest, holdings = list();
    if (!holdings.length) {
      split.innerHTML = '';
      out.innerHTML = '<div class="empty-state">No holdings yet. Add a ticker and an amount above; stocks and funds '
        + 'outside the database can be added too, so the weights are right.</div>';
      return;
    }
    fetch('/api/portfolio?tickers=' + encodeURIComponent(holdings.map(function (h) { return h.ticker; }).join(',')))
      .then(function (resp) { if (!resp.ok) throw new Error(resp.status); return resp.json(); })
      .then(function (body) {
        if (turn !== latest) return;
        out.innerHTML = table(body.holdings);
        split.innerHTML = '<h2 class="section-heading mt-4">Weight by sector</h2><div class="chip-row">'
          + sectors(body.holdings).map(function (s) {
            return '<span class="pill verdict-none">' + esc(s[0]) + ' ' + pct(s[1]) + '</span>';
          }).join('') + '</div>';
      })
      .catch(function () {
        if (turn !== latest) return;
        split.innerHTML = '';
        out.innerHTML = '<div class="empty-state">Could not load the comparison. Your holdings are kept; reload the page to try again.</div>';
      });
  }

  form.addEventListener('submit', function (evt) {
    evt.preventDefault();
    if (!add(tickerBox.value, amountBox.value)) {
      error.textContent = 'Give a ticker and an amount above 0.';
      return;
    }
    error.textContent = '';
    form.reset();
    tickerBox.focus();
    draw();
  });
  out.addEventListener('click', function (evt) {
    var button = evt.target.closest('[data-remove]');
    if (button) { remove(button.dataset.remove); draw(); }
  });
  draw();
})();
