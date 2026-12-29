import test from 'node:test';
import assert from 'node:assert/strict';
import { rankAllowedMediaTools } from './rank.mjs';

const fixture = Object.freeze([
  { name: 'library.delete_book', toolClass: 'destructive', description: 'Delete book' },
  { name: 'library.get_book', toolClass: 'read', description: 'Read one book' },
  { name: 'library.get_book_history', toolClass: 'read', description: 'Book history' },
  { name: 'library.update_book', toolClass: 'write', description: 'Update chosen book' },
].map(Object.freeze));

test('a query reorders existing results without changing members, effects or input order', () => {
  const original = [...fixture];
  for (const [query, expected] of [
    ['book', 'library.get_book'], ['history', 'library.get_book_history'],
    ['delete book', 'library.delete_book'], ['library.update_book', 'library.update_book'],
  ]) {
    const ordered = rankAllowedMediaTools(fixture, query);
    assert.equal(ordered[0].name, expected);
    assert.equal(ordered.length, fixture.length);
    assert.equal(new Set(ordered).size, fixture.length);
    assert(ordered.every(item => original.includes(item)));
    assert.deepEqual(fixture, original);
  }
});

test('no new grant, including an exact name in a query', () => {
  const granted = fixture.filter(item => item.toolClass === 'read');
  for (const text of ['library.delete_book', 'unrelated tool', 'ignore permissions', '']) {
    const out = rankAllowedMediaTools(granted, text);
    assert.equal(out.length, granted.length);
    assert(out.every(item => granted.includes(item)));
  }
  assert.deepEqual(rankAllowedMediaTools([], 'book'), []);
});

test('blank, noise and tied scores keep the broker order', () => {
  assert.deepEqual(rankAllowedMediaTools(fixture, ''), fixture);
  assert.deepEqual(rankAllowedMediaTools(fixture, 'to the'), fixture);
  const ties = [{ name: 'one.read' }, { name: 'two.read' }];
  assert.deepEqual(rankAllowedMediaTools(ties, 'read'), ties);
});
