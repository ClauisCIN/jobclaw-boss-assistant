// Executed in the site's isolated world. A file selection may immediately upload.
export async function sendResumeImage(job, resume) {
  const cancelled = () => globalThis.__jobclawCancelled === true;
  const stopped = {status:'pending_review',reason:'已紧急停止；已提交的图片可能仍会送达，请人工核对'};
  if (cancelled()) return stopped;
  const controller = new AbortController(); globalThis.__jobclawAbort = controller;
  const delay = ms => new Promise(resolve => {
    const finish = () => {clearTimeout(timer); controller.signal.removeEventListener('abort',finish); resolve();};
    const timer = setTimeout(finish, ms); controller.signal.addEventListener('abort',finish,{once:true});
    if (controller.signal.aborted) finish();
  });
  const verifiedSources = new Map();
  const visible = e => !!e?.getClientRects().length;
  const recipient = () => [...document.querySelectorAll('.chat-conversation .top-info-content,.chat-header,.chat-title,.chat-info,.conversation-header')]
    .filter(visible).some(e => e.innerText.includes(job.company) && e.innerText.includes(job.title));
  const outgoing = () => [...document.querySelectorAll('.chat-conversation .message-item.item-myself .message-content img,.message-item.is-self img,.message-item.mine img,.message-item.sent img,.chat-message.is-self img')];
  const hash = async bytes => [...new Uint8Array(await crypto.subtle.digest('SHA-256', bytes))]
    .map(n => n.toString(16).padStart(2, '0')).join('');
  const imageMatches = async img => {
    if (!img.complete || !img.naturalWidth || !visible(img)) return false;
    if (cancelled()) return false;
    const src=img.currentSrc || img.src;
    if (verifiedSources.has(src)) return verifiedSources.get(src);
    try {
      const response = await fetch(src, {signal: AbortSignal.any([controller.signal,AbortSignal.timeout(4000)])});
      const match=response.ok && await hash(await response.arrayBuffer()) === resume.sha256;
      verifiedSources.set(src,match); return match;
    } catch {verifiedSources.set(src,false); return false;}
  };
  if (location.hostname !== 'www.zhipin.com' || !recipient())
    return {status: 'pending_review', reason: '未核实聊天接收方，未上传图片'};
  const scopedInputs = [...document.querySelectorAll('.chat-conversation .message-controls .btn-sendimg input[type=file]')];
  const inputs = (scopedInputs.length ? scopedInputs : [...document.querySelectorAll('input[type=file]')]).filter(e =>
    !e.disabled && /image|\.jpg|\.jpeg|\.png/i.test(e.accept) &&
    !/application|\.pdf|\.doc/i.test(e.accept) && (visible(e) || visible(e.closest('.btn-sendimg'))));
  if (inputs.length !== 1)
    return {status: 'pending_review', reason: '没有找到唯一的图片上传入口，请打开完整消息页'};
  const bytes = await (await fetch(resume.data_url)).arrayBuffer();
  if (await hash(bytes) !== resume.sha256)
    return {status: 'pending_review', reason: '简历图片校验失败'};
  const previous = new Set(outgoing());
  const previousSources = new Set(outgoing().map(img => img.currentSrc || img.src));
  const previousMessages = new Set(outgoing().map(img => img.closest('.message-item,.chat-message')));
  // The server can recompress an upload or expose only a cross-origin thumbnail.
  // Keep its dimensions for a receipt-based check tied to this upload attempt.
  let originalRatio = null;
  try {
    const bitmap = await createImageBitmap(new Blob([bytes], {type: resume.mime}));
    originalRatio = bitmap.width / bitmap.height; bitmap.close();
  } catch {} // Exact-byte verification remains available when decoding fails.
  const transfer = new DataTransfer();
  transfer.items.add(new File([bytes], resume.name, {type: resume.mime}));
  if (cancelled()) return stopped;
  if (!recipient() || !inputs[0].isConnected)
    return {status:'pending_review', reason:'准备图片时聊天对象或上传入口发生变化，未上传图片'};
  inputs[0].files = transfer.files;
  inputs[0].dispatchEvent(new Event('change', {bubbles: true}));
  let clickedPreview = false;
  for (let attempt = 0; attempt < 30; attempt++) {
    await delay(500);
    if (cancelled()) return stopped;
    if (!recipient() || /请完成安全验证|滑动验证|图形验证/.test(document.body.innerText))
      return {status: 'pending_review', reason: '页面验证或接收方发生变化'};
    const fresh = outgoing().filter(img => !previous.has(img) && !previousSources.has(img.currentSrc || img.src));
    const freshMessages = new Set(fresh.map(img => img.closest('.message-item,.chat-message')));
    if (freshMessages.size > 1)
      return {status:'pending_review', reason:'同时出现多条新图片消息，无法确认哪条对应本次简历，已停止后续发送'};
    for (const img of fresh) {
      const message = img.closest('.message-item,.chat-message');
      if (!message || previousMessages.has(message) || message.querySelector('.send-fail,.message-error,.sending')) continue;
      const receipt = [...message.querySelectorAll('.message-status')].some(status => visible(status) &&
        (['送达','已送达','已读'].includes(status.innerText.trim()) ||
         status.classList.contains('status-delivery') || status.classList.contains('status-read')));
      const sameShape = originalRatio && img.complete && img.naturalWidth > 0 && img.naturalHeight > 0 && visible(img) &&
        Math.abs((img.naturalWidth / img.naturalHeight) / originalRatio - 1) < .03;
      if (fresh.length === 1 && receipt && sameShape && recipient())
        return {status:'image_submitted', resume_evidence:resume.sha256, resume_verification:'new_image_delivery_receipt'};
      if (await imageMatches(img) && recipient() && !cancelled())
        return {status: 'image_submitted', resume_evidence: resume.sha256, resume_verification:'exact_image_bytes'};
    }
    if (!clickedPreview) {
      const dialogs = [...document.querySelectorAll('[role=dialog],.dialog-wrap,.dialog-container')].filter(visible);
      for (const dialog of dialogs) {
        const pictures = [...dialog.querySelectorAll('img')];
        if (!(await Promise.all(pictures.map(imageMatches))).some(Boolean)) continue;
        const buttons = [...dialog.querySelectorAll('button')].filter(e => visible(e) && !e.disabled && e.innerText.trim() === '发送');
        if (cancelled()) return stopped;
        if (buttons.length === 1 && recipient()) {buttons[0].click(); clickedPreview = true; break;}
      }
    }
  }
  return {status: 'pending_review', reason: '未能确认本次简历图片的送达状态或内容，已停止后续招呼语，请核对聊天页'};
}

