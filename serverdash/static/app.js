// Setzt die Server-Module in die Reiter von Homepage. Homepage behält sein eigenes DOM; hier kommt nur
// #sd-root dazu und in der Fußzeile die Statuszeile.
import { areaChart } from './chart.js'
import { CATEGORIES, colorVar, isDir, label, Treemap } from './treemap.js'
import { api, bar, bytes, confirm, count, day, dialog, duration, h, percent, plural, segmented, showLogs, stamp, hideTip, tip, uptime } from './ui.js'

const REFRESH = 10_000
const state = {
  usage: { root: '/', path: [], only: null },
  load: { metric: 'mem', range: '24h', group: null, key: null },
  services: { filter: 'wichtig', text: '', stopped: new Set() },
  security: { filter: 'hits' },
  sites: { filter: 'all', range: 'all', open: new Set() },
}

// ---------- Statuszeile ----------
const status = h('div', { class: 'sd-status', role: 'status' })
const info = h('div', { class: 'sd-status-info' })
const logout = h('button', { type: 'button', class: 'sd-btn sd-btn-small sd-btn-quiet', onclick: async () => { await api('logout'); location.replace('/sd/login') } }, 'Abmelden')
const password = h('a', { class: 'sd-btn sd-btn-small sd-btn-quiet', href: '/sd/password' }, 'Passwort ändern')
function say(kind, text) {
  const [cls, name] = { S: ['sd-ok', 'Erfolg'], W: ['sd-warn', 'Warnung'], E: ['sd-error', 'Fehler'], I: ['', 'Info'] }[kind]
  status.replaceChildren(h('span', { class: `sd-badge ${cls}`, title: name }, kind), h('span', {}, text))
}
const goto = (tab) => [...document.querySelectorAll('#tabs [role="tab"]')].find((b) => b.textContent === tab)?.click()

/** Lädt sofort und dann regelmäßig, solange der Reiter offen und sichtbar ist. */
function poll(work, every = REFRESH) {
  let alive = true, first = true, timer
  const run = async () => {
    if (!document.hidden) {
      try { await work(!first, () => alive) } catch (e) { if (alive) say('E', e.message) }
      first = false
    }
    if (alive) timer = setTimeout(run, every)
  }
  run()
  return () => { alive = false; clearTimeout(timer) }
}

// ---------- Übersicht ----------
function overview(root) {
  const meters = h('div', { class: 'sd-panel sd-meters' })
  const alerts = h('div', { class: 'sd-panel' }, h('p', { class: 'sd-empty' }, 'Wird geladen …'))
  const top = h('div', { class: 'sd-panel' })
  root.append(meters, h('div', { class: 'sd-split sd-section' },
    h('section', {}, h('h3', {}, 'Meldungen'), alerts), h('section', {}, h('h3', {}, 'Größte Verbraucher im Arbeitsspeicher'), top)))
  let security = null, sites = null
  api('bsi', {}, true).then((r) => { security = r; if (last) draw(last) }, () => {})
  let last = null

  const meter = (name, value, share, sub, tab, prepare) => h('button', { type: 'button', class: 'sd-meter', onclick: () => { prepare?.(); goto(tab) } },
    h('span', { class: 'sd-meter-label' }, h('span', {}, name), h('span', {}, percent(share * 100))),
    h('span', { class: 'sd-meter-value' }, value), bar(share), h('span', { class: 'sd-meter-sub' }, sub))
  const line = (kind, text, tab) => h('button', { type: 'button', class: 'sd-line', onclick: () => goto(tab) },
    h('span', { class: `sd-badge ${{ E: 'sd-error', W: 'sd-warn', S: 'sd-ok', I: '' }[kind]}` }, kind), h('span', { class: 'sd-line-main' }, text))

  function draw(o) {
    last = o
    const m = o.sample
    meters.replaceChildren(
      ...(m ? [
        meter('Prozessor', percent(m.h.cpu), m.h.cpu / 100, `${plural(o.ncpu, 'Kern', 'Kerne')}, Last ${o.load.map((l) => l.toFixed(2).replace('.', ',')).join(' / ')}`, 'Verbrauch', () => { state.load = { ...state.load, metric: 'cpu', group: null, key: null } }),
        meter('Arbeitsspeicher', bytes(m.h.mem), m.h.mem / m.h.mem_total, `von ${bytes(m.h.mem_total)}, ausgelagert ${bytes(m.h.swap)}`, 'Verbrauch', () => { state.load = { ...state.load, metric: 'mem', group: null, key: null } }),
      ] : []),
      ...o.disks.filter((d) => !d.minor).map((d) => meter(d.label, bytes(d.used), d.used / (d.used + d.free), `von ${bytes(d.size)}, frei ${bytes(d.free)} · ${d.mount}`, 'Belegung', () => { state.usage = { root: d.mount, path: [], only: null } })))

    const lines = []
    if (o.containers.error) lines.push(line('E', o.containers.error, 'Container'))
    for (const n of o.failed) lines.push(line('E', `Dienst ${n.replace('.service', '')} ist fehlgeschlagen`, 'Dienste'))
    for (const n of o.containers.unhealthy) lines.push(line('E', `Container ${n} meldet sich als nicht gesund`, 'Container'))
    for (const d of o.disks) if (d.used / (d.used + d.free) >= 0.8) lines.push(line('W', `${d.label} (${d.mount}) ist zu ${percent((d.used / (d.used + d.free)) * 100)} voll`, 'Belegung'))
    if (m && m.h.mem / m.h.mem_total >= 0.8) lines.push(line('W', `Der Arbeitsspeicher ist zu ${percent((m.h.mem / m.h.mem_total) * 100)} belegt`, 'Verbrauch'))
    for (const d of o.unmounted) lines.push(line('W', `Datenträger ${d.name} (${bytes(d.size)}) ist angeschlossen, aber nicht eingebunden`, 'Belegung'))
    if (security) {
      const urgent = security.updates.filter((u) => u.security).length, open = byProduct(security.hits).filter(([first]) => first.match.status === 'update')
      if (open.length) lines.push(line('W', `Update verfügbar für ${open.map(([first]) => first.match.product).join(', ')}, dazu gibt es BSI-Meldungen`, 'Sicherheit'))
      if (urgent) lines.push(line('W', `${plural(urgent, 'Sicherheitsupdate steht', 'Sicherheitsupdates stehen')} aus`, 'Sicherheit'))
      for (const url of security.broken_sources) lines.push(line('W', `Paketquelle ${new URL(url).host} lässt sich nicht laden, Updates daraus fehlen`, 'Sicherheit'))
      if (security.reboot) lines.push(line('W', 'Ein Neustart steht aus, damit Updates wirksam werden', 'Sicherheit'))
    }
    // Was noch nie erreichbar war, ist keine neue Störung und steht nur im Reiter Webseiten
    for (const x of sites?.sites ?? []) if (x.seen && !x.up) lines.push(line('E', `${x.key} ist nicht erreichbar: ${x.reason}`, 'Webseiten'))
    for (const n of o.containers.stopped) lines.push(line('I', `Container ${n} ist gestoppt`, 'Container'))
    if (!lines.length) lines.push(line('S', 'Alle Dienste und Container laufen, Speicher ist genug frei', 'Container'))
    alerts.replaceChildren(...lines)

    if (m) {
      const list = Object.entries(m.m).sort((a, b) => b[1] - a[1]).slice(0, 8)
      top.replaceChildren(...list.map(([key, value]) => h('button', { type: 'button', class: 'sd-line', onclick: () => { state.load = { ...state.load, metric: 'mem', group: key[0], key: key[0] === 'x' ? null : key }; if (key[0] === 'x') state.load.group = null; goto('Verbrauch') } },
        h('span', { class: 'sd-line-main' }, nameOf(key), ' ', h('span', { class: 'sd-muted sd-small' }, KIND[key[0]])), bar(value / m.h.mem_total, false), h('span', { class: 'sd-num' }, bytes(value)))))
    }
  }
  return poll(async (auto, alive) => { const o = await api('overview', {}, auto); sites = await api('sites', { range: '24h' }, true).catch(() => sites); if (alive()) { draw(o); statusInfo(o) } })
}
function statusInfo(o) {
  info.replaceChildren(h('span', { title: 'Betriebssystem' }, o.os), h('span', { title: 'Laufzeit' }, `Laufzeit ${duration(o.uptime)}`), h('span', { title: 'Letzte Messung' }, `Stand ${new Date().toLocaleTimeString('de-DE')}`))
}

