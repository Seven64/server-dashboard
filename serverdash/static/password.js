const form = document.getElementById('form')
const [current, password, repeat] = ['current', 'password', 'repeat'].map((id) => document.getElementById(id))
const error = document.getElementById('error')
const button = form.querySelector('button')

function fail(text, field) {
  error.textContent = text
  button.disabled = false
  field?.select()
}

form.addEventListener('submit', async (event) => {
  event.preventDefault()
  error.textContent = ''
  if (password.value !== repeat.value) return fail('Die beiden neuen Passwörter stimmen nicht überein.', repeat)
  button.disabled = true
  try {
    const res = await fetch('/sd/api/password', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ current: current.value, password: password.value }),
    })
    if (res.ok) return location.replace('/')
    if (res.status === 401) return location.replace('/sd/login')
    fail((await res.json()).error, res.status === 403 ? current : password)
  } catch {
    fail('Der Server antwortet nicht.')
  }
})
