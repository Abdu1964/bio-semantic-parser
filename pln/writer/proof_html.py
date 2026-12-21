"""The proof view of the PLN page (pln/writer/pln_visualizer.py):
the stated facts a proof starts from, each rule step with its result and arithmetic (pln/chaining/explain.py), and
the final truth value. Plain JavaScript, put into each page's <script>.

    plnProofHtml(steps, s, c, via, question)   an inferred triple: stated facts → steps → result
    plnFactHtml(stv, note)                     a stated fact: its truth value and where it comes from
"""

PROOF_JS = r"""
function _pEsc(t) { return String(t == null ? '' : t).replace(/[&<>"]/g, function(c) {
  return {'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;'}[c]; }); }
function _pEnt(name, id) {
  return '<span style="color:#e6edf3">' + _pEsc(name) + '</span>' +
         (id && id !== name ? ' <span style="color:#6e7681;font-family:monospace;font-size:10px">' + _pEsc(id) + '</span>' : '');
}
function _pTriple(t, ids) {
  ids = ids || [];
  return _pEnt(t[1], ids[0]) + ' <span style="color:#c084fc">—' + _pEsc(t[0]) + '→</span> ' + _pEnt(t[2], ids[1]);
}
function _pChip(tv, color) {
  return tv ? '<span style="font-family:monospace;font-size:10px;color:' + (color || '#8b949e') +
              ';background:#21262d;border-radius:4px;padding:1px 6px;white-space:nowrap">stv ' +
              tv[0].toFixed(3) + ' ' + tv[1].toFixed(3) + '</span>' : '';
}
function _pCalc(label, text) {
  return '<div style="font-size:10px;line-height:1.5;margin-top:3px"><span style="color:#58a6ff">' + label +
         '</span> <span style="color:#c9d1d9;font-family:monospace">' + _pEsc(text) + '</span></div>';
}
function plnStepsHtml(steps) {
  var stated = [], seen = {};
  steps.forEach(function(st) { st.premises.forEach(function(p) {
    var k = p.triple.join('|');
    if (p.stated && !seen[k]) { seen[k] = 1; stated.push(p); }
  }); });
  var html = '<div style="color:#3fb950;font-size:10px;font-weight:700;text-transform:uppercase;letter-spacing:.05em;margin-bottom:6px">Stated in the papers</div>';
  stated.forEach(function(p) {
    html += '<div style="background:#161b22;border-radius:6px;padding:7px 9px;margin-bottom:6px;border-left:3px solid #238636">' +
            '<div style="font-size:11px;line-height:1.6">' + _pTriple(p.triple, p.ids) + ' ' + _pChip(p.stv, '#3fb950') + '</div>' +
            (p.note ? '<div style="color:#8b949e;font-size:10px;line-height:1.5;margin-top:4px">' + _pEsc(p.note) + '</div>' : '') +
            '</div>';
  });
  steps.forEach(function(st, i) {
    var isLast = i === steps.length - 1;
    var numbers = st.exact
      ? (st.premises.length > 1 ? _pCalc('both hold:', st.both_calc) : '') +
        _pCalc('strength', st.strength_calc) + _pCalc('confidence', st.confidence_calc)
      : (isLast ? (st.petta ? plnPettaHtml(st.petta)
                            : _pCalc('PeTTaChainer', 'computed this value from more than this one proof (merged proofs), ' +
                                                     'so no step-by-step arithmetic is shown')) : '');
    html += '<div style="text-align:center;color:#484f58;font-size:12px;margin:2px 0">↓</div>' +
      '<div style="background:#161b22;border-radius:6px;padding:8px 10px;margin-bottom:6px;border-left:3px solid #a855f7">' +
      '<div style="display:flex;justify-content:space-between;gap:6px;align-items:center">' +
        '<span style="color:#c084fc;font-size:10px;font-weight:700;text-transform:uppercase">Step ' + (i + 1) +
          (st.rule.indexOf('mined_') === 0 ? ' · learned rule' : ' · schema rule') + '</span>' + _pChip(st.rule_stv, '#a855f7') + '</div>' +
      '<div style="font-family:monospace;font-size:10px;color:#a855f7;margin-top:3px;word-break:break-all">' + _pEsc(st.rule) + '</div>' +
      (st.meaning ? '<div style="color:#8b949e;font-size:10px;font-style:italic;margin-top:2px">' + _pEsc(st.meaning) + '</div>' : '') +
      (st.premises.length > 1
        ? '<div style="color:#8b949e;font-size:10px;margin-top:5px;line-height:1.6">uses: ' +
            st.premises.map(function(p) { return _pTriple(p.triple, p.ids) + ' ' + (st.exact || p.stated ? _pChip(p.stv) : ''); }).join('<br>and ') + '</div>'
        : '') +
      '<div style="font-size:11px;line-height:1.6;margin-top:6px">→ ' + _pTriple(st.result, st.result_ids) + ' ' +
        (st.exact || isLast ? _pChip(st.stv, '#c084fc') : '') + '</div>' +
      numbers + '</div>';
  });
  return html;
}
function _pPapers(c) {                        // a confidence in plain words: how many papers' worth of evidence
  var n = c / (1 - c + 1e-9);
  return n >= 0.95 ? 'about ' + n.toFixed(1) + ' papers\u2019 worth of evidence'
                   : 'about ' + n.toFixed(2) + ' of one paper\u2019s worth of evidence';
}
// How PeTTaChainer computed a rule step it does not compute by the plain rule formula (a learned rule):
// its modus ponens weighs the case where the premise does not hold; that term is read back from its result
function plnPettaHtml(t) {
  var f = function(x) { return x.toFixed(3); };
  var row = function(v, color, label, what) {
    return '<div style="display:flex;gap:8px;align-items:baseline;margin-top:4px"><span style="font-family:monospace;color:' + color +
           ';min-width:42px;text-align:right">' + f(v) + '</span><span style="color:#c9d1d9"><b>' + label + '</b> ' + what + '</span></div>';
  };
  var lowC = t.confidence < Math.min(t.premise_c, t.rule_c);
  return '<div style="margin-top:8px;padding:10px 12px;border-radius:8px;background:linear-gradient(180deg,#1f1335,#161b22);' +
           'border:1px solid #a855f755;font-size:11px;line-height:1.55">' +
    '<div style="color:#e9d5ff;font-size:10px;font-weight:700;letter-spacing:.06em;text-transform:uppercase;margin-bottom:8px">' +
      'How PeTTaChainer calculated it</div>' +
    '<div style="color:#8b949e;font-size:10px;margin-bottom:6px">PLN modus ponens: the conclusion can hold because the premise holds, ' +
      'or for some other reason</div>' +
    '<div style="background:#0d1117;border-radius:6px;padding:8px 10px;font-family:monospace;font-size:10.5px;color:#e6edf3;line-height:1.8">' +
      'strength = <span style="color:#a855f7">P(concl | premise)</span> × <span style="color:#3fb950">P(premise)</span><br>' +
      '&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;+ <span style="color:#f0883e">P(concl | no premise)</span> × (1 − <span style="color:#3fb950">P(premise)</span>)<br>' +
      '&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;&nbsp;= <span style="color:#a855f7">' + f(t.rule_s) + '</span> × <span style="color:#3fb950">' + f(t.premise_s) +
      '</span> + <span style="color:#f0883e">' + f(t.otherwise) + '</span> × ' + f(1 - t.premise_s) +
      ' = <b style="color:#c084fc">' + f(t.strength) + '</b></div>' +
    row(t.rule_s, '#a855f7', 'the rule', 'holds this often when the premise holds (its strength)') +
    row(t.premise_s, '#3fb950', 'the premise', 'holds this likely (its strength)') +
    row(t.otherwise, '#f0883e', 'otherwise', 'PeTTaChainer\u2019s estimate of how often the conclusion holds when the premise does not; read back from its result') +
    '<div style="margin-top:8px;padding-top:8px;border-top:1px dashed #a855f744;color:#c9d1d9">' +
      '<b style="color:#c084fc">confidence ' + f(t.confidence) + '</b>: PLN carries the uncertainty of every term through the formula. ' +
      'The premise (' + f(t.premise_c) + ') and the rule (' + f(t.rule_c) + ') are backed by evidence' +
      (lowC ? ', but the \u201cotherwise\u201d estimate rests on almost none, so the result keeps very little: '
            : '; the result keeps ') + _pPapers(t.confidence) + '.</div></div>';
}
function plnProofHtml(steps, s, c, via, question) {
  var last = steps[steps.length - 1];
  return '<div style="padding:10px 12px;background:#0d1117;border-radius:8px;font-family:Inter,system-ui,sans-serif">' +
    '<div style="color:' + (via === 'backward' ? '#22d3ee' : '#c084fc') + ';font-size:10px;font-weight:700;text-transform:uppercase;letter-spacing:.05em;margin-bottom:8px">' +
      (via === 'backward' ? 'Backward chaining proof' : 'Forward chaining proof') + ' · ' + steps.length +
      ' rule' + (steps.length > 1 ? 's' : '') + '</div>' +
    (question ? '<div style="color:#8b949e;font-size:10px;margin-bottom:6px">Proved for the question: <span style="color:#22d3ee">' + _pEsc(question) + '</span></div>' : '') +
    plnStepsHtml(steps) +
    '<div style="margin-top:8px;padding:8px 10px;border-radius:6px;background:#a855f71a;border:1px solid #a855f744;font-size:11px;line-height:1.6;color:#c9d1d9">' +
      '<b style="color:#c084fc">Result (stv ' + s.toFixed(3) + ' ' + c.toFixed(3) + ')</b>' +
        ' <span style="color:#8b949e;font-size:10px">computed by PeTTaChainer</span><br>' +
      'strength ' + s.toFixed(3) + ': how likely it holds' +
        (last.exact ? ' (the rule strengths × the premise strengths along the steps).' : '.') + '<br>' +
      'confidence ' + c.toFixed(3) + ': ' + _pPapers(c) + ' (one paper = 0.5, two = 0.67).' +
    '</div></div>';
}
function plnChannelsHtml(ch, score) {
  ch = ch || {};
  var rows = [['C1', 'Section weight', ch.C1_section_weight, 0.20, 'Results/Tables=100% · Abstract=60% · Discussion=40% · Methods=20%'],
              ['C2', 'Factuality', ch.C2_factuality != null ? ch.C2_factuality : ch.C2_factuality_nli, 0.30, '"demonstrated"=95% · "suggests"=75% · "may"=50% · "unlikely"=20%'],
              ['C3', 'Quantitative evidence', ch.C3_quantitative_evidence, 0.25, 'p≤0.001=100% · p≤0.05=75% · fold-change/OR=70% · none=40%'],
              ['C4', 'Direct co-sentence', ch.C4_direct_claim, 0.15, 'Both entities in same sentence=90% · inferred across sentences=35%'],
              ['C5', 'NLI entailment', ch.C5_nli_entailment != null ? ch.C5_nli_entailment : ch.C5_llm_reliability, 0.10, 'Does the source sentence support the extracted relation?']];
  if (!rows.some(function(r) { return r[2] != null; })) return '';
  return '<div style="margin-top:10px;padding:10px 12px;background:#0d1117;border-radius:8px;border:1px solid #21262d;font-size:11px">' +
    '<div style="color:#8b949e;font-size:10px;font-weight:700;letter-spacing:.06em;text-transform:uppercase;margin-bottom:10px">' +
      'Strength: the 5-channel score (Layer 7)' + (score != null ? ' · ' + Math.round(score * 100) + '%' : '') + '</div>' +
    rows.map(function(r) {
      var v = r[2], pct = v != null ? Math.round(v * 100) : null;
      var clr = v == null ? '#484f58' : v >= 0.75 ? '#238636' : v >= 0.5 ? '#d29922' : '#f85149';
      return '<div style="padding:8px 10px;background:#161b22;border-radius:6px;margin-bottom:6px">' +
        '<div style="display:flex;align-items:center;gap:6px;margin-bottom:3px">' +
          '<span style="color:#58a6ff;font-weight:700;font-family:monospace">' + r[0] + '</span>' +
          '<span style="color:#c9d1d9">' + r[1] + '</span>' +
          '<span style="color:' + clr + ';font-weight:700;font-family:monospace;margin-left:auto">' + (pct != null ? pct + '%' : '—') + '</span>' +
          '<span style="color:#484f58;font-size:10px">w=' + Math.round(r[3] * 100) + '%</span></div>' +
        '<div style="color:#484f58;font-size:10px;line-height:1.4">' + r[4] + '</div>' +
        (pct != null ? '<div style="background:#21262d;border-radius:2px;height:4px;margin-top:4px"><div style="background:' + clr +
                       ';height:4px;border-radius:2px;width:' + pct + '%"></div></div>' : '') + '</div>';
    }).join('') +
    '<div style="color:#484f58;font-size:10px;margin-top:8px">Combined via Open Targets weighted harmonic sum (Ochoa et al. NAR 2021)</div></div>';
}
function plnFactHtml(stv, note) {
  return '<div style="padding:10px 12px;background:#0d1117;border-radius:8px;border-left:3px solid #238636;font-size:11px;line-height:1.6;color:#c9d1d9">' +
    '<div style="font-family:monospace;font-weight:700;color:#3fb950;margin-bottom:4px">(stv ' + stv[0].toFixed(3) + ' ' + stv[1].toFixed(3) + ')</div>' +
    _pEsc(note) + '</div>';
}
"""
