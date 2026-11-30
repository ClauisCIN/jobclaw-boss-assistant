// Runs in the page's isolated extension world. No CDP, cookies or browser secrets.
export function readPage(mode = 'list') {
  const text = (s, root = document) => root.querySelector(s)?.innerText?.trim() || '';
  const visible = e => {
    if (!e || !e.getClientRects().length || e.getBoundingClientRect().width <= 0 || e.getBoundingClientRect().height <= 0) return false;
    for (let node=e; node instanceof Element; node=node.parentElement) {
      const style=getComputedStyle(node);
      if (style.display==='none' || style.visibility==='hidden' || style.visibility==='collapse' || Number(style.opacity)===0) return false;
    }
    return true;
  };
  const body = document.body?.innerText || '';
  const contactEvidence = root => [...root.querySelectorAll('a,button,span,div')].find(e =>
    visible(e) && !e.closest('.job-sec-text,.job-detail-section,.recommend-job') &&
    (root !== document || !e.closest('.job-card-box,.job-card-wrapper')) &&
    /^(继续沟通|已沟通|已投递|已申请)$/.test(e.innerText?.trim()) &&
    (e.matches('a,button,[role="button"],.job-status,.communicate-status,.job-card-status') || e.children.length === 0)
  )?.innerText.trim() || '';
  if (location.hostname !== 'www.zhipin.com') return {blocked: '请在BOSS页面继续'};
  const challenge = [...document.querySelectorAll('#captcha,.slide-verify,.geetest_panel,.captcha-wrapper,iframe[src*="captcha"],iframe[src*="/verify"]')]
    .find(visible);
  const prompt = [...document.querySelectorAll('h1,h2,p,span,div')].find(e => visible(e) &&
    !e.closest('.job-sec-text,.job-detail-section,.job-card-wrapper,.job-card-box,.recommend-job') &&
    e.children.length === 0 && (e.innerText || '').trim().length < 120 &&
    /请完成安全验证|请完成下方验证|拖动滑块|滑动验证|图形验证|访问过于频繁|操作过于频繁/.test(e.innerText));
  if (challenge || prompt)
    return {blocked: '请在BOSS页面人工完成验证或处理访问频繁提示', verification_required:true,
      detection:challenge ? 'visible_challenge' : 'visible_prompt'};
  const loginButton = [...document.querySelectorAll('a,button,[role="button"]')].some(e =>
    visible(e) && /^登录(?:[\/／]?注册)?$/.test(e.innerText.replace(/\s/g, '')));
  const restricted = /登录(?:后)?查看完整内容|登录(?:后)?查看薪资|登录(?:后)?查看更多/.test(body);
  if (/\/web\/user|\/login/.test(location.pathname) || loginButton || restricted)
    return {blocked: '当前普通Chrome尚未登录BOSS，或内容被登录限制。请在此窗口点击“登录/注册”并完成登录', login_required: true};
  if (mode === 'detail') {
    const description = text('.job-sec-text, .job-detail .text, .job-detail-section .text');
    const title = text('.job-primary .name h1, .job-banner h1, .job-detail-header .job-name, h1');
    // A generic .company-info .name can actually be the job title. Only use
    // company links (the /gongsi/ route), then narrowly scoped company labels.
    let company = '';
    const selectors = ['.sider-company a[href*="/gongsi/"]', '.job-company-info a[href*="/gongsi/"]',
      '.company-info a[href*="/gongsi/"]', '.company-name a[href*="/gongsi/"]', 'a[href*="/gongsi/"]',
      '.sider-company .company-name', '.job-company-info .company-name'];
    for (const selector of selectors) {
      const candidate = [...document.querySelectorAll(selector)].find(e => {
        const value = e.innerText?.trim();
        return visible(e) && value && value !== title && value.length <= 100 &&
          !e.closest('.job-card-box,.job-card-wrapper,.recommend-job');
      });
      if (candidate) {company = candidate.innerText.trim(); break;}
    }
    const salary = text('.job-primary .salary, .job-banner .salary, .job-salary, .salary');
    return {description, detail_complete: !!description, contact_evidence: contactEvidence(document),
      title, company,
      salary: /\d/.test(salary) ? salary : '',
      salary_hidden: !!salary && !/\d/.test(salary),
      location: text('.job-primary .text-city, .job-banner .text-city, .job-location, .job-address'),
      requirements: text('.job-primary .info-primary, .job-banner .info-primary, .job-detail-header')};
  }
  const params = new URL(location.href).searchParams;
  const seen = new Set();
  const jobs = [...document.querySelectorAll('.job-card-wrapper, .job-card-box')].filter(visible).map(c => {
    const href = c.querySelector('a[href*="/job_detail/"]')?.getAttribute('href');
    if (!href) return null;
    const url = new URL(href, location.origin);
    if (url.hostname !== 'www.zhipin.com' || !/^\/job_detail\/[\w~-]+\.html$/.test(url.pathname) || seen.has(url.pathname)) return null;
    seen.add(url.pathname);
    return {url: url.href, title: text('.job-name, .job-title', c), contact_evidence: contactEvidence(c),
      company: text('.company-name, .boss-name', c),
      location: text('.job-area, .job-area-wrapper, .company-location', c),
      salary: text('.salary, .job-salary', c),
      tags: [...c.querySelectorAll('.tag-list li,.tag-list span,.job-tag-list li')].map(e => e.innerText.trim()),
      description: '', detail_complete: false, search_query: params.get('query') || ''};
  }).filter(Boolean);
  return {jobs, query: params.get('query') || '', city_code: params.get('city') || '',
    empty: [...document.querySelectorAll('.job-empty,.search-job-empty,.job-list-empty')].some(visible)};
}

