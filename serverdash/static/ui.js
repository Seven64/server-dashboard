// Gemeinsame Helfer: Elemente, Zahlen, Anfragen, Hinweisfeld, Dialoge.

/** h('div', {class: 'x', onclick: fn}, 'Text', kind). Text landet immer als Textknoten, nie als HTML. */
export function h(tag, props = {}, ...children) {
  const el = document.createElement(tag)
  for (const [key, value] of Object.entries(props ?? {})) {
    if (value === undefined || value === null || value === false) continue
    if (key.startsWith('on')) el.addEventListener(key.slice(2), value)
    else if (key === 'swatch') el.style.setProperty('--swatch', value)
    else el.setAttribute(key, value === true ? '' : value)
  }
  el.append(...children.flat(9).filter((c) => c !== null && c !== undefined && c !== false))
  return el
}

const nf = (digits) => new Intl.NumberFormat('de-DE', { maximumFractionDigits: digits, minimumFractionDigits: digits })
const [nf0, nf1] = [nf(0), nf(1)]
export function bytes(n) {
  if (n === null || n === undefined) return '–'
  const units = ['B', 'KB', 'MB', 'GB', 'TB']
  let i = 0
  while (n >= 1023.5 && i < units.length - 1) { n /= 1024; i++ }
  return `${(n < 10 && i > 1 ? nf1 : i > 2 ? nf1 : nf0).format(n)} ${units[i]}`
}
/** Uptime nie aufrunden: 100 % gibt es nur ohne jede Störung. */
export const uptime = (share) => (share === null ? '–' : share === 1 ? '100 %' : `${nf(2).format(Math.floor(share * 10000) / 100)} %`)
export const percent = (n) => (n === null || n === undefined ? '–' : `${(n < 10 ? nf1 : nf0).format(n)} %`)
export const count = (n) => nf0.format(n)
export const plural = (n, one, many) => `${count(n)} ${n === 1 ? one : many}`
const dateTime = new Intl.DateTimeFormat('de-DE', { day: '2-digit', month: '2-digit', year: 'numeric', hour: '2-digit', minute: '2-digit' })
const dateOnly = new Intl.DateTimeFormat('de-DE', { day: '2-digit', month: '2-digit', year: 'numeric' })
export const stamp = (seconds) => (seconds ? dateTime.format(seconds * 1000) : 'noch nie')
export const day = (iso) => dateOnly.format(new Date(iso))
export function duration(seconds) {
  const d = Math.floor(seconds / 86400), hours = Math.floor((seconds % 86400) / 3600)
  return d ? `${plural(d, 'Tag', 'Tage')} ${hours} Std.` : `${hours} Std. ${Math.floor((seconds % 3600) / 60)} Min.`
}

export const css = (name) => getComputedStyle(document.documentElement).getPropertyValue(name).trim()

/** automatic: Hintergrundabfrage, verlängert die Sitzung nicht. */
export async function api(op, args = {}, automatic = false) {
  let res
  try {
    res = await fetch(`/sd/api/${op}`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', ...(automatic && { 'X-Automatic': '1' }) },
      body: JSON.stringify(args),
    })
  } catch {
    throw new Error('Der Server antwortet nicht.')
  }
  if (res.status === 401) { location.replace('/sd/login'); return new Promise(() => {}) }
  const data = await res.json()
  if (!res.ok) throw new Error(data.error)
  return data
}

// ---------- Hinweisfeld ----------
let tipEl
export function tip(x, y, ...content) {
  tipEl ??= document.body.appendChild(h('div', { class: 'sd-tip', hidden: true }))
  tipEl.replaceChildren(...content)
  tipEl.hidden = false
  const box = tipEl.getBoundingClientRect()
  const left = x + 16 + box.width > innerWidth - 8 ? x - box.width - 16 : x + 16
  const top = Math.min(y + 16, innerHeight - box.height - 8)
  tipEl.style.transform = `translate(${Math.max(8, left)}px, ${Math.max(8, top)}px)`
}
export const tipRow = (color, value, label) =>
  h('div', { class: 'sd-tip-row' }, color && h('i', { swatch: color }), h('b', {}, value), h('span', {}, label))
