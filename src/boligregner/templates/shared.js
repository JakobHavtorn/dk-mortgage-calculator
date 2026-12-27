// Shared by results.html and alternative.html. base.html includes it after FACTS (page_facts.py).
// Plain JavaScript without Jinja, so that `node --test` can load it.

const ALT_COLORS = ['navy', 'cyan', 'lime', 'amber', 'purple'];

/** Start what both pages need: the theme, and a reload when the calculation in the URL changes. */
function startPage() {
  initTheme();
  window.addEventListener('hashchange', () => location.reload());
}

// ── HTML ──
const HTML_ESCAPES = {'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'};
/** Escape a value for HTML text and for quoted attributes. */
function escapeHtml(value) { return String(value).replace(/[&<>"']/g, c => HTML_ESCAPES[c]); }
function colorDot(altIndex) { return '<span class="dot dot-' + ALT_COLORS[altIndex % ALT_COLORS.length] + '"></span>'; }

// ── Number formatting ──
function fmtDKK(v) { return Number(v).toLocaleString('da-DK', {maximumFractionDigits: 0}); }
function fmtKurs(v) { return Number(v).toFixed(2).replace('.', ','); }
function fmtPct(v) { return (Number(v) * 100).toFixed(2).replace('.', ',') + '%'; }
/** Return a rate change with its sign, for example +0,5%. */
function fmtShock(v) {
  const n = Number(v) * 100;
  return (n >= 0 ? '+' : '') + n.toLocaleString('da-DK', {maximumFractionDigits: 2}) + '%';
}

// ── Theme ──
const THEME_KEY = 'boligregner-theme';
function isDarkTheme() { return document.documentElement.getAttribute('data-theme') === 'dark'; }
function setTheme(dark) {
  if (dark) document.documentElement.setAttribute('data-theme', 'dark');
  else document.documentElement.removeAttribute('data-theme');
  document.getElementById('theme-label').textContent = dark ? 'Lyst tema' : 'Mørkt tema';
}
/** Use the saved theme. Follow the theme of the OS as long as none is saved. */
function initTheme() {
  const osTheme = window.matchMedia('(prefers-color-scheme: dark)');
  const saved = localStorage.getItem(THEME_KEY);
  setTheme(saved ? saved === 'dark' : osTheme.matches);
  osTheme.addEventListener('change', (e) => {
    if (!localStorage.getItem(THEME_KEY)) setTheme(e.matches);
  });
}
function toggleTheme() {
  const dark = !isDarkTheme();
  localStorage.setItem(THEME_KEY, dark ? 'dark' : 'light');
  setTheme(dark);
}

// ── Calculation in the URL fragment ──
// The browser never sends the fragment to the server.
/** Return the CalculatorInput in the URL, or null if there is none. Throws if it is unreadable. */
function calculationFromUrl() {
  const json = new URLSearchParams(location.hash.slice(1)).get('beregning');
  if (json === null) return null;
  let input = null;
  try { input = JSON.parse(json); } catch (e) { /* reported below */ }
  const alternatives = input?.alternatives;
  if (!Array.isArray(alternatives) || !alternatives.every(a => Array.isArray(a?.components))) {
    throw new Error('Beregningen i linket kan ikke læses.');
  }
  return input;
}
/** Return the URL fragment that carries a CalculatorInput. */
function calculationFragment(input) {
  return '#' + new URLSearchParams({beregning: JSON.stringify(input)});
}

// ── API ──
/** Return the request body for the API: the CalculatorInput without the fields that only the form uses. */
function requestBody(input) {
  const {_property_value, _savings, ...calculatorInput} = input;
  return JSON.stringify(calculatorInput);
}
/** Return the message for a failed API response. Validation errors have a list as detail. */
async function apiErrorMessage(resp) {
  const err = await resp.json().catch(() => ({}));
  if (Array.isArray(err.detail)) return 'Beregningen er ugyldig. Et gemt link fra en ældre version virker ikke længere.';
  return err.detail || ('HTTP ' + resp.status);
}
/** Return the CalculatorResult for a CalculatorInput. Throws with a message for the user. */
async function fetchResult(input) {
  const resp = await fetch('/api/calculate', {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: requestBody(input),
  });
  if (!resp.ok) throw new Error(await apiErrorMessage(resp));
  return resp.json();
}
async function fetchDefaultExample() {
  const resp = await fetch('/api/presets/default');
  if (!resp.ok) throw new Error('Kunne ikke hente preset: ' + resp.status);
  return resp.json();
}

/** Show an error in place of the results. */
function showError(msg) {
  const el = document.getElementById('error');
  el.textContent = 'Fejl: ' + msg;
  el.style.display = 'block';
  document.getElementById('results').innerHTML = '';
}
function clearError() { document.getElementById('error').style.display = 'none'; }

// ── Parts of the results ──
const BORROWERS = {one_person: 'én person', couple: 'ægtepar'};
/** Return a note with the tax rule used for the after-tax results. */
function taxNote(result) {
  const limit = FACTS.tax_nedslag_limits[result.tax_deduction];
  const note = limit === null
    ? 'Efter skat: flad skatteprocent af al rente og bidrag, som boligregner.dk ser ud til at bruge. Skattereglerne giver mindre for større lån.'
    : 'Efter skat: ' + BORROWERS[result.tax_deduction] + ', med lavere skatteprocent af rente og bidrag over ' + fmtDKK(limit) + ' kr. om året. boligregner.dk ser ud til at bruge en flad sats, så større lån afviger.';
  return '<p class="tax-note">' + escapeHtml(note) + '</p>';
}

const HORIZON_COLUMNS = [
  ['Renteændring', sc => fmtShock(sc.rate_shock)],
  ['Ydelse start (kr./md)', sc => fmtDKK(sc.monthly_ydelse_start_after_tax)],
  ['Ydelse slut (kr./md)', sc => fmtDKK(sc.monthly_ydelse_end_after_tax)],
  ['Rente i alt', sc => fmtDKK(sc.rente_and_bidrag_total_after_tax)],
  ['Afdrag i alt', sc => fmtDKK(sc.afdrag_total)],
  ['Ydelse i alt', sc => fmtDKK(sc.ydelse_total_after_tax)],
  ['Restgæld', sc => fmtDKK(sc.restgaeld)],
  ['Gns. kurs', sc => fmtKurs(sc.indfrielseskurs)],
  ['Indfrielse', sc => fmtDKK(sc.indfrielse)],
  ['Periodeomk.', sc => fmtDKK(sc.periodeomkostning)],
];
/** Return the table with one row per rate shock of an alternative. */
function horizonTable(scenarios) {
  const head = HORIZON_COLUMNS.map(([title]) => '<th>' + title + '</th>').join('');
  const rows = scenarios.map(sc => '<tr>' + HORIZON_COLUMNS.map(([, format], i) => '<td' + (i ? ' class="num"' : '') + '>' + format(sc) + '</td>').join('') + '</tr>');
  return '<div class="card"><table><thead><tr>' + head + '</tr></thead><tbody>' + rows.join('') + '</tbody></table></div>';
}