export function nextPage() {
  const next = document.querySelector('.options-pages a.next,.pagination-next,.ui-icon-arrow-right');
  if (next && next.getClientRects().length && !next.className.includes('disabled')) {
    next.click(); return 'next';
  }
  window.scrollTo(0, document.body.scrollHeight);
  return 'scroll';
}

export function readJobStatus(job) {
  if (location.hostname !== 'www.zhipin.com' || location.pathname !== new URL(job.url).pathname)
    return {status:'unknown', reason:'岗位页面尚未加载'};
  const visible = e => !!e.getClientRects().length;
  const body = document.body?.innerText || '';
  if (/请完成安全验证|滑动验证|图形验证|安全检测|登录\/注册/.test(body))
    return {status:'unknown', reason:'需要登录或人工验证，未修改岗位状态'};
  // Only explicit status text, never a substring in requirements or recommendations.
  const closed = [...document.querySelectorAll('h1,h2,p,span,div,a,button')].filter(visible).find(e =>
    !e.closest('.job-sec-text,.recommend-job,.job-card-box,.job-card-wrapper') &&
    /^(?:(?:该|此|本)?(?:职位|岗位)(?:已关闭|已下线|已下架|已停止招聘|已结束招聘|不存在)|停止招聘|已停止招聘|职位已结束)[。！!。]?$/.test(e.innerText?.trim()));
  if (closed) return {status:'closed', reason:closed.innerText.trim()};
  if (body.includes(job.title) && body.includes(job.company) && [...document.querySelectorAll('a,button')]
      .some(e => visible(e) && !e.closest('.job-sec-text,.recommend-job,.job-card-box,.job-card-wrapper') && /^(立即沟通|继续沟通)$/.test(e.innerText.trim()))) {
    const existing = [...document.querySelectorAll('a,button')].some(e => visible(e) &&
      !e.closest('.job-sec-text,.recommend-job,.job-card-box,.job-card-wrapper') && e.innerText.trim()==='继续沟通');
    return {status:'open', reason:'招聘入口可用', contact_evidence:existing ? '继续沟通' : ''};
  }
  return {status:'unknown', reason:'未读到明确招聘状态，保留原岗位'};
}

export function startConversation(job) {
  if (globalThis.__jobclawCancelled) return {error:'已紧急停止，未建立沟通'};
  if (location.pathname !== new URL(job.url).pathname) return {error: '岗位地址不一致'};
  const body = document.body?.innerText || '';
  if (!body.includes(job.title) || !body.includes(job.company)) return {error: '无法核实接收方，请在页面人工核查'};
  const buttons = [...document.querySelectorAll('a,button')].filter(e => e.getClientRects().length);
  if (buttons.some(e => e.innerText.trim() === '继续沟通')) return {error: '已存在沟通记录，禁止重复发送'};
  const button = buttons.find(e => e.innerText.trim() === '立即沟通');
  if (!button) return {error: '未找到立即沟通，需人工核查'};
  button.click();
  return {started: true};
}