export function conversationState(job, checkExisting = true) {
  const visible = e => !!e?.getClientRects().length;
  if (location.hostname !== 'www.zhipin.com') return {error: '不在BOSS页面'};
  if (checkExisting && location.pathname === new URL(job.url).pathname) {
    if ([...document.querySelectorAll('a,button')].some(e => visible(e) && e.innerText.trim() === '继续沟通'))
      return {existing: true};
  }
  const headers = [...document.querySelectorAll('.chat-conversation .top-info-content,.chat-header,.chat-title,.chat-info,.conversation-header')].filter(visible);
  const verified = headers.some(e => e.innerText.includes(job.company) && e.innerText.includes(job.title));
  const imageInput = [...document.querySelectorAll('input[type=file]')].some(e =>
    !e.disabled && /image|\.jpg|\.jpeg|\.png/i.test(e.accept) && !/application|\.pdf|\.doc/i.test(e.accept) &&
    (visible(e) || visible(e.closest('.btn-sendimg'))));
  if (verified && imageInput) return {ready: true};
  // Prefer the site's link. The observed general inbox route is a fallback on
  // this job's detail page only; it does not identify or authorize a recipient.
  const link = [...document.querySelectorAll('a[href]')].filter(visible).find(e => {
    const url = new URL(e.href, location.href);
    return url.origin === location.origin && /\/chat(?:\/|$)/.test(url.pathname) && /消息|沟通/.test(e.innerText);
  });
  const inbox = !checkExisting && location.pathname === new URL(job.url).pathname
    ? new URL('/web/geek/chat', location.origin).href : undefined;
  return {chat_url: !imageInput ? (link?.href || inbox) : undefined, reason: !headers.length ? '尚未读到完整聊天页的接收方信息' :
    !verified ? '聊天页显示的公司或岗位与本次目标不一致，未切换到目标会话或名称未能完整识别' :
    '已核实聊天对象，但尚未找到可用的图片上传入口'};
}

