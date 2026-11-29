// 데모 웹(run.sh web) 전용 모의 서버. Backend 에 없는 화면 API 만 대신 답한다. Node 22+(TypeScript 타입 제거 실행) 필요.
//
//   catalog       데모 CommerceCore DB 의 실제 상품 스냅샷(web_data.py)으로 목록·상세·purchase-check·상품 쿠폰·기획전에 답한다.
//                 브랜드·세부분류·정가·만족도처럼 Backend 에 없는 표시값만 상품 ID 를 씨앗으로 만든다. 옵션·라이브 할인은 주문에
//                 반영되지 않으므로 넣지 않는다.
//   gateway       GET /v1/coupon-drops/today 와 그 모의 쿠폰의 받기만 답하고, 나머지는 실제 commercecore 로 그대로 넘긴다.
//   notification  서비스가 없으므로 화면이 부르는 알림 API 에 최소 응답을 한다. 신청 상태는 이 프로세스가 켜진 동안만 기억한다.
//
// 기획전·선착순 쿠폰·상품 목록 규칙은 Frontend/scripts 의 모의 모듈을 그대로 불러 쓴다(Frontend 는 수정하지 않는다).
// 127.0.0.1 에만 연다. 로그인 확인은 실제 commercecore 에 같은 Authorization 으로 물어본다.
import { createServer, request as forward } from 'node:http'
import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import { pathToFileURL } from 'node:url'

const options = Object.fromEntries(process.argv.slice(2).filter(a => a.startsWith('--') && a.includes('=')).map(a => {
  const [key, ...rest] = a.slice(2).split('=')
  return [key, rest.join('=')]
}))
const required = name => {
  if (!options[name]) throw new Error(`--${name}= 가 필요합니다`)
  return options[name]
}
const scripts = name => import(pathToFileURL(join(required('frontend'), 'scripts', name)).href)
const { seeded } = await scripts('mockServer.ts')
const { catalogMock, readContent } = await scripts('mockCatalog.ts')
const { couponDrops, exhibitionMock } = await scripts('mockPromotions.ts')

const corePort = Number(required('core-port'))
const snapshot = JSON.parse(readFileSync(required('catalog'), 'utf8'))

// ---------------------------------------------------------------- 상품: 실제 값 + 상품 ID 시드 표시값
const BRANDS = {
  FOOD: ['으뜸한돈', '진한식품', '이쌀이다', '바다곳간', '과일상회'], LIVING: ['살림공방', '코지홈', '데이린넨', '정리왕', '숲내음'],
  DIGITAL: ['소닉랩', '픽셀원', '에어모션', '라이트온', '볼트'], BEAUTY: ['수분결', '라벨르', '퓨어랩', '메르시', '오롯'],
  FASHION: ['드넬', '모노웨어', '어반핏', '라온', '시티무드'], KIDS: ['베리키즈', '리틀숲', '꼬마공방'], ETC: ['데일리굿', '생활연구소', '모두상회'],
}
// 이름에 들어 있는 낱말 -> 세부 분류(Frontend domain/subcategories 의 값). 분류마다 먼저 맞는 것을 쓴다.
const SUBCATEGORY_WORDS = {
  FOOD: [['drink', ['콜드브루', '음료', '커피', '주스', '차 ']], ['fresh', ['한우', '사과', '감귤', '쌀', '삼겹살', '새우', '딸기']], ['processed', []]],
  LIVING: [['bedding', ['이불', '베개']], ['bath', ['수건', '청소', '세제']], ['kitchen', ['냄비', '프라이팬', '티포트', '식기']],
    ['storage', ['수납', '바구니']], ['interior', []]],
  DIGITAL: [['audio', ['이어폰', '스피커', '헤드폰']], ['mobile', ['태블릿', '워치', '배터리']], ['pc', ['키보드', 'SSD', '마우스']],
    ['camera', ['카메라', '액션캠']], ['home', []]],
  BEAUTY: [['body', ['클렌징 오일', '바디', '헤어', '향수']], ['skin', []]],
  FASHION: [['shoes', ['스니커즈', '부츠', '구두']], ['bag', ['스카프', '머플러', '가방', '백']], ['men', ['데님', '셔츠', '점퍼', '맨투맨']],
    ['kids', ['내복', '아기']], ['women', []]],
}
const subcategory = (category, name) => SUBCATEGORY_WORDS[category]?.find(([, words]) => !words.length || words.some(w => name.includes(w)))?.[0] ?? null
const round100 = value => Math.round(value / 100) * 100

