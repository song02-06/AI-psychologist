/* 把演示站的 41 个页面逐页截图，输出到 斐思同行/页面截图。

   全部页面都走 5178 的开发服务器（转发到已启动的后端），按页面所属角色注入对应演示账号的
   token，这样每个页面拿到的都是真实数据，不会停在「读取中」。用机器上已有的 Chrome
   （channel: 'chrome'），不需要下载浏览器。
 */
import { mkdir } from 'node:fs/promises'
import path from 'node:path'

import { chromium } from 'playwright'

const OUT = 'C:\\Users\\26329\\Desktop\\斐思同行\\页面截图'
const DEV = 'http://127.0.0.1:5178'

/* session：open 不登录 / user 用户 / coach 教练 / admin 管理员 / live 自我教练（要设备） */
const PAGES = [
  ['01', '首页', 'index.html', 'open'],
  ['02', '登录', 'login.html', 'open'],
  ['03', '注册', 'register.html', 'open'],
  ['04', '找回密码', 'forgot-password.html', 'open'],
  ['05', '服务协议与免责声明', 'terms.html', 'open'],
  ['06', '使用说明', 'how-to-use.html', 'user'],
  ['07', '自我教练', 'self-coaching.html', 'live'],
  ['08', '自我教练-历史记录', 'self-coaching-history.html', 'user'],
  ['09', '自我教练-记录详情', 'self-coaching-record.html', 'user'],
  ['10', '情绪日记', 'emotion-journal.html', 'user'],
  ['11', '找教练', 'coaches.html', 'user'],
  ['12', '教练详情', 'coach-detail.html', 'user'],
  ['13', '预约教练', 'booking.html', 'user'],
  ['14', '科普中心', 'articles.html', 'user'],
  ['15', '文章详情', 'article-detail.html', 'user'],
  ['16', '我的成长', 'my-growth.html', 'user'],
  ['17', '个人资料', 'profile.html', 'user'],
  ['18', '通知', 'notifications.html', 'user'],
  ['19', '我的钱包', 'wallet.html', 'user'],
  ['20', '我的收藏', 'favorites.html', 'user'],
  ['21', '每日打卡', 'check-ins.html', 'user'],
  ['22', '成长测评', 'assessment.html', 'user'],
  ['23', '社群广场', 'communities.html', 'user'],
  ['24', '社群详情', 'community-detail.html', 'user'],
  ['25', '帖子详情', 'community-post.html', 'user'],
  ['26', '我的预约', 'orders.html', 'user'],
  ['27', '消息', 'messages.html', 'user'],
  ['28', 'AI 会话详情', 'ai-conversation.html', 'user'],
  ['29', '教练工作台', 'coach.html', 'coach'],
  ['30', '教练-客户管理', 'coach-clients.html', 'coach'],
  ['31', '教练-服务时段', 'coach-slots.html', 'coach'],
  ['32', '教练-工具', 'coach-tools.html', 'coach'],
  ['33', '教练-资料', 'coach-profile.html', 'coach'],
  ['34', '管理后台-概览', 'admin.html', 'admin'],
  ['35', '后台-用户管理', 'admin-users.html', 'admin'],
  ['36', '后台-教练审核', 'admin-coach-audits.html', 'admin'],
  ['37', '后台-内容管理', 'admin-articles.html', 'admin'],
  ['38', '后台-订单管理', 'admin-orders.html', 'admin'],
  ['39', '后台-危机处理', 'admin-crisis.html', 'admin'],
  ['40', '后台-审计日志', 'admin-audit-logs.html', 'admin'],
  ['41', '后台-平台配置', 'admin-system-configs.html', 'admin'],
]

const ACCOUNTS = {
  user: { phone: '13900000002', password: 'Demo123456' },
  coach: { phone: '13900000001', password: 'Demo123456' },
  admin: { phone: '13800138000', password: 'Admin@123456' },
}

async function login(role) {
  const account = ACCOUNTS[role]
  if (!account) return null
  try {
    const response = await fetch('http://127.0.0.1:8000/api/v1/auth/login', {
      method: 'POST',
      headers: { 'content-type': 'application/json' },
      body: JSON.stringify(account),
    })
    const body = await response.json()
    return body?.data?.accessToken || null
  } catch {
    return null
  }
}

await mkdir(OUT, { recursive: true })

const tokens = {
  user: await login('user'),
  coach: await login('coach'),
  admin: await login('admin'),
}
console.log('token 获取：', Object.entries(tokens).map(([k, v]) => `${k}=${v ? 'ok' : 'x'}`).join(' '))

const browser = await chromium.launch({
  channel: 'chrome',
  args: [
    '--force-color-profile=srgb',
    '--font-render-hinting=none',
    '--use-fake-ui-for-media-stream',
    '--use-fake-device-for-media-stream',
    ...(process.env.VC_AUDIO ? [`--use-file-for-fake-audio-capture=${process.env.VC_AUDIO}`] : []),
  ],
})

const only = process.argv.slice(2)
const targets = only.length ? PAGES.filter(([no]) => only.includes(no)) : PAGES

for (const [no, name, file, session] of targets) {
  const role = session === 'live' ? 'user' : session
  const token = role === 'open' ? null : tokens[role]
  const context = await browser.newContext({
    viewport: { width: 1440, height: 900 },
    deviceScaleFactor: 2,
    locale: 'zh-CN',
    reducedMotion: 'reduce',
    permissions: session === 'live' ? ['microphone', 'camera'] : [],
  })
  if (token) {
    await context.addInitScript((value) => {
      try {
        window.localStorage.setItem('mb_access_token', value)
        window.localStorage.setItem('feisi_backend', 'live')
      } catch {
        /* 忽略 */
      }
    }, token)
  }
  const page = await context.newPage()
  const problems = []
  page.on('pageerror', (e) => problems.push(`pageerror: ${e.message}`))

  await page.goto(`${DEV}/${file}`, { waitUntil: 'networkidle', timeout: 30000 }).catch(() => {})
  await page.evaluate(() => document.fonts.ready)

  if (session === 'live') {
    await page.evaluate(() => localStorage.setItem('mb_ai_ack_v1', '1'))
    await page.reload({ waitUntil: 'networkidle' }).catch(() => {})
    await page.getByRole('button', { name: '开始自我教练' }).click().catch(() => {})
    await page.locator('.vc-msg, .chat-msg').nth(1).waitFor({ timeout: 40000 }).catch(() => {})
    await page
      .waitForFunction(() => document.body.innerText.includes('聆听中'), null, { timeout: 60000 })
      .catch(() => {})
    await page.waitForTimeout(2000)
  } else {
    await page.waitForTimeout(1200)
  }

  const dest = path.join(OUT, `${no}_${name}.png`)
  await page.screenshot({ path: dest, fullPage: session !== 'live' })
  const metrics = await page.evaluate(() => ({
    h: document.documentElement.scrollHeight,
    w: document.documentElement.scrollWidth,
  }))
  const flags = await page.evaluate(() => {
    const text = document.body.innerText
    return ['请求失败', '读取失败', '读取中', '正在读取', '服务未连接', '加载失败'].filter((w) =>
      text.includes(w),
    )
  })
  console.log(
    `${no}_${name}.png  ${metrics.w}x${metrics.h}` +
      `${flags.length ? '  [文本:' + flags.join(',') + ']' : ''}${problems.length ? '  ! ' + problems.join(' | ') : ''}`,
  )
  await context.close()
}

await browser.close()
console.log('完成，输出目录：', OUT)