export function hideTip() { if (tipEl) tipEl.hidden = true }

// ---------- Bausteine ----------
export function segmented(label, options, value, onchange) {
  return h('div', { class: 'sd-seg', role: 'group', 'aria-label': label }, options.map(([key, text]) =>
    h('button', { type: 'button', 'aria-pressed': String(key === value), onclick: () => onchange(key) }, text)))
}
export function bar(share, levels = true) {
  const fill = h('span')
  fill.style.transform = `scaleX(${Math.max(0, Math.min(1, share || 0))})`
  return h('span', { class: 'sd-bar', 'data-level': levels && (share >= 0.92 ? 'error' : share >= 0.8 ? 'warn' : false) }, fill)
}

export function dialog(props, ...content) {
  const el = h('dialog', props, ...content)
  el.addEventListener('close', () => el.remove())
  document.body.append(el)
  el.showModal()
  return el
}

/** Fragt nach; liefert true nur beim Klick auf den benannten Knopf. */
export function confirm(title, text, action, danger = true) {
  return new Promise((resolve) => {
    const el = dialog({ class: 'sd-dialog sd-confirm', 'aria-labelledby': 'sd-confirm-title' },
      h('h2', { id: 'sd-confirm-title' }, title), h('p', {}, text),
      h('div', { class: 'sd-row' },
        h('button', { type: 'button', class: 'sd-btn', autofocus: true, onclick: () => el.close() }, 'Abbrechen'),
        h('button', { type: 'button', class: `sd-btn ${danger ? 'sd-btn-danger' : 'sd-btn-solid'}`, onclick: () => el.close('ja') }, action)))
    el.addEventListener('close', () => resolve(el.returnValue === 'ja'))
  })
}

export function showLogs(title, op, args) {
  let text = '', timer
  const pre = h('pre', { tabindex: '0', 'aria-label': 'Log' }, 'Wird geladen …')
  const filter = h('input', { class: 'sd-field', type: 'search', placeholder: 'Zeilen filtern', 'aria-label': 'Zeilen filtern', oninput: render })
  const lines = h('select', { class: 'sd-field', 'aria-label': 'Anzahl Zeilen', onchange: () => load() },
    [200, 500, 2000].map((n) => h('option', { value: n }, `${count(n)} Zeilen`)))
  const follow = h('input', { type: 'checkbox', onchange: () => { clearInterval(timer); if (follow.checked) { load(); timer = setInterval(() => load(true), 3000) } } })

  function render() {
    const stuck = pre.scrollHeight - pre.scrollTop - pre.clientHeight < 40
    const needle = filter.value.trim().toLowerCase()
    const shown = needle ? text.split('\n').filter((l) => l.toLowerCase().includes(needle)).join('\n') : text
    pre.textContent = shown.trim() ? shown : needle ? 'Keine Zeile passt zum Filter.' : 'Das Log ist leer.'
    if (stuck) pre.scrollTop = pre.scrollHeight
  }
  async function load(automatic = false) {
    try {
      const next = (await api(op, { ...args, lines: Number(lines.value) }, automatic)).text
      const first = !text
      text = next
      render()
      if (first) pre.scrollTop = pre.scrollHeight
    } catch (e) {
      pre.textContent = e.message
    }
  }
  const el = dialog({ class: 'sd-dialog sd-logs', 'aria-label': `Log von ${title}` },
    h('header', {}, h('h2', {}, title), filter, lines, h('label', {}, follow, 'Mitlesen'),
      h('button', { type: 'button', class: 'sd-btn', onclick: () => load() }, 'Neu laden'),
      h('button', { type: 'button', class: 'sd-btn', onclick: () => el.close() }, 'Schließen')), pre)
  el.addEventListener('close', () => clearInterval(timer))
  load()
}
