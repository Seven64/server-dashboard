// Belegungskarte: verschachtelte Rechtecke wie in WinDirStat, Fläche = Größe, Farbe = Dateiart.
// Knoten: [Name, Bytes, Kategorie, Dateien, Kinder | 1 (gekürzt) | 0 (leer) | null (Datei)]
import { bytes, count, css, h, hideTip, tip } from './ui.js'

export const CATEGORIES = ['Medien und Dokumente', 'Container-Images', 'System und Programme', 'Archive und Backups',
  'Datenbanken', 'Logs', 'Code und Web', 'Sonstiges']
export const isDir = (node) => node[4] !== null
export const label = (node) => node[0] || `Kleinere Einträge (${count(node[3])} Dateien)`
export const colorVar = (category) => (category === 7 ? '--chart-other' : `--chart-${category + 1}`)

const HEAD = 18, GAP = 2, MIN = 4

/** Squarified Treemap (Bruls, Huizing, van Wijk): hält die Rechtecke möglichst quadratisch. */
export function squarify(sizes, x, y, w, height) {
  const out = []
  const total = sizes.reduce((a, b) => a + b, 0)
  if (!total || w <= 0 || height <= 0) return out
  const scale = (w * height) / total
  let i = 0
  while (i < sizes.length) {
    const side = Math.min(w, height)
    let sum = 0, best = Infinity, end = i
    while (end < sizes.length) {
      const next = sum + sizes[end] * scale
      const thick = next / side
      const worst = Math.max((sizes[i] * scale) / thick / thick, (thick * thick) / (sizes[end] * scale || 1e-9))
      if (worst > best) break
      best = worst
      sum = next
      end++
    }
    const thick = sum / side
    let offset = 0
    for (; i < end; i++) {
      const length = (sizes[i] * scale) / thick
      out.push(w >= height ? [x, y + offset, thick, length] : [x + offset, y, length, thick])
      offset += length
    }
    if (w >= height) { x += thick; w -= thick } else { y += thick; height -= thick }
  }
  return out
}

export class Treemap {
  /** open(Pfad): Ordner öffnen. hot(Name | null): direktes Kind unter dem Zeiger. */
  constructor(box, { open, hot }) {
    this.box = box
    this.open = open
    this.hot = hot
    this.node = null
    this.cells = []
    this.over = null
    this.only = null
    this.canvas = h('canvas', { role: 'img' })
    box.append(this.canvas)
    this.canvas.addEventListener('pointermove', (e) => this.move(e))
    this.canvas.addEventListener('pointerleave', () => { hideTip(); this.focus(null) })
    this.canvas.addEventListener('click', (e) => this.click(e))
    this.watch = new ResizeObserver(() => { this.layout(); this.draw() })
    this.watch.observe(box)
  }

  destroy() { this.watch.disconnect(); cancelAnimationFrame(this.frame); hideTip() }

  /** from: Rechteck, aus dem die neue Ebene aufgeht (Klick auf einen Ordner). */
  show(node, from = null) {
    this.node = node
    this.over = null
    this.canvas.setAttribute('aria-label', `Belegung von ${node[0]}: ${bytes(node[1])}. Die Liste daneben zeigt dieselben Einträge.`)
    this.layout()
    cancelAnimationFrame(this.frame)
    if (!from || matchMedia('(prefers-reduced-motion: reduce)').matches) return this.draw()
    const start = performance.now()
    const step = (now) => {
      const t = Math.min(1, (now - start) / 260), k = 1 - (1 - t) ** 3
      this.draw([from[0] * (1 - k), from[1] * (1 - k), from[2] + (this.w - from[2]) * k, from[3] + (this.h - from[3]) * k])
      if (t < 1) this.frame = requestAnimationFrame(step)
    }
    this.frame = requestAnimationFrame(step)
  }

  highlight(category) { this.only = category; this.draw() }

  rectOf(name) { return this.cells.find((c) => c.path.length === 1 && c.path[0] === name)?.rect ?? null }

  layout() {
    this.w = this.box.clientWidth
    this.h = this.box.clientHeight
    this.cells = []
    if (!this.node || !this.w || !this.h) return
    const place = (nodes, x, y, w, height, path) => {
      const rects = squarify(nodes.map((n) => n[1]), x, y, w, height)
      rects.forEach((rect, i) => {
        const node = nodes[i], [rx, ry, rw, rh] = rect
        if (rw < MIN || rh < MIN) return
        const kids = Array.isArray(node[4]) && node[4].length ? node[4] : null
        const head = kids && rw > 44 && rh > 40 ? HEAD : 0
        const nested = kids && rw > 14 && rh > 14
        const cell = { node, rect, path: [...path, node[0]], leaf: !nested, head }
        this.cells.push(cell)
        if (nested) place(kids, rx + GAP, ry + GAP + head, rw - 2 * GAP, rh - 2 * GAP - head, cell.path)
      })
    }
    const kids = Array.isArray(this.node[4]) ? this.node[4] : []
    place(kids, 0, 0, this.w, this.h, [])
  }