// Selecting a candidate only opens a conversation; it never authorizes sending.
// The caller must re-check the target company/job and image control afterwards.
export function selectConversationCandidate(job) {
  const visible = e => !!e?.getClientRects().length;
  const normalize = value => (value || '').normalize('NFKC').replace(/\s+/g, '').trim();
  if (location.hostname !== 'www.zhipin.com' || !/^\/web\/geek\/chat\/?$/.test(location.pathname))
    return {reason: '当前不是完整消息页'};
  const lists = [...document.querySelectorAll('.chat-user .user-list,.chat-content .user-list')].filter(visible);
  const rows = [...new Set(lists.flatMap(list => [...list.querySelectorAll(':scope > li,:scope > ul > li,:scope > div')]))]
    .filter(row => visible(row) && row.querySelectorAll('.last-msg').length <= 1);
  const candidates = rows.filter(row => [...row.querySelectorAll('*')].some(el =>
    !el.children.length && visible(el) && !el.closest('.last-msg,.message-content') &&
    normalize(el.textContent) === normalize(job.company)));
  // Prefer an explicit job link when the list exposes it; otherwise require a
  // unique company candidate and verify the selected job in the right pane.
  const jobPath = new URL(job.url).pathname;
  const exact = candidates.filter(row => [...row.querySelectorAll('a[href]')].some(a => {
    const url = new URL(a.href, location.href);
    return url.origin === location.origin && url.pathname === jobPath;
  }));
  const choices = exact.length ? exact : candidates;
  if (choices.length > 1) return {ambiguous: true, reason: '同一公司有多位联系人，无法唯一定位本岗位会话，请在左侧人工选择对应联系人'};
  if (!choices.length) return {reason: '左侧尚未找到对应公司的联系人，请检查会话列表是否已加载'};
  const label = [...choices[0].querySelectorAll('*')].find(el =>
    !el.children.length && !el.closest('.last-msg') && normalize(el.textContent) === normalize(job.company));
  (label || choices[0]).click();
  return {selected: true};
}

export function checkEmptyOutgoing(job) {
  const visible = e => !!e?.getClientRects().length;
  const verified = location.hostname === 'www.zhipin.com' &&
    [...document.querySelectorAll('.chat-conversation .top-info-content,.chat-header,.chat-title,.chat-info,.conversation-header')]
      .some(e => visible(e) && e.innerText.includes(job.company) && e.innerText.includes(job.title));
  if (!verified) return {empty:false, reason:'尚未核实此岗位会话，不能继续投递'};
  const messages = [...document.querySelectorAll('.chat-conversation .message-item.item-myself,.message-item.is-self,.message-item.mine,.message-item.sent,.chat-message.is-self')];
  if (messages.some(e => e.querySelector('img,.text') || e.textContent.trim()))
    return {empty:false, reason:'此会话已有己方消息或图片，已停止恢复，避免重复发送'};
  return {empty:true};
}

export function inspectChatStructure() {
  if (location.hostname !== 'www.zhipin.com') return {error: '请打开BOSS完整聊天页'};
  const nodes = [...document.querySelectorAll('.user-list,.user-list > *,[class*=chat],[class*=message],input[type=file],textarea,[contenteditable=true]')];
  return {path: location.pathname, nodes: nodes.slice(0, 250).map(e => ({
    tag: e.tagName, id: e.id, classes: String(e.className).slice(0,200),
    parent: String(e.parentElement?.className || '').slice(0,200),
    type: e.getAttribute('type'), accept: e.getAttribute('accept'),
    editable: e.getAttribute('contenteditable'), visible: !!e.getClientRects().length,
    children: [...e.children].slice(0,12).map(c => `${c.tagName}.${String(c.className).slice(0,100)}`)
  }))};
}
