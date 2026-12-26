const form = document.getElementById('form')
const field = document.getElementById('password')
const error = document.getElementById('error')
const button = form.querySelector('button')

form.addEventListener('submit', async (event) => {
  event.preventDefault()
  button.disabled = true
  error.textContent = ''
  try {
    const res = await fetch('/sd/api/login', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ password: field.value }),
    })
    if (res.ok) return location.replace('/')
    error.textContent = (await res.json()).error
  } catch {
    error.textContent = 'Der Server antwortet nicht.'
  }
  button.disabled = false
  field.select()
})