// ---------- Belegung ----------
function usage(root) {
  const s = state.usage, cache = new Map()
  const roots = h('div'), crumbs = h('nav', { class: 'sd-crumbs', 'aria-label': 'Pfad' }), scanned = h('span', { class: 'sd-muted sd-small' })
  const rescan = h('button', { type: 'button', class: 'sd-btn', onclick: scan }, 'Neu scannen')
  const box = h('div', { class: 'sd-map' }, h('p', { class: 'sd-empty' }, 'Wird geladen …')), entries = h('div', { class: 'sd-entries' }), legend = h('div', { class: 'sd-legend' })
  root.append(h('div', { class: 'sd-row' }, roots, h('span', { class: 'sd-spacer' }), scanned, rescan), h('div', { class: 'sd-row sd-section' }, crumbs),
    h('div', { class: 'sd-usage' }, box, h('div', { class: 'sd-panel sd-usage-side' }, entries)), legend)
  const map = new Treemap(box, {
    open: (path, rect) => open([...s.path, ...path], rect),
    hot: (name) => entries.querySelectorAll('.sd-entry').forEach((e) => e.toggleAttribute('data-hot', name !== null && e.dataset.name === name)),
  })
  let finished = null, alive = true, asked = 0

  async function open(path, rect = null, auto = false) {
    const ticket = ++asked, key = JSON.stringify([s.root, path])
    try {
      let data = cache.get(key)
      if (!data) {
        data = await api('tree', { root: s.root, path }, auto)
        if (data.node) cache.set(key, data)
      }
      if (!alive || ticket !== asked) return
      s.path = path
      draw(data, rect)
    } catch (e) {
      if (alive) { say('E', e.message); if (path.length) open([]) }
    }
  }
  function draw({ node, roots: all, scan: scanState }, rect) {
    progress(scanState)
    if (!node) {
      box.querySelector('.sd-empty')?.remove()
      box.append(h('p', { class: 'sd-empty' }, scanState.error ? `Der Scan ist fehlgeschlagen: ${scanState.error}` : 'Der erste Scan läuft. Die Karte erscheint, sobald er fertig ist.'))
      return
    }
    box.querySelector('.sd-empty')?.remove()
    roots.replaceChildren(segmented('Laufwerk', all.map((r) => [r.root, `${r.root === '/' ? 'Systemplatte' : 'Zusatzspeicher'} · ${bytes(r.used || r.size)}`]), s.root,
      (key) => { s.root = key; s.only = null; map.highlight(null); open([]) }))
    const parts = [s.root, ...s.path]
    crumbs.replaceChildren(...parts.flatMap((p, i) => [i > 1 || (i === 1 && s.root !== '/') ? h('span', { class: 'sd-muted' }, '/') : null,
      h('button', { type: 'button', title: p, 'aria-current': i === parts.length - 1 && 'page', onclick: () => open(s.path.slice(0, i)) }, p)]).filter(Boolean))
    const kids = Array.isArray(node[4]) ? node[4] : []
    entries.replaceChildren(...kids.map((k) => {
      const dir = isDir(k)
      return h(dir ? 'button' : 'div', { class: 'sd-entry', type: dir && 'button', 'data-dir': dir, 'data-name': k[0], title: label(k),
        onclick: dir && (() => open([...s.path, k[0]], map.rectOf(k[0]))), onpointerenter: () => map.focusName(k[0]), onpointerleave: () => map.focusName(null) },
      h('span', { class: 'sd-swatch', swatch: `var(${colorVar(k[2])})` }), h('span', { class: 'sd-entry-name' }, label(k)), h('span', { class: 'sd-num' }, bytes(k[1])), bar(k[1] / node[1], false))
    }), ...(kids.length ? [] : [h('p', { class: 'sd-empty' }, 'Hier liegt nichts, was größer als 1 MB ist.')]))
    entries.scrollTop = 0
    const cats = all.find((r) => r.root === s.root).cats
    legend.replaceChildren(...cats.map((v, i) => [v, i]).filter(([v]) => v > 0).sort((a, b) => b[0] - a[0]).map(([v, i]) =>
      h('button', { type: 'button', 'aria-pressed': String(s.only === i), title: 'Nur diese Dateiart hervorheben', onclick: () => { s.only = s.only === i ? null : i; map.highlight(s.only); draw({ node, roots: all, scan: scanState }) } },
        h('span', { class: 'sd-swatch', swatch: `var(${colorVar(i)})` }), `${CATEGORIES[i]} ${bytes(v)}`)))
    map.only = s.only
    map.show(node, rect)
  }
  function progress(scanState) {
    rescan.disabled = scanState.running
    rescan.textContent = scanState.running ? 'Scan läuft …' : 'Neu scannen'
    scanned.textContent = scanState.finished ? `Stand ${stamp(scanState.finished)}` : ''
    if (finished !== scanState.finished) { finished = scanState.finished; cache.clear() }
  }
  async function scan() {
    try { await api('scan'); rescan.disabled = true; rescan.textContent = 'Scan läuft …'; say('I', 'Der Scan läuft im Hintergrund, meist ein bis zwei Minuten.') } catch (e) { say('E', e.message) }
  }
  open(s.path)
  const stop = poll(async (auto, on) => {
    const data = await api('tree', {}, true)
    if (!on()) return
    const fresh = finished !== data.scan.finished
    progress(data.scan)
    if (auto && fresh) { say('S', 'Die Belegung ist neu eingelesen.'); open(s.path, null, true) }
  }, 5000)
  return () => { alive = false; stop(); map.destroy() }
}

