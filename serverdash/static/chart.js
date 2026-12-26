// Gestapelte Flächen über die Zeit, mit Fadenkreuz und Klick zum Aufschlüsseln.
import { h, hideTip, tip, tipRow } from './ui.js'

const NS = 'http://www.w3.org/2000/svg'
function s(tag, props, ...children) {
  const el = document.createElementNS(NS, tag)
  for (const [k, v] of Object.entries(props)) if (v !== undefined && v !== false) el.setAttribute(k, v)
  el.append(...children)
  return el
}

/** Schöne Achsenschritte; base 1024 für Bytes, 10 für Prozent. */
export function ticks(max, base) {
  if (max <= 0) return [0, 1]
  const unit = base === 1024 ? 1024 ** Math.floor(Math.log(max) / Math.log(1024)) : 1
  const raw = max / unit / 4
  const power = 10 ** Math.floor(Math.log10(raw))
  const step = [1, 2, 2.5, 5, 10].find((n) => n * power >= raw) * power * unit
  const out = []
  for (let v = 0; v < max + step * 0.999; v += step) out.push(v)
  return out
}

/** series: [{key, name, color, values}], von unten nach oben. */
export function areaChart(box, { t, series, format, base, pick, label }) {
  const width = box.clientWidth - 32, height = box.clientHeight - 32
  if (width <= 0) return
  const left = 64, right = 8, top = 6, bottom = 22
  const sums = t.map((_, i) => series.reduce((a, one) => a + one.values[i], 0))
  const grid = ticks(Math.max(...sums), base)
  const max = grid.at(-1), t0 = t[0], span = Math.max(1, t.at(-1) - t0)
  const x = (i) => left + ((t[i] - t0) / span) * (width - left - right)
  const y = (v) => top + (1 - v / max) * (height - top - bottom)
  const svg = s('svg', { viewBox: `0 0 ${width} ${height}`, role: 'img', 'aria-label': label })

  for (const v of grid) {
    svg.append(s('line', { class: 'sd-grid', x1: left, x2: width - right, y1: y(v), y2: y(v) }),
      s('text', { x: left - 8, y: y(v) + 4, 'text-anchor': 'end' }, format(v)))
  }
  const long = span > 86400 * 1.5
  const time = new Intl.DateTimeFormat('de-DE', long ? { weekday: 'short', day: '2-digit', month: '2-digit' } : { hour: '2-digit', minute: '2-digit' })
  const marks = Math.max(2, Math.min(6, Math.floor(width / 140)))
  for (let i = 0; i < marks; i++) {
    const at = i / (marks - 1)
    svg.append(s('text', { x: left + at * (width - left - right), y: height - 2, 'text-anchor': i === 0 ? 'start' : i === marks - 1 ? 'end' : 'middle' },
      time.format((t0 + at * span) * 1000)))
  }

  const floor = t.map(() => 0)
  const bands = series.map((one) => {
    const lower = floor.map((v, i) => `${x(i).toFixed(1)},${y(v).toFixed(1)}`)
    one.values.forEach((v, i) => { floor[i] += v })
    const upper = floor.map((v, i) => `${x(i).toFixed(1)},${y(v).toFixed(1)}`)
    const band = s('path', { class: 'sd-band', d: `M${upper.join('L')}L${lower.reverse().join('L')}Z` })
    band.style.fill = one.color
    band.addEventListener('click', () => { hideTip(); pick?.(one.key) })
    svg.append(band)
    return band
  })
  const cross = s('line', { class: 'sd-cross', y1: top, y2: height - bottom, visibility: 'hidden' })
  svg.append(cross)

  const stampFormat = new Intl.DateTimeFormat('de-DE', { day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit' })
  svg.addEventListener('pointermove', (e) => {
    const rect = svg.getBoundingClientRect()
    const wanted = t0 + ((e.clientX - rect.left - left) / (width - left - right)) * span
    let i = 0
    for (let j = 1; j < t.length; j++) if (Math.abs(t[j] - wanted) < Math.abs(t[i] - wanted)) i = j
    cross.setAttribute('x1', x(i))
    cross.setAttribute('x2', x(i))
    cross.setAttribute('visibility', 'visible')
    const on = bands.indexOf(e.target)
    bands.forEach((b, k) => b.toggleAttribute('data-dim', on >= 0 && k !== on))
    tip(e.clientX, e.clientY, h('div', { class: 'sd-muted' }, `${stampFormat.format(t[i] * 1000)} Uhr`),
      series.length > 1 && tipRow(null, format(sums[i]), 'zusammen'),
      ...[...series].reverse().filter((one) => one.values[i] > 0).map((one) => tipRow(one.color, format(one.values[i]), one.name)))
  })
  svg.addEventListener('pointerleave', () => {
    cross.setAttribute('visibility', 'hidden')
    bands.forEach((b) => b.removeAttribute('data-dim'))
    hideTip()
  })
  box.replaceChildren(svg)
}
