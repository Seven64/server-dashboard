import assert from 'node:assert/strict'
import { test } from 'node:test'

// Die Module werden für Node als Data-URL geladen; ihre DOM-Helfer laufen in diesen Tests nicht.
import { readFileSync } from 'node:fs'
const read = (name) => readFileSync(new URL(`../serverdash/static/${name}`, import.meta.url), 'utf8')
const load = (code) => import(`data:text/javascript,${encodeURIComponent(code)}`)
const ui = await load(read('ui.js'))
const { squarify } = await load(read('treemap.js').replace(/^import .*'\.\/ui\.js'$/m, ''))
const { ticks } = await load(read('chart.js').replace(/^import .*'\.\/ui\.js'$/m, ''))

test('Treemap: Flächen entsprechen den Größen und bleiben im Rahmen', () => {
  const sizes = [600, 300, 200, 90, 40, 9, 1]
  for (const [w, h] of [[800, 400], [300, 900], [500, 500]]) {
    const rects = squarify(sizes, 10, 20, w, h), total = sizes.reduce((a, b) => a + b)
    assert.equal(rects.length, sizes.length)
    rects.forEach(([x, y, rw, rh], i) => {
      assert.ok(Math.abs(rw * rh - (sizes[i] / total) * w * h) < 1e-6)
      assert.ok(x >= 10 - 1e-6 && y >= 20 - 1e-6 && x + rw <= 10 + w + 1e-6 && y + rh <= 20 + h + 1e-6)
    })
    for (let a = 0; a < rects.length; a++) for (let b = a + 1; b < rects.length; b++) {
      const [ax, ay, aw, ah] = rects[a], [bx, by, bw, bh] = rects[b]
      assert.ok(ax + aw <= bx + 1e-6 || bx + bw <= ax + 1e-6 || ay + ah <= by + 1e-6 || by + bh <= ay + 1e-6)
    }
  }
})
test('Treemap: leere und einzelne Ordner', () => {
  assert.deepEqual(squarify([], 0, 0, 10, 10), [])
  assert.deepEqual(squarify([0], 0, 0, 10, 10), [])
  assert.deepEqual(squarify([5], 0, 0, 10, 10), [[0, 0, 10, 10]])
})
test('Achse deckt den Höchstwert ab', () => {
  for (const [max, base] of [[0.3, 10], [7, 10], [99, 10], [1.3e9, 1024], [5e8, 1024], [1.7e11, 1024]]) {
    const t = ticks(max, base)
    assert.ok(t.at(-1) >= max && t.length >= 3 && t.length <= 7, `${max}: ${t}`)
  }
})
test('Größen auf Deutsch', () => {
  assert.equal(ui.bytes(0), '0 B')
  assert.equal(ui.bytes(1536), '2 KB')
  assert.equal(ui.bytes(136 * 2 ** 30), '136,0 GB')
  assert.equal(ui.bytes(null), '–')
  assert.equal(ui.percent(4.25), '4,3 %')
})