// ---------- Verbrauch ----------
const KIND = { c: 'Container', s: 'Dienst', u: 'Anmeldungen', x: 'Kernel und Rest' }
const GROUPS = [['c', 'Container', '--chart-1'], ['s', 'Dienste', '--chart-2'], ['u', 'Sitzungen', '--chart-3'], ['x', 'System', '--chart-other']]
const nameOf = (key) => (key[0] === 'x' ? 'System' : key.slice(2).replace(/\.service$/, ''))
const colors = new Map() // Eintrag -> Farbe; bleibt gleich, wenn Zeitraum oder Messgröße wechseln
function colorOf(key, scope) {
  if (!colors.has(key)) {
    const used = new Set([...colors].filter(([k]) => scope.includes(k)).map(([, c]) => c))
    const free = [1, 2, 3, 4, 5, 6, 7].map((i) => `--chart-${i}`).find((c) => !used.has(c))
    if (!free) return '--chart-other'
    colors.set(key, free)
  }
  return colors.get(key)
}

function load(root) {
  const s = state.load
  const filters = h('div', { class: 'sd-row' }), crumbs = h('nav', { class: 'sd-crumbs sd-section', 'aria-label': 'Ebene' })
  const box = h('div', { class: 'sd-panel sd-chart' }), table = h('div', { class: 'sd-panel sd-table-wrap sd-section' }), detail = h('div')
  root.append(filters, crumbs, box, table, detail)
  let last = null
  const redraw = new ResizeObserver(() => last && areaChart(box, last))
  redraw.observe(box)
  const change = (patch) => { Object.assign(s, patch); refresh(false) }

  function controls() {
    filters.replaceChildren(
      segmented('Zeitraum', [['1h', '1 Stunde'], ['6h', '6 Stunden'], ['24h', '24 Stunden'], ['7d', '7 Tage']], s.range, (range) => change({ range })),
      segmented('Messgröße', [['mem', 'Arbeitsspeicher'], ['cpu', 'Prozessor'], ['disk', 'Festplatten']], s.metric, (metric) => change({ metric, ...(metric === 'disk' && { group: null, key: null }) })))
    const crumb = (text, patch, current) => h('button', { type: 'button', 'aria-current': current && 'page', onclick: () => change(patch) }, text)
    const parts = [crumb(s.metric === 'disk' ? 'Alle Laufwerke' : 'Alles', { group: null, key: null }, !s.group)]
    if (s.group) parts.push('/', crumb(GROUPS.find((g) => g[0] === s.group)[1], { key: null }, !s.key))
    if (s.key) parts.push('/', crumb(nameOf(s.key), {}, true))
    crumbs.replaceChildren(...parts)
  }

  function pickSeries(data) {
    const n = data.t.length, all = Object.entries(data.series)
    const sum = (list) => { const out = Array(n).fill(0); for (const [, v] of list) v.forEach((x, i) => { out[i] += x }); return out }
    if (s.metric === 'disk') return all.map(([key, values], i) => ({ key, name: key === '/' ? 'Systemplatte' : key, color: `var(--chart-${i + 1})`, values }))
    if (!s.group) return GROUPS.map(([key, name, color]) => ({ key, name, color: `var(${color})`, values: sum(all.filter(([k]) => k[0] === key)), drill: key !== 'x' })).filter((g) => g.values.some((v) => v > 0))
    const members = all.filter(([k]) => k[0] === s.group).map(([key, values]) => ({ key, name: nameOf(key), values, total: values.reduce((a, b) => a + b, 0), drill: true })).sort((a, b) => b.total - a.total)
    if (s.key) return members.filter((m) => m.key === s.key).map((m) => ({ ...m, color: `var(${colorOf(m.key, [m.key])})`, drill: false }))
    const head = members.slice(0, 7), scope = members.map((m) => m.key)
    const shown = head.map((m) => ({ ...m, color: `var(${colorOf(m.key, scope)})` }))
    const rest = members.slice(7)
    if (rest.length) shown.push({ key: null, name: `Übrige (${rest.length})`, color: 'var(--chart-other)', values: sum(rest.map((m) => [m.key, m.values])), rest })
    return shown
  }

  async function refresh(auto, alive = () => true) {
    controls()
    box.setAttribute('aria-busy', String(!auto))
    const asked = JSON.stringify(s)
    const data = await api('history', { metric: s.metric, range: s.range }, auto).finally(() => box.setAttribute('aria-busy', 'false'))
    if (!alive() || asked !== JSON.stringify(s)) return
    const format = s.metric === 'cpu' ? percent : bytes
    if (data.t.length < 2) {
      last = null
      box.replaceChildren(h('p', { class: 'sd-empty' }, 'Der Verlauf füllt sich gerade. In einer Minute gibt es hier etwas zu sehen.'))
      return table.replaceChildren()
    }
    const series = pickSeries(data)
    const drill = (key) => { if (s.metric === 'disk') { state.usage = { root: key, path: [], only: null }; goto('Belegung') } else if (key && key !== 'x') change(s.group ? { key } : { group: key }) }
    last = { t: data.t, series, format, base: s.metric === 'cpu' ? 10 : 1024, pick: drill, label: `Verlauf ${s.metric === 'cpu' ? 'der Prozessorlast' : 'der Belegung'}` }
    areaChart(box, last)
    const rows = series.flatMap((one) => (one.rest ? one.rest.map((m) => ({ ...m, color: one.color })) : [one]))
    table.replaceChildren(h('table', { class: 'sd-table' },
      h('thead', {}, h('tr', {}, h('th', {}, s.group ? 'Name' : 'Bereich'), h('th', { class: 'sd-num' }, 'Aktuell'), h('th', { class: 'sd-num' }, 'Durchschnitt'), h('th', { class: 'sd-num' }, 'Höchstwert'))),
      h('tbody', {}, rows.map((one) => h('tr', {},
        h('td', {}, h('span', { class: 'sd-row' }, h('span', { class: 'sd-swatch', swatch: one.color }), one.drill || s.metric === 'disk' ? h('button', { type: 'button', class: 'sd-link', onclick: () => drill(one.key) }, one.name) : one.name)),
        h('td', { class: 'sd-num' }, format(one.values.at(-1))), h('td', { class: 'sd-num' }, format(one.values.reduce((a, b) => a + b, 0) / one.values.length)), h('td', { class: 'sd-num' }, format(Math.max(...one.values))))))))
    if (!s.key) return detail.replaceChildren()
    try {
      const { processes } = await api('processes', { key: s.key }, auto)
      if (!alive() || asked !== JSON.stringify(s)) return
      detail.replaceChildren(h('section', { class: 'sd-section' }, h('h3', {}, 'Prozesse gerade jetzt'), h('div', { class: 'sd-panel sd-table-wrap' }, h('table', { class: 'sd-table' },
        h('thead', {}, h('tr', {}, h('th', {}, 'Programm'), h('th', { class: 'sd-hide-small' }, 'Ordner'), h('th', { class: 'sd-num' }, 'Arbeitsspeicher'), h('th', { class: 'sd-num' }, 'Ausgelagert'))),
        h('tbody', {}, processes.map((p) => h('tr', {}, h('td', {}, p.name, ' ', h('span', { class: 'sd-muted sd-mono' }, p.pid)), h('td', { class: 'sd-mono sd-hide-small' }, p.cwd), h('td', { class: 'sd-num' }, bytes(p.mem)), h('td', { class: 'sd-num' }, bytes(p.swap)))))))))
    } catch (e) {
      detail.replaceChildren(h('p', { class: 'sd-note' }, e.message))
    }
  }
  const stop = poll((auto, alive) => refresh(auto, alive), 30_000)
  return () => { stop(); redraw.disconnect() }
}

