// 網頁測試：用 390 px 寬（手機）打開每一頁，每個按鈕按一次、每個滑桿拉到底，看有沒有錯誤、會不會要左右滑。
//
// 用法：
//   node tools/check_web.mjs                 # 測本機全部的 .html
//   node tools/check_web.mjs 01-流體力學      # 只測路徑裡有這段字的
//
// 需要 Node 22 以上和 Chrome（不在預設位置就設環境變數 CHROME）。對應 docs/審核標準.md 第 10 條。
import { execFileSync, spawn } from 'node:child_process'
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import { pathToFileURL } from 'node:url'

const root = path.join(import.meta.dirname, '..'), only = process.argv[2] || ''
const pages = execFileSync('git', ['ls-files', '-z', '--cached', '--others', '--exclude-standard', '*.html'], { cwd: root, encoding: 'utf8' })
  .split('\0').filter(f => f && f.includes(only) && fs.existsSync(path.join(root, f)))
const chrome = [process.env.CHROME, '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome', '/usr/bin/google-chrome', '/usr/bin/chromium']
  .find(p => p && fs.existsSync(p))
if (!chrome) { console.error('找不到 Chrome，請設環境變數 CHROME'); process.exit(1) }

const sleep = ms => new Promise(r => setTimeout(r, ms)), port = 9300 + process.pid % 600
const profile = fs.mkdtempSync(path.join(os.tmpdir(), 'check-web-'))
const browser = spawn(chrome, ['--headless=new', `--remote-debugging-port=${port}`, `--user-data-dir=${profile}`, 'about:blank'], { stdio: 'ignore' })
// 一定要關掉測試用的 Chrome：留著的話，之後在這台電腦上點 .html 會被它接走，畫面上什麼都不會出現
process.on('exit', () => { browser.kill(); try { fs.rmSync(profile, { recursive: true, force: true, maxRetries: 5 }) } catch { } })
for (const s of ['SIGINT', 'SIGTERM', 'SIGHUP']) process.on(s, () => process.exit(1))
setTimeout(() => { console.error('超過 3 分鐘，停止'); process.exit(1) }, 180000).unref()

const api = p => `http://127.0.0.1:${port}/json${p}`
for (let k = 0; ; k++) { try { await fetch(api('')); break } catch { if (k > 60) { console.error('Chrome 沒有啟動'); process.exit(1) } await sleep(250) } }

const PLAY = `(() => {
  let n = 0
  for (const b of [...document.querySelectorAll('button')]) { b.click(); n++ }
  for (const r of document.querySelectorAll('input[type=range]')) { r.value = r.max; r.dispatchEvent(new Event('input', { bubbles: true })); n++ }
  return n
})()`

async function test(page) {
  const tab = await (await fetch(api('/new?about:blank'), { method: 'PUT' })).json()
  const socket = new WebSocket(tab.webSocketDebuggerUrl), waiting = {}, errors = []
  await new Promise(r => { socket.onopen = r })
  let id = 0
  const send = (method, params = {}) => new Promise(r => { waiting[++id] = r; socket.send(JSON.stringify({ id, method, params })) })
  const run = async x => { const r = await send('Runtime.evaluate', { expression: x, returnByValue: true }); if (r.exceptionDetails) errors.push(r.exceptionDetails.exception?.description?.split('\n')[0]); return r.result?.value }
  socket.onmessage = e => {
    const m = JSON.parse(e.data)
    if (m.id) waiting[m.id](m.result || {})
    else if (m.method === 'Runtime.exceptionThrown') errors.push(m.params.exceptionDetails.exception?.description?.split('\n')[0])
    else if (m.method === 'Runtime.consoleAPICalled' && m.params.type === 'error') errors.push(m.params.args.map(a => a.value).join(' '))
    else if (m.method === 'Network.loadingFailed' && !m.params.canceled) errors.push('有檔案載不到：' + m.params.errorText)
  }
  for (const d of ['Runtime', 'Page', 'Network']) await send(d + '.enable')
  await send('Emulation.setDeviceMetricsOverride', { width: 390, height: 844, deviceScaleFactor: 1, mobile: true })
  await send('Emulation.setFocusEmulationEnabled', { enabled: true })
  await send('Page.navigate', { url: pathToFileURL(path.join(root, page)).href })
  await sleep(1200)
  const title = await run('document.title'), controls = await run(PLAY)
  await sleep(500)
  const wide = await run('document.documentElement.scrollWidth - innerWidth')
  if (!title) errors.push('沒有標題，可能沒打開')
  if (wide > 0) errors.push(`超出畫面 ${wide} px，要左右滑`)
  socket.close()
  await fetch(api('/close/' + tab.id))
  return { page, controls: controls || 0, errors }
}

const results = [], queue = [...pages]
await Promise.all(Array.from({ length: 6 }, async () => { while (queue.length) results.push(await test(queue.shift())) }))
const bad = results.filter(r => r.errors.length)
for (const r of bad) console.log(`不過　${r.page}\n　　－ ${[...new Set(r.errors)].slice(0, 4).join('\n　　－ ')}`)
console.log(`網頁 ${results.length} 頁、按鈕和滑桿 ${results.reduce((s, r) => s + r.controls, 0)} 個，有問題 ${bad.length} 頁`)
process.exit(bad.length ? 1 : 0)
