/* The overview's numbers for the offline snapshot: a line-by-line port of
   ops.view() (and the ops.py functions it calls), so any crane, preset, custom
   date range and granularity can be shown without the dashboard.
   test_snapshot_parity.py runs this under Node and checks it returns exactly
   what the Python returns. Dates are whole days counted from 1970-01-01. */
(function (root) {
  'use strict';
  var DAY = 86400000;
  var MON = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
  var MONTH = ['January', 'February', 'March', 'April', 'May', 'June', 'July', 'August', 'September',
               'October', 'November', 'December'];
  var WDAY = ['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat'];

  // ------------------------------------------------------------ helpers ---
  function pad(n, w) { var s = String(n); while (s.length < (w || 2)) s = '0' + s; return s; }

  /* Python's f"{x:.{d}f}": correctly rounded, exact ties go to the even digit
     (toFixed sends them up). */
  function pyFixed(x, d) {
    if (x === null || x === undefined || Number.isNaN(x)) return 'nan';
    if (!Number.isFinite(x)) return x > 0 ? 'inf' : '-inf';
    var s = x.toFixed(d);
    var exact = Math.abs(x).toFixed(Math.min(100, d + 60));    // the double's exact decimal value
    var dot = exact.indexOf('.');
    if (/^50*$/.test(exact.slice(dot + 1 + d))) {              // exactly half way
      var trunc = exact.slice(0, d ? dot + 1 + d : dot);
      if (Number(trunc.charAt(trunc.length - 1)) % 2 === 0) s = (x < 0 ? '-' : '') + trunc;
    }
    return s;
  }
  function pyRound(x, d) { return Number(pyFixed(x, d)); }

  function num(v) { return v === null || v === undefined || Number.isNaN(v) ? null : v; }
  function rate(n, d) { return d ? n / d * 100 : NaN; }

  function dayOf(str) {        // 'YYYY-MM-DD' (anything after the day is ignored) -> day number
    var m = /^(\d{4})-(\d{2})-(\d{2})/.exec(String(str || ''));
    if (!m) return null;
    var t = new Date(0);
    t.setUTCFullYear(Number(m[1]), Number(m[2]) - 1, Number(m[3]));
    return Math.floor(t.getTime() / DAY);
  }
  function date(n) { return new Date(n * DAY); }
  function iso(n) {
    var t = date(n);
    return pad(t.getUTCFullYear(), 4) + '-' + pad(t.getUTCMonth() + 1) + '-' + pad(t.getUTCDate());
  }
  function sunIdx(n) { return ((n + 4) % 7 + 7) % 7; }          // 0 = Sunday
  function monIdx(n) { return ((n + 3) % 7 + 7) % 7; }          // 0 = Monday (Python weekday)
  function weekStart(n) { return n - sunIdx(n); }
  function monthStart(n) {
    var t = date(n);
    return Math.floor(Date.UTC(t.getUTCFullYear(), t.getUTCMonth(), 1) / DAY);
  }
  function monthEnd(n) {
    var t = date(n);
    return Math.floor(Date.UTC(t.getUTCFullYear(), t.getUTCMonth() + 1, 0) / DAY);
  }
  function periodOf(n, gran) {
    return gran === 'weekly' ? weekStart(n) : gran === 'monthly' ? monthStart(n) : n;
  }
  function periodEnd(p, gran) {
    return gran === 'weekly' ? p + 6 : gran === 'monthly' ? monthEnd(p) : p;
  }
  function fmt(n, f) {          // the strftime codes the overview uses
    var t = date(n);
    return f.replace(/%([dbBYaAm])/g, function (_m, c) {
      switch (c) {
        case 'd': return pad(t.getUTCDate());
        case 'm': return pad(t.getUTCMonth() + 1);
        case 'b': return MON[t.getUTCMonth()];
        case 'B': return MONTH[t.getUTCMonth()];
        case 'Y': return pad(t.getUTCFullYear(), 4);
        case 'a': return WDAY[t.getUTCDay()];
      }
      return c;
    });
  }
  function rangeLabel(s, e) {
    if (s === e) return fmt(s, '%d %b %Y');
    if (date(s).getUTCFullYear() !== date(e).getUTCFullYear()) return fmt(s, '%d %b %Y') + ' – ' + fmt(e, '%d %b %Y');
    return fmt(s, '%d %b') + ' – ' + fmt(e, '%d %b %Y');
  }
  function tsText(ms) { return new Date(ms).toISOString().slice(0, 19).replace('T', ' '); }

  // ------------------------------------------------------------- data ---
  /* Unpack the compact tables snapshot.py embeds. */
  function decode(raw) {
    var K = raw.consts, D = { K: K, daily: [], hist: {}, jobs: [] };
    var dl = raw.daily, cols = K.COUNTS.concat(K.PLACE_COLS);
    for (var i = 0; i < dl.date.length; i++) {
      var r = { date: dl.date[i], crane: K.CRANES[dl.crane[i]] };
      cols.forEach(function (c) { r[c] = dl[c][i]; });
      D.daily.push(r);
    }
    Object.keys(raw.hist).forEach(function (g) {
      var h = raw.hist[g], rows = [];
      for (var i = 0; i < h.period.length; i++) {
        var r = {};
        Object.keys(h).forEach(function (c) { r[c] = h[c][i]; });
        rows.push(r);
      }
      D.hist[g] = rows;
    });
    var j = raw.jobs, d = j.dict, t = 0;
    for (var k = 0; k < j.t.length; k++) {
      t += j.t[k];
      D.jobs.push({
        ms: t, date: Math.floor(t / DAY), hour: (Math.floor(t / 3600000) % 24 + 24) % 24,
        crane: K.CRANES[j.crane[k]], mode: d.mode[j.mode[k]], out: d.outcome[j.out[k]],
        r_coarse: j.r_coarse[k] < 0 ? null : d.result[j.r_coarse[k]], r_fine: j.r_fine[k] < 0 ? null : d.result[j.r_fine[k]],
        len: j.len[k] < 0 ? null : d.length[j.len[k]], rail: j.rail[k] < 0 ? null : d.rail[j.rail[k]],
        id: j.id[k], ver: j.ver[k] < 0 ? null : d.version[j.ver[k]],
      });
    }
    var dates = D.daily.map(function (r) { return r.date; });
    D.stale = raw.stale || [];
    D.first = dates.length ? Math.min.apply(null, dates) : null;
    D.last = dates.length ? Math.max.apply(null, dates) : null;
    return D;
  }

  /* ops.version_key: release numbers, then a pre-release (rc) before the release itself */
  function versionKey(v) {
    var m = /^(\d+(?:\.\d+)*)(?:[.\-]?([A-Za-z]+)\.?(\d*))?/.exec(String(v));
    if (!m) return [[], 0, String(v), 0];
    var rel = m[1].split('.').map(Number);
    return m[2] ? [rel, 0, m[2].toLowerCase(), Number(m[3] || 0)] : [rel, 1, '', 0];
  }
  function cmp(a, b) {
    if (Array.isArray(a)) {
      for (var i = 0; i < Math.min(a.length, b.length); i++) { var c = cmp(a[i], b[i]); if (c) return c; }
      return a.length - b.length;
    }
    return a < b ? -1 : a > b ? 1 : 0;
  }
  function versionCmp(a, b) { return cmp(versionKey(a), versionKey(b)); }

  function addRates(r) {
    r.other_faults = r.jobs - r.ok - r.reseats;
    r.reseat_pct = r.places > 0 ? r.reseats / r.places * 100 : NaN;
    r.other_fault_pct = r.jobs > 0 ? r.other_faults / r.jobs * 100 : NaN;
    return r;
  }
  function zero(cols) { var r = {}; cols.forEach(function (c) { r[c] = 0; }); return r; }
  function dailyIn(D, cranes, s, e) {
    return D.daily.filter(function (r) {
      return (!cranes || cranes.indexOf(r.crane) >= 0) && r.date >= s && r.date <= e;
    });
  }
  function totals(D, cranes, s, e) {
    var t = zero(D.K.COUNTS);
    dailyIn(D, cranes, s, e).forEach(function (r) { D.K.COUNTS.forEach(function (c) { t[c] += r[c]; }); });
    return addRates(t);
  }
  function perCrane(D, s, e) {
    var by = {};
    D.K.CRANES.forEach(function (c) { by[c] = zero(D.K.COUNTS); by[c].crane = c; });
    dailyIn(D, null, s, e).forEach(function (r) {
      if (by[r.crane]) D.K.COUNTS.forEach(function (c) { by[r.crane][c] += r[c]; });
    });
    return D.K.CRANES.map(function (c) { return addRates(by[c]); });
  }
  function byCrane(pc) { var o = {}; pc.forEach(function (r) { o[r.crane] = r; }); return o; }

  function resolvePeriod(D, preset, dfrom, dto) {
    var last = D.last !== null ? D.last : Math.floor(Date.now() / DAY);
    var first = D.first !== null ? D.first : last;
    var s, e, span, ps;
    if (dfrom || dto) {
      s = dfrom ? dayOf(dfrom) : first;
      e = dto ? dayOf(dto) : s;
      if (e < s) { var x = s; s = e; e = x; }
      span = e - s + 1;
      return { s: s, e: e, label: rangeLabel(s, e), ps: s - span, pe: s - 1 };
    }
    if (preset === 'this_week') {
      s = weekStart(last);
      return { s: s, e: last, label: fmt(s, 'week of %d %b %Y'), ps: s - 7, pe: s - 1 };
    }
    if (preset === 'last_week') {
      s = weekStart(last) - 7;
      return { s: s, e: s + 6, label: fmt(s, 'week of %d %b %Y'), ps: s - 7, pe: s - 1 };
    }
    if (preset === '4_weeks') {
      s = weekStart(last) - 21;
      span = last - s + 1;
      return { s: s, e: last, label: rangeLabel(s, last), ps: s - span, pe: s - 1 };
    }
    if (preset === 'this_month') {
      s = monthStart(last);
      return { s: s, e: last, label: fmt(s, '%B %Y'), ps: monthStart(s - 1), pe: s - 1 };
    }
    if (preset === 'last_month') {
      e = monthStart(last) - 1;
      s = monthStart(e);
      ps = monthStart(s - 1);
      return { s: s, e: e, label: fmt(s, '%B %Y'), ps: ps, pe: s - 1 };
    }
    return { s: first, e: last, label: rangeLabel(first, last), ps: null, pe: null };
  }

  function jobsIn(D, cranes, s, e) {
    return D.jobs.filter(function (j) { return cranes.indexOf(j.crane) >= 0 && j.date >= s && j.date <= e; });
  }

  function summary(D, cranes, s, e, gran, allHistory) {
    var K = D.K, cols = K.COUNTS.concat(K.PLACE_COLS), groups = {}, order = [];
    dailyIn(D, cranes, s, e).forEach(function (r) {
      var p = periodOf(r.date, gran), g = groups[p];
      if (!g) {
        g = groups[p] = { period: p };
        cols.forEach(function (c) { g[c] = null; });
        order.push(p);
      }
      cols.forEach(function (c) { if (r[c] !== null) g[c] = (g[c] === null ? 0 : g[c]) + r[c]; });
    });
    var rows = order.map(function (p) {
      var g = addRates(groups[p]);
      g.source = 'computed';
      g.partial = p < s || periodEnd(p, gran) > e;
      return g;
    });
    var h = D.hist[gran];
    if (gran !== 'daily' && h && h.length && cranes.length === K.CRANES.length) {
      var lo = allHistory ? -Infinity : periodOf(s, gran);
      var hh = h.filter(function (r) { return r.period >= lo && r.period <= e; });
      var have = {};
      hh.forEach(function (r) { have[r.period] = true; });
      rows = rows.filter(function (r) { return !have[r.period]; });
      hh.forEach(function (r) {
        rows.push({ period: r.period, jobs: r.jobs, picks: r.picks, places: r.places, reseats: r.reseats,
                    other_faults: r.other_faults,
                    reseat_pct: r.places > 0 ? r.reseats / r.places * 100 : NaN,
                    other_fault_pct: r.jobs > 0 ? r.other_faults / r.jobs * 100 : NaN,
                    source: 'report history', partial: false });
      });
    }
    return rows.sort(function (a, b) { return b.period - a.period; });
  }

  function outRows(rows, cols) {
    return rows.map(function (r) {
      var o = {};
      cols.forEach(function (c) {
        var v = r[c];
        o[c] = c === 'period' || c === 'week' || c === 'date' ? iso(v)
          : typeof v === 'boolean' || typeof v === 'string' ? v : num(v === undefined ? null : v);
      });
      return o;
    });
  }

  function missingDays(D, cranes, s, e) {
    var d = dailyIn(D, null, s, e), active = {}, out = [];
    d.forEach(function (r) { if (r.jobs > 0) active[r.date] = true; });
    cranes.forEach(function (c) {
      var have = {};
      d.forEach(function (r) { if (r.crane === c && r.jobs > 0) have[r.date] = true; });
      var gap = Object.keys(active).map(Number).filter(function (x) { return !have[x]; })
        .sort(function (a, b) { return a - b; });
      if (gap.length) out.push([c, gap]);
    });
    return out;
  }

  // ---------------------------------------------------- recommendations ---
  var CAUSE_ACTIONS = [
    ['fail_detection_error', 'Detection errors',
     'The camera service could not detect the container. Clean the camera lenses, check camera aim ' +
     "and image quality on this crane, and review a few of these jobs' images."],
    ['fail_uncertain_targets', 'Uncertain targets',
     'The AI could not trust the corner targets it found. Check target visibility (dirt, glare, ' +
     'lighting) and camera aim, and review images of these jobs.'],
    ['fail_move_limit', 'Move limit',
     'The crane needed more correction moves than allowed. Check crane positioning (gantry/trolley ' +
     'encoders, PLC target position) and the correction limits with the software team.'],
    ['fail_hoisting', 'Hoisting interruptions',
     'Jobs were stopped before the AI finished (crane hoisted or closed the job, or guidance ' +
     'cancelled it). Review with operators and check the crane interlocks.'],
  ];

  function recommendations(D, cranes, s, e, ps, pe) {
    var K = D.K, MIN = K.MIN_PLACES, recs = [], f1 = function (x) { return pyFixed(x, 1); };
    var label = function (c) { return K.SHORT[c] + ' (' + c + ')'; };
    var pcl = perCrane(D, s, e), pc = byCrane(pcl);
    var inScope = cranes.filter(function (c) { return pc[c].jobs > 0; });
    if (!inScope.length) {
      return [{ priority: 'LOW', scope: 'No data', title: 'No jobs recorded in this period', evidence: [],
                action: 'Pick dates inside the data range shown at the top of the page.' }];
    }
    var others = function (c, col) {
      return pcl.reduce(function (a, r) { return r.crane === c ? a : a + r[col]; }, 0);
    };

    // 1. a crane's reseat rate well above the other cranes
    inScope.forEach(function (c) {
      var rc = pc[c].reseat_pct, ro = rate(others(c, 'reseats'), others(c, 'places'));
      if (pc[c].places >= MIN && others(c, 'places') >= MIN && rc >= ro + 3 && rc >= 1.3 * ro) {
        recs.push({ priority: rc >= 1.6 * ro ? 'HIGH' : 'MEDIUM', scope: label(c),
          title: K.SHORT[c] + ' reseats ' + f1(rc) + '% of places — ' + f1(rc - ro) +
                 ' pts above the other cranes (' + f1(ro) + '%)',
          evidence: [pc[c].reseats + ' reseats out of ' + pc[c].places + ' places'],
          action: "Look at this crane's reseated jobs below (rail cars, container sizes, hours) and check its " +
                  'landing alignment: spreader and target calibration.' });
      }
    });

    // 2. change against the previous period
    if (ps !== null) {
      var pp = byCrane(perCrane(D, ps, pe));
      inScope.forEach(function (c) {
        var now, before;
        if (pc[c].places >= MIN && pp[c].places >= MIN) {
          now = pc[c].reseat_pct; before = pp[c].reseat_pct;
          if (now - before >= 3) {
            recs.push({ priority: 'MEDIUM', scope: label(c),
              title: K.SHORT[c] + ' reseat rate rose from ' + f1(before) + '% to ' + f1(now) + '%',
              evidence: ['previous period ' + pp[c].reseats + '/' + pp[c].places + ' places, this period ' +
                         pc[c].reseats + '/' + pc[c].places],
              action: 'Find what changed: software version (see the timeline), maintenance work, or a ' +
                      'different mix of rail cars and container sizes.' });
          } else if (before - now >= 3) {
            recs.push({ priority: 'GOOD', scope: label(c),
              title: K.SHORT[c] + ' reseat rate improved from ' + f1(before) + '% to ' + f1(now) + '%',
              evidence: [], action: 'Note what changed so it can be repeated on the other cranes.' });
          }
        }
        if (pc[c].jobs >= 100 && pp[c].jobs >= 100) {
          now = pc[c].other_fault_pct; before = pp[c].other_fault_pct;
          if (now - before >= 2) {
            recs.push({ priority: 'MEDIUM', scope: label(c),
              title: K.SHORT[c] + ' other faults rose from ' + f1(before) + '% to ' + f1(now) + '% of jobs',
              evidence: [pc[c].other_faults + ' of ' + pc[c].jobs + ' jobs'],
              action: 'See the failure-cause columns in the table below for which fault grew.' });
          }
        }
      });
    }

    // 3. one failure cause concentrated on a crane
    CAUSE_ACTIONS.forEach(function (ca) {
      var cause = ca[0];
      inScope.forEach(function (c) {
        var n = pc[c][cause], rc = rate(n, pc[c].jobs), ro = rate(others(c, cause), others(c, 'jobs'));
        if (n >= 5 && rc >= 0.5 && (ro === 0 || rc >= 2 * ro) && rc - (ro || 0) >= 0.5) {
          recs.push({ priority: 'MEDIUM', scope: label(c),
            title: ca[1] + ' concentrated on ' + K.SHORT[c] + ': ' + n + ' jobs (' + f1(rc) + '% vs ' + f1(ro) +
                   '% on the other cranes)',
            evidence: [], action: ca[2] });
        }
      });
    });

    var places = jobsIn(D, cranes, s, e).filter(function (j) { return j.mode === 'place'; });

    // 4. rail cars with repeated reseats
    var cars = {};
    places.forEach(function (j) {
      if (j.rail === null) return;
      var r = cars[j.rail] || (cars[j.rail] = { car: j.rail, places: 0, reseats: 0, cranes: {} });
      r.places += 1;
      if (j.out === 'fail_reseat') r.reseats += 1;
      r.cranes[K.SHORT[j.crane]] = true;
    });
    var rc = Object.keys(cars).sort().map(function (k) { return cars[k]; })
      .filter(function (r) { return r.reseats >= 3 && r.reseats / r.places >= 0.3; })
      .sort(function (a, b) { return b.reseats - a.reseats || a.places - b.places; });
    if (rc.length) {
      recs.push({ priority: 'MEDIUM', scope: 'Rail cars',
        title: rc.length + ' rail car(s) reseated 3+ times in this period',
        evidence: rc.slice(0, 5).map(function (r) {
          return r.car + ': ' + r.reseats + ' reseats in ' + r.places + ' places (cranes ' +
                 Object.keys(r.cranes).sort().join(', ') + ')';
        }),
        action: "Inspect these wagons' corner castings, pins and deck. Repeated reseats on the same wagon " +
                'across cranes point to the wagon rather than the crane.' });
    }

    // 5. container size
    var byLen = {};
    places.forEach(function (j) {
      if (j.len === null) return;
      var r = byLen[j.len] || (byLen[j.len] = { places: 0, reseats: 0 });
      r.places += 1;
      if (j.out === 'fail_reseat') r.reseats += 1;
    });
    var lens = Object.keys(byLen);
    if (byLen[6096] && byLen[12192] && lens.every(function (k) { return byLen[k].places >= MIN; })) {
      var a = byLen[6096], b = byLen[12192];
      var r20 = rate(a.reseats, a.places), r40 = rate(b.reseats, b.places);
      var big = r20 > r40, hi = big ? r20 : r40, lo = big ? r40 : r20, hn = big ? '20 ft' : '40 ft',
          ln = big ? '40 ft' : '20 ft';
      if (hi >= 1.5 * lo && hi - lo >= 3) {
        recs.push({ priority: 'MEDIUM', scope: 'Container size',
          title: hn + ' containers are reseated ' +
                 (lo > 0 ? f1(hi / lo) + '× as often as ' + ln : 'far more often than ' + ln) +
                 ' (' + f1(hi) + '% vs ' + f1(lo) + '%)',
          evidence: ['20 ft: ' + a.reseats + '/' + a.places + ' places, 40 ft: ' + b.reseats + '/' + b.places],
          action: 'Check the landing target offsets and twistlock positions used for ' + hn + ' containers.' });
      }
    }

    // 6. hours of the day with a reseat spike
    if (places.length >= 200) {
      var rs = places.filter(function (j) { return j.out === 'fail_reseat'; }).length;
      var overall = rate(rs, places.length), hrs = {};
      places.forEach(function (j) {
        var r = hrs[j.hour] || (hrs[j.hour] = { places: 0, reseats: 0 });
        r.places += 1;
        if (j.out === 'fail_reseat') r.reseats += 1;
      });
      var hot = Object.keys(hrs).map(Number).sort(function (x, y) { return x - y; }).filter(function (hr) {
        var r = hrs[hr], rt = r.reseats / r.places * 100;
        return r.places >= 15 && rt >= 1.5 * overall && rt >= overall + 4;
      });
      if (hot.length) {
        var spans = [], cur = [hot[0]];
        hot.slice(1).forEach(function (x) {
          if (x === cur[cur.length - 1] + 1) cur.push(x); else { spans.push(cur); cur = [x]; }
        });
        spans.push(cur);
        var text = spans.map(function (sp) { return pad(sp[0]) + ':00–' + pad(sp[sp.length - 1] + 1) + ':00'; })
          .join(', ');
        var hr_ = hot.reduce(function (a, h) { return a + hrs[h].reseats; }, 0),
            hp = hot.reduce(function (a, h) { return a + hrs[h].places; }, 0);
        recs.push({ priority: 'LOW', scope: 'Time of day',
          title: 'Reseats peak at ' + text + ' (' + f1(rate(hr_, hp)) + '% vs ' + f1(overall) + '% overall)',
          evidence: hot.map(function (h) { return hrs[h].reseats + '/' + hrs[h].places + ' places at ' + pad(h) + ':00'; })
            .slice(0, 6),
          action: 'Compare lighting, weather and shift handover in those hours with the rest of the day.' });
      }
    }

    // 7. missing data
    missingDays(D, cranes, s, e).forEach(function (cg) {
      var c = cg[0], days = cg[1];
      recs.push({ priority: 'LOW', scope: label(c),
        title: 'No jobs recorded for ' + K.SHORT[c] + ' on ' + days.length + ' day(s) when other cranes were working',
        evidence: [days.slice(0, 10).map(function (d) { return fmt(d, '%d %b'); }).join(', ') +
                   (days.length > 10 ? ' …' : '')],
        action: 'Likely missing logs — collect this crane\'s logs again for those dates.' });
    });

    if (!recs.some(function (r) { return r.priority === 'HIGH' || r.priority === 'MEDIUM'; })) {
      recs.push({ priority: 'GOOD', scope: 'All cranes in view',
        title: 'No crane stands out — reseat and fault rates are within the normal range',
        evidence: [], action: 'No action needed this period.' });
    }
    var order = { HIGH: 0, MEDIUM: 1, LOW: 2, GOOD: 3 };
    return recs.map(function (r, i) { return [r, i]; })
      .sort(function (x, y) { return order[x[0].priority] - order[y[0].priority] || x[1] - y[1]; })
      .map(function (x) { return x[0]; });
  }

  // ----------------------------------------------------------- versions ---
  // ops.py's version section: everything works on the selected period's jobs.
  function signed(x) {            // Python f"{x:+.1f}"
    var t = pyFixed(x, 1);
    return t.charAt(0) === '-' ? t : (Object.is(x, -0) ? '-' : '+') + t;
  }
  function comma(n) { return String(n).replace(/\B(?=(\d{3})+(?!\d))/g, ','); }

  function rates(t) {
    var other = t.jobs - t.ok - t.reseats;
    return { jobs: t.jobs, places: t.places, reseats: t.reseats,
             reseat_pct: t.places > 0 ? t.reseats / t.places * 100 : null,
             other_faults: other, other_fault_pct: t.jobs > 0 ? other / t.jobs * 100 : null };
  }
  function tally(js) {
    var t = { jobs: js.length, places: 0, ok: 0, reseats: 0 };
    js.forEach(function (j) {
      if (j.mode === 'place') t.places += 1;
      if (j.out === 'ok') t.ok += 1;
      if (j.out === 'fail_reseat') t.reseats += 1;
    });
    return rates(t);
  }
  function minMax(js) {
    var lo = Infinity, hi = -Infinity;
    js.forEach(function (j) { if (j.ms < lo) lo = j.ms; if (j.ms > hi) hi = j.ms; });
    return [lo, hi];
  }
  function assign(a, b) { Object.keys(b).forEach(function (k) { a[k] = b[k]; }); return a; }

  function craneStretches(cj, tot, running, runFrom) {
    var runs = [], out = [], used = { jobs: 0, places: 0, ok: 0, reseats: 0 };
    cj.forEach(function (j) {
      if (j.ver === null) return;
      var last = runs[runs.length - 1];
      if (!last || last.ver !== j.ver) runs.push(last = { ver: j.ver, jobs: [] });
      last.jobs.push(j);
    });
    runs.forEach(function (r) {
      var t = tally(r.jobs), mm = minMax(r.jobs);
      out.push(assign({ version: r.ver, start: tsText(mm[0]), end: tsText(mm[1]),
                        now: r.ver === running && mm[0] >= runFrom }, t));
      used.jobs += t.jobs;
      used.places += t.places;
      used.reseats += t.reseats;
      used.ok += t.jobs - t.reseats - t.other_faults;
    });
    var rest = {};
    Object.keys(used).forEach(function (k) { rest[k] = tot[k] - used[k]; });
    if (rest.jobs > 0) out.push(assign({ version: null, start: null, end: null, now: false }, rates(rest)));
    return out;
  }

  function uniqueVersions(js) {
    var seen = {};
    js.forEach(function (j) { seen[j.ver] = true; });
    return Object.keys(seen).sort(versionCmp);
  }
  function craneNames(K, js) {
    var seen = {};
    js.forEach(function (j) { seen[j.crane] = true; });
    return Object.keys(seen).sort().map(function (c) { return K.SHORT[c]; }).join(', ');
  }

  // ops.py's version decision: each upgrade judged on its own crane, before vs after,
  // minus what the other cranes did over the same weeks.
  var CRITERIA = [['reseats', 'Reseat %', false], ['completion', 'Completion %', true],
                  ['ai_faults', 'AI fault %', false], ['unexplained', 'Unexplained %', false]];
  var VERDICT_SCORE = { 'better': 1.0, 'leaning better': 0.5, 'worse': -1.0, 'leaning worse': -0.5 };

  function critCounts(K, js, key) {
    var k = 0, n = 0;
    js.forEach(function (j) {
      var done = j.out === 'ok' || j.out === 'fail_reseat';
      if (key === 'reseats') { if (j.out === 'fail_reseat') k += 1; if (j.mode === 'place') n += 1; }
      else if (key === 'completion') { if (done) k += 1; n += 1; }
      else if (key === 'ai_faults') { if (K.AI_FAULTS.indexOf(j.out) >= 0) k += 1; n += 1; }
      else { if (j.out === 'fail_other') k += 1; if (!done) n += 1; }
    });
    return [k, n];
  }
  function pctOf(c) { return c[1] > 0 ? c[0] / c[1] * 100 : null; }

  function versionScorecard(K, scope) {
    return uniqueVersions(scope).map(function (v) {
      var g = scope.filter(function (j) { return j.ver === v; }), mm = minMax(g);
      var row = { version: v, cranes: craneNames(K, g), start: tsText(mm[0]), end: tsText(mm[1]), jobs: g.length,
                  places: g.filter(function (j) { return j.mode === 'place'; }).length };
      CRITERIA.forEach(function (c) { row[c[0]] = pctOf(critCounts(K, g, c[0])); });
      var other = g.filter(function (j) { return j.out !== 'ok' && j.out !== 'fail_reseat'; }).length;
      row.other_fault_pct = other / g.length * 100;
      // counts for the fault-type table
      row.counts = { reseats: g.filter(function (j) { return j.out === 'fail_reseat'; }).length, other_faults: other };
      K.CAUSES.forEach(function (c) { row.counts[c[0]] = g.filter(function (j) { return j.out === c[0]; }).length; });
      return row;
    });
  }

  function effectOf(parts, withTrend) {
    var r = parts.map(function (p) { return p[0] / p[1]; });
    var eff = (r[0] - r[1]) - (withTrend ? (r[2] - r[3]) : 0), v = 0.0;
    r.forEach(function (x, i) { v += x * (1 - x) / parts[i][1]; });
    return [eff, Math.sqrt(v)];
  }

  function judge(K, vj, cset, oldJ, newJ, key, higher) {
    var a = critCounts(K, newJ, key), b = critCounts(K, oldJ, key), MIN = K.VERSION_MIN;
    var out = { key: key, before: pctOf(b), after: pctOf(a), a: a, b: b, trend: null, effect: null, range: null };
    if (a[1] < MIN || b[1] < MIN) { out.verdict = 'too few jobs'; return out; }
    var ctrl = vj.filter(function (j) { return cset.indexOf(j.crane) < 0; });
    var ta = minMax(newJ), tb = minMax(oldJ);
    var ca = critCounts(K, ctrl.filter(function (j) { return j.ms >= ta[0] && j.ms <= ta[1]; }), key);
    var cb = critCounts(K, ctrl.filter(function (j) { return j.ms >= tb[0] && j.ms <= tb[1]; }), key);
    var trend = null, es;
    if (ca[1] >= MIN && cb[1] >= MIN) {
      trend = ca[0] / ca[1] - cb[0] / cb[1];
      es = effectOf([a, b, ca, cb], true);
    } else {
      es = effectOf([a, b], false);
    }
    var effect = es[0], se = es[1];
    var z = se > 0 ? Math.abs(effect) / se : 0.0;
    var lo = effect - 1.96 * se, hi = effect + 1.96 * se, same = K.SAME_PTS / 100;
    var good = higher ? effect > 0 : effect < 0, verdict;
    if (-same < lo && hi < same) verdict = 'about the same';
    else if (Math.abs(effect) < same) verdict = 'no difference seen';
    else if (z > K.Z95) verdict = good ? 'better' : 'worse';
    else if (z > K.Z80) verdict = good ? 'leaning better' : 'leaning worse';
    else verdict = 'not clear yet';
    // the crane itself must have moved that way: a version is not better or worse only
    // because the other cranes changed while this one stayed put
    var raw = (a[0] / a[1]) - (b[0] / b[1]);
    if (trend !== null && ['better', 'worse', 'leaning better', 'leaning worse'].indexOf(verdict) >= 0) {
      var rawGood = higher ? raw > 0 : raw < 0;
      if (Math.abs(raw) < same) verdict = 'unchanged on the crane';
      else if (rawGood !== /better$/.test(verdict)) verdict = 'mixed signals';
    }
    return assign(out, { trend: trend === null ? null : trend * 100, effect: effect * 100,
                         range: [lo * 100, hi * 100], verdict: verdict });
  }

  function daysOf(js) { var mm = minMax(js); return (mm[1] - mm[0]) / 1000 / 86400; }

  function compare(K, vj, cset, oldJ, newJ) {
    var crit = CRITERIA.map(function (c) { return judge(K, vj, cset, oldJ, newJ, c[0], c[2]); });
    var score = 0.0;
    crit.forEach(function (c) { score += VERDICT_SCORE[c.verdict] || 0.0; });
    return { criteria: crit, score: score, short: Math.min(daysOf(oldJ), daysOf(newJ)) < K.MIN_DAYS };
  }

  function versionDecision(K, vj, cranes, running) {
    // each upgrade judged on its own crane; the final verdict is a vote over cranes
    var scope = vj.filter(function (j) { return cranes.indexOf(j.crane) >= 0; });
    var upgrades = [], pairs = [], index = {};
    cranes.forEach(function (c) {
      var runs = [];
      scope.forEach(function (j) {
        if (j.crane !== c) return;
        var last = runs[runs.length - 1];
        if (!last || last.ver !== j.ver) runs.push(last = { ver: j.ver, jobs: [] });
        last.jobs.push(j);
      });
      for (var i = 0; i + 1 < runs.length; i++) {
        var o = runs[i], n = runs[i + 1], r = compare(K, vj, [c], o.jobs, n.jobs);
        var winner = r.short ? null : r.score > 0 ? n.ver : r.score < 0 ? o.ver : null;
        upgrades.push(assign({ crane: c, old: o.ver, 'new': n.ver, at: tsText(minMax(n.jobs)[0]), winner: winner }, r));
        var key = o.ver + '\u0000' + n.ver;
        if (!(key in index)) {
          index[key] = pairs.length;
          pairs.push({ old: o.ver, 'new': n.ver, cranes: [], votes_new: 0, votes_old: 0, short: true });
        }
        var p = pairs[index[key]];
        p.cranes.push(c);
        p.short = p.short && r.short;
        p.votes_new += winner === n.ver ? 1 : 0;
        p.votes_old += winner === o.ver ? 1 : 0;
      }
    });
    pairs.forEach(function (p) {
      p.winner = p.votes_new > p.votes_old ? p['new'] : p.votes_old > p.votes_new ? p.old : null;
    });
    return { upgrades: upgrades, pairs: pairs, 'final': finalRec(K, upgrades, pairs, cranes, running) };
  }

  function finalRec(K, upgrades, pairs, cranes, running) {
    var names = {};
    CRITERIA.forEach(function (c) { names[c[0]] = c[1]; });
    var evidence = upgrades.map(function (u) {
      var parts = u.criteria.map(function (c) {
        var t = names[c.key] + ' ' + c.verdict;
        if (c.before !== null && c.after !== null && c.verdict !== 'too few jobs') {
          t += ' (' + pyFixed(c.before, 1) + '% → ' + pyFixed(c.after, 1) + '%)';
        }
        return t;
      });
      var verdict = u.winner !== null ? 'v' + u.winner + ' comes out ahead'
        : u.short ? 'not counted: under ' + K.MIN_DAYS + ' days on one side' : 'no clear winner';
      return K.SHORT[u.crane] + ': v' + u.old + ' → v' + u['new'] + ': ' + parts.join('; ') + ' → ' + verdict;
    });
    if (!upgrades.length) {
      return { best: null, priority: 'LOW', confidence: '', title: 'No crane changed software version in this period',
               evidence: [], action: "Pick a period that includes an upgrade (for example 'All data') to compare versions." };
    }
    var wins = {}, losses = {}, order = [];
    pairs.forEach(function (p) {
      [p.old, p['new']].forEach(function (v) {
        if (order.indexOf(v) < 0) order.push(v);
        if (!(v in wins)) { wins[v] = 0; losses[v] = 0; }
      });
      if (p.winner !== null) {
        wins[p.winner] += 1;
        losses[p.winner === p['new'] ? p.old : p['new']] += 1;
      }
    });
    var unbeaten = order.filter(function (v) { return wins[v] > 0 && losses[v] === 0; }).sort(versionCmp);
    if (!unbeaten.length) {
      return { best: null, priority: 'LOW', confidence: '', title: 'No software version is clearly better yet',
               evidence: evidence, action: 'Keep the current versions and check again as more data comes in.' };
    }
    var best = unbeaten[unbeaten.length - 1];
    // clear needs a win on two cranes, unless only one could be judged
    var judged = upgrades.filter(function (u) { return !u.short && (u.old === best || u['new'] === best); }).length;
    var clear = upgrades.filter(function (u) { return u.winner === best; }).length >= Math.min(2, judged);
    upgrades.forEach(function (u) {
      if (u.winner !== best) return;
      var pro = u['new'] === best ? 'better' : 'worse', con = u['new'] === best ? 'worse' : 'better';
      if (!u.criteria.some(function (c) { return c.verdict === pro; }) ||
          u.criteria.some(function (c) { return c.verdict === con; })) clear = false;
    });
    // a newer version that performs the same as the best one is just as good: keep the newer
    var tied = null, seen = {};
    seen[best] = true;
    for (var i = 0; i < pairs.length; i++) {
      var nxt = pairs.filter(function (p) {
        return p.old === best && p.winner === null && !p.short && !seen[p['new']];
      })[0];
      if (!nxt) break;
      tied = best;
      clear = false;         // it inherits the win, it has not shown one itself
      best = nxt['new'];
      seen[best] = true;
    }
    var others = cranes.filter(function (c) { return running[c] !== undefined && running[c] !== best; })
      .map(function (c) { return K.SHORT[c] + ' (now on v' + running[c] + ')'; });
    return { best: best, priority: clear ? 'GOOD' : 'MEDIUM',
             confidence: clear ? 'Clear result' : 'Tentative — few cranes, or leaning or mixed results; check again with more data',
             title: 'Recommended: v' + best + ' — the best performing software so far' +
                    (tied ? ' (no clear difference from v' + tied + ')' : ''), evidence: evidence,
             action: others.length ? 'Run v' + best + ' on ' + others.join(', ') + '.'
               : 'Keep v' + best + ' on ' + (cranes.length > 1 ? 'all cranes' : K.SHORT[cranes[0]]) + '.' };
  }

  // --------------------------------------------------------------- view ---
  function view(D, sel, preset, dfrom, dto, gran) {
    var K = D.K;
    gran = gran || 'weekly';
    var cranes = sel === 'all' ? K.CRANES.slice() : [sel];
    var custom = Boolean(dfrom || dto);
    var allHist = preset === 'all' && !custom;
    var P = resolvePeriod(D, preset, dfrom, dto), s = P.s, e = P.e;
    var cur = totals(D, cranes, s, e);
    var prev = P.ps !== null ? totals(D, cranes, P.ps, P.pe) : null;
    if (prev !== null && !prev.jobs) prev = null;
    var note = 'Showing ' + P.label + (prev ? ', compared with ' + rangeLabel(P.ps, P.pe) : '') + '.';
    if (allHist && gran !== 'daily' && sel === 'all') {
      note += " The weekly/monthly table and trend also include the legacy report's earlier totals " +
              '(fleet only, without the fault breakdown).';
    }

    var pc = perCrane(D, s, e);
    var worst = null;
    pc.forEach(function (r) {
      if (r.places >= K.MIN_PLACES && (worst === null || r.reseat_pct > worst)) worst = r.reseat_pct;
    });
    var craneRows = [];
    pc.forEach(function (r) {
      if (cranes.length === 1 && cranes.indexOf(r.crane) < 0) return;
      var top = null;
      K.CAUSES.forEach(function (c) { if (r[c[0]] && (top === null || r[c[0]] > top[1])) top = [c[1], r[c[0]]]; });
      var row = { crane: r.crane };
      ['jobs', 'places', 'reseats', 'reseat_pct', 'other_faults', 'other_fault_pct']
        .forEach(function (k) { row[k] = num(r[k]); });
      row.top_cause = top ? top[0] : null;
      row.top_n = top ? top[1] : null;
      row.flag = cranes.length > 1 && worst !== null && r.places >= K.MIN_PLACES && r.reseat_pct === worst;
      craneRows.push(row);
    });
    var fl = zero(K.COUNTS);
    pc.forEach(function (r) {
      if (cranes.indexOf(r.crane) >= 0) K.COUNTS.forEach(function (c) { fl[c] += r[c]; });
    });
    addRates(fl);
    var jobs = jobsIn(D, cranes, s, e);
    // software version: what each crane runs now (and since when), and its stretches in this period
    var running = {}, runFrom = {}, allv = D.jobs.filter(function (j) { return j.ver !== null; });
    allv.forEach(function (j) {
      if (running[j.crane] !== j.ver) runFrom[j.crane] = j.ms;
      running[j.crane] = j.ver;
    });
    craneRows.forEach(function (row) {
      row.running = running[row.crane] || null;
      row.stretches = craneStretches(jobs.filter(function (j) { return j.crane === row.crane; }),
                                     pc.filter(function (r) { return r.crane === row.crane; })[0],
                                     running[row.crane], runFrom[row.crane]);
    });
    var vj = allv.filter(function (j) { return j.date >= s && j.date <= e; });
    var versions = assign({ all: uniqueVersions(allv),
                            scorecard: versionScorecard(K, vj.filter(function (j) { return cranes.indexOf(j.crane) >= 0; })) },
                          versionDecision(K, vj, cranes, running));

    var causeKeys = K.CAUSES.map(function (c) { return c[0]; });
    var scols = ['period', 'source', 'partial', 'jobs', 'picks', 'places', 'reseats', 'reseat_pct',
                 'other_faults', 'other_fault_pct'].concat(causeKeys);
    var tcols = ['period', 'source', 'reseat_pct', 'other_fault_pct'].concat(causeKeys);
    var summ = summary(D, cranes, s, e, gran, allHist);
    var trend = { fleet: outRows(summ.slice().reverse(), tcols) };
    if (cranes.length > 1) {
      trend.per_crane = {};
      cranes.forEach(function (c) {
        trend.per_crane[c] = outRows(summary(D, [c], s, e, gran, allHist).reverse(), tcols);
      });
    }

    var byHour = [];
    for (var hr = 0; hr < 24; hr++) byHour.push({ hour: hr, places: 0, reseats: 0 });
    jobs.forEach(function (j) {
      if (j.mode !== 'place') return;
      var rs = j.out === 'fail_reseat' ? 1 : 0;
      byHour[j.hour].places += 1;
      byHour[j.hour].reseats += rs;
    });

    var dd = dailyIn(D, cranes, s, e).filter(function (r) { return r.p_n !== null; });
    var place = { weekly: [], daily: {} };
    if (dd.length && dd.reduce(function (a, r) { return a + r.p_n; }, 0) > 0) {
      var wk = {};
      dd.forEach(function (r) {
        var w = r.date - monIdx(r.date);
        var g = wk[w] || (wk[w] = zero(K.PLACE_COLS));
        g.week = w;
        K.PLACE_COLS.forEach(function (c) { g[c] += r[c]; });
      });
      var weeks = Object.keys(wk).map(Number).sort(function (a, b) { return a - b; }).map(function (w) {
        wk[w].partial = w < s || w + 6 > e;
        return wk[w];
      });
      place.weekly = outRows(weeks, ['week', 'partial'].concat(K.PLACE_COLS));
      cranes.forEach(function (c) {
        var g = {};
        dd.forEach(function (r) {
          if (r.crane !== c) return;
          var x = g[r.date] || (g[r.date] = zero(K.PLACE_COLS));
          x.date = r.date;
          K.PLACE_COLS.forEach(function (col) { x[col] += r[col]; });
        });
        var rows = Object.keys(g).map(Number).sort(function (a, b) { return a - b; }).map(function (k) { return g[k]; });
        if (rows.length) place.daily[c] = outRows(rows, ['date'].concat(K.PLACE_COLS));
      });
    }

    var f = jobs.filter(function (j) { return j.out !== 'ok'; }).sort(function (a, b) {
      return b.ms - a.ms || (a.id < b.id ? -1 : a.id > b.id ? 1 : 0);
    });
    var failed = f.slice(0, K.FAILED_LIMIT).map(function (j) {
      return { ts: tsText(j.ms), crane: j.crane, job_id: j.id, mode: j.mode, length: j.len, r_coarse: j.r_coarse, r_fine: j.r_fine,
               outcome: j.out, rail_car: j.rail, recording: null };
    });

    var kp = function (t) { var o = {}; K.KPI_KEYS.forEach(function (k) { o[k] = num(t[k]); }); return o; };
    var fleet = {};
    ['jobs', 'places', 'reseats', 'reseat_pct', 'other_faults', 'other_fault_pct']
      .forEach(function (k) { fleet[k] = num(fl[k]); });
    return {
      sel: sel, gran: gran, all_hist: allHist, label: P.label, note: note,
      start: iso(s), end: iso(e),
      prev_start: prev ? iso(P.ps) : null, prev_end: prev ? iso(P.pe) : null,
      kpis: { cur: kp(cur), prev: prev ? kp(prev) : null },
      recs: recommendations(D, cranes, s, e, P.ps, P.pe),
      cranes: craneRows, fleet: fleet,
      summary: outRows(summ, scols),
      // the daily table shown under a weekly/monthly one (the same table when gran is daily)
      summary_daily: gran === 'daily' ? [] : outRows(summary(D, cranes, s, e, 'daily', false), scols),
      summary_total: (function () {
        var o = {};
        K.COUNTS.concat(['reseat_pct', 'other_faults', 'other_fault_pct']).forEach(function (k) { o[k] = num(cur[k]); });
        return o;
      })(),
      versions: versions,
      stale: D.stale.filter(function (r) {
        var d = dayOf(r.start);
        return cranes.indexOf(r.crane) >= 0 && d >= s && d <= e;
      }).sort(function (a, b) { return a.start < b.start ? 1 : a.start > b.start ? -1 : 0; }),
      trend: trend,
      hourly: { by_hour: byHour },
      place: place,
      failed: { total: f.length, rows: failed },
    };
  }

  var api = { decode: decode, view: view, pyFixed: pyFixed, pyRound: pyRound, signed: signed, dayOf: dayOf, iso: iso, fmt: fmt,
              rangeLabel: rangeLabel };
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
  else root.SnapCalc = api;
})(typeof window !== 'undefined' ? window : this);
