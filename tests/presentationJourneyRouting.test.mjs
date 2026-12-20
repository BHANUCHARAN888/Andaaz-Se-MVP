import test from 'node:test'
import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'

const [home, header, upload, app, demoStart, savedPage] = await Promise.all([
  readFile(new URL('../src/pages/HomePage.tsx', import.meta.url), 'utf8'),
  readFile(new URL('../src/components/SiteHeader.tsx', import.meta.url), 'utf8'),
  readFile(new URL('../src/pages/UploadPage.tsx', import.meta.url), 'utf8'),
  readFile(new URL('../src/App.tsx', import.meta.url), 'utf8'),
  readFile(new URL('../src/pages/DemoStartPage.tsx', import.meta.url), 'utf8'),
  readFile(new URL('../src/pages/SavedPage.tsx', import.meta.url), 'utf8'),
])

test('primary upload actions open the presentation demo and real processing stays explicitly experimental', () => {
  assert.match(home, /<Button to="\/demo\/start">Upload cooking video/)
  assert.match(home, /Real processing \(experimental\)/)
  assert.match(home, /to="\/upload"/)
  assert.match(header, /<NavLink to="\/demo\/start">Upload video/)
  assert.ok(app.includes('<Route path="/demo/start" element={<DemoStartPage/>}/>'))
})

test('real upload route remains available and the demo offers a clear experimental escape hatch', () => {
  assert.match(app, /<Route path="\/upload" element={<UploadPage\/>\}\/>/)
  assert.match(upload, /Real processing \(experimental\)/)
  assert.match(demoStart, /Need backend-powered processing\?/)
  assert.match(demoStart, /to="\/upload">Real processing \(experimental\)<\/Link>/)
})

test('browser-saved demo filename and transcript are surfaced in the Saved section', () => {
  assert.match(savedPage, /savedPresentationDemo\.videoName/)
  assert.match(savedPage, /savedPresentationDemo\.transcript\}/)
  assert.match(savedPage, /to="\/demo\/saved">View saved demo result/)
})