// ---------- Container und Dienste ----------
const WORDS = { start: ['startet', 'gestartet'], stop: ['stoppt', 'gestoppt'], restart: ['startet neu', 'neu gestartet'] }
async function act(kind, name, action, args, warning, done) {
  const verb = { stop: 'stoppen', restart: 'neu starten' }[action]
  if (verb && !(await confirm(`${name} ${verb}?`, warning, action === 'stop' ? 'Stoppen' : 'Neu starten', action === 'stop'))) return
  say('I', `${name} ${WORDS[action][0]} …`)
  try {
    await api(`${kind}_action`, { ...args, action })
    say('S', `${name} wurde ${WORDS[action][1]}.`)
  } catch (e) {
    say('E', e.message)
  }
  done()
}
const button = (text, onclick, extra = '') => h('button', { type: 'button', class: `sd-btn sd-btn-small ${extra}`, onclick }, text)
/** Während einer Aktion bleiben die Knöpfe der Zeile gesperrt, damit nichts doppelt ausgelöst wird. */
const locking = (work) => async (e) => {
  const buttons = [...e.currentTarget.parentElement.children]
  buttons.forEach((b) => { b.disabled = true })
  await work()
  buttons.forEach((b) => { b.disabled = false })
}

function containers(root) {
  const summary = h('p', { class: 'sd-muted' }), table = h('div', { class: 'sd-panel sd-table-wrap sd-section' }, h('p', { class: 'sd-empty' }, 'Wird geladen …'))
  root.append(summary, table)
  const states = { running: ['läuft', 'sd-ok'], exited: ['gestoppt', ''], created: ['angelegt', ''], paused: ['pausiert', 'sd-warn'], restarting: ['startet neu', 'sd-warn'], dead: ['defekt', 'sd-error'] }
  async function refresh(auto = false, alive = () => true) {
    const { containers: list } = await api('containers', {}, auto)
    if (!alive() || table.querySelector('button:disabled')) return
    summary.textContent = `${count(list.filter((c) => c.state === 'running').length)} von ${plural(list.length, 'Container läuft', 'Containern laufen')}. Löschen ist hier absichtlich nicht möglich.`
    const done = () => refresh().catch((e) => say('E', e.message))
    table.replaceChildren(h('table', { class: 'sd-table sd-stack' },
      h('thead', {}, h('tr', {}, h('th', {}, 'Container'), h('th', {}, 'Zustand'), h('th', { class: 'sd-num' }, 'Prozessor'), h('th', { class: 'sd-num' }, 'Arbeitsspeicher'), h('th', { class: 'sd-hide-small' }, 'Ports'), h('th', {}))),
      h('tbody', {}, list.map((c) => {
        const running = c.state === 'running', sick = c.status.includes('(unhealthy)')
        const [word, cls] = sick ? ['nicht gesund', 'sd-error'] : states[c.state] ?? [c.state, '']
        const run = (action, warning) => locking(() => act('container', c.name, action, { id: c.id }, warning, done))
        return h('tr', {},
          h('td', {}, h('div', { class: 'sd-cell-main' }, c.name), h('div', { class: 'sd-cell-sub' }, c.image)),
          h('td', {}, h('span', { class: `sd-badge ${cls}` }, word), h('div', { class: 'sd-cell-sub' }, c.status)),
          h('td', { class: 'sd-num' }, running ? percent(c.cpu) : '–'), h('td', { class: 'sd-num' }, running ? bytes(c.mem) : '–'),
          h('td', { class: 'sd-mono sd-hide-small' }, c.ports.join(', ') || '–'),
          h('td', {}, h('div', { class: 'sd-cell-actions' }, button('Log', () => showLogs(c.name, 'container_logs', { id: c.id })),
            running ? [button('Neustart', run('restart', 'Die Anwendung ist kurz nicht erreichbar.')), c.protected ? h('span', { class: 'sd-badge', title: 'Dieser Container zeigt das Dashboard an.' }, 'geschützt') : button('Stop', run('stop', 'Die Anwendung ist nicht mehr erreichbar, bis du den Container wieder startest. Daten bleiben erhalten.'), 'sd-btn-danger')]
              : button('Start', run('start')))))
      }))))
  }
  return poll(refresh)
}

