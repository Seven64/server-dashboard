async (page) => {
  const out = [], shot = (n) => page.screenshot({ path: `tests/dev-state/${n}.png` })
  page.on('pageerror', (e) => out.push('PAGEERROR ' + e.message))
  await page.setViewportSize({ width: 1440, height: 900 })
  await page.goto('http://localhost:9500/')
  if (page.url().includes('login')) {
    await page.getByLabel('Passwort').fill('nur-fuer-tests-0815')
    await page.getByRole('button', { name: 'Anmelden' }).click()
    await page.waitForURL('http://localhost:9500/')
  }
  await page.evaluate(() => localStorage.setItem('theme-mode', 'light'))
  await page.reload()
  await page.getByRole('tab', { name: 'Sicherheit' }).click()
  await page.locator('.sd-advisory').first().waitFor({ timeout: 30000 })
  out.push('Zeilen: ' + (await page.locator('.sd-panel > .sd-advisory > details > summary').allInnerTexts()).map((t) => t.replace(/\s*\n+\s*/g, ' | ')).join('  ##  '))
  await shot('update-liste')
  const row = page.locator('.sd-panel > .sd-advisory').filter({ has: page.locator('summary .sd-cell-main', { hasText: /^Node\.js$/ }) })
  await row.getByRole('button', { name: 'Update installieren' }).click()
  await page.locator('.sd-update tbody tr').first().waitFor({ timeout: 40000 })
  await shot('update-vorschau')
  out.push('Vorschau: ' + (await page.locator('.sd-update').innerText()).replace(/\s*\n+\s*/g, ' | '))
  // Ab hier abgefangen: Auf dem Server wird nichts installiert
  let polls = 0
  await page.route('**/sd/api/update_start', (r) => r.fulfill({ json: { id: 'test', name: 'x' } }))
  await page.route('**/sd/api/update_status', (r) => { polls++; return polls === 2 ? r.abort() : r.fulfill({ json: { id: 'test', state: polls < 5 ? 'running' : 'done', log: 'Setting up nodejs …\n'.repeat(polls), plan: [{ name: 'nodejs', from: '1', to: '2' }], warnings: [], error: '' } }) })
  await page.getByRole('button', { name: 'Installieren', exact: true }).click()
  await page.waitForTimeout(3500)
  out.push('Laeuft: ' + (await page.locator('.sd-update p').innerText()))
  await page.getByText('Fertig: nodejs 2.').waitFor({ timeout: 15000 })
  await shot('update-fertig')
  await page.locator('.sd-update').getByRole('button', { name: 'Schließen' }).click()
  await page.unrouteAll()
  out.push('Status: ' + (await page.locator('.sd-status').innerText()).replace(/\n/g, ' '))
  return out
}
