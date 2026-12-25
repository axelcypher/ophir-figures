// Logic of the views that needs no browser and is not in unit.test.mjs: release dates given only
// as a year, and amounts on their way into a form field and back.
import assert from 'node:assert/strict';
import { describe, test } from 'node:test';
import { loadScripts } from './scripts.mjs';

const { run } = loadScripts(['js/core.js', 'js/figures-ui.js', 'js/views.js', 'js/dashboard.js']);
run(`state.boot={user:{id:1},settings:{},conditions:{},statuses:{ordered:'Bestellt',delivered:'Angekommen'},watchlists:[]}`);
const labels = rows => run(`preorderGroups(${JSON.stringify(rows)}).map(group=>group.label)`);
const order = (expected_release, status = 'ordered') => ({ id: 1, status, expected_release });
const year = new Date().getUTCFullYear();

describe('releases in the preorder list', () => {
  test('last year is overdue, next year is not', () => {
    assert.deepEqual(labels([order(`${year - 1}-12`)]), ['Überfällig']);
    assert.deepEqual(labels([order(`${year - 1}`)]), ['Überfällig']);
    assert.deepEqual(labels([order(`${year + 1}`)]), [`${year + 1}`]);
  });

  test('"some time this year" is not overdue', { todo: 'BUG OF-15: „2026“ steht im Vergleich vor „2026-01“ und gilt damit als überfällig' }, () => {
    assert.notDeepEqual(labels([order(`${year}`)]), ['Überfällig']);
  });
});

describe('amounts in form fields', () => {
  test('are written with a comma and full cents, so that they are read back as they were', () => {
    const written = amount => run(`amountValue(${JSON.stringify(amount)})`);
    assert.deepEqual([0, 5, 189.9, 0.05, 1299.95, 19800, 1000000].map(written), ['0', '5', '189,90', '0,05', '1299,95', '19800', '1000000']);
    assert.deepEqual([null, ''].map(written), ['', ''], 'no amount is not zero');
  });
});