function services(root) {
  const s = state.services
  const filter = h('div'), summary = h('span', { class: 'sd-muted' })
  const search = h('input', { class: 'sd-field', type: 'search', placeholder: 'Dienst suchen', 'aria-label': 'Dienst suchen', value: s.text, oninput: () => { s.text = search.value; draw() } })
  const table = h('div', { class: 'sd-panel sd-table-wrap sd-section' }, h('p', { class: 'sd-empty' }, 'Wird geladen …'))
  root.append(h('div', { class: 'sd-row' }, filter, search, h('span', { class: 'sd-spacer' }), summary), table)
  let list = []
  const stopped = state.services.stopped // hier gestoppte Dienste bleiben sichtbar, damit man sie wieder starten kann
  // Einmal-Aufgaben beim Start („erledigt“) sind keine laufenden Dienste
  const matters = (u) => u.active === 'failed' || (u.active !== 'inactive' && u.sub !== 'exited') || stopped.has(u.name)
  function draw() {
    filter.replaceChildren(segmented('Auswahl', [['wichtig', 'Laufende und fehlgeschlagene'], ['switch', 'Schaltbare'], ['all', 'Alle']], s.filter, (f) => { s.filter = f; draw() }))
    const needle = s.text.trim().toLowerCase()
    const shown = list.filter((u) => (s.filter === 'all' || (s.filter === 'switch' ? u.startable : matters(u))) && `${u.name} ${u.text}`.toLowerCase().includes(needle))
    summary.textContent = `${count(list.filter((u) => u.active === 'active').length)} aktiv, ${count(list.filter((u) => u.active === 'failed').length)} fehlgeschlagen`
    if (!shown.length) return table.replaceChildren(h('p', { class: 'sd-empty' }, 'Kein Dienst passt zu dieser Auswahl.'))
    const done = () => refresh().catch((e) => say('E', e.message))
    table.replaceChildren(h('table', { class: 'sd-table sd-stack' },
      h('thead', {}, h('tr', {}, h('th', {}, 'Dienst'), h('th', {}, 'Zustand'), h('th', { class: 'sd-num' }, 'Prozessor'), h('th', { class: 'sd-num' }, 'Arbeitsspeicher'), h('th', {}))),
      h('tbody', {}, shown.map((u) => {
        const name = u.name.replace(/\.service$/, ''), on = u.active === 'active' || u.active === 'activating'
        const [word, cls] = u.active === 'failed' ? ['fehlgeschlagen', 'sd-error'] : u.active === 'activating' ? ['startet', 'sd-warn'] : on ? [u.sub === 'exited' ? 'erledigt' : 'läuft', 'sd-ok'] : ['gestoppt', '']
        const run = (action, warning) => locking(() => { if (action === 'stop') stopped.add(u.name); return act('service', name, action, { name: u.name }, warning, done) })
        const heavy = { apache2: 'Solange er steht, sind alle Webseiten auf diesem Server offline.', cloudflared: 'Solange er steht, sind alle Adressen offline, die über den Cloudflare-Tunnel laufen.' }[name] ?? 'Solange er steht, ist nicht verfügbar, was er bereitstellt.'
        return h('tr', {}, h('td', {}, h('div', { class: 'sd-cell-main' }, name), h('div', { class: 'sd-cell-sub' }, u.text)),
          h('td', {}, h('span', { class: `sd-badge ${cls}` }, word)), h('td', { class: 'sd-num' }, percent(u.cpu)), h('td', { class: 'sd-num' }, bytes(u.mem)),
          h('td', {}, h('div', { class: 'sd-cell-actions' }, button('Log', () => showLogs(name, 'service_logs', { name: u.name })),
            u.protected ? h('span', { class: 'sd-badge', title: 'Ohne diesen Dienst kämst du nicht mehr auf den Server oder das Dashboard.' }, 'geschützt')
              : !u.startable ? null : on ? [button('Neustart', run('restart', heavy)), button('Stop', run('stop', heavy), 'sd-btn-danger')] : button('Start', run('start')))))
      }))))
  }
  async function refresh(auto = false, alive = () => true) {
    const next = (await api('services', {}, auto)).services
    if (!alive() || table.querySelector('button:disabled')) return
    list = next
    draw()
  }
  return poll(refresh, 15_000)
}

// ---------- Webseiten ----------
const span = (seconds) => (seconds < 60 ? 'unter 1 Min.' : seconds < 3600 ? `${Math.round(seconds / 60)} Min.` : duration(seconds))

/** Zeitleiste: grün erreichbar, rot gestört, grau nicht gemessen. */
function strip(site, begin, now) {
  const width = Math.max(1, now - begin), from = Math.max(begin, site.since)
  const piece = (cls, start, end) => {
    const el = h('i', { class: cls })
    el.style.setProperty('left', `${((start - begin) / width) * 100}%`)
    el.style.setProperty('width', `${((end - start) / width) * 100}%`)
    return el
  }
  const at = (t) => {
    const down = site.downs.find(([a, b]) => t >= a && t <= b)
    if (down) return ['Gestört', `${down[2]}, ${span(down[1] - down[0])}`]
    return t < from || site.gaps.some(([a, b]) => t > a && t < b) ? ['Nicht gemessen', ''] : ['Erreichbar', '']
  }
  return h('span', { class: 'sd-strip', role: 'img', 'aria-label': `${uptime(site.uptime)} erreichbar, ${plural(site.count, 'Störung', 'Störungen')}`,
    onpointermove: (e) => {
      const box = e.currentTarget.getBoundingClientRect(), t = begin + ((e.clientX - box.left) / box.width) * width, [word, more] = at(t)
      tip(e.clientX, e.clientY, h('div', {}, h('b', {}, word), ` · ${stamp(t)}`), more && h('div', { class: 'sd-muted' }, more))
    }, onpointerleave: hideTip },
    piece('sd-strip-up', from, now), site.gaps.map(([a, b]) => piece('sd-strip-gap', a, b)), site.downs.map(([a, b]) => piece('sd-strip-down', a, b)))
}