// Open the verified editor just as a user would, without typing or sending.
export async function focusChatEditor(job) {
  const verified = () => location.hostname === 'www.zhipin.com' &&
    [...document.querySelectorAll('.chat-conversation .top-info-content,.chat-header,.chat-title,.chat-info,.conversation-header')]
      .some(e => e.getClientRects().length && e.innerText.includes(job.company) && e.innerText.includes(job.title));
  if (!verified()) return {ready:false, reason:'聊天对象尚未核实，未聚焦输入框'};
  let input;
  for (let attempt = 0; attempt < 5; attempt++) {
    if (!verified()) return {ready:false, reason:'聚焦过程中聊天对象发生变化，未继续操作'};
    input = [...document.querySelectorAll('#chat-input,.chat-input textarea,.chat-editor textarea,.edit-area [contenteditable=true]')]
      .find(e => e.getClientRects().length && !e.disabled && !e.readOnly);
    if (input) {
      input.scrollIntoView({block:'nearest'});
      input.focus({preventScroll:true}); input.click();
      if (verified() && input.isConnected && (document.activeElement === input || input.contains(document.activeElement)))
        return {ready:true, focused:true};
    }
    await new Promise(resolve => setTimeout(resolve,100));
  }
  // Focus is helpful for page activation, but is not proof of a recipient or
  // a prerequisite for uploading a file. Do not abort an otherwise valid chat.
  return {ready:verified(), focused:false, reason:input ? '输入框未保持焦点，继续核验图片入口' : '输入框尚未加载，继续核验图片入口'};
}

export async function sendGreeting(job, greeting) {
  const cancelled = () => globalThis.__jobclawCancelled === true;
  if (cancelled()) return {status:'pending_review'};
  const controller = new AbortController(); globalThis.__jobclawAbort = controller;
  const delay = ms => new Promise(resolve => {
    const finish = () => {clearTimeout(timer); controller.signal.removeEventListener('abort',finish); resolve();};
    const timer=setTimeout(finish,ms); controller.signal.addEventListener('abort',finish,{once:true});
    if (controller.signal.aborted) finish();
  });
  let input, button;
  const recipientVerified = () => [...document.querySelectorAll('.chat-conversation .top-info-content,.chat-header,.chat-title,.chat-info,.conversation-header')]
    .filter(e => e.getClientRects().length).some(e => e.innerText.includes(job.company) && e.innerText.includes(job.title));
  for (let n = 0; n < 20; n++) {
    if (cancelled()) return {status:'pending_review'};
    const body = document.body?.innerText || '';
    if (/请完成安全验证|滑动验证|图形验证/.test(body)) return {status: 'pending_review'};
    input = document.querySelector('#chat-input,.chat-input textarea,.chat-editor textarea,.edit-area [contenteditable=true]');
    button = [...document.querySelectorAll('button')].find(e => e.innerText.trim() === '发送' && e.getClientRects().length);
    if (input && button && recipientVerified()) break;
    await delay(500);
  }
  if (!input || !button || !recipientVerified()) return {status: 'pending_review'};
  const outgoing = () => [...document.querySelectorAll('.chat-conversation .message-item.item-myself .message-content .text,.message-item.is-self .text,.message-item.mine .text,.message-item.sent .text,.chat-message.is-self .text')];
  const messageText = el => {
    const copy = el.cloneNode(true);
    copy.querySelectorAll('.message-status').forEach(e => e.remove());
    return copy.textContent.trim();
  };
  // Existing identical text is not evidence of this attempt; never duplicate it.
  if (outgoing().some(e => messageText(e) === greeting)) return {status: 'pending_review'};
  input.scrollIntoView({block:'nearest'});
  input.focus({preventScroll:true}); input.click();
  if (cancelled() || !input.isConnected || !recipientVerified()) return {status:'pending_review'};
  if (input instanceof HTMLTextAreaElement || input instanceof HTMLInputElement) {
    const prototype = input instanceof HTMLTextAreaElement ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
    Object.getOwnPropertyDescriptor(prototype, 'value').set.call(input, greeting);
  } else input.textContent = greeting;
  input.dispatchEvent(new Event('input', {bubbles: true}));
  input.dispatchEvent(new Event('change', {bubbles: true}));
  // Some editors enable Send only after focus/click and an asynchronous render.
  for (let attempt = 0; attempt < 20; attempt++) {
    await delay(250);
    if (cancelled()) return {status:'pending_review'};
    if (!recipientVerified() || !input.isConnected || (input.value ?? input.textContent).trim() !== greeting)
      return {status:'pending_review'};
    button = [...document.querySelectorAll('button')].find(e => e.innerText.trim() === '发送' && e.getClientRects().length);
    if (button && !button.disabled && !button.classList.contains('disabled') && button.getAttribute('aria-disabled') !== 'true') break;
  }
  if (!button || button.disabled || button.classList.contains('disabled') || button.getAttribute('aria-disabled') === 'true')
    return {status:'pending_review'};
  if (cancelled()) return {status:'pending_review'};
  button.click();
  for (let n = 0; n < 20; n++) {
    await delay(500);
    if (cancelled()) return {status:'pending_review'};
    if (!recipientVerified()) return {status: 'pending_review'};
    const evidence = outgoing().find(e => messageText(e) === greeting &&
      !e.closest('.message-item,.chat-message')?.querySelector('.send-fail,.message-error,.sending'));
    if (evidence) return {status: 'submitted', evidence: greeting};
  }
  return {status: 'pending_review'};
}
