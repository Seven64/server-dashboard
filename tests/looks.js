async (page) => {
  const out = [], shot = (n) => page.screenshot({ path: `tests/dev-state/${n}.png` })
  page.on('pageerror', (e) => out.push('PAGEERROR ' + e.message))
  const tab = async (name) => { await page.getByRole('tab', { name, exact: true }).click(); await page.waitForTimeout(1800) }
  await page.setViewportSize({ width: 1440, height: 900 })
  await page.evaluate(() => localStorage.setItem('theme-mode', 'dark'))
  await page.goto('http://localhost:9500/')
  await page.waitForTimeout(1500)
  out.push('html: ' + await page.evaluate(() => document.documentElement.className))
  await tab('Belegung'); await shot('dunkel-map')
  await tab('Sicherheit')
  await page.locator('.sd-advisory summary').first().click()
  await page.waitForTimeout(300); await shot('dunkel-sicherheit')
  await page.setViewportSize({ width: 390, height: 844 })
  for (const name of ['Übersicht', 'Belegung', 'Verbrauch', 'Container', 'Sicherheit']) {
    await tab(name)
    const wide = await page.evaluate(() => { const w = document.querySelector('#inner_wrapper'); return w.scrollWidth - w.clientWidth })
    if (wide > 0) out.push(`${name}: ${wide}px zu breit`)
    await shot('handy-' + name.replace('Ü', 'Ue'))
  }
  await page.setViewportSize({ width: 1440, height: 900 })
  return out
}
