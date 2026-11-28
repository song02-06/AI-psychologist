// 检查换肤可能破坏的资源、窄屏布局与主要导航；无需后端。
import { chromium } from 'playwright'
import { mkdir } from 'node:fs/promises'
import { fileURLToPath } from 'node:url'
const base = process.env.UNSEEN_URL || 'http://127.0.0.1:5186'
const output = new URL('../../验收截图/', import.meta.url)
await mkdir(output, { recursive: true })
const browser = await chromium.launch({ channel: 'chrome', headless: true })
const failures = []
try {
  const page = await browser.newPage()
  page.on('pageerror', error => failures.push(error.message))
  for (const width of [1366,390]) {
    await page.setViewportSize({ width, height:768 })
    for (const file of ['index','login','register','emotion-journal','self-coaching','admin-users','coaches','articles','my-growth']) {
      await page.goto(`${base}/${file}.html`)
      await page.evaluate(() => document.fonts.ready)
      await page.waitForTimeout(400)
      if(file==='self-coaching') {
        const notice=page.getByRole('button',{name:'我已知晓，开始使用'})
        if(await notice.isVisible()) await notice.click()
      }
      const state = await page.evaluate(() => ({
        path:location.pathname,
        overflow:document.documentElement.scrollWidth > innerWidth,
        broken:[...document.images].filter(i => !i.complete || i.naturalWidth === 0).map(i=>i.getAttribute('src')),
        theme:!!document.querySelector('link[href$="styles/unseen.css"]'),
        background:getComputedStyle(document.body).backgroundImage,
      }))
      if(state.overflow || state.broken.length || !state.theme) failures.push({width,file,...state})
      if(file==='index') {
        const links=await page.locator('.nav__link').evaluateAll(nodes=>nodes.map(n=>n.getAttribute('href')))
        if(JSON.stringify(links)!==JSON.stringify(['index.html','self-coaching.html','emotion-journal.html','coaches.html','articles.html'])) failures.push('主导航服务入口发生变化')
        const title=await page.locator('.hero__title').boundingBox()
        if(!title || title.y+title.height>768) failures.push('首页文案不可见')
      }
      await page.screenshot({path:fileURLToPath(new URL(`${file}-${width}.png`,output)),fullPage:true})
      console.log(JSON.stringify({width,file,...state}))
    }
  }
} finally { await browser.close() }
if(failures.length) { console.error(JSON.stringify(failures,null,2)); process.exitCode=1 }