function satisfaction(random) {
  if (random() < 0.1) return { veryGood: 0, good: 0, bad: 0, veryBad: 0 }
  const total = Math.floor(10 ** (0.5 + random() * 3))
  const veryGood = Math.round(total * (0.45 + random() * 0.45))
  const good = Math.round((total - veryGood) * (0.3 + random() * 0.4))
  const bad = Math.round((total - veryGood - good) * 0.6)
  return { veryGood, good, bad, veryBad: total - veryGood - good - bad }
}

const internal = new Map()
const products = snapshot.products.map(row => {
  const id = row.productId
  const roll = salt => seeded(id * salt)()
  const category = row.category
  const brands = BRANDS[category] ?? BRANDS.ETC
  const discounted = roll(7919) < 0.7
  internal.set(id, { saleEnabled: row.saleEnabled })
  return {
    productId: id, name: row.name, description: row.description,
    mainImageUrl: row.imageId ? `/api/commercecore/v1/product-images/${row.imageId}` : '',
    price: Number(row.price), available: Number(row.available), salesStatus: row.salesStatus,
    purchasable: row.saleEnabled && row.salesStatus === 'ON_SALE', category, createdAt: row.createdAt,
    subcategory: subcategory(category, row.name), brandName: brands[Math.floor(roll(104729) * brands.length)],
    originalPrice: discounted ? round100(Number(row.price) / (1 - (0.1 + roll(15485863) * 0.35))) : null,
    satisfaction: satisfaction(seeded(id * 31)), freeShipping: roll(37) < 0.6, emoji: '', options: [],
    salesCount: Number(row.sold), orderingCount: Math.floor(roll(41) * 300), viewingCount: Math.floor(roll(43) * 4000),
    deliveryType: category === 'FOOD' ? (roll(47) < 0.75 ? 'DAWN' : null) : roll(47) < 0.45 ? 'TODAY' : null,
    freeReturn: roll(53) < 0.4, ...readContent(row.name),
  }
})
const byId = new Map(products.map(product => [product.productId, product]))

const ok = (data, status = 200) => ({ status, body: { success: true, data, error: null } })
const fail = (status, code, message) => ({ status, body: { success: false, data: null, error: { code, message } } })
const empty = status => ({ status })
const invalid = message => fail(400, 'INVALID_REQUEST', message)
const notFound = () => fail(404, 'NOT_FOUND', '찾을 수 없습니다.')

// ---------------------------------------------------------------- catalog
const CATEGORIES = Object.keys(BRANDS)
const list = catalogMock(products)
const exhibitions = exhibitionMock(products)

function listError(params) {
  const number = name => params.get(name) === null ? null : /^\d+$/.test(params.get(name)) ? Number(params.get(name)) : NaN
  const category = params.get('category'), status = params.get('status')
  const min = number('minPrice'), max = number('maxPrice'), size = number('size')
  if (category && !CATEGORIES.includes(category)) return '목록에 없는 분류입니다.'
  if (status && !['ON_SALE', 'SOLD_OUT'].includes(status)) return '판매 상태가 올바르지 않습니다.'
  if (Number.isNaN(min) || Number.isNaN(max) || (min !== null && max !== null && min > max)) return '가격 범위가 올바르지 않습니다.'
  if (size !== null && !(size >= 1 && size <= 50)) return 'size 는 1~50 입니다.'
  if ((params.get('q') ?? '').length > 100) return '검색어가 너무 깁니다.'
}