  draw(view = null) {
    const ratio = devicePixelRatio || 1
    const { canvas, w, h: height } = this
    if (!w || !height) return
    if (canvas.width !== Math.round(w * ratio) || canvas.height !== Math.round(height * ratio)) {
      canvas.width = Math.round(w * ratio)
      canvas.height = Math.round(height * ratio)
    }
    const g = canvas.getContext('2d')
    // Canvas versteht light-dark() nicht: Farben über ein echtes Element auflösen
    const probe = (value) => { canvas.style.color = value; return getComputedStyle(canvas).color }
    const fills = CATEGORIES.map((_, i) => probe(`color-mix(in srgb, var(${colorVar(i)}) 62%, var(--surface))`))
    const dims = CATEGORIES.map((_, i) => probe(`color-mix(in srgb, var(${colorVar(i)}) 12%, var(--surface))`))
    const ink = probe('var(--ink)'), muted = probe('var(--ink-muted)'), accent = probe('var(--accent)')
    const folder = [probe('var(--sunken)'), probe('var(--surface)')]
    canvas.style.color = ''
    g.setTransform(ratio, 0, 0, ratio, 0, 0)
    g.clearRect(0, 0, w, height)
    if (view) {
      g.globalAlpha = 0.4 + 0.6 * (view[2] / w)
      g.transform(view[2] / w, 0, 0, view[3] / height, view[0], view[1])
    }
    g.font = `12px ${css('--font')}`
    g.textBaseline = 'middle'
    for (const { node, rect: [x, y, rw, rh], path, leaf, head } of this.cells) {
      const [bx, by, bw, bh] = [x + GAP / 2, y + GAP / 2, rw - GAP, rh - GAP]
      const dim = this.only !== null && leaf && node[2] !== this.only
      g.beginPath()
      g.roundRect(bx, by, bw, bh, Math.min(4, bw / 4, bh / 4))
      g.fillStyle = leaf ? (dim ? dims : fills)[node[2]] : folder[path.length % 2]
      g.fill()
      if (head) this.text(g, label(node), bytes(node[1]), bx + 6, by + HEAD / 2 + 1, bw - 12, path.length === 1 ? ink : muted, muted)
      else if (leaf && bw > 48 && bh > 20) {
        g.globalAlpha = dim ? 0.5 : g.globalAlpha
        this.text(g, label(node), '', bx + 6, by + 11, bw - 12, ink, ink)
        if (bh > 38) this.text(g, bytes(node[1]), '', bx + 6, by + 27, bw - 12, ink, ink)
        if (!view) g.globalAlpha = 1
      }
    }
    if (this.over && !view) {
      const [x, y, rw, rh] = this.over.rect
      g.beginPath()
      g.roundRect(x + 1, y + 1, rw - 2, rh - 2, 4)
      g.strokeStyle = accent
      g.lineWidth = 2
      g.stroke()
    }
  }

  text(g, text, right, x, y, width, color, rightColor) {
    let room = width
    if (right) {
      const size = g.measureText(right).width
      if (size + 60 < width) {
        g.fillStyle = rightColor
        g.fillText(right, x + width - size, y)
        room -= size + 8
      }
    }
    if (g.measureText(text).width > room) {
      let lo = 0, hi = text.length
      while (lo < hi) {
        const mid = (lo + hi + 1) >> 1
        if (g.measureText(text.slice(0, mid) + '…').width <= room) lo = mid
        else hi = mid - 1
      }
      if (lo < 2) return
      text = text.slice(0, lo) + '…'
    }
    g.fillStyle = color
    g.fillText(text, x, y)
  }

  at(e) {
    const box = this.canvas.getBoundingClientRect(), x = e.clientX - box.left, y = e.clientY - box.top
    let hit = null
    for (const cell of this.cells) {
      const [cx, cy, cw, ch] = cell.rect
      if (x >= cx && x < cx + cw && y >= cy && y < cy + ch) hit = cell // Kinder stehen hinter ihren Eltern
    }
    return hit
  }

  focus(cell) {
    if (cell === this.over) return
    this.over = cell
    this.hot(cell ? cell.path[0] : null)
    this.draw()
  }

  focusName(name) { this.over = this.cells.find((c) => c.path.length === 1 && c.path[0] === name) ?? null; this.draw() }

  move(e) {
    const cell = this.at(e)
    this.focus(cell)
    this.canvas.style.cursor = cell && isDir(cell.node) ? 'zoom-in' : 'default'
    if (!cell) return hideTip()
    const { node, path } = cell
    tip(e.clientX, e.clientY, h('b', {}, bytes(node[1])),
      h('div', {}, [...path.slice(0, -1), label(node)].join('/')),
      h('div', { class: 'sd-muted' }, `${((node[1] / this.node[1]) * 100).toLocaleString('de-DE', { maximumFractionDigits: 1 })} % dieser Ansicht · ${CATEGORIES[node[2]]}`))
  }

  /** Klick auf einen Ordner öffnet genau ihn, Klick auf eine Datei den Ordner, in dem sie liegt. */
  click(e) {
    const cell = this.at(e)
    if (!cell) return
    const path = isDir(cell.node) ? cell.path : cell.path.slice(0, -1)
    if (!path.length) return
    hideTip()
    this.open(path, this.cells.find((c) => c.path.length === path.length && c.path.every((p, i) => p === path[i]))?.rect)
  }
}
