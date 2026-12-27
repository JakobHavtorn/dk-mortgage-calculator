// Tests of templates/shared.js. Run them with `make test-js`; they need only Node.js.
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {test} from 'node:test';
import vm from 'node:vm';

const source = readFileSync(new URL('../src/boligregner/templates/shared.js', import.meta.url), 'utf8');

/** Load the script as a page does, with the globals that the tested functions use. */
function loadPage({hash = '', respond} = {}) {
  const page = vm.createContext({
    URLSearchParams,
    location: {hash},
    fetch: async (url, options) => respond(url, options),
    FACTS: {tax_nedslag_limits: {one_person: 50000, couple: 100000, flat: null}},
  });
  vm.runInContext(source, page);
  return page;
}
const response = (status, body) => ({ok: status < 400, status, json: async () => body});

test('escapeHtml makes text safe in HTML and in attributes', () => {
  assert.equal(loadPage().escapeHtml(`<img src="x" onerror='a&b'>`), '&lt;img src=&quot;x&quot; onerror=&#39;a&amp;b&#39;&gt;');
});

test('numbers use Danish separators', () => {
  const page = loadPage();
  assert.equal(page.fmtDKK('2546000.49'), '2.546.000');
  assert.equal(page.fmtPct('0.0536'), '5,36%');
  assert.equal(page.fmtKurs('94.5'), '94,50');
});

test('fmtShock keeps the sign and the decimals', () => {
  const page = loadPage();
  assert.deepEqual(['-0.005', '0', '0.0025', '0.07'].map(page.fmtShock), ['-0,5%', '+0%', '+0,25%', '+7%']);
});

test('a calculation survives the trip through the URL', () => {
  const input = {rate_shocks: ['-0.01', '0', '0.01', '0.03'], alternatives: [{label: 'Lån & "50% #1" +', components: []}]};
  const hash = loadPage().calculationFragment(input);
  assert.equal(JSON.stringify(loadPage({hash}).calculationFromUrl()), JSON.stringify(input));
});

test('calculationFromUrl returns null without a calculation and throws on an unreadable one', () => {
  assert.equal(loadPage().calculationFromUrl(), null);
  for (const json of ['{x', 'null', '{}', '{"alternatives":[null]}', '{"alternatives":[{"label":"a"}]}']) {
    const hash = '#beregning=' + encodeURIComponent(json);
    assert.throws(() => loadPage({hash}).calculationFromUrl(), /kan ikke læses/, json);
  }
});

test('fetchResult sends the input without the fields of the form', async () => {
  let sent;
  const page = loadPage({respond: (url, options) => { sent = JSON.parse(options.body); return response(200, {}); }});
  await page.fetchResult({desired_provenu: '1', _property_value: 2, _savings: 3});
  assert.deepEqual(sent, {desired_provenu: '1'});
});

test('fetchResult turns a failed response into a message', async () => {
  const fail = (status, body) => loadPage({respond: () => response(status, body)}).fetchResult({});
  await assert.rejects(fail(422, {detail: [{msg: 'extra field'}]}), /Beregningen er ugyldig/);
  await assert.rejects(fail(422, {detail: 'fra motoren'}), /fra motoren/);
  await assert.rejects(fail(500, {}), /HTTP 500/);
});

test('taxNote takes the limit from FACTS', () => {
  const page = loadPage();
  assert.match(page.taxNote({tax_deduction: 'couple'}), /ægtepar, .* over 100\.000 kr\./);
  assert.match(page.taxNote({tax_deduction: 'flat'}), /flad skatteprocent/);
});

test('horizonTable has one row per rate shock', () => {
  const html = loadPage().horizonTable([{rate_shock: '-0.01', indfrielseskurs: '100'}, {rate_shock: '0.03', indfrielseskurs: '91.5'}]);
  assert.equal(html.match(/<tr>/g).length, 3);
  assert.match(html, /<td>\+3%<\/td>/);
});