function catalog(url, req) {
  if (req.method !== 'GET') return notFound()
  if (url.pathname === '/health') return ok({ products: products.length })
  if (url.pathname === '/v1/products') {
    const error = listError(url.searchParams)
    if (error) return invalid(error)
    return ok(list(url, req).body)
  }
  const match = url.pathname.match(/^\/v1\/products\/(\d+)(\/purchase-check|\/coupons)?$/)
  if (match) {
    const product = byId.get(Number(match[1]))
    if (match[2] === '/coupons') {
      const now = Date.now()
      return ok(snapshot.coupons
        .filter(c => c.productIds.includes(Number(match[1])) && Date.parse(c.startsAt) <= now && now < Date.parse(c.endsAt))
        .map(({ productIds, ...coupon }) => coupon))
    }
    if (!product) return notFound()
    const maxQuantity = internal.get(product.productId).saleEnabled ? 999999999 : 0
    if (match[2] === '/purchase-check') {
      const quantity = url.searchParams.get('quantity') ?? ''
      if (!/^[1-9]\d{0,8}$/.test(quantity)) return invalid('quantity 가 올바르지 않습니다.')
      const orderable = maxQuantity > 0
      return ok({ productId: product.productId, quantity: Number(quantity), orderable, reason: orderable ? null : 'SALE_SUSPENDED',
        maxQuantity, unitPrice: product.price })
    }
    return ok({ ...product, maxQuantity })
  }
  // 기획전: 실제 상품으로 채울 수 없는 묶음·기획전은 뺀다.
  const reply = exhibitions(url, req)
  if (!reply) return notFound()
  if (Array.isArray(reply.body)) return ok(reply.body.filter(item => item.previewProducts.length))
  const sections = reply.body.sections.filter(section => section.products.length)
  return sections.length ? ok({ ...reply.body, sections }) : notFound()
}

// ---------------------------------------------------------------- 로그인 확인(실제 commercecore)
async function member(req) {
  const authorization = req.headers.authorization
  if (!authorization?.startsWith('Bearer ')) return { error: fail(401, 'UNAUTHORIZED', '로그인이 필요합니다.') }
  let status
  try {
    status = (await fetch(`http://127.0.0.1:${corePort}/v1/me/coupons?size=1`, { headers: { authorization } })).status
  } catch {
    return { error: fail(503, 'SERVICE_UNAVAILABLE', '인증을 확인할 수 없습니다.') }
  }
  if (status !== 200) return { error: fail(status, status === 401 ? 'UNAUTHORIZED' : 'FORBIDDEN', '인증을 확인할 수 없습니다.') }
  return { id: JSON.parse(Buffer.from(authorization.split('.')[1], 'base64url')).sub }
}

// ---------------------------------------------------------------- gateway(선착순 쿠폰만 모의)
const claimed = new Map()

async function gateway(url, req) {
  if (req.method === 'GET' && url.pathname === '/v1/coupon-drops/today') return ok(couponDrops())
  const claim = req.method === 'POST' && url.pathname.match(/^\/v1\/coupons\/([^/]+)\/claims$/)
  const drop = claim && couponDrops().find(item => String(item.couponId) === claim[1])
  if (!drop) return undefined   // 실제 commercecore 로 전달(실제 쿠폰 받기 포함)
  const who = await member(req)
  if (who.error) return who.error
  const key = `${who.id}:${drop.couponId}`
  if (claimed.has(key)) return ok(claimed.get(key))
  const now = Date.now()
  if (now < Date.parse(drop.opensAt) || now >= Date.parse(drop.endsAt) || drop.remaining <= 0) {
    return fail(409, 'CONFLICT', '지금은 받을 수 없는 쿠폰입니다.')
  }
  const coupon = { id: `mock-${drop.couponId}-${who.id}`, couponId: String(drop.couponId), name: drop.name, fixedDiscount: drop.fixedDiscount,
    status: 'AVAILABLE', claimedAt: new Date(now).toISOString(), expiresAt: new Date(Date.parse(drop.endsAt) + 7 * 86_400_000).toISOString() }
  claimed.set(key, coupon)
  return ok(coupon, 201)
}

