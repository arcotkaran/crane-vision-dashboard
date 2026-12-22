/* Snapshot page: works out the chosen view with SnapCalc.view() (the JavaScript
   copy of ops.view()) and draws it the way overview.py draws it on the dashboard.
   Text from the data is always escaped before it goes into the page. */
(function () {
  'use strict';
  var S = window.SNAPSHOT, C = window.SnapCalc, U = S.ui;
  var D = C.decode(S.raw);
  var CONFIG = { displayModeBar: false, responsive: true };
  var state = { crane: 'all', period: S.default_period, from: '', to: '', gran: 'weekly' };
  var lastView = null, pending = [], timer = null;

  function $(id) { return document.getElementById(id); }
  function esc(v) {
    return String(v === null || v === undefined ? '' : v).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  }
  function n_(v) {
    return v === null || v === undefined ? '–' : String(Math.trunc(v)).replace(/\B(?=(\d{3})+(?!\d))/g, ',');
  }
  function p_(v) { return v === null || v === undefined ? '–' : C.pyFixed(v, 1) + '%'; }
  function day(isoStr, f) { return C.fmt(C.dayOf(isoStr), f); }
  function clone(o) { return JSON.parse(JSON.stringify(o)); }
  function craneLabel(c) { return S.raw.consts.SHORT[c] + ' (' + c + ')'; }

  // ------------------------------------------------------------ figures ---
  function layout(height, extra) {
    var l = clone(S.base_layout);
    l.height = height || 300;
    l.title = Object.assign(l.title || {}, { text: '' });
    return merge(l, extra || {});
  }
  function merge(a, b) {
    Object.keys(b).forEach(function (k) {
      if (b[k] && typeof b[k] === 'object' && !Array.isArray(b[k]) && a[k] && typeof a[k] === 'object') merge(a[k], b[k]);
      else a[k] = b[k];
    });
    return a;
  }
  function emptyFig() { return { data: [], layout: layout(300, { annotations: [clone(S.empty_note)] }) }; }
  function helpTip(key) {
    var h = S.help[key] || [];
    return '<span class="help" tabindex="0" role="button" aria-label="What does this show?">ⓘ</span>' +
      '<div class="help-pop" role="tooltip">' + h.map(function (x) {
        return '<div><b>' + esc(x[0]) + ': </b>' + esc(x[1]) + '</div>';
      }).join('') + '</div>';
  }
  function chart(title, key, fig) {
    pending.push(fig);
    return '<div class="chart"><div class="chart-head"><span class="chart-title">' + esc(title) + '</span>' +
      helpTip(key) + '</div><div class="snap-graph" data-pending="' + (pending.length - 1) + '"></div></div>';
  }
  function fill(id, markup) {
    var el = $(id);
    el.querySelectorAll('.js-plotly-plot').forEach(function (p) { Plotly.purge(p); });
    el.innerHTML = markup;
    el.querySelectorAll('.snap-graph').forEach(function (g) {
      var f = pending[Number(g.getAttribute('data-pending'))];
      Plotly.newPlot(g, f.data, Object.assign({}, f.layout, { template: S.template }), CONFIG);
    });
  }
  function table(head, rows, wrapCls) {
    return '<div class="' + (wrapCls || 'table-wrap') + '"><table class="daily-table"><thead><tr>' +
      head.map(function (h) { return '<th>' + esc(h) + '</th>'; }).join('') + '</tr></thead><tbody>' +
      rows.join('') + '</tbody></table></div>';
  }
  function td(v, cls) { return '<td' + (cls ? ' class="' + cls + '"' : '') + '>' + v + '</td>'; }

  // ----------------------------------------------------------- sections ---
  function kpiTiles(k) {
    return U.kpi_defs.map(function (def) {
      var key = def[0], label = def[1], kind = def[2], hb = def[3], helpKey = def[4];
      var v = k.cur[key], pv = k.prev ? k.prev[key] : null, delta;
      if (pv !== null && pv !== undefined && v !== null) {
        var d, txt, cls, word;
        if (kind === 'p') {
          d = v - pv;
          txt = (d >= 0 ? '▲' : '▼') + C.pyFixed(Math.abs(d), 1) + ' pts vs previous (' + p_(pv) + ')';
        } else {
          d = pv ? (v - pv) / pv * 100 : 0;
          txt = (d >= 0 ? '▲' : '▼') + C.pyFixed(Math.abs(d), 0) + '% vs previous (' + n_(pv) + ')';
        }
        if (hb === null) { cls = 'neutral'; word = d > 0 ? 'MORE' : d < 0 ? 'FEWER' : 'SAME'; }
        else if (Math.abs(d) < 0.5) { cls = 'neutral'; word = 'STABLE'; }
        else { var worse = (d > 0) !== Boolean(hb); cls = worse ? 'bad' : 'good'; word = worse ? 'WORSE' : 'BETTER'; }
        delta = '<div class="kpi-delta-row"><span class="badge ' + cls + '">' + word + '</span><span class="kpi-change"> ' +
                esc(txt) + '</span></div>';
      } else {
        delta = '<div class="kpi-delta-row"><span class="badge neutral">nothing earlier to compare — pick a shorter period</span></div>';
      }
      return '<div class="kpi-tile"><div class="kpi-label-row"><span class="kpi-label-group"><span class="kpi-label">' +
        esc(label) + '</span>' + helpTip(helpKey) + '</span><span class="kpi-hint">' + (hb === null ? '' : 'lower is better') +
        '</span></div><div><span class="kpi-value">' + (kind === 'p' ? p_(v) : n_(v)) + '</span></div>' + delta + '</div>';
    }).join('');
  }

  function recCards(recs) {
    return recs.map(function (r) {
      var cls = U.priority_cls[r.priority];
      return '<div class="action-card ' + cls + '"><div class="action-head"><span class="action-title">' + esc(r.scope) +
        '</span><span class="badge ' + cls + '">' + esc(r.priority) + '</span></div><div class="action-headline">' +
        esc(r.title) + '</div>' + (r.evidence.length ? '<ul class="action-evidence">' + r.evidence.map(function (e) {
          return '<li>' + esc(e) + '</li>';
        }).join('') + '</ul>' : '') + '<div class="action-do"><strong>→ Do this: </strong>' + esc(r.action) + '</div></div>';
    }).join('');
  }

  function when(ts) { return ts ? esc(day(ts.slice(0, 10), '%d %b %Y') + ' ' + ts.slice(11, 16)) : '–'; }
  function verCell(st) {
    if (st.version === null) return 'report days without job detail';
    return esc('v' + st.version) + (st.now ? '<span class="badge good"> now</span>' : '');
  }
  function measures(r) {
    return td(n_(r.jobs)) + td(n_(r.places)) + td(n_(r.reseats)) +
      td(r.flag ? '<span class="badge bad">' + p_(r.reseat_pct) + '</span>' : p_(r.reseat_pct)) +
      td(n_(r.other_faults)) + td(p_(r.other_fault_pct));
  }
  function vsTable(head, rows) {
    return table(head, rows).replace('class="daily-table"', 'class="daily-table vs-table"');
  }

  function staleCell(rows) {
    if (!rows.length) return 'none';
    var count = function (k) { return rows.filter(function (r) { return r.ended === k; }).length; };
    var failed = count('restart did not fix it');
    return rows.length + ' (' + count('fixed by automatic restart') + ' auto-fixed, ' + count('service stop') +
      ' service stop' + (failed ? ', ' + failed + ' restart did not fix it' : '') + ')';
  }
  function dur(m) {
    if (m < 1) return '<1 min';
    return m < 90 ? C.pyFixed(m, 0) + ' min' : C.pyFixed(m / 60, 1) + ' h';
  }
  function staleTime(rows) {
    if (!rows.length) return '–';
    var total = 0.0, longest = 0;
    rows.forEach(function (r) { total += r.minutes || 0; longest = Math.max(longest, r.minutes || 0); });
    return rows.length === 1 ? dur(total) : dur(total) + ' total · longest ' + dur(longest);
  }
  function staleHead(html) {           // the column headers explain themselves on hover
    Object.keys(U.stale_help).forEach(function (h) {
      html = html.replace('<th>' + h + '</th>', '<th title="' + esc(U.stale_help[h]) + '">' + h + '</th>');
    });
    return html;
  }

  function craneTable(v) {
    var rows = [];
    v.cranes.forEach(function (r) {
      var sts = r.stretches, one = sts.length === 1 ? sts[0] : null;
      var stale = v.stale.filter(function (x) { return x.crane === r.crane; });
      rows.push('<tr' + (rows.length ? ' class="crane-first"' : '') + '>' + td(esc(craneLabel(r.crane)), 'score-kpi') +
        td(one ? verCell(one) : '', 'mono') + td(one ? when(one.start) : '') + td(one ? when(one.end) : '') +
        measures(r) + td(staleCell(stale)) + td(staleTime(stale)) +
        td(r.top_cause ? esc(r.top_cause + ' (' + r.top_n + ')') : '–') + '</tr>');
      if (sts.length > 1) {
        sts.forEach(function (st) {
          rows.push('<tr class="sub-row">' + td('') + td(verCell(st), 'mono') + td(when(st.start)) + td(when(st.end)) +
            measures(st) + td(st.version ? staleCell(stale.filter(function (x) { return x.version === st.version; })) : '') +
            td(st.version ? staleTime(stale.filter(function (x) { return x.version === st.version; })) : '') +
            td('') + '</tr>');
        });
      }
    });
    var now = v.cranes.filter(function (r) { return r.running; }).map(function (r) {
      return S.raw.consts.SHORT[r.crane] + ' v' + r.running;
    }).join(' · ');
    return '<div class="muted-note">For the selected period. When a crane ran more than one software version in it, ' +
      "the rows under it split its numbers by version ('now' = the version it still runs; 'report days without job detail' = " +
      'days the legacy report only has totals for; report days count as v' + esc(S.sheet_version) + ').' + (now ? esc(' Running now: ' + now + '.') : '') + '</div>' +
      staleHead(vsTable(['Crane', 'Version', 'From', 'To', 'Jobs', 'Places', 'Reseats', 'Reseat %', 'Other faults',
               'Other fault %', 'Stale cameras', 'Time stale', 'Biggest other fault'], rows));
  }

  // ------------------------------------------------- software decision ---

  function upgradeVerdict(u) {
    if (u.short) return '<span class="badge neutral">too early — under ' + U.min_days + ' days</span>';
    if (u.winner === u['new']) return '<span class="badge good">' + esc('v' + u['new'] + ' better') + '</span>';
    if (u.winner === u.old) return '<span class="badge bad">' + esc('v' + u['new'] + ' worse') + '</span>';
    return '<span class="badge neutral">no clear difference</span>';
  }

  function upgradesTable(ups) {
    var arrow = function (b, a) {
      return b === null || a === null ? '–' : esc(C.pyFixed(b, 1) + '% → ' + C.pyFixed(a, 1) + '%');
    };
    var rows = ups.map(function (u) {
      var c = {};
      u.criteria.forEach(function (x) { c[x.key] = x; });
      var rs = c.reseats, cp = c.completion;
      return '<tr>' + td(esc(craneLabel(u.crane)), 'score-kpi') + td(esc('v' + u.old + ' → v' + u['new']), 'mono') +
        td(esc(day(u.at.slice(0, 10), '%d %b %Y'))) + td(n_(cp.b[1]) + ' / ' + n_(cp.a[1])) +
        td(arrow(rs.before, rs.after)) +
        td(arrow(cp.before === null ? null : 100 - cp.before, cp.after === null ? null : 100 - cp.after)) +
        td(upgradeVerdict(u)) + '</tr>';
    });
    return vsTable(['Crane', 'Upgrade', 'On', 'Jobs before / after', 'Reseat %', 'Other fault %', 'Verdict'], rows);
  }

  function decision(v) {
    var vv = v.versions;
    if (!vv.upgrades.length) return '<div class="muted-note">No crane changed software version in this period.</div>';
    return upgradesTable(vv.upgrades) + '<div class="muted-note">Same crane, before and after. A version only counts ' +
      'as better or worse when the crane itself changed and by more than the other cranes did over the same weeks. ' +
      'Upgrades with under ' + U.min_days + ' days on either side are not judged yet.</div>';
  }

  // ---------------------------------------------------------- glance view ---
  function upgradeState(u) {
    if (!u.short) return u.winner === u['new'] ? 'better' : u.winner === u.old ? 'worse' : 'same';
    return u.score > 0 ? 'early better' : u.score < 0 ? 'early worse' : 'early same';
  }

  function daysToConfirm(u, end) {
    var ms = function (ts) { return Date.parse(ts.replace(' ', 'T') + 'Z'); };
    var rs = u.criteria.filter(function (c) { return c.key === 'reseats'; })[0];
    var days = (ms(end) - ms(u.at)) / 86400000, more = Math.max(U.min_days - days, 0);
    if (rs.before !== null && rs.after !== null && days > 0 && rs.a[1]) {
      var p1 = rs.b[0] / rs.b[1], p2 = rs.a[0] / rs.a[1];
      if (p1 !== p2) {
        var k = 1.96 + 0.84;
        var need = k * k * (p1 * (1 - p1) + p2 * (1 - p2)) / ((p1 - p2) * (p1 - p2));
        more = Math.max(more, (need - rs.a[1]) / (rs.a[1] / days));
      }
    }
    return more;
  }

  function verdictBanner(v) {
    var vv = v.versions, running = {}, on = {}, SHORT = S.raw.consts.SHORT, order = vv.all;
    v.cranes.forEach(function (r) { if (r.running) running[r.crane] = r.running; });
    var cs = Object.keys(running);
    if (!cs.length) return '<div class="muted-note">No software version information in this period.</div>';
    cs.forEach(function (c) { (on[running[c]] = on[running[c]] || []).push(SHORT[c]); });
    var vers = Object.keys(on), target = vers[0];
    vers.forEach(function (ver) {
      if (on[ver].length > on[target].length ||
          (on[ver].length === on[target].length && order.indexOf(ver) > order.indexOf(target))) target = ver;
    });
    var head = vers.length === 1 ? (v.cranes.length > 1 ? 'All cranes run v' + target : on[target][0] + ' runs v' + target)
      : 'Cranes run different versions: ' + vers.slice().sort(function (a, b) { return order.indexOf(b) - order.indexOf(a); })
          .map(function (ver) { return 'v' + ver + ' on ' + on[ver].join(', '); }).join('; ');
    var lines = [], cls = 'neutral', ends = {};
    v.cranes.forEach(function (r) { r.stretches.forEach(function (st) { if (st.start) ends[r.crane + '|' + st.start] = st.end; }); });
    var ups = vv.upgrades.filter(function (u) { return u['new'] === target && running[u.crane] === target; });
    if (ups.length) {
      var fin = vv.final;
      if (fin.best) lines.push(fin.title + '. ' + fin.confidence + '.');
      // upgrades under the minimum days are only read when there is nothing better to go on
      var base = ups.filter(function (u) { return !u.short; });
      if (!base.length) base = ups;
      var old = base.every(function (u) { return u.old === base[0].old; }) ? 'v' + base[0].old : 'the version it replaced';
      var states = base.map(upgradeState);
      var good = states.filter(function (s) { return /better$/.test(s); }).length;
      var bad = states.filter(function (s) { return /worse$/.test(s); }).length;
      var word = good > bad ? 'better than' : bad > good ? 'worse than' : 'about the same as';
      cls = good > bad ? 'good' : bad > good ? 'bad' : 'neutral';
      var k = Math.max(good, bad), where = k > 0 && base.length > 1 ? ' on ' + k + ' of ' + base.length + ' cranes judged' : '';
      var rs = base.map(function (u) { return u.criteria.filter(function (c) { return c.key === 'reseats'; })[0]; })
        .filter(function (c) { return c.before !== null && c.after !== null; });
      var sum = function (key) { return rs.reduce(function (a, c) { return a + c[key]; }, 0); };
      var avg = rs.length ? ' Reseats ' + C.pyFixed(sum('before') / rs.length, 1) + '% → ' +
        C.pyFixed(sum('after') / rs.length, 1) + '%' + (rs.length > 1 ? ' on average' : '') + '.' : '';
      var early = states.some(function (s) { return /^early/.test(s); });
      lines.push((early ? 'Early readings: ' : '') + 'v' + target + ' is ' + word + ' ' + old + where + '.' + avg);
      ups.filter(function (u) { return u.short; }).forEach(function (u) {
        var more = Math.max(1, Math.ceil(daysToConfirm(u, ends[u.crane + '|' + u.at] || u.at)));
        lines.push(SHORT[u.crane] + ' is too early to judge: its reseat change needs about ' + more + ' more day' +
                   (more !== 1 ? 's' : '') + ' of data at the current pace.');
      });
    }
    if (vers.length > 1) {
      lines.push('Goal: one stable version on all cranes — v' + target + ' is on ' + on[target].length + ' of ' + cs.length + '.');
    }
    return '<div class="action-card decision-card ' + cls + '"><div class="action-headline decision-title">' + esc(head) +
      '</div>' + lines.map(function (t) { return '<div class="early-signs">' + esc(t) + '</div>'; }).join('') + '</div>';
  }



  function versionsGlance(v) {
    var vv = v.versions;
    if (!vv.scorecard.length) return '<div class="muted-note">No software version information in this period.</div>';
    var rows = vv.scorecard.map(function (r) {
      var on = v.cranes.filter(function (c) { return c.running === r.version; })
        .map(function (c) { return S.raw.consts.SHORT[c.crane]; });
      return '<tr>' + td(esc('v' + r.version), 'score-kpi') +
        td(on.length ? esc(on.length + ' crane' + (on.length !== 1 ? 's' : '') + ' (' + on.join(', ') + ')') : 'none now') +
        td(esc(day(r.start.slice(0, 10), '%d %b %Y'))) + td(n_(r.jobs)) + td(p_(r.reseats)) + td(p_(r.other_fault_pct)) +
        td(staleCell(v.stale.filter(function (x) { return x.version === r.version; }))) +
        td(staleTime(v.stale.filter(function (x) { return x.version === r.version; }))) + '</tr>';
    });
    return staleHead(vsTable(['Version', 'Running now on', 'Since', 'Jobs', 'Reseat %', 'Other fault %',
                              'Stale cameras', 'Time stale'], rows)) +
      '<div class="muted-note">Rates are for the selected period and mix cranes — a version that ran on a good crane ' +
      'looks better here. How each crane did before and after its upgrade is under \'More detail\'.</div>';
  }

  function faultsGlance(v) {
    var tot = v.summary_total, vers = v.versions.scorecard;
    var cols = [['This period', tot, tot.places, tot.jobs]].concat(vers.map(function (r) {
      return ['v' + r.version, r.counts, r.places, r.jobs];
    }));
    if (vers.length === 1) cols = cols.slice(0, 1);      // one version: its column would repeat the period's
    var rows = [];
    U.fault_rows.forEach(function (fr) {
      var key = fr[0], label = fr[1], of = fr[2];
      if (!cols.some(function (c) { return c[1][key]; })) return;
      var cells = cols.map(function (c) {
        var n = c[1][key] || 0, base = of === 'places' ? c[2] : c[3];
        return td(base ? esc(C.pyFixed(n / base * 100, 1) + '% (' + n_(n) + ')') : '–');
      }).join('');
      rows.push('<tr' + (key === 'other_faults' ? ' class="total-row"' : '') + '>' +
                '<td' + (label.charAt(0) === '·' ? '' : ' class="score-kpi"') + ' title="' +
                esc(U.fault_help[key] || '') + '">' + esc(label) + '</td>' + cells + '</tr>');
    });
    return vsTable(['Fault'].concat(cols.map(function (c) { return c[0]; })), rows) +
      '<div class="muted-note">Hover a fault for what it means. Reseats are a % of places; the other faults a % of jobs. \'No reason given\' = the job ' +
      'failed without the software saying why — a version that reports its faults clearly keeps this low. ' +
      'Days from the legacy report (before the crane logs) count as v' + esc(S.sheet_version) + '.</div>';
  }

  function upgradeMarks(v) {
    var marks = {}, keys = [];
    v.versions.upgrades.forEach(function (u) {
      var key = u.at.slice(0, 10) + '\u0000' + u['new'];
      if (!marks[key]) { marks[key] = []; keys.push(key); }
      marks[key].push(S.raw.consts.SHORT[u.crane]);
    });
    return keys.sort().map(function (k) {
      var p = k.split('\u0000');
      return [p[0], marks[k].join(', ') + ' → v' + p[1]];
    });
  }

  function trendGlance(v) {
    var rows = v.trend.fleet;
    var title = 'Reseat % and other fault % per ' + U.unit[v.gran] + ' — dashed lines = software upgrades';
    if (!rows.length) return chart(title, 'ov_trend_reseat', emptyFig());
    // each point sits in the middle of its day/week/month, so an upgrade line falls inside the period it splits
    var fmtP = { daily: '%a %d %b %Y', weekly: 'week of %d %b %Y', monthly: '%B %Y' }[v.gran];
    var mids = rows.map(function (r) {
      var s = C.dayOf(r.period), d = new Date(s * 86400000), e;
      if (v.gran === 'weekly') e = s + 7;
      else if (v.gran === 'monthly') e = Date.UTC(d.getUTCFullYear(), d.getUTCMonth() + 1, 1) / 86400000;
      else e = s + 1;
      return new Date((s + e) / 2 * 86400000).toISOString().slice(0, 16).replace('T', ' ');
    });
    var labels = rows.map(function (r) { return day(r.period, fmtP); });
    var data = [['reseat_pct', 'Reseat %', '#d62728'], ['other_fault_pct', 'Other fault %', '#2a78d6']].map(function (k) {
      return { type: 'scatter', x: mids, y: col(rows, k[0]), name: k[1], mode: 'lines+markers', customdata: labels,
               hovertemplate: '%{customdata}: %{y:.1f}%<extra>' + k[1] + '</extra>',
               line: { color: k[2], width: 2 }, marker: { size: 5 } };
    });
    var marks = upgradeMarks(v);
    var shapes = marks.map(function (m) {
      return { type: 'line', xref: 'x', yref: 'paper', x0: m[0], x1: m[0], y0: 0, y1: 1,
               line: { color: '#52514e', width: 1, dash: 'dash' } };
    });
    var notes = marks.map(function (m, i) {
      return { x: m[0], y: 1 - 0.09 * (i % 3), yref: 'paper', text: esc(m[1]), showarrow: false, xanchor: 'left',
               font: { size: 10, color: '#52514e' }, bgcolor: 'rgba(252,252,251,0.85)' };
    });
    return '<div class="panel">' + chart(title, 'ov_trend_reseat', { data: data, layout: layout(300, {
      yaxis: { ticksuffix: '%', rangemode: 'tozero' }, shapes: shapes, annotations: notes }) }) + '</div>';
  }

  function versionFig(v) {
    var order = v.versions.all, labels = v.cranes.map(function (r) { return craneLabel(r.crane); }), data = [];
    var ms = function (ts) { return Date.parse(ts.replace(' ', 'T') + 'Z'); };
    order.forEach(function (ver, i) {
      var sts = [];
      v.cranes.forEach(function (r) {
        r.stretches.forEach(function (st) { if (st.version === ver) sts.push([craneLabel(r.crane), st]); });
      });
      if (!sts.length) return;
      data.push({ type: 'bar', orientation: 'h', name: 'v' + ver, y: sts.map(function (x) { return x[0]; }),
        x: sts.map(function (x) { return Math.max(ms(x[1].end) - ms(x[1].start), 3.6e6); }),
        base: sts.map(function (x) { return x[1].start; }),
        marker: { color: U.version_palette[i % U.version_palette.length], line: { width: 0 } },
        customdata: sts.map(function (x) {
          return [day(x[1].start.slice(0, 10), '%d %b') + ' ' + x[1].start.slice(11, 16),
                  day(x[1].end.slice(0, 10), '%d %b') + ' ' + x[1].end.slice(11, 16), x[1].jobs];
        }),
        hovertemplate: 'v' + ver + ': %{customdata[0]} → %{customdata[1]} (%{customdata[2]} jobs)<extra></extra>' });
    });
    return { data: data, layout: layout(90 + 46 * labels.length, { barmode: 'overlay', hovermode: 'closest',
      xaxis: { type: 'date' }, yaxis: { categoryorder: 'array', categoryarray: labels, autorange: 'reversed' } }) };
  }

  function col(rows, k) { return rows.map(function (r) { return r[k]; }); }

  function trend(v) {
    var unit = U.unit[v.gran], fleet = v.trend.fleet;
    var t1 = 'Reseat % per ' + unit, t2 = 'Other faults by cause per ' + unit;
    if (!fleet.length) return chart('Other faults by cause', 'ov_trend_faults', emptyFig());
    var multi = Boolean(v.trend.per_crane), d1 = [];
    if (multi) {
      Object.keys(v.trend.per_crane).forEach(function (c) {
        var rows = v.trend.per_crane[c];
        if (rows.length) d1.push({ type: 'scatter', x: col(rows, 'period'), y: col(rows, 'reseat_pct'),
          name: S.raw.consts.SHORT[c], mode: 'lines+markers', line: { color: U.crane_colors[c], width: 2 },
          marker: { size: 5 } });
      });
    }
    d1.push({ type: 'scatter', x: col(fleet, 'period'), y: col(fleet, 'reseat_pct'),
      name: multi ? 'All cranes' : craneLabel(v.sel), mode: 'lines+markers',
      line: { color: '#0b0b0b', width: 3, dash: multi ? 'dot' : 'solid' }, marker: { size: 6 } });
    var f1 = { data: d1, layout: layout(320, { yaxis: { ticksuffix: '%', rangemode: 'tozero' } }) };
    var comp = fleet.filter(function (r) { return r.source === 'computed'; }), d2 = [];
    S.raw.consts.CAUSES.forEach(function (c) {
      var ys = col(comp, c[0]);
      if (ys.some(function (y) { return y; })) d2.push({ type: 'bar', x: col(comp, 'period'), y: ys, name: c[1],
        marker: { color: U.cause_colors[c[0]], line: { width: 0 } } });
    });
    var f2 = comp.length ? { data: d2, layout: layout(320, { barmode: 'stack', bargap: 0.3 }) } : emptyFig();
    return chart(t2, 'ov_trend_faults', f2);
  }

  function summaryTitle(v) {
    if (v.gran !== 'daily') return U.summary_title[v.gran];
    return 'Daily summary — ' + (v.sel === 'all' ? 'all cranes' : S.raw.consts.SHORT[v.sel]);
  }

  function summaryTable(rows, gran, total) {
    if (!rows.length) return '<div class="muted-note">No data in this period.</div>';
    var f = { daily: '%a %d %b %Y', weekly: 'week of %d %b %Y', monthly: '%B %Y' }[gran];
    var head = [{ daily: 'Date', weekly: 'Week', monthly: 'Month' }[gran]].concat(U.summary_cols.map(function (c) { return c[1]; }));
    var body = rows.map(function (r) {
      var badge = r.source === 'report history' ? '<span class="badge neutral"> report</span>'
        : r.partial && gran !== 'daily' ? '<span class="badge warn"> partial</span>' : '';
      return '<tr>' + td(esc(day(r.period, f)) + badge) + U.summary_cols.map(function (c) {
        return td(c[2] === 'p' ? p_(r[c[0]]) : n_(r[c[0]]));
      }).join('') + '</tr>';
    });
    if (total && !rows.some(function (r) { return r.source === 'report history'; })) {
      body.unshift('<tr class="total-row">' + td('Whole period') + U.summary_cols.map(function (c) {
        return td(c[2] === 'p' ? p_(total[c[0]]) : n_(total[c[0]]));
      }).join('') + '</tr>');
    }
    return table(head, body, 'table-wrap summary-wrap');
  }

  function hourly(hv) {
    var bh = hv.by_hour;
    if (!bh.some(function (r) { return r.places; })) {
      return '<div><div class="panel place-panel">' + chart('Reseat % by hour of day', 'ov_hourly_bar', emptyFig()) +
        '</div></div>';
    }
    var f1 = { data: [{ type: 'bar', x: bh.map(function (r) { return (r.hour < 10 ? '0' : '') + r.hour + ':00'; }),
      y: bh.map(function (r) { return r.places ? C.pyRound(r.reseats / r.places * 100, 1) : null; }),
      marker: { color: '#d62728', line: { width: 0 } }, customdata: bh.map(function (r) { return [r.reseats, r.places]; }),
      hovertemplate: '%{x}: %{y:.1f}% (%{customdata[0]} of %{customdata[1]} places)<extra></extra>' }],
      layout: layout(300, { yaxis: { ticksuffix: '%' }, hovermode: 'closest' }) };
    return '<div><div class="panel place-panel">' +
      chart('Reseat % by hour of day (whole period)', 'ov_hourly_bar', f1) + '</div></div>';
  }

  function placeBars(rows, style, labels, showText) {
    var data = style.map(function (st) {
      var colName = st[0], name = st[1], color = st[2];
      var n = rows.map(function (r) { return r[colName] || 0; });
      var pct = n.map(function (k, i) { return rows[i].p_n ? C.pyRound(k / rows[i].p_n * 100, 2) : null; });
      return { type: 'bar', x: labels, y: pct, name: name, marker: { color: color, line: { width: 0 } },
        text: showText ? pct.map(function (p, i) { return n[i] ? String(p) : ''; }) : undefined,
        textposition: 'outside', textfont: { size: 10 },
        customdata: n.map(function (k, i) { return [k, rows[i].p_n]; }),
        hovertemplate: name + ': %{y:.2f}% (%{customdata[0]} of %{customdata[1]})<extra></extra>' };
    });
    return { data: data, layout: layout(360, { barmode: 'group', bargap: 0.25, bargroupgap: 0.05,
      yaxis: { range: [0, 108], title: { text: 'percentage', font: { size: 11 } } }, xaxis: { type: 'category' } }) };
  }

  function place(v) {
    var pv = v.place;
    if (!pv.weekly.length) return '<div class="muted-note">No place jobs with job-level detail in this period.</div>';
    var out = '<div class="muted-note">Place jobs only, hoisting interruptions left out. ' +
      'fail_coarse / fail_fine = the AI failed at gantry height or at fine-positioning height; fail_timeout = move ' +
      'limit + CCS timeout. Weekly chart weeks start Monday.</div>';
    var labels = pv.weekly.map(function (r) {
      return day(r.week, '%d %b') + (r.partial ? ' (partial)' : '') + '<br>jobs: ' + r.p_n;
    });
    out += '<div class="panel">' + chart('Place job outcomes, by week', 'place_weekly',
                                        placeBars(pv.weekly, U.place_weekly_style, labels, true)) + '</div>';
    Object.keys(pv.daily).forEach(function (c) {
      var rows = pv.daily[c];
      var total = rows.reduce(function (a, r) { return a + r.p_n; }, 0);
      var lb = rows.map(function (r) { return day(r.date, '%d %b') + '<br>(' + r.p_n + ')'; });
      out += '<div class="panel place-panel">' + chart(craneLabel(c) + ': number of jobs ' + total, 'place_daily',
                                                      placeBars(rows, U.place_daily_style, lb, rows.length <= 14)) + '</div>';
    });
    return '<div>' + out + '</div>';
  }

  function failed(fv) {
    if (!fv.total) return ['<div class="muted-note">No failed jobs in this period.</div>', '0 jobs'];
    var rows = fv.rows.map(function (r) {
      var d = r.ts.slice(0, 10);
      return '<tr>' + td(esc(day(d, '%d %b %Y'))) + td(esc(r.ts.slice(11))) + td(esc(S.raw.consts.SHORT[r.crane])) +
        td(esc(r.job_id), 'mono') + td(esc(r.mode)) + td(r.length === null ? '–' : Math.round(r.length / 304.8) + ' ft') +
        td(esc(r.r_coarse || '–')) + td(esc(r.r_fine || '–')) + td(esc(r.outcome)) + td(esc(r.rail_car || '–'), 'mono') + '</tr>';
    });
    var shown = fv.total > fv.rows.length ? ', showing the newest ' + fv.rows.length + ' of ' + n_(fv.total) : '';
    return ['<div><div class="muted-note">Newest first' + shown + '. Camera recordings are only on the dashboard PC.</div>' +
            table(['Date', 'Time', 'Crane', 'Job ID', 'Type', 'Length', 'Coarse', 'Fine', 'Outcome', 'Rail car'], rows) + '</div>',
            n_(fv.total) + ' jobs'];
  }

  // ------------------------------------------------------------ controls ---
  function segment(id, items, key) {
    var el = $(id);
    el.replaceChildren();
    items.forEach(function (it) {
      var b = document.createElement('button');
      b.type = 'button';
      b.className = 'seg-label' + (state[key] === it.key ? ' active' : '');
      b.textContent = it.label;
      b.addEventListener('click', function () {
        state[key] = it.key;
        if (key === 'period') { state.from = ''; state.to = ''; }    // a preset replaces picked dates
        render();
      });
      el.appendChild(b);
    });
  }

  function validDate(s) {
    var n = C.dayOf(s);
    return n !== null && C.iso(n) === s.slice(0, 10) && Number(s.slice(0, 4)) >= 2000 && Number(s.slice(0, 4)) <= 2100;
  }

  function onDates() {
    var f = $('d-from').value, t = $('d-to').value;
    if ((f && !validDate(f)) || (t && !validDate(t))) return;   // still being typed
    if (f && t && f > t) { var x = f; f = t; t = x; }          // picked backwards: swap
    state.from = f; state.to = t;
    state.period = f || t ? null : S.default_period;           // both cleared: back to the default
    clearTimeout(timer);
    timer = setTimeout(render, 250);
  }

  function writeHash() {
    var parts = ['crane=' + state.crane, 'gran=' + state.gran];
    if (state.from || state.to) parts.push('from=' + state.from, 'to=' + state.to);
    else parts.push('period=' + state.period);
    try { history.replaceState(null, '', '#' + parts.join('&')); } catch (e) { /* some viewers block it */ }
  }

  function readHash() {
    var h = {};
    (location.hash || '').replace(/^#/, '').split('&').forEach(function (kv) {
      var p = kv.split('=');
      if (p[0]) h[p[0]] = decodeURIComponent(p[1] || '');
    });
    var ok = function (list, v) { return list.some(function (x) { return x.key === v; }); };
    if (ok(S.cranes, h.crane)) state.crane = h.crane;
    if (ok(S.grans, h.gran)) state.gran = h.gran;
    if (ok(S.periods, h.period)) state.period = h.period;
    var f = h.from && validDate(h.from) ? h.from.slice(0, 10) : '', t = h.to && validDate(h.to) ? h.to.slice(0, 10) : '';
    if (f || t) {
      if (f && t && f > t) { var x = f; f = t; t = x; }
      state.from = f; state.to = t; state.period = null;
    }
  }

  // -------------------------------------------------------------- render ---
  function charts(v) {
    return (v.versions.scorecard.length ? '<div class="panel">' + chart('Software version on each crane in this period',
              'ov_versions', versionFig(v)) + '</div>' : '') +
      '<div class="panel">' + trend(v) + '</div>' + hourly(v.hourly) + place(v);
  }

  function showCharts() {               // drawn only while the section is open
    if (lastView && $('more-box').open) fill('s-charts', charts(lastView));
  }

  function render() {
    clearTimeout(timer);
    segment('nav', S.cranes, 'crane');
    segment('period-seg', S.periods, 'period');
    segment('gran-seg', S.grans, 'gran');
    $('d-from').value = state.from;
    $('d-to').value = state.to;
    $('date-box').classList.toggle('active', Boolean(state.from || state.to));
    writeHash();
    var v = C.view(D, state.crane, state.period || S.default_period, state.from || null, state.to || null, state.gran);
    lastView = v;
    pending = [];
    var lbl = S.cranes.filter(function (c) { return c.key === state.crane; })[0].label;
    $('subtitle').textContent = lbl + ' · data ' + S.range;
    $('s-note').textContent = v.note;
    fill('s-verdict', verdictBanner(v));
    fill('s-kpis', kpiTiles(v.kpis));
    fill('s-versions', versionsGlance(v));
    fill('s-faults', faultsGlance(v));
    fill('s-trend', trendGlance(v));
    fill('s-decision', decision(v));
    fill('s-cranes', craneTable(v));
    $('s-summary-title').textContent = summaryTitle(v);
    fill('s-summary', summaryTable(v.summary, v.gran, v.summary_total));
    var daily = v.summary_daily.length;
    $('s-daily-title').textContent = daily ? summaryTitle(Object.assign({}, v, { gran: 'daily' })) : '';
    fill('s-daily', daily ? summaryTable(v.summary_daily, 'daily', v.summary_total) : '');
    var fj = failed(v.failed);
    fill('s-failed', fj[0]);
    $('s-failed-n').textContent = fj[1];
    fill('s-recs', recCards(v.recs));
    showCharts();
  }

  S.range = S.first ? C.rangeLabel(C.dayOf(S.first), C.dayOf(S.last)) : '';
  ['d-from', 'd-to'].forEach(function (id) {
    var el = $(id);
    if (S.first) { el.min = S.first; el.max = S.last; }
    el.addEventListener('change', onDates);
  });
  $('d-clear').addEventListener('click', function () {
    $('d-from').value = ''; $('d-to').value = '';
    onDates();
  });
  $('snap-meta').textContent = 'Snapshot taken ' + S.generated + ' · site time · works offline, no dashboard needed · ' +
    'pick a crane, a period or your own dates (' + S.range + '), and a granularity.';
  $('s-foot').textContent = S.footnote;
  $('more-box').addEventListener('toggle', showCharts);
  readHash();
  render();
})();