function websites(root) {
  const s = state.sites
  const facts = h('div', { class: 'sd-panel sd-facts' }), filter = h('div'), range = h('div'), checked = h('span', { class: 'sd-muted sd-small' })
  const note = h('p', { class: 'sd-note' }), list = h('div', { class: 'sd-panel' }, h('p', { class: 'sd-empty' }, 'Wird geladen …')), links = h('div', { class: 'sd-section' })
  const again = button('Jetzt prüfen', async () => {
    again.disabled = true
    const before = data?.checked
    try {
      await api('sites_refresh')
      for (let i = 0; i < 30 && root.isConnected && data?.checked === before; i++) { await new Promise((done) => setTimeout(done, 1500)); await refresh() }
    } catch (e) { say('E', e.message) }
    again.disabled = false
  })
  root.append(facts, h('div', { class: 'sd-row sd-section' }, filter, range, h('span', { class: 'sd-spacer' }), checked, again), note, list, links)
  let data = null
  const STATES = (x) => (x.up ? ['sd-ok', 'erreichbar'] : x.seen ? ['sd-error', 'gestört'] : ['sd-warn', 'nie erreicht'])

  function row(x) {
    const [cls, word] = STATES(x)
    const answer = x.up ? `HTTP ${x.status} in ${count(x.ms)} ms${x.internal ? ' · nur auf dem Server, ohne öffentliche Adresse' : ''}` : x.reason
    return h('details', { class: 'sd-site', open: s.open.has(x.key), ontoggle: (e) => { s.open[e.currentTarget.open ? 'add' : 'delete'](x.key) } },
      h('summary', { 'data-key': x.key }, h('span', { class: `sd-badge ${cls}` }, word),
        h('span', {}, h('span', { class: 'sd-cell-main' }, x.key), h('div', { class: 'sd-cell-sub' }, answer)),
        strip(x, data.begin, data.now), h('span', { class: 'sd-num' }, uptime(x.uptime))),
      h('div', { class: 'sd-site-body' },
        h('p', { class: 'sd-mono' }, x.way.join(' → ')), x.note && h('p', {}, x.note),
        h('p', { class: 'sd-muted' }, `Gemessen seit ${stamp(x.since)}. Im gewählten Zeitraum ${span(x.observed)} beobachtet, ${x.count ? plural(x.count, 'Störung', 'Störungen') : 'keine Störung'}.`),
        x.downs.length > 0 && h('div', { class: 'sd-table-wrap' }, h('table', { class: 'sd-table' }, h('thead', {}, h('tr', {}, h('th', {}, 'Beginn'), h('th', {}, 'Dauer'), h('th', {}, 'Grund'))),
          h('tbody', {}, x.downs.slice(-20).reverse().map(([a, b, why]) => h('tr', {}, h('td', { class: 'sd-nowrap' }, stamp(a)), h('td', { class: 'sd-nowrap' }, span(b - a)), h('td', {}, why)))))),
        !x.internal && h('p', {}, h('a', { class: 'sd-link', href: x.url, target: '_blank', rel: 'noreferrer' }, `${x.key} öffnen`))))
  }
  function draw() {
    const all = data.sites, up = all.filter((x) => x.up).length, broken = all.filter((x) => x.seen && !x.up).length, never = all.length - up - broken
    const fact = (value, text) => h('div', { class: 'sd-fact' }, h('b', {}, value), h('span', { class: 'sd-muted sd-small' }, text))
    const server = data.server
    facts.replaceChildren(fact(`${count(up)} von ${count(all.length)}`, 'Webseiten erreichbar'), fact(count(broken), 'gestört, vorher erreichbar'), fact(count(never), 'seit Beginn der Messung nie erreicht'),
      ...(server ? [fact(duration(data.now - server.boot), `Laufzeit des Servers seit dem letzten Start am ${stamp(server.boot)}`)] : []))
    filter.replaceChildren(segmented('Auswahl', [['all', 'Alle'], ['bad', 'Nicht erreichbar'], ['apache', 'Apache'], ['tunnel', 'Tunnel']], s.filter, (f) => { s.filter = f; draw() }))
    range.replaceChildren(segmented('Zeitraum', [['24h', '24 Std.'], ['7d', '7 Tage'], ['30d', '30 Tage'], ['all', 'Gesamt']], s.range, (r) => { s.range = r; refresh().catch((e) => say('E', e.message)) }))
    checked.textContent = data.checked ? `Geprüft ${new Date(data.checked * 1000).toLocaleTimeString('de-DE')}` : 'Erste Prüfung läuft …'
    note.textContent = data.first ? `Jede Adresse wird jede Minute so aufgerufen, wie ein Besucher es tut. Gemessen wird dauerhaft seit ${stamp(data.first)}. War der Server aus, zählt das als Ausfall.` : ''
    if (data.error) say('E', data.error)
    const shown = all.filter((x) => ({ all: true, bad: !x.up, apache: x.apache, tunnel: x.tunnel })[s.filter])
    const focus = document.activeElement?.dataset?.key
    list.replaceChildren(...(shown.length ? shown.map(row) : [h('p', { class: 'sd-empty' }, !data.checked ? 'Die erste Prüfung läuft.' : all.length ? 'Keine Webseite in dieser Auswahl.' : 'Auf diesem Server gibt es weder Apache-Seiten noch Tunnel-Routen.')]))
    if (focus) list.querySelector(`[data-key="${CSS.escape(focus)}"]`)?.focus({ preventScroll: true })
    const apache = all.filter((x) => x.apache).length
    links.replaceChildren(h('h3', {}, 'Worüber die Webseiten laufen'), h('div', { class: 'sd-panel sd-table-wrap' }, h('table', { class: 'sd-table' },
      h('thead', {}, h('tr', {}, h('th', {}, 'Weg'), h('th', {}, 'Zustand'), h('th', { class: 'sd-num' }, 'Adressen'))),
      h('tbody', {}, data.ports.length > 0 && h('tr', {}, h('td', {}, h('div', { class: 'sd-cell-main' }, 'Apache'), h('div', { class: 'sd-cell-sub' }, `Port ${data.ports.join(', ')}`)), h('td', {}, 'Details im Reiter Dienste unter apache2'), h('td', { class: 'sd-num' }, count(apache))),
        data.tunnels.map((t) => h('tr', {}, h('td', {}, h('div', { class: 'sd-cell-main' }, 'Cloudflare-Tunnel'), h('div', { class: 'sd-cell-sub' }, `Connector ${t.id}`)),
          h('td', {}, h('span', { class: `sd-badge ${t.connections ? 'sd-ok' : 'sd-error'}` }, t.connections ? 'verbunden' : 'getrennt'), h('div', { class: 'sd-cell-sub' }, plural(t.connections, 'Verbindung zu Cloudflare', 'Verbindungen zu Cloudflare'))), h('td', { class: 'sd-num' }, count(t.routes)))),
        !data.tunnels.length && all.some((x) => x.tunnel) && h('tr', {}, h('td', { class: 'sd-cell-main' }, 'Cloudflare-Tunnel'), h('td', {}, h('span', { class: 'sd-badge sd-error' }, 'läuft nicht')), h('td', { class: 'sd-num' }, count(all.filter((x) => x.tunnel).length)))))),
      ...(server ? [h('p', { class: 'sd-note sd-small' }, `Der Server hat seit ${stamp(server.since)} ${plural(server.starts, 'Start', 'Starts')} aufgezeichnet${server.hard ? `, davon ${count(server.hard)} ohne vorheriges Herunterfahren (zum Beispiel Absturz oder harter Neustart). Wie lange er dabei aus war, ist für die Zeit vor Beginn der Messung nicht bekannt` : ''}.`)] : []))
  }
  let wanted = 0
  async function refresh(auto = false, alive = () => true) {
    const mine = ++wanted, next = await api('sites', { range: s.range }, auto)
    if (!alive() || mine !== wanted || JSON.stringify(data) === JSON.stringify(next)) return
    data = next
    draw()
  }
  const stop = poll(refresh, 15_000)
  return () => { stop(); hideTip() }
}

// ---------- Updates ----------
/** Wartet auf das Ende des laufenden Auftrags. Ein Aussetzer ist normal: Ein Update kann auch das Dashboard neu starten. */
async function finished(onstate = () => {}, alive = () => true) {
  for (let misses = 0; alive();) {
    await new Promise((done) => setTimeout(done, 1200))
    let state
    try { state = await api('update_status', {}, true); misses = 0 } catch (e) { if (++misses > 20) throw e; continue }
    onstate(state)
    if (state.state !== 'running') return state
  }
  return { state: 'closed' }
}

function planTable(plan) {
  return h('div', { class: 'sd-table-wrap' }, h('table', { class: 'sd-table' }, h('thead', {}, h('tr', {}, h('th', {}, 'Was'), h('th', {}, 'Jetzt'), h('th', {}, 'Danach'))),
    h('tbody', {}, plan.map((p) => h('tr', {}, h('td', { class: 'sd-cell-main' }, p.name), h('td', { class: 'sd-mono' }, p.from || (p.to ? 'neu' : '')), h('td', { class: 'sd-mono' }, p.to || 'neueste Version'))))))
}