// ---------------------------------------------------------------- notification(최소 응답)
const alerts = { broadcast: new Map(), restock: new Map() }   // 회원 -> Map(대상 ID -> 신청 시각)
const dropAlerts = new Set()

const readJson = req => new Promise(resolve => {
  const chunks = []
  req.on('data', chunk => chunks.push(chunk))
  req.on('end', () => { try { resolve(JSON.parse(Buffer.concat(chunks).toString() || '{}')) } catch { resolve({}) } })
})

async function notification(url, req) {
  if (url.pathname === '/health') return ok({})
  const who = await member(req)
  if (who.error) return who.error
  const path = url.pathname, method = req.method
  if (path === '/v1/notifications/unread-count' && method === 'GET') return ok({ unreadCount: 0 })
  if (path === '/v1/notifications' && method === 'GET') return ok({ items: [], nextCursor: null, hasNext: false })
  if (method === 'POST' && (path === '/v1/notifications/read-all' || /^\/v1\/notifications\/[^/]+\/read$/.test(path))) return empty(204)
  if (path === '/v1/coupon-drop-alerts') {
    if (method === 'POST') dropAlerts.add(who.id)
    if (method === 'DELETE') dropAlerts.delete(who.id)
    return ok({ subscribed: dropAlerts.has(who.id) })
  }
  const match = path.match(/^\/v1\/(broadcast|restock)-alerts(?:\/(\d+))?$/)
  if (!match) return notFound()
  const [, kind, target] = match
  const mine = alerts[kind].get(who.id) ?? alerts[kind].set(who.id, new Map()).get(who.id)
  if (method === 'GET' && target) return ok({ subscribed: mine.has(target) })
  if (method === 'GET') {
    return ok({ items: [...mine].map(([targetId, createdAt]) => ({ targetId: Number(targetId), createdAt })), nextCursor: null, hasNext: false })
  }
  if (method === 'POST' && !target) {
    const body = await readJson(req)
    const id = body[kind === 'broadcast' ? 'broadcastId' : 'productId']
    if (!Number.isInteger(id) || id <= 0) return invalid('대상 ID 가 올바르지 않습니다.')
    mine.set(String(id), new Date().toISOString())
    return empty(201)
  }
  if (method === 'DELETE' && target) {
    mine.delete(target)
    return empty(204)
  }
  return notFound()
}

// ---------------------------------------------------------------- 서버
function serve(port, handle, fallbackPort) {
  const server = createServer(async (req, res) => {
    try {
      const reply = await handle(new URL(req.url ?? '/', 'http://127.0.0.1'), req)
      if (reply) {
        if (!reply.body) { res.writeHead(reply.status); res.end(); return }
        res.writeHead(reply.status, { 'content-type': 'application/json', 'cache-control': 'no-store' })
        res.end(JSON.stringify(reply.body))
        return
      }
      const proxied = forward({ host: '127.0.0.1', port: fallbackPort, path: req.url, method: req.method, headers: req.headers }, upstream => {
        res.writeHead(upstream.statusCode ?? 502, upstream.headers)
        upstream.pipe(res)
      })
      proxied.on('error', () => { res.writeHead(502); res.end() })
      req.pipe(proxied)
    } catch (error) {
      console.error(error)
      if (!res.headersSent) res.writeHead(500)
      res.end()
    }
  })
  server.listen(port, '127.0.0.1')
}

serve(Number(required('catalog-port')), catalog)
serve(Number(required('gateway-port')), gateway, corePort)
serve(Number(required('notification-port')), notification)
console.log(`모의 서버: 상품 ${products.length}개 · catalog ${options['catalog-port']} · gateway ${options['gateway-port']} -> ${corePort} · notification ${options['notification-port']}`)
