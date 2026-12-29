// The dialogs that write: what is saved is what was meant, an untouched dialog changes nothing,
// "Rückgängig" brings back what was there, and texts from the shared catalogue stay texts.
// A known fault would be marked { todo: 'BUG OF-…' }: it fails today, and the mark goes with the fault.
import assert from 'node:assert/strict';
import { after, before, beforeEach, describe, test } from 'node:test';
import { chromePath, startBrowser, startServer } from './harness.mjs';

const MIKU = 1, FRIEREN = 2, REM = 3, MIKASA = 4, TWINS = 5;
const skip = !chromePath() && !process.env.CI ? 'Chrome not found' : false;
const js = JSON.stringify;

describe('dialogs in the browser', { skip }, () => {
  let server, page;

  before(async () => {
    server = await startServer();
    page = await startBrowser();
    await page.login(server.base, 'demo', 'figuren-1234');
  });
  after(async () => { await page?.close(); server?.stop(); });
  beforeEach(async () => {
    page.problems.splice(0);
    await page.evaluate(`(()=>{while(document.querySelector('.dl-modal-overlay'))closeDialog();if(state.modalFigure)closeOverlay('figure-modal');document.querySelectorAll('.toast').forEach(toast=>toast.remove());return 1})()`);
  });

  const click = async selector => { await shown(selector); await page.evaluate(`(document.querySelector(${js(selector)}).click(),1)`); };
  const fill = (selector, value) => page.evaluate(`(()=>{const field=document.querySelector(${js(selector)});field.value=${js(value)};field.dispatchEvent(new Event('input'));field.dispatchEvent(new Event('change'));return 1})()`);
  const shown = selector => page.waitFor(`Boolean(document.querySelector(${js(selector)}))`, { message: selector });
  const gone = selector => page.waitFor(`!document.querySelector(${js(selector)})`, { message: `${selector} to close` });
  // Straight to the server, as the app itself asks: path, and for a write the method and the body.
  const api = (path, method, body) => page.evaluate(`api(${js(path)}${method ? `,{method:${js(method)}${body ? `,body:${js(js(body))}` : ''}}` : ''})`);
  const figure = id => api(`/api/figures/${id}`);
  const copies = async id => (await figure(id)).entries;
  async function open(id, tab) {
    await page.evaluate(`openFigure(${id}${tab ? `,${js(tab)}` : ''}).then(()=>1)`);
    await page.waitFor(`state.modalFigure?.id===${id}&&!document.querySelector('#figure-modal').classList.contains('hidden')`, { message: 'the figure to open' });
  }
  const undo = async () => {
    await page.waitFor(`[...document.querySelectorAll('.toast button')].some(button=>button.innerText==='Rückgängig')`, { message: 'the offer to undo' });
    await page.evaluate(`([...document.querySelectorAll('.toast button')].find(button=>button.innerText==='Rückgängig').click(),1)`);
  };

  test('saving an untouched dialog changes nothing', async () => {
    await api(`/api/figures/${MIKU}`, 'PATCH', { original_name: '初音ミク', msrp: 19800, msrp_currency: 'JPY', height_mm: 230, release_date: '2025-03-14',
      source_url: 'https://shop.example.test/miku?a=1&b=2', attributes: { Sockel: 'rund, 12 cm' }, description: 'Zeile 1\nZeile 2 mit "Zitat" & <Klammern>' });
    await api('/api/collection', 'POST', { figure_id: MIKU, quantity: 2, condition: 'loose', purchase_price: '1.299,95', purchased_at: '2024-02-29', shop: 'Laden "Süd"',
      location: 'Vitrine 2', notes: 'Kratzer; links\nKarton fehlt' });
    await api('/api/preorders', 'POST', { figure_id: MIKU, shop: "Mike's", order_number: 'A-1', ordered_at: '2025-11-30', price: '250,5', shipping: 15, paid: 100,
      expected_release: '2099-10', tracking: 'DE 1', notes: 'Anzahlung\nüberwiesen' });
    const withoutStamps = value => JSON.parse(js(value, (key, inner) => key === 'updated_at' ? undefined : inner));
    const before = withoutStamps(await figure(MIKU));

    await open(MIKU, 'copies');
    await click('[data-edit-entry]');
    await shown('#entry-save');
    assert.equal(await page.evaluate(`document.querySelector('#entry-dialog [data-field="purchase_price"]').value`), '1299,95');
    await click('#entry-save');
    await gone('#entry-dialog');

    await open(MIKU, 'preorders');
    await click('[data-edit-preorder]');
    await click('#preorder-save');
    await gone('#preorder-dialog');

    await click('[data-figure-action="edit"]');
    await click('#figure-save');
    await gone('#figure-form');

    assert.deepEqual(withoutStamps(await figure(MIKU)), before);
    assert.deepEqual(page.problems.splice(0), []);
  });

  test('a removed copy comes back as it was', async () => {
    await api('/api/collection', 'POST', { figure_id: FRIEREN, quantity: 3, condition: 'sealed', purchase_price: '45,50', purchased_at: '2025-03', shop: 'AmiAmi', location: 'Regal', notes: 'Geschenk' });
    const fields = ({ quantity, condition, purchase_price, purchased_at, shop, location, notes }) => ({ quantity, condition, purchase_price, purchased_at, shop, location, notes });
    const [before] = await copies(FRIEREN);
    await open(FRIEREN, 'copies');
    await click('[data-delete-entry]');
    await page.waitFor(`state.modalFigure?.entries?.length===0`, { message: 'the copy to go' });
    assert.deepEqual(await copies(FRIEREN), []);
    await undo();
    await page.waitFor(`state.modalFigure?.entries?.length===1`, { message: 'the copy to come back' });
    assert.deepEqual((await copies(FRIEREN)).map(fields), [fields(before)]);
    assert.deepEqual(page.problems.splice(0), []);
  });

  test('a removed copy that comes back still belongs to its preorder', async () => {
    const order = await api('/api/preorders', 'POST', { figure_id: REM, price: 60, status: 'delivered' });
    await open(REM, 'copies');
    await click('[data-delete-entry]');
    await page.waitFor(`state.modalFigure?.entries?.length===0`, { message: 'the copy to go' });
    await undo();
    await page.waitFor(`state.modalFigure?.entries?.length===1`, { message: 'the copy to come back' });
    // A correction of the order reaches the copy it booked, and does not book a second one.
    await api(`/api/preorders/${order.id}`, 'PATCH', { price: 66 });
    assert.deepEqual((await copies(REM)).map(copy => copy.purchase_price), [66]);
  });

  test('every wishlist keeps its own target price and note', async () => {
    const second = await api('/api/watchlists', 'POST', { name: 'Später' });
    await page.evaluate(`refreshCounts().then(()=>1)`);
    const own = (await page.evaluate(`state.boot.watchlists`)).find(list => list.id !== second.id);
    await api(`/api/watchlists/${own.id}/figures`, 'POST', { figure_id: MIKASA, target_price: 100, note: 'nur mit Karton' });
    await api(`/api/watchlists/${second.id}/figures`, 'POST', { figure_id: MIKASA, target_price: 50, note: 'gebraucht' });
    const wishes = async () => Object.fromEntries((await figure(MIKASA)).lists.map(list => [list.list_id, [list.target_price, list.note]]));
    const before = await wishes();
    await page.evaluate(`(openWishDialog(${MIKASA}),1)`);
    await click('#wish-save');
    await gone('#wish-dialog');
    assert.deepEqual(await wishes(), before);
    // A changed field goes to both lists, the other field stays each list's own.
    await page.evaluate(`(openWishDialog(${MIKASA}),1)`);
    await shown('#wish-save');
    await fill('#wish-dialog [data-field="target_price"]', '80');
    await click('#wish-save');
    await gone('#wish-dialog');
    assert.deepEqual(await wishes(), { [own.id]: [80, 'nur mit Karton'], [second.id]: [80, 'gebraucht'] });
  });

  test('a wish that is refused leaves no empty list behind', async () => {
    const names = () => page.evaluate(`api('/api/watchlists').then(answer=>(answer.lists||answer).map(list=>list.name))`);
    const before = await names();
    await page.evaluate(`(openWishDialog(${TWINS}),1)`);
    await shown('#wish-save');
    await fill('#wish-new-list', 'Gebraucht suchen');
    await fill('#wish-dialog [data-field="target_price"]', 'ca. 50');
    await click('#wish-save');
    await page.waitFor(`document.querySelector('.toast')`, { message: 'the message' });
    assert.deepEqual(await names(), before);
  });

  test('the heart of a figure on a second list takes it off that list', async () => {
    const second = await api('/api/watchlists', 'POST', { name: 'Geburtstag' });
    await api(`/api/watchlists/${second.id}/figures`, 'POST', { figure_id: TWINS, target_price: 150 });
    await page.evaluate(`refreshCounts().then(()=>1)`);
    await page.route('watchlist', second.id);
    await click(`.fig-tile[data-figure="${TWINS}"] [data-wish].active`);
    await page.waitFor(`document.querySelector('.toast')`, { message: 'the answer' });
    assert.deepEqual((await figure(TWINS)).lists, []);
  });

  test('the heart in the catalogue shows the lists of a figure that is only on a second one', async () => {
    const second = await api('/api/watchlists', 'POST', { name: 'Messe' });
    await api(`/api/watchlists/${second.id}/figures`, 'POST', { figure_id: TWINS });
    await page.evaluate(`refreshCounts().then(()=>1)`);
    await page.route('catalog');
    await click(`.fig-tile[data-figure="${TWINS}"] [data-wish].active`);
    await shown(`#wish-dialog [data-wish-list="${second.id}"]:checked`);
    assert.deepEqual((await figure(TWINS)).lists.map(list => list.list_id), [second.id]);
    await api(`/api/watchlists/${second.id}`, 'DELETE');
    await page.evaluate(`refreshCounts().then(()=>1)`);
  });

  test('a restore is previewed, replaces the collection and can be taken back', async () => {
    const id = (await api('/api/figures', 'POST', { name: 'Aus der Sicherung', manufacturer: 'Alter' })).id;
    const own = await api('/api/collection', 'POST', { figure_id: id, purchase_price: 80, location: 'Regal' });
    const collection = async () => (await page.evaluate(`api('/api/export.json').then(backup=>backup.collection.map(({quantity,purchase_price,location,notes})=>({quantity,purchase_price,location,notes})))`));
    const before = await collection();
    const backup = { ...await api('/api/export.json'), collection: [{ figure_ref: id, quantity: 2, condition: 'boxed', purchase_price: 75, location: 'Kiste' }], preorders: [], watchlists: [] };
    const choose = content => page.evaluate(`(()=>{const files=new DataTransfer();files.items.add(new File([${js(content)}],'sicherung.json',{type:'application/json'}));
      const input=document.querySelector('#import-json-file');input.files=files.files;input.dispatchEvent(new Event('change'));return 1})()`);
    await page.evaluate(`(openImportExport('import'),1)`);
    assert.equal(await page.evaluate(`document.querySelector('#apply-import').disabled`), true, 'nothing chosen yet');
    await choose('{"collection": [');
    await page.waitFor(`/Keine gültige JSON-Datei/.test(document.querySelector('#import-preview').innerText)`, { message: 'half a file to be refused' });
    assert.equal(await page.evaluate(`document.querySelector('#apply-import').disabled`), true);
    await choose(js(backup));
    await page.waitFor(`!document.querySelector('#apply-import').disabled`, { message: 'the preview' });
    assert.match(await page.evaluate(`document.querySelector('#import-preview').innerText`), /davon 0 neu für den Katalog · 1 Sammlungseintrag/);
    assert.deepEqual(await collection(), before, 'a preview changes nothing');
    await page.evaluate(`(document.querySelector('input[name="strategy"][value="replace"]').checked=true,1)`);
    await click('#apply-import');
    await page.waitFor(`document.querySelector('#import-modal').classList.contains('hidden')`, { message: 'the restore' });
    assert.deepEqual(await collection(), [{ quantity: 2, purchase_price: 75, location: 'Kiste', notes: '' }]);
    await undo();
    await page.waitFor(`[...document.querySelectorAll('.toast')].some(toast=>/rückgängig gemacht/.test(toast.innerText))`, { message: 'the restore to be taken back' });
    assert.deepEqual(await collection(), before);
    assert.ok(own.id);
    assert.deepEqual(page.problems.splice(0), []);
  });

  test('deleting asks first, and a booked copy outlives its preorder', async () => {
    const id = (await api('/api/figures', 'POST', { name: 'Zum Löschen' })).id;
    await api('/api/preorders', 'POST', { figure_id: id, price: 40, status: 'delivered' });
    const answer = yes => page.evaluate(`(window.asked=[],window.confirm=question=>{asked.push(question);return ${yes}},1)`);
    const remove = async () => { await open(id, 'preorders'); await click('[data-edit-preorder]'); await click('#preorder-delete'); };
    await answer(false);
    await remove();
    assert.match(await page.evaluate(`asked.join()`), /bleiben in der Sammlung/);
    assert.equal((await figure(id)).preorders.length, 1);
    await page.evaluate(`(closeDialog(),1)`);
    await answer(true);
    await remove();
    await gone('#preorder-dialog');
    const { entries, preorders } = await figure(id);
    assert.deepEqual([entries.length, entries[0].preorder_id, preorders.length], [1, null, 0]);
    assert.deepEqual(page.problems.splice(0), []);
  });

  test('a figure leaves the catalogue only after a yes', async () => {
    const id = (await api('/api/figures', 'POST', { name: 'Doppelt angelegt' })).id;
    const known = () => page.evaluate(`api('/api/figures').then(answer=>answer.figures.some(figure=>figure.id===${id}))`);
    const answer = yes => page.evaluate(`(window.asked=[],window.confirm=question=>{asked.push(question);return ${yes}},1)`);
    await open(id, 'info');
    await answer(false);
    await click('#figure-delete');
    assert.match(await page.evaluate(`asked.join()`), /Doppelt angelegt.*endgültig/);
    assert.equal(await known(), true);
    await answer(true);
    await click('#figure-delete');
    await page.waitFor(`!state.modalFigure`, { message: 'the figure to close' });
    assert.equal(await known(), false);
    assert.deepEqual(page.problems.splice(0), []);
  });

  test('a figure that is in the catalogue already is only entered again on purpose', async () => {
    await page.evaluate(`(openFigureForm({name:'figma Rem',manufacturer:'Max Factory'}),1)`);
    await click('#figure-save');
    await shown('#figure-force');
    assert.match(await page.evaluate(`document.querySelector('#import-result').innerText`), /Schon im Katalog\?/);
    const named = () => page.evaluate(`api('/api/figures').then(answer=>answer.figures.filter(figure=>figure.name==='figma Rem').length)`);
    assert.equal(await named(), 1);
    await click('#figure-force');
    await gone('#figure-form');
    assert.equal(await named(), 2);
    assert.deepEqual(page.problems.splice(0), []);
  });

  test('the currencies to choose from are text', async () => {
    await page.evaluate(`(openFigureForm({name:'Neu',msrp:5,msrp_currency:'<b>x</b>'}),1)`);
    await shown('#figure-save');
    assert.equal(await page.evaluate(`document.querySelector('#figure-form [data-field="msrp_currency"]').value`), '<b>x</b>');
    await page.evaluate(`(document.querySelector('#figure-form').remove(),1)`);
    assert.deepEqual(page.problems.splice(0), []);
  });

  test('a price in a currency the form does not know keeps it', async () => {
    await api(`/api/figures/${TWINS}`, 'PATCH', { msrp: 899, msrp_currency: 'SEK' });
    await open(TWINS);
    await click('[data-figure-action="edit"]');
    await shown('#figure-save');
    await fill('#figure-form [data-field="description"]', 'Nur die Beschreibung geändert');
    await click('#figure-save');
    await gone('#figure-form');
    const { msrp, msrp_currency, description } = await figure(TWINS);
    assert.deepEqual([msrp, msrp_currency, description], [899, 'SEK', 'Nur die Beschreibung geändert']);
  });

  test('an unfinished source link does not lock the info tab', async () => {
    await open(TWINS, 'copies');
    await page.evaluate(`(state.modalFigure.source_url='https://',1)`);   // as the catalogue may have it
    await click('[data-figure-tab="info"]');
    assert.ok(await page.evaluate(`Boolean(document.querySelector('#figure-tab-body .fig-facts'))`));
    assert.deepEqual(page.problems.splice(0), []);
  });

  test('a second click on the save button adds nothing twice', async () => {
    const twice = selector => page.evaluate(`(()=>{const button=document.querySelector(${js(selector)});button.click();button.click();return 1})()`);
    const id = (await api('/api/figures', 'POST', { name: 'Doppelklick' })).id;
    await open(id);
    await click('[data-figure-action="copy"]');
    await shown('#entry-save');
    await twice('#entry-save');
    await gone('#entry-dialog');
    await click('[data-figure-action="preorder"]');
    await shown('#preorder-save');
    await twice('#preorder-save');
    await gone('#preorder-dialog');
    const { entries, preorders } = await figure(id);
    assert.deepEqual([entries.length, preorders.length], [1, 1]);
  });

  describe('texts from other accounts', () => {
    const evil = field => `"><img src=x onerror="window.pwned='${field}'"><b data-injected="${field}">${field}</b>`;
    const fields = ['name', 'original_name', 'characters', 'series', 'manufacturer', 'brand', 'category', 'line', 'scale', 'edition', 'sculptor', 'material', 'description'];
    const clean = async where => assert.deepEqual(await page.evaluate(`[window.pwned??null,[...document.querySelectorAll('[data-injected]')].map(element=>element.dataset.injected)]`), [null, []], where);
    let id, list;

    before(async () => {
      id = (await api('/api/figures', 'POST', { ...Object.fromEntries(fields.map(field => [field, evil(field)])), attributes: { [evil('key')]: evil('value') },
        source_url: 'https://example.test/"><b data-injected="link">' })).id;
      await api('/api/collection', 'POST', { figure_id: id, shop: evil('shop'), location: evil('location'), notes: evil('notes') });
      await api('/api/preorders', 'POST', { figure_id: id, shop: evil('order shop'), order_number: evil('order'), tracking: evil('tracking'), notes: evil('order notes') });
      await api(`/api/figures/${id}/prices`, 'POST', { amount: 5, note: evil('price note') });
      list = (await api('/api/watchlists', 'POST', { name: evil('list') })).id;
      await api(`/api/watchlists/${list}/figures`, 'POST', { figure_id: id, note: evil('wish note') });
      await page.evaluate(`refreshCounts().then(()=>1)`);
    });

    test('stay texts in every view', async () => {
      for (const route of ['dashboard', 'catalog', 'collection', 'preorders']) {
        await page.route(route);
        assert.match(await page.evaluate(`document.querySelector('#content').innerText`), /<b data-injected=/, `${route} shows the figure`);
        await clean(route);
      }
      await page.route('watchlist', list);
      await clean('watchlist');
      for (const kind of ['series', 'brand', 'manufacturer', 'line']) {
        await page.route('catalog');
        await click(`[data-group-by="${kind}"]`);
        await shown('.fig-group-tile');
        await clean(`groups by ${kind}`);
      }
      await click('[data-group-by=""]');
      assert.deepEqual(page.problems.splice(0), []);
    });

    test('stay texts in every tab and dialog of the figure', async () => {
      for (const tab of ['copies', 'preorders', 'value', 'lists', 'info']) {
        await open(id);
        await click(`[data-figure-tab="${tab}"]`);
        await clean(tab);
      }
      for (const dialog of [`openEntryDialog(state.modalFigure,state.modalFigure.entries[0])`, `openPreorderDialog(state.modalFigure,state.modalFigure.preorders[0])`,
        `openWishDialog(${id})`, `openImageDialog(state.modalFigure)`, `openFigureForm(state.modalFigure,{figureId:${id}})`]) {
        await page.evaluate(`(${dialog},1)`);
        await shown('.dl-modal-overlay .dl-control');
        await clean(dialog);
        await page.evaluate(`(closeDialog(),1)`);
      }
      assert.deepEqual(page.problems.splice(0), []);
    });

    // Last, it leaves the app.
    test('stay texts on the public profile', async () => {
      await api('/api/account/public-profile', 'PUT', { enabled: true, slug: 'alex', show_wishlist: true });
      await page.goto(`${server.base}/u/alex`);
      await page.waitFor(`/<b data-injected=/.test(document.body.innerText)`, { message: 'the figure on the public profile' });
      await clean('public profile');
      assert.deepEqual(page.problems.splice(0), []);
    });
  });
});