/** Vorschau zeigen, nach Bestätigung installieren, Protokoll live mitlesen. */
function installUpdate(product, fix, done) {
  let open = true, touched = false
  const alive = () => open
  const text = h('p', { role: 'status' }, 'Vorschau wird erstellt …'), body = h('div', { class: 'sd-update-body' })
  const go = h('button', { type: 'button', class: 'sd-btn sd-btn-solid', disabled: true, onclick: install }, 'Installieren')
  const close = h('button', { type: 'button', class: 'sd-btn', onclick: () => el.close() }, 'Abbrechen')
  const el = dialog({ class: 'sd-dialog sd-update', 'aria-label': `${product} aktualisieren` }, h('h2', {}, `${product} aktualisieren`), text, body, h('div', { class: 'sd-row' }, h('span', { class: 'sd-spacer' }), close, go))
  el.addEventListener('close', () => { open = false; if (touched) done() })
  const fail = (message) => { text.textContent = message; text.className = 'sd-failed'; close.textContent = 'Schließen' }
  const order = (mode) => api('update_start', { mode, kind: fix.kind, names: fix.names })

  const effects = (plan) => {
    const names = plan.map((p) => p.name)
    if (fix.kind === 'container') return 'Compose lädt das neue Image und legt den Container damit neu an. Er ist kurz nicht erreichbar. Volumes und Einstellungen bleiben, das alte Image bleibt als Rückweg liegen.'
    if (fix.kind === 'snap') return 'Die Anwendung wird kurz beendet und mit der neuen Version gestartet.'
    if (names.some((n) => n.startsWith('linux-image'))) return 'Der neue Kernel wirkt erst nach einem Neustart des Servers. Den löst dieser Knopf nicht aus.'
    if (names.some((n) => /^(docker|containerd|runc)/.test(n))) return 'Dabei starten alle Container neu, auch dieses Dashboard. Es ist danach nach etwa einer Minute wieder da.'
    return 'Dienste, die diese Pakete nutzen, starten dabei kurz neu. Deine Konfigurationsdateien bleiben, wie sie sind. Es wird nichts entfernt.'
  }
  async function preview() {
    try {
      await order('preview')
      const state = await finished(() => {}, alive)
      if (!open) return
      if (state.state !== 'done') return fail(state.error)
      if (!state.plan.length) return fail('Es gibt nichts zu installieren. Das Update ist offenbar schon eingespielt.')
      text.textContent = effects(state.plan)
      body.replaceChildren(planTable(state.plan))
      if (state.warnings.length) say('W', state.warnings.join(' '))
      go.disabled = false
      go.focus()
    } catch (e) { fail(e.message) }
  }
  async function install() {
    go.disabled = true
    touched = true
    const log = h('pre', { tabindex: '0', 'aria-label': 'Protokoll' })
    text.textContent = 'Das Update läuft. Du kannst dieses Fenster schließen, es läuft auf dem Server weiter.'
    close.textContent = 'Schließen'
    body.replaceChildren(log)
    try {
      await order('install')
      const state = await finished((s) => { log.textContent = s.log; log.scrollTop = log.scrollHeight }, alive)
      if (!open) return
      if (state.state !== 'done') return fail(state.error)
      go.remove()
      text.textContent = `Fertig: ${state.plan.map((p) => [p.name, p.to].filter(Boolean).join(' ')).join(', ')}.`
      say('S', `${product} ist aktualisiert.`)
    } catch (e) { fail(e.message) }
  }
  preview()
}

// ---------- Sicherheit ----------
/** Meldungen je Produkt; die Reihenfolge der Liste (Dringlichkeit) bleibt erhalten. */
const byProduct = (hits) => [...Map.groupBy(hits, (x) => x.match.product).values()]

function security(root) {
  const facts = h('div', { class: 'sd-panel sd-facts' }), filter = h('div'), fetched = h('span', { class: 'sd-muted sd-small' })
  const reload = button('Neu prüfen', async () => {
    checking = true
    reload.disabled = true
    say('I', 'BSI-Meldungen, Paketquellen, Images und Snaps werden geprüft.')
    try {
      await api('bsi_refresh')
      await api('update_start', { mode: 'check', kind: 'apt', names: [] })
      const result = await finished()
      if (result.state !== 'done') say('E', result.error)
      else if (result.warnings.length) say('W', `Prüfung fertig. ${result.warnings.join(' ')}`)
      else say('S', 'Prüfung fertig.')
    } catch (e) { say('E', e.message) }
    checking = false
    data = null
    refresh().catch((e) => say('E', e.message))
  })
  let checking = false
  const list = h('div', { class: 'sd-panel' }, h('p', { class: 'sd-empty' }, 'Wird geladen …')), rest = h('div'), broken = h('div', { class: 'sd-broken' })
  root.append(facts, broken, h('div', { class: 'sd-row sd-section' }, filter, h('span', { class: 'sd-spacer' }), fetched, reload),
    h('p', { class: 'sd-note' }, 'Meldungen des BSI (CERT-Bund), abgeglichen mit den Namen deiner installierten Pakete, Container und Snaps. Das ist kein Schwachstellen-Scan: Ob eine Lücke dich wirklich betrifft, hängt von Version und Einstellungen ab.'), list, rest)
  const LEVEL = { kritisch: 'sd-error', hoch: 'sd-error', mittel: 'sd-warn', niedrig: '', unbekannt: '' }
  const boxNames = (list) => `Container ${list.map((c) => c.name).join(', ')}`
  const VERDICT = {
    update: ['sd-warn', 'Update liegt bereit', (m) => `Ein neuerer Stand liegt bereit für ${m.fixes.map((f) => `${{ apt: 'Paket', snap: 'Snap', container: 'Container' }[f.kind]} ${f.names.join(', ')}`).join(' und ')}. Ob er genau diese Lücke schließt, sagt der Hersteller in seinen Versionshinweisen.`],
    neustart: ['sd-warn', 'Neustart nötig', (m) => `Alle Kernel-Updates sind installiert, aber es läuft noch ${m.version}. Erst nach einem Neustart des Servers wirkt der neue Kernel.`],
    pruefen: ['', 'Version prüfen', (m) => { const old = m.containers.filter((c) => c.newer), rest = m.containers.filter((c) => c.newer === null); return [old.length && `Für ${boxNames(old)} gibt es ein neueres Image, aber keine Compose-Datei. Lege ihn mit dem neuen Image selbst neu an.`, rest.length && `Bei ${boxNames(rest)} lässt sich nicht feststellen, ob es etwas Neueres gibt, zum Beispiel weil das Image selbst gebaut ist. Vergleiche die Version mit der BSI-Meldung.`].filter(Boolean).join(' ') }],
    aktuell: ['sd-ok', 'Kein Update ausstehend', (m) => `${m.containers.length ? `${boxNames(m.containers)}: Es läuft schon das neueste Image aus der Registry. ` : ''}Es gibt gerade nichts Neueres. Entweder ist die Lücke schon geschlossen, oder ein Fix fehlt noch.`],
  }
  let data = null
  const fixButtons = (m) => m.fixes.length > 0 && h('div', { class: 'sd-advisory-fix' }, m.fixes.map((f) =>
    h('button', { type: 'button', class: 'sd-btn sd-btn-small sd-btn-solid', onclick: () => installUpdate(m.product, f, () => { data = null; refresh().catch((e) => say('E', e.message)) }) }, m.fixes.length > 1 ? `${f.kind === 'apt' ? m.product : f.names[0]} aktualisieren` : 'Update installieren')))
  function group(list) {
    if (list.length === 1) return advisory(list[0])
    const [first] = list, m = first.match, verdict = VERDICT[m.status]
    return h('div', { class: 'sd-advisory' }, h('details', {},
      h('summary', {}, h('span', { class: `sd-badge ${LEVEL[first.severity]}` }, first.severity),
        h('span', {}, h('span', { class: 'sd-cell-main' }, m.product), h('div', { class: 'sd-cell-sub' }, `${count(list.length)} Meldungen${m.version ? ` · installiert ${m.version}` : ''}`)),
        h('span', { class: `sd-badge ${verdict[0]}` }, verdict[1])),
      h('p', { class: 'sd-advisory-body' }, verdict[2](m)), h('div', { class: 'sd-advisory-list' }, list.map((a) => advisory({ ...a, match: null })))), fixButtons(m))
  }
  function advisory(a) {
    const m = a.match, verdict = m && VERDICT[m.status]
    return h('div', { class: 'sd-advisory' }, h('details', {},
      h('summary', {}, h('span', { class: `sd-badge ${LEVEL[a.severity]}` }, a.severity),
        h('span', {}, h('span', { class: 'sd-cell-main' }, a.title), h('div', { class: 'sd-cell-sub' }, `${a.id} · ${day(a.date)}${a.update ? ' · aktualisiert' : ''}${m ? ` · ${m.product}${m.version ? ` ${m.version}` : ''}` : ''}`)),
        verdict ? h('span', { class: `sd-badge ${verdict[0]}` }, verdict[1]) : h('span')),
      h('div', { class: 'sd-advisory-body' }, h('p', {}, a.text), verdict && h('p', {}, verdict[2](m)),
        a.count > 0 && h('p', { class: 'sd-mono sd-muted' }, a.cves.join(', '), a.count > a.cves.length && ` und ${count(a.count - a.cves.length)} weitere`),
        h('p', {}, h('a', { class: 'sd-link', href: a.url, target: '_blank', rel: 'noreferrer' }, 'Meldung beim BSI öffnen')))), m && fixButtons(m))
  }
  function draw() {
    const urgent = data.updates.filter((u) => u.security).length, products = byProduct(data.hits), open = products.filter(([first]) => first.match.status === 'update').length
    const fact = (value, text) => h('div', { class: 'sd-fact' }, h('b', {}, value), h('span', { class: 'sd-muted sd-small' }, text))
    facts.replaceChildren(fact(count(data.hits.length), `BSI-Meldungen zu deiner Software, von ${count(data.total)} insgesamt`), fact(count(open), `von ${plural(products.length, 'genannten Produkt hat', 'genannten Produkten haben')} ein Update`),
      fact(count(urgent), `Sicherheitsupdates von ${count(data.updates.length)} Updates`), fact(data.reboot ? 'Ja' : 'Nein', 'Neustart nach Updates nötig'))
    filter.replaceChildren(segmented('Auswahl', [['hits', `Deine Software (${count(data.hits.length)})`], ['others', 'Andere Produkte']], state.security.filter, (f) => { state.security.filter = f; draw() }))
    fetched.textContent = data.busy ? 'Abruf läuft …' : `Stand ${stamp(data.fetched)}`
    reload.disabled = data.busy || checking
    if (data.error) say('E', data.error)
    broken.replaceChildren(...data.broken_sources.map((url) => h('p', { class: 'sd-row' }, h('span', { class: 'sd-badge sd-warn' }, 'W'), h('span', {}, `Die Paketquelle ${url} lässt sich nicht laden. Updates und Sicherheitsfixes daraus fehlen hier. Meist ist ihr Schlüssel abgelaufen.`))))
    const mine = state.security.filter === 'hits', shown = mine ? products : data.others
    list.replaceChildren(...(shown.length ? shown.map(mine ? group : advisory) : [h('p', { class: 'sd-empty' }, data.fetched ? 'Keine Meldung in dieser Auswahl.' : 'Der erste Abruf beim BSI läuft.')]))
    rest.replaceChildren(h('div', { class: 'sd-split sd-section' },
      h('section', {}, h('h3', {}, 'Ausstehende Paket-Updates'), h('div', { class: 'sd-panel sd-table-wrap' }, data.updates.length ? h('table', { class: 'sd-table' },
        h('thead', {}, h('tr', {}, h('th', {}, 'Paket'), h('th', {}, 'Installiert'), h('th', {}, 'Verfügbar'))),
        h('tbody', {}, data.updates.map((u) => h('tr', {}, h('td', {}, u.name, ' ', u.security && h('span', { class: 'sd-badge sd-warn' }, 'Sicherheit')), h('td', { class: 'sd-mono' }, u.from), h('td', { class: 'sd-mono' }, u.to))))) : h('p', { class: 'sd-empty' }, 'Alle Pakete sind aktuell.'))),
      h('section', {}, h('h3', {}, 'Offene Ports auf allen Netzwerkadressen'), h('div', { class: 'sd-panel sd-table-wrap' }, h('table', { class: 'sd-table' },
        h('thead', {}, h('tr', {}, h('th', {}, 'Port'), h('th', {}, 'Programm oder Container'))), h('tbody', {}, data.listeners.map((l) => h('tr', {}, h('td', { class: 'sd-mono' }, l.port), h('td', {}, l.process || 'unbekannt')))))),
      h('p', { class: 'sd-note sd-small' }, 'Ob ein Port aus dem Internet erreichbar ist, entscheidet zusätzlich die Firewall im IONOS-Panel.'))))
  }
  async function refresh(auto = false, alive = () => true) {
    const next = await api('bsi', {}, auto)
    if (!alive()) return
    // Aufgeklappte Meldungen nicht zuklappen, solange sich nichts geändert hat
    if (JSON.stringify(data) === JSON.stringify(next)) return
    data = next
    draw()
  }
  return poll(refresh, 15_000)
}

// ---------- In Homepage einsetzen ----------
const VIEWS = { 'Übersicht': overview, Belegung: usage, Verbrauch: load, Container: containers, Dienste: services, Webseiten: websites, Sicherheit: security }
let current = null, leave = null, root = null
function sync() {
  const page = document.querySelector('#inner_wrapper > div'), footer = document.getElementById('footer')
  const tab = document.querySelector('#tabs [role="tab"][aria-selected="true"]')?.textContent
  if (footer && !footer.contains(status)) footer.append(status, info, password, logout)
  if (!page || !tab || (tab === current && root?.isConnected)) return
  leave?.()
  root?.remove()
  current = tab
  root = h('main', { id: 'sd-root', 'aria-label': tab })
  page.append(root)
  leave = VIEWS[tab]?.(root) ?? null
}
say('S', 'Bereit')
new MutationObserver(sync).observe(document.body, { subtree: true, childList: true, attributes: true, attributeFilter: ['aria-selected'] })
sync()
api('overview', {}, true).then(statusInfo, () => {})
