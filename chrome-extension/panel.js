import {orderKeywords, mountKeywordPresets} from './keyword-presets.js';
import {readPage, readJobStatus, nextPage, startConversation, focusChatEditor, sendGreeting} from './page.js';
import {sendResumeImage, conversationState, selectConversationCandidate, checkEmptyOutgoing, inspectChatStructure} from './resume.js';
const $ = id => document.getElementById(id);
const delay = ms => chrome.runtime.sendMessage({type:'jobclaw-wait', ms});
let pairing, running = false, stopped = false, resumeAction, sending = false, lastSnapshot;
let outboxWork = Promise.resolve();
let batchRunning = false, batchStopped = false;
let savedPreferences = '', latestItems = [], minimumScore = 75;
const selectedJobs = new Set();
const conversationChecks = new Map();
let inspectingJobId = null;
let deliveryChatTabId = null, deliveryDetailTabId = null;
let locatedJobs = new Set();
let emergencyStopped = false;
let pausedTabId = null;
const emergencyMessage = '紧急停止已生效：不再执行后续图片确认、招呼语和批次操作。已提交给BOSS的内容可能仍会送达，不能撤回；请核对聊天，勿重复投递。';
const searchNormalize = text => (text || '').normalize('NFKC').replace(/\s+/g,'').toLowerCase();
function showConversationCheck(jobId, message) {
  conversationChecks.set(jobId, message);
  for (const node of document.querySelectorAll('.conversation-check-status'))
    if (node.dataset.jobId === jobId) node.textContent = message;
  $('diagnose-status').textContent = message;
}
function visibleInFilter(item) {
  if (locatedJobs.size) return locatedJobs.has(item.job.id);
  const terms = $('job-search').value.trim().toLowerCase().split(/\s+/).filter(Boolean);
  const haystack = `${item.job.company} ${item.job.title} ${item.job.location} ${item.job.id} ${item.job.url}`.toLowerCase();
  if (!terms.every(term => haystack.includes(term))) return false;
  const filter = $('result-filter').value, archived = !!item.job.metadata.archived;
  if (filter === 'everything') return true;
  if (filter === 'archived' ? !archived : archived) return false;
  if (filter === 'useful') return item.job.metadata.eligibility === 'eligible' || !!item.delivery;
  if (['excluded','pending'].includes(filter)) return item.job.metadata.eligibility === filter || item.delivery === 'pending_review';
  return true;
}
function selectionBlock(item) {
  const {job, match} = item;
  if (item.delivery === 'submitted') return '已投递，不可重复投递';
  if (item.delivery === 'pending_review') return '待核验，禁止重复投递';
  if (item.delivery === 'existing_contact') return 'BOSS已有沟通，不再投递';
  if (item.delivery) return '已有投递记录，不可重复投递';
  if (job.metadata.archived) return '已隐藏';
  if (job.metadata.recruitment_status === 'closed') return '岗位已关闭';
  if (item.scoring) return '评分中';
  if (job.metadata.eligibility !== 'eligible') return job.metadata.eligibility_reason || '未通过筛选';
  if (match?.status !== 'ok' || !match.greeting) return '尚未完成评分和招呼语';
  if (match.score < minimumScore/100) return `未达到 ${minimumScore} 分`;
  if (!job.company || job.company === job.title || /登录(?:后)?查看完整内容/.test(job.description || '')) return '岗位资料待核实';
  const cities = [...$('cities').selectedOptions].map(o => o.textContent);
  if (!cities.some(city => job.location.startsWith(city))) return '不在已选城市内';
  return '';
}
function updateSelection() {
  const allowed = new Set(latestItems.filter(i => visibleInFilter(i) && !selectionBlock(i)).map(i => i.job.id));
  for (const id of selectedJobs) if (!allowed.has(id)) selectedJobs.delete(id);
  const busy = running || sending || batchRunning || emergencyStopped;
  $('check-status').disabled = busy;
  $('job-search').disabled = $('locate-chat').disabled = $('clear-job-search').disabled = busy;
  $('selection-count').textContent = `已选 ${selectedJobs.size} 个 · 当前列表可选 ${allowed.size} 个`;
  $('auto-send').textContent = `投递已选 ${selectedJobs.size} 个岗位：先简历图片，后招呼语`;
  $('auto-send').disabled = busy || !selectedJobs.size;
  $('select-all').disabled = busy || !allowed.size;
  $('clear-selection').disabled = busy || !selectedJobs.size;
  $('result-filter').disabled = busy;
  for (const button of document.querySelectorAll('.inspect-conversation')) {
    button.disabled = busy;
    button.textContent = button.dataset.jobId === inspectingJobId ? '正在定位，请稍候…' : '定位并检查此会话（不发送）';
  }
  for (const button of document.querySelectorAll('.recover-delivery')) button.disabled = busy;
  for (const box of document.querySelectorAll('.job-select')) {
    box.checked = selectedJobs.has(box.dataset.jobId);
    box.disabled = busy || !allowed.has(box.dataset.jobId);
  }
}
function serializedOutbox(fn) {const next = outboxWork.then(fn); outboxWork = next.catch(() => {}); return next;}
const cityNames = Object.fromEntries([...$('cities').options].map(o => [o.value, o.textContent]));
function addCityOption(code, name) {
  let option = [...$('cities').options].find(o => o.value === code);
  if (option) return option;
  option = new Option(name, code);
  $('cities').append(option);
  appendCityCheckbox(option);
  return option;
}
function appendCityCheckbox(option) {
  const label = document.createElement('label'), box = document.createElement('input');
  box.type = 'checkbox'; box.value = option.value; box.checked = option.selected;
  box.addEventListener('change', () => {
    option.selected = box.checked;
    $('settings-status').textContent = '条件已修改，尚未保存。';
    renderCitySearch();
  });
  label.append(box, document.createTextNode(option.textContent)); $('city-checkboxes').append(label);
}
for (const option of $('cities').options) appendCityCheckbox(option);
function renderCitySearch() {
  const query = $('city-search').value.trim().replace(/市$/, '').toLowerCase();
  $('city-search-results').replaceChildren();
  if (!query) {
    $('city-search-status').textContent = '输入城市名后，点击结果添加。添加后点击“保存条件”。';
    return;
  }
  const matches = Object.entries(cityNames).filter(([, name]) => name.toLowerCase().includes(query));
  $('city-search-status').textContent = matches.length ? `找到 ${matches.length} 个城市` : '未找到城市，请输入完整中文城市名。';
  for (const [code, name] of matches) {
    const selected = [...$('cities').selectedOptions].some(o => o.value === code);
    const button = document.createElement('button');
    button.type = 'button'; button.className = 'secondary';
    button.textContent = selected ? `${name}（已选择）` : `添加 ${name}`;
    button.disabled = selected;
    button.addEventListener('click', () => {
      addCityOption(code, name).selected = true;
      const box = [...$('city-checkboxes').querySelectorAll('input')].find(e => e.value === code);
      box.checked = true;
      $('settings-status').textContent = `已添加 ${name}，点击“保存条件”保存。`;
      renderCitySearch();
    });
    $('city-search-results').append(button);
  }
}
$('city-search').addEventListener('input', renderCitySearch);
const syncKeywords = mountKeywordPresets($('keyword-presets'), $('queries'), $('settings-status'));
function readPreferences() {
  return {minimum_daily_salary: Number($('salary-floor').value), minimum_score: Number($('score-floor').value),
    limit: Number($('limit').value), cities: [...$('cities').selectedOptions].map(o => o.value),
    queries: orderKeywords($('queries').value.split('\n'))};
}
function applyPreferences(data) {
  Object.assign(cityNames, data.city_catalog || {});
  for (const code of data.cities) {
    if (!cityNames[code]) throw new Error('城市列表缺少已保存的城市，请更新本地服务。');
    addCityOption(code, cityNames[code]);
  }
  $('salary-floor').value = data.minimum_daily_salary; $('score-floor').value = data.minimum_score;
  $('limit').value = data.limit; $('queries').value = orderKeywords(data.queries).join('\n'); syncKeywords();
  for (const option of $('cities').options) option.selected = data.cities.includes(option.value);
  for (const box of $('city-checkboxes').querySelectorAll('input')) box.checked = data.cities.includes(box.value);
  renderCitySearch();
  minimumScore = data.minimum_score; savedPreferences = JSON.stringify(readPreferences());
  $('policy-summary').textContent = `仅实习 · 日薪下限 ≥ ${data.minimum_daily_salary} 元 · 投递评分 ≥ ${minimumScore} 分`;
}
async function savePreferences() {
  const data = readPreferences();
  if (!Number.isInteger(data.limit) || data.limit < 1 || data.limit > 100)
    throw new Error('每个关键词/城市读取条数须为1至100的整数');
  if (!data.queries.length || data.queries.length > 10) throw new Error('请选择1至10个关键词');
  if (JSON.stringify(data) === savedPreferences) return;
  const result = await api('/settings', data);
  applyPreferences(result.settings);
  $('settings-status').textContent = `已保存，现有岗位已重新筛选；${result.queued} 个岗位加入评分。`;
  lastSnapshot = null;
}
const progress = message => {
  if (emergencyStopped) message = emergencyMessage;
  $('progress').textContent = message;
  if (batchRunning) $('auto-progress').textContent = message;
};

async function api(path, body) {
  if (!pairing) throw new Error('请先选择连接文件');
  let response;
  try {response = await fetch(pairing.endpoint + path, {method: body ? 'POST' : 'GET',
    headers: {Authorization: 'Bearer ' + pairing.token, 'Content-Type': 'application/json'},
    ...(body ? {body: JSON.stringify(body)} : {}), signal: AbortSignal.timeout(15000)});
  } catch {
    const message = '无法连接本地评分服务。请双击项目中的“启动岗位助手.cmd”，服务启动后会自动重连，无需重选连接文件。';
    $('connection').textContent = message;
    throw new Error(message);
  }
  const result = await response.json();
  if (!response.ok) throw new Error(result.error || '本地服务请求失败');
  $('connection').textContent = '已连接本地服务';
  return result;
}
async function runScript(tabId, func, args = []) {
  if ((sending || running || batchRunning) && (await chrome.storage.session.get('emergencyStopped')).emergencyStopped)
    throw new Error('紧急停止已生效，操作已中断');
  const result = await chrome.scripting.executeScript({target: {tabId}, func, args});
  if (!result.length) throw new Error('无法读取页面');
  return result[0].result;
}
async function activateJobTab(tabId) {
  const tab = await chrome.tabs.update(tabId, {active:true});
  await chrome.windows.update(tab.windowId, {focused:true});
}
const isChatTab = tab => {
  try {const url = new URL(tab.url); return url.origin === 'https://www.zhipin.com' && /^\/web\/geek\/chat\/?$/.test(url.pathname);} catch {return false;}
};
async function chooseChatTab(createUrl) {
  const tabs = (await chrome.tabs.query({url:'https://www.zhipin.com/*'})).filter(isChatTab);
  // Select one browser surface; company + job are still verified in its DOM
  // before any upload. Never broadcast clicks or sends to every BOSS tab.
  let tab = tabs.find(t => t.id === deliveryChatTabId);
  if (!tab) tab = tabs.sort((a,b) => Number(b.active)-Number(a.active) || (b.lastAccessed||0)-(a.lastAccessed||0))[0];
  const reused = !!tab;
  if (!tab && createUrl) tab = await openJobTab(createUrl);
  if (!tab) throw new Error('未找到BOSS完整消息页。请先在BOSS顶部点击“消息”，再回来检查');
  deliveryChatTabId = tab.id;
  await activateJobTab(tab.id);
  // Load contacts created after an already-open inbox's last refresh.
  if (createUrl && reused) {await chrome.tabs.reload(tab.id); await delay(2000);}
  return tab.id;
}
async function openDeliveryJob(url) {
  if (deliveryDetailTabId !== null) {
    const tab = await chrome.tabs.get(deliveryDetailTabId).catch(() => null);
    // Reuse only a detail tab created by this panel, never a user's inbox.
    if (tab?.url?.startsWith('https://www.zhipin.com/job_detail/'))
      return chrome.tabs.update(tab.id, {url, active:true});
  }
  const tab = await openJobTab(url); deliveryDetailTabId = tab.id; return tab;
}
async function openJobTab(url) {
  const target = new URL(url);
  if (target.origin !== 'https://www.zhipin.com') throw new Error('仅支持BOSS页面');
  const tab = await chrome.tabs.create({url: 'about:blank', active: true});
  await delay(300);
  await chrome.tabs.update(tab.id, {url: target.href});
  return tab;
}
function checkStop() {if (stopped) throw new Error('已停止；已读取的岗位保留在报告中');}
async function pause(message, tabId) {
  pausedTabId = tabId;
  $('open-paused').hidden = !tabId;
  progress(message + '。处理好后回到此面板点击“已处理，继续”。');
  $('resume').hidden = false;
  await new Promise(resolve => {resumeAction = resolve;});
  resumeAction = null; pausedTabId=null; $('resume').hidden = $('open-paused').hidden = true;
  checkStop();
}
async function readReady(tabId, mode, expected) {
  for (;;) {
    for (let attempt = 0; attempt < 20; attempt++) {
      checkStop();
      let data;
      try {data = await runScript(tabId, readPage, [mode]);} catch {
        await chrome.tabs.get(tabId);
        if (attempt === 19) {await pause('无法读取此标签页，请在该页恢复BOSS结果',tabId); break;}
        await delay(500); continue;
      }
      if (data.blocked) {
        // Recheck after a short settling period: completed widgets can linger
        // briefly during SPA navigation. Do not navigate or submit anything.
        await delay(1500); checkStop();
        data=await runScript(tabId,readPage,[mode]);
        if (data.blocked) {await pause(data.blocked,tabId); break;}
      }
      if (mode === 'detail' && (data.description || data.contact_evidence)) return data;
      if (mode === 'list' && (data.jobs?.length || data.empty)) {
        if (expected && (data.query !== expected.query || data.city_code !== expected.code)) {
          await pause('页面搜索条件与任务不一致，请确认关键词和城市',tabId); break;
        }
        return data;
      }
      if (attempt === 19) {
        if (mode === 'detail') return data; // Preserve partial listing, exclude from sending.
        await pause('未读到岗位，请检查BOSS页面、登录状态和搜索结果',tabId); break;
      }
      await delay(500);
    }
  }
}
async function submit(job) {
  return serializedOutbox(async () => {
  const saved = await chrome.storage.local.get('outbox');
  const jobs = [...(saved.outbox || []).filter(x => x.url !== job.url), job];
  await chrome.storage.local.set({outbox: jobs});
  await drainOutbox();
  });
}
function flushOutbox() {return serializedOutbox(drainOutbox);}
async function drainOutbox() {
  let {outbox = []} = await chrome.storage.local.get('outbox');
  while (outbox.length) {
    const batch = outbox.slice(0, 50);
    await api('/jobs', {jobs: batch});
    outbox = outbox.slice(batch.length);
    await chrome.storage.local.set({outbox});
  }
}
async function collect(tabId, limit, expected, stats) {
  const seen = new Set();
  let repeats = 0, collected = 0;
  for (let page = 0; page < 50 && collected < limit; page++) {
    const data = await readReady(tabId, 'list', expected);
    let added = 0;
    for (const row of data.jobs || []) {
      checkStop();
      const key = new URL(row.url).pathname;
      if (seen.has(key)) continue;
      seen.add(key); added++;
      stats.scanned++;
      const jobId = 'boss:' + key.split('/').pop().replace(/\.html$/, '');
      if (stats.contactedIds.has(jobId)) {
        stats.contacted++; stats.known.add(key); continue;
      }
      // Check visible contact evidence even on a previously collected card.
      if (row.contact_evidence) {
        if (row.company && row.title) await submit(row);
        else if (stats.reportIds.has(jobId)) await api('/contacted', {job_id:jobId, evidence:row.contact_evidence});
        stats.contacted++; stats.contactedIds.add(jobId); stats.known.add(key); continue;
      }
      if (stats.known.has(key) || stats.visited.has(key)) {
        stats.skipped++;
        progress(`已扫描 ${stats.scanned} 条，跳过已采集 ${stats.skipped} 条，继续查找新岗位…`);
        continue;
      }
      stats.visited.add(key);
      const previouslySaved = stats.reportIds.has(jobId);
      row.search_city = expected?.city || cityNames[data.city_code] || '';
      progress(`${previouslySaved ? "正在复查历史岗位" : `正在检查第 ${collected+1}/${limit} 条新岗位`}：${row.title}（已排除 ${stats.contacted} 条已有沟通岗位）`);
      if (row.company && row.title) await submit(row); // Save list data before opening details.
      await collectionRest(3);
      const detailTab = await openJobTab(row.url);
      try {
        const detail = await readReady(detailTab.id, 'detail');
        if (detail.contact_evidence) {
          row.contact_evidence = detail.contact_evidence;
          row.company = detail.company || row.company;
          if (row.title && row.company) await submit(row);
          stats.contacted++; stats.contactedIds.add(jobId); stats.known.add(key);
          continue; // Old contacts do not consume the requested new-job count.
        }
        for (const key of ['title', 'company', 'salary', 'location', 'description', 'requirements'])
          if (detail[key]) row[key] = detail[key];
        row.detail_complete = !!detail.description && !!row.company && row.company !== row.title && !/[.…]{2,}/.test(row.company);
        if (row.company === row.title) row.company = '';
        if (detail.salary_hidden && !/\d/.test(row.salary || '')) row.salary = '登录后查看薪资';
        if (row.title && row.company) {
          await submit(row);
          stats.reportIds.add(jobId);
          if (previouslySaved) stats.revisited++;
          else collected++;
        }
        else progress(`岗位资料不完整，已跳过：${row.title || row.url}`);
      } finally {
        // Only close the detail tab created by this task, never the user's search tab.
        if (!stopped) await chrome.tabs.remove(detailTab.id).catch(() => {});
      }
      if (collected >= limit) break;
      await delay(1000);
    }
    if (collected >= limit || data.empty) break;
    if (!added && ++repeats >= 2) {stats.stalled++; break;}
    if (added) repeats = 0;
    if (page === 49) {stats.capped++; break;}
    await collectionRest(5);
    await runScript(tabId, nextPage);
    await delay(2000);
  }
  return collected;
}
async function collectionRest(seconds) {
  for (let left=seconds; left>0; left--) {
    checkStop(); progress(`采集间隔：${left}秒后继续，避免连续打开页面。`);
    await delay(1000);
  }
  checkStop();
}
async function execute(current) {
  if (running || sending || batchRunning) return;
  running = true; stopped = false;
  $('conditions').disabled = true;
  $('search').disabled = $('current').disabled = true; $('stop').disabled = false;
  try {
    await api('/health'); await savePreferences(); await flushOutbox();
    const limit = Number($('limit').value);
    if (!Number.isInteger(limit) || limit < 1 || limit > 100) throw new Error('每组读取条数须为1至100');
    const snapshot = await api('/results');
    const stats = {scanned:0, skipped:0, contacted:0, stalled:0, capped:0, revisited:0, visited:new Set(),
      contactedIds:new Set([...(snapshot.excluded_job_ids || []), ...snapshot.items.filter(i=>i.delivery).map(i=>i.job.id)]),
      reportIds:new Set(snapshot.items.map(i=>i.job.id)), known:new Set(snapshot.items.filter(i =>
      i.delivery || i.job.metadata.archived || (i.job.metadata.detail_complete && i.job.salary?.minimum != null &&
      i.job.company && i.job.company !== i.job.title && !/登录(?:后)?查看完整内容/.test(i.job.description || '')))
      .map(i => new URL(i.job.url).pathname))};
    let total = 0;
    if (current) {
      const tabs = await chrome.tabs.query({url: 'https://www.zhipin.com/*'});
      const results = tabs.filter(t => /^\/web\/geek\/jobs?$/.test(new URL(t.url).pathname));
      if (results.length !== 1) throw new Error('请只保留一个BOSS搜索结果标签页，再点击读取');
      total += await collect(results[0].id, limit, undefined, stats);
    } else {
      const queries = orderKeywords($('queries').value.split('\n'));
      const cities = [...$('cities').selectedOptions];
      if (!queries.length || !cities.length) throw new Error('请填写关键词并选择城市');
      if (queries.length > 10) throw new Error('一次最多10个关键词');
      for (const query of queries) for (const city of cities) {
        checkStop();
        const url = new URL('https://www.zhipin.com/web/geek/jobs');
        url.searchParams.set('query', query); url.searchParams.set('city', city.value);
        const tab = await openJobTab(url.href);
        total += await collect(tab.id, limit, {query, code: city.value, city: city.textContent}, stats);
      }
    }
    progress(`采集完成，共读取 ${total} 条新增岗位，复查 ${stats.revisited} 条旧岗位，排除 ${stats.contacted} 条已投递／已有沟通／待核验岗位，跳过 ${stats.skipped} 条历史岗位。` +
      (stats.stalled ? `${stats.stalled} 组结果连续两次未加载出不同岗位，已停止该组；这不代表平台没有更多岗位。` : '') +
      (stats.capped ? `${stats.capped} 组已达到50页扫描上限，可在BOSS页面继续翻页后使用“读取已打开的结果页”。` : '') +
      '只有符合筛选条件的岗位才会评分。没有自动发送消息。');
    await refresh();
  } catch (error) {progress(error.message);} finally {
    running = false; $('search').disabled = $('current').disabled = false; $('stop').disabled = true;
    $('conditions').disabled = false;
    $('resume').hidden = $('open-paused').hidden = true; pausedTabId=null;
    await refresh().catch(() => {}); updateSelection();
  }
}
function element(tag, text, className) {
  const el = document.createElement(tag); el.textContent = text;
  if (className) el.className = className;
  return el;
}
async function send(item, automatic = false, recovering = false) {
  if (emergencyStopped || sending || running || (!automatic && batchRunning)) return;
  const {job, match} = item;
  if (!automatic && !window.confirm(`接收方：${job.company}\n岗位：${job.title}\n${job.url}\n\n${recovering ? '仅用于人工核对后确认此会话尚无简历图片和招呼语的情况。将在已打开的原会话继续，不重新发起沟通。\n' : ''}发送顺序：先发送已配置的简历图片，确认成功后再发送以下招呼语。\n\n最终文本：${match.greeting}\n\n${recovering ? '我已检查完整聊天记录，确认图片和招呼语都没发出，继续投递？' : 'BOSS点击“立即沟通”可能先发送平台默认招呼语。确认投递此岗位？'}`)) return;
  sending = true;
  updateSelection();
  let reservation;
  let imageResult = {};
  let ownsDelivery = false;
  let deliveryStage = 'opening_job';
  try {
    const lock = await chrome.runtime.sendMessage({type:'delivery-acquire'});
    if (!lock?.ok) throw new Error(lock?.error || '无法启动投递，请重新加载扩展');
    ownsDelivery = true;
    let chatTabId;
    if (recovering) {
      chatTabId = await chooseChatTab();
    } else {
    const tab = await openDeliveryJob(job.url);
    await activateJobTab(tab.id);
    await delay(2000);
    let jobState;
    for (let attempt=0; attempt<8; attempt++) {
      jobState = await runScript(tab.id, readJobStatus, [job]).catch(() => ({status:'unknown'}));
      if (jobState.status !== 'unknown' || /登录|验证/.test(jobState.reason || '')) break;
      await delay(500);
    }
    await api('/job-status', {job_id:job.id, ...jobState});
    if (jobState.status === 'closed') {progress(`${job.company} · ${job.title}：岗位已关闭，已自动隐藏。`); return 'skipped';}
    if (jobState.status !== 'open') throw new Error(jobState.reason || '岗位状态未能核实，未发起沟通');
    const initial = await runScript(tab.id, conversationState, [job]);
    if (initial.existing) {
      await api('/contacted', {job_id:job.id, evidence:'继续沟通'});
      progress('此岗位已有沟通，已记录并隐藏，后续采集和投递将自动排除。'); return 'skipped';
    }
    reservation = await api('/reserve', {job_id: job.id, greeting: match.greeting, include_resume: true});
    const before = new Set((await chrome.tabs.query({url: 'https://www.zhipin.com/*'})).map(t => t.id));
    deliveryStage = 'starting_conversation';
    const start = await runScript(tab.id, startConversation, [job]);
    if (start.error) throw new Error(start.error);
    await delay(2500);
    const opened = (await chrome.tabs.query({url: 'https://www.zhipin.com/*'}))
      .filter(t => !before.has(t.id) && t.openerTabId === tab.id && isChatTab(t));
    if (opened.length > 1) throw new Error('打开了多个聊天页面，需要人工核对');
    chatTabId = opened[0]?.id || tab.id;
    }
    await activateJobTab(chatTabId);
    deliveryStage = 'locating_conversation';
    { // Single and batch delivery share the same image-first path.
      let state = await runScript(chatTabId, conversationState, [job, false]);
      if (!state.ready && state.chat_url) {
        chatTabId = await chooseChatTab(state.chat_url);
        await delay(2500);
      }
      if (isChatTab(await chrome.tabs.get(chatTabId))) deliveryChatTabId = chatTabId;
      // A general Messages link can open the last conversation, not this job.
      // Wait for the exact target and image control before providing the file.
      let candidateSelected = false, selectionReason = '';
      for (let attempt = 0; attempt < 20; attempt++) {
        state = await runScript(chatTabId, conversationState, [job, false]);
        if (state.ready) break;
        if (automatic && batchStopped) throw new Error('已停止，未上传简历图片');
        if (!candidateSelected || attempt === 6 || attempt === 12) {
          const candidate = await runScript(chatTabId, selectConversationCandidate, [job]);
          candidateSelected = !!candidate.selected;
          selectionReason = candidate.reason || '';
          if (candidate.ambiguous) {state.reason = selectionReason; break;}
        }
        progress(`正在核实聊天对象：${job.company} · ${job.title}（${attempt + 1}/20）`);
        await delay(500);
      }
      if (!state.ready) {
        if (reservation) await api('/delivery', {reservation: reservation.reservation, status: 'pending_review', failure_stage:deliveryStage});
        reservation = null;
        progress(`自动投递已暂停：${job.company} · ${job.title}。${selectionReason || state.reason || '未能核实聊天对象'}。未上传简历图片或发送自定义招呼语；请核对保留的BOSS聊天页。`);
        return 'pending_review';
      }
      await activateJobTab(chatTabId);
      if (recovering) {
        const check = await runScript(chatTabId, checkEmptyOutgoing, [job]);
        if (!check.empty) throw new Error(check.reason);
        reservation = await api('/resume-delivery', {job_id:job.id, greeting:match.greeting, include_resume:true, review:'both_missing'});
        const recheck = await runScript(chatTabId, checkEmptyOutgoing, [job]);
        if (!recheck.empty) throw new Error(recheck.reason);
      }
      deliveryStage = 'preparing_editor';
      progress(`正在激活聊天输入框：${job.company} · ${job.title}`);
      const editor = await runScript(chatTabId, focusChatEditor, [job]);
      if (!editor.ready) throw new Error(editor.reason || '聊天输入框尚未就绪，未上传图片');
      deliveryStage = 'verifying_image';
      progress(`正在发送并核验简历图片：${job.company} · ${job.title}`);
      imageResult = await runScript(chatTabId, sendResumeImage, [job, reservation.resume]);
      if (imageResult.status !== 'image_submitted') {
        await api('/delivery', {reservation: reservation.reservation, status: 'pending_review', failure_stage:deliveryStage});
        reservation = null;
        progress(`${job.company} · ${job.title}：${imageResult.reason}；自动投递已暂停。`);
        return 'pending_review';
      }
    }
    await activateJobTab(chatTabId);
    deliveryStage = 'sending_greeting';
    progress(`图片已核验，正在发送招呼语：${job.company} · ${job.title}`);
    const delivery = await runScript(chatTabId, sendGreeting, [job, reservation.greeting]);
    if (delivery.status !== 'submitted') delivery.failure_stage = deliveryStage;
    delivery.resume_evidence = imageResult.resume_evidence;
    delivery.resume_verification = imageResult.resume_verification;
    const result = await api('/delivery', {reservation: reservation.reservation, ...delivery});
    reservation = null;
    progress(result.status === 'submitted' ? '已验证发送的消息。' : '发送结果待核验，已阻止自动重发；请检查保留的聊天页。');
    return result.status;
  } catch (error) {
    if (reservation) await api('/delivery', {reservation: reservation.reservation, status: 'pending_review', failure_stage:deliveryStage,
      resume_evidence:imageResult.resume_evidence, resume_verification:imageResult.resume_verification}).catch(() => {});
    const message = `${job.company} · ${job.title}：${error.message}。若已开始操作，发送记录保持待核验，不自动重发。`;
    showConversationCheck(job.id, message); progress(message);
    return 'pending_review';
  } finally {
    if (ownsDelivery) await chrome.runtime.sendMessage({type:'delivery-release'}).catch(() => {});
    sending = false; await refresh().catch(() => {});
  }
}
async function inspectJobConversation(job) {
  if (running || sending || batchRunning) {
    showConversationCheck(job.id, '其他任务正在执行，请等任务结束后再检查。'); return;
  }
  sending = true; inspectingJobId = job.id; updateSelection();
  showConversationCheck(job.id, '正在查找BOSS消息页…只定位检查，不发送。');
  try {
    const tabId = await chooseChatTab();
    let selected = false, reason = '';
    for (let attempt = 0; attempt < 20; attempt++) {
      const state = await runScript(tabId, conversationState, [job, false]);
      if (state.ready) {
        const editor = await runScript(tabId, focusChatEditor, [job]);
        if (!editor.ready) throw new Error(editor.reason || '聚焦时聊天对象发生变化');
        const message = `检查通过：${job.company} · ${job.title}，已定位会话和图片入口。${editor.focused ? '输入框焦点已就绪。' : '输入框未保持焦点，新版会继续核验图片入口，不因此中断。'}未上传图片或发送消息；待核验记录未更改。`;
        showConversationCheck(job.id, message); progress(message); return;
      }
      reason = state.reason;
      if (!selected) {
        const candidate = await runScript(tabId, selectConversationCandidate, [job]);
        selected = !!candidate.selected;
        reason = candidate.reason || reason;
        if (candidate.ambiguous) break;
      }
      showConversationCheck(job.id, `正在定位并核对：${job.company} · ${job.title}（${attempt + 1}/20，不发送）`);
      await delay(500);
    }
    throw new Error(reason || '尚未核实目标会话');
  } catch (error) {
    const message = `检查未通过：${job.company} · ${job.title}。${error.message}。未上传图片或发送消息。`;
    showConversationCheck(job.id, message); progress(message);
  } finally {sending = false; inspectingJobId = null; updateSelection(); await refresh().catch(() => {});}
}
async function automaticDelivery() {
  if (emergencyStopped || batchRunning || running || sending) return;
  if (!selectedJobs.size) {progress('请先在第3部分勾选要投递的岗位，或点击全选可投递岗位。'); return;}
  const requested = new Set(selectedJobs);
  batchRunning = true; batchStopped = false;
  $('conditions').disabled = true;
  $('auto-send').disabled = true; $('stop-send').disabled = false;
  $('search').disabled = $('current').disabled = true;
  let sent = 0, skipped = 0;
  updateSelection();
  try {
    await savePreferences();
    const health = await api('/health');
    if (!health.resume_first) throw new Error('请重启本地评分服务后使用简历图片投递');
    await api('/resume');
    const data = await api('/results');
    const queue = data.items.filter(item => requested.has(item.job.id) && !selectionBlock(item))
      .sort((a,b) => b.match.score - a.match.score);
    if (!queue.length) {progress('当前没有可投递的新岗位：请检查所选城市、最低评分，以及岗位是否已发送、待核验或被隐藏。'); return;}
    for (const item of queue) {
      if (batchStopped) break;
      progress(`自动投递：${item.job.company} · ${item.job.title}，先简历图片，后招呼语。`);
      const result = await send(item, true);
      selectedJobs.delete(item.job.id);
      if (result === 'submitted') sent++;
      else if (result === 'skipped') skipped++;
      else return;
      if (!batchStopped) await delay(1500);
    }
    progress(`${batchStopped ? '已停止' : '本批投递结束'}：完成 ${sent} 个，跳过已有沟通 ${skipped} 个。新评分结果可下次启动投递。`);
  } catch (error) {progress(error.message);}
  finally {
    batchRunning = false; $('auto-send').disabled = false; $('stop-send').disabled = true;
    $('conditions').disabled = false;
    $('search').disabled = $('current').disabled = false;
    await refresh().catch(() => {});
  }
}
async function refreshJobStatuses() {
  if (running || sending || batchRunning) {progress('请等待当前任务结束后检查岗位状态'); return;}
  running = true; stopped = false; updateSelection();
  $('stop').disabled = false;
  let tab, closed = 0, unknown = 0, contacted = 0;
  try {
    await flushOutbox();
    const snapshot = await api('/results');
    const jobs = snapshot.items.filter(i => !i.job.metadata.archived && !i.delivery).map(i => i.job);
    for (let index=0; index<jobs.length; index++) {
      checkStop();
      const job = jobs[index];
      progress(`检查岗位状态 ${index+1}/${jobs.length}：${job.company} · ${job.title}`);
      if (!tab) tab = await openJobTab(job.url);
      else await chrome.tabs.update(tab.id, {url:job.url, active:true});
      let state;
      for (let attempt=0; attempt<8; attempt++) {
        await delay(500); checkStop();
        state = await runScript(tab.id, readJobStatus, [job]).catch(() => ({status:'unknown'}));
        if (state.status !== 'unknown' || /登录|验证/.test(state.reason || '')) break;
      }
      await api('/job-status', {job_id:job.id, ...state});
      if (state.status==='closed') closed++;
      if (state.contact_evidence) contacted++;
      if (state.status==='unknown') unknown++;
      if (/登录|验证/.test(state.reason || '')) throw new Error(state.reason);
    }
    progress(`岗位状态检查完成：已隐藏 ${closed} 个关闭岗位、${contacted} 个已有沟通岗位，${unknown} 个状态不明的岗位保留。`);
  } catch(error) {progress(error.message);}
  finally {
    running=false; $('stop').disabled=true;
    // Keep the final page available for inspection, including login/verification.
    await refresh().catch(() => {}); updateSelection();
  }
}
async function refresh() {
  const data = await api('/results');
  latestItems = data.items;
  updateSelection();
  const signature = JSON.stringify([data, running, sending, batchRunning, $('result-filter').value, minimumScore, $('job-search').value, [...locatedJobs]]);
  if (signature === lastSnapshot) return;
  lastSnapshot = signature;
  const count = state => data.items.filter(item => item.job.metadata.eligibility === state).length;
  const scored = data.items.filter(item => item.match?.status === 'ok').length;
  const failed = data.items.filter(item => item.match?.status === 'failed').length;
  $('summary').textContent = `${data.items.length} 个岗位 · ${count('eligible')} 个符合条件 · ${count('excluded')} 个已排除 · ${count('pending')} 个待确认 · ${scored} 个已评分 · ${data.pending} 个评分中` + (failed ? ` · ${failed} 个评分失败` : '') + (data.legacy_history ? ' · 存在旧历史，请核对已有沟通' : '');
  $('report-path').textContent = '报告目录：' + data.report_path;
  const fragment = document.createDocumentFragment();
  data.items.sort((a,b) => ((b.match?.score ?? -1) - (a.match?.score ?? -1)) ||
    (new Date(b.job.scraped_at).getTime() - new Date(a.job.scraped_at).getTime()));
  for (const item of data.items) {
    const {job, match} = item;
    const archived = !!job.metadata.archived;
    if (!visibleInFilter(item)) continue;
    const article = element('article', '');
    if (locatedJobs.has(job.id)) {article.classList.add('job-located'); article.tabIndex = -1;}
    if (job.metadata.recruitment_status === 'closed') article.append(element('strong', '岗位已关闭 · 已自动隐藏'));
    article.dataset.jobId = job.id;
    if (item.delivery) article.classList.add(item.delivery === 'submitted' ? 'job-delivered' : 'job-review');
    const block = selectionBlock(item);
    const selector = element('label', '', 'job-select-label'), checkbox = document.createElement('input');
    checkbox.type = 'checkbox'; checkbox.className = 'job-select'; checkbox.dataset.jobId = job.id;
    checkbox.setAttribute('aria-label', `选择投递：${job.company} ${job.title}`);
    checkbox.checked = selectedJobs.has(job.id); checkbox.disabled = !!block || running || sending || batchRunning;
    checkbox.addEventListener('change', () => {if (checkbox.checked) selectedJobs.add(job.id); else selectedJobs.delete(job.id); updateSelection();});
    selector.append(checkbox, document.createTextNode(block || '选择投递此岗位')); article.append(selector);
    if (item.delivery) article.append(element('p', item.delivery === 'submitted' ? '✓ 已投递 · 不可重复投递' : item.delivery === 'pending_review' ? '⚠ 待核验 · 禁止重复投递' : item.delivery === 'existing_contact' ? 'BOSS已有沟通 · 已自动排除' : '已有投递记录 · 不可重复投递', 'delivery-badge'));
    const companyValid = job.company && job.company !== job.title;
    article.append(element('h3', `${job.title} · ${companyValid ? job.company : '公司待核实'}`));
    article.append(element('p', `${job.location || '城市待确认'} ｜ ${/\d/.test(job.salary?.raw || '') ? job.salary.raw : '薪资未公开或需登录'}`));
    const link = element('a', '查看原岗位'); link.href = job.url; link.target = '_blank'; link.rel = 'noopener noreferrer';
    const loginRestricted = /登录(?:后)?查看完整内容/.test(job.description || '');
    const stateLabel = {eligible: '符合条件', excluded: '已排除', pending: '待确认'}[job.metadata.eligibility] || '待确认';
    article.append(link, element('p', loginRestricted ? '未登录时采集，描述和薪资不完整；请登录后重新采集。' : `${stateLabel}：${job.metadata.eligibility_reason}`));
    if (item.delivery === 'pending_review') {
      const stageLabel = {opening_job:'打开岗位页',starting_conversation:'建立沟通',locating_conversation:'定位并核对会话',
        preparing_editor:'准备聊天输入框',verifying_image:'上传或确认简历图片',sending_greeting:'发送或确认招呼语'}[item.failure_stage];
      if (stageLabel) article.append(element('p', `上次停止阶段：${stageLabel}。待核验不等于已发送成功。`));
      const inspect = element('button', '定位并检查此会话（不发送）', 'secondary inspect-conversation');
      inspect.dataset.jobId = job.id;
      inspect.disabled = running || sending || batchRunning;
      inspect.addEventListener('click', () => inspectJobConversation(job)); article.append(inspect);
      const checkStatus = element('p', conversationChecks.get(job.id) || '这里尚未确认发送成功。可检查会话；检查不会上传、发送或解除待核验状态。', 'conversation-check-status');
      checkStatus.dataset.jobId = job.id; checkStatus.setAttribute('role', 'status'); checkStatus.setAttribute('aria-live', 'polite');
      article.append(checkStatus);
      if (!selectionBlock({...item, delivery:null})) {
        const recover = element('button', '核对后继续投递（图片和文字均未发）', 'secondary recover-delivery');
        recover.disabled = running || sending || batchRunning;
        recover.addEventListener('click', () => send(item, false, true)); article.append(recover);
      }
      const manual = element('button', '我已手动投递（解除待核验）', 'secondary');
      manual.addEventListener('click', async () => {
        if (!confirm(`确认你已经手动投递了“${job.company} · ${job.title}”？\n\n确认后将记录为已投递，并禁止再次投递；不会发送任何消息。`)) return;
        manual.disabled = true;
        try {await api('/manual-confirm', {job_id: job.id}); progress('已记录手动投递：'+job.company+' · '+job.title); await refresh();}
        catch (error) {manual.disabled=false; progress(error.message);}
      });
      article.append(manual);
    }
    if (item.scoring) article.append(element('p', '评分中…', 'badge'));
    if (match) {
      article.append(element('p', match.status === 'ok' ? `匹配分数 ${Math.round(match.score*100)}%` : '评分未完成', 'badge'));
      const detail = element('details', '', 'job-details'); detail.append(element('summary', '查看评分理由与招呼语'));
      if (locatedJobs.has(job.id)) detail.open = true;
      detail.append(element('p', match.reasoning.join('；')));
      detail.append(element('p', '技能差距：' + (match.missing_skills.join('、') || '无明确缺项')));
      if (match.greeting) {
        detail.append(element('div', match.greeting, 'greeting'));
        const copy = element('button', '复制招呼语', 'secondary');
        copy.addEventListener('click', () => navigator.clipboard.writeText(match.greeting).then(() => {copy.textContent = '已复制';}).catch(() => {copy.textContent = '请选中文本复制';}));
        detail.append(copy);
      }
      article.append(detail);
    }
    if (!block) {
      const button = element('button', '投递此岗位：先图片后招呼语'); button.disabled = running || sending || batchRunning;
      button.addEventListener('click', () => send(item)); article.append(button);
    }
    if (item.delivery !== 'pending_review') {
      const hide = element('button', archived ? '恢复显示' : '隐藏此岗位', 'secondary');
      hide.addEventListener('click', async () => {try {await api('/archive', {job_ids:[job.id],archived:!archived}); await refresh();} catch(e) {progress(e.message);}});
      article.append(hide);
    }
    fragment.append(article);
  }
  $('results').replaceChildren(fragment);
  if (!$('results').children.length) $('results').append(element('p', '没有匹配的岗位。可清空搜索，或将显示范围切换为“所有岗位（含已隐藏）”。'));
  $('search-count').textContent = `当前显示 ${$('results').querySelectorAll('article').length} / ${data.items.length} 个岗位`;
  updateSelection();
}

function readChatIdentity() {
  if (location.hostname !== 'www.zhipin.com' || !/^\/web\/geek\/chat\/?$/.test(location.pathname)) return null;
  const headers = [...document.querySelectorAll('.chat-conversation .top-info-content,.chat-header,.chat-title,.chat-info,.conversation-header')]
    .filter(e => e.getClientRects().length);
  // Only the current recipient/job header; never the conversation transcript.
  return {headers:headers.map(e => e.innerText.slice(0,1500)), links:headers.flatMap(e => [...e.querySelectorAll('a[href*="/job_detail/"]')].map(a => a.href))};
}
async function locateChat(tabId) {
  if (running || sending || batchRunning) throw new Error('请等待当前任务结束后定位。');
  const identity = await runScript(tabId, readChatIdentity);
  if (!identity?.headers.length) throw new Error('该消息页还没有选中聊天，请先打开要查找的BOSS会话。');
  await refresh();
  const paths = identity.links.map(link => new URL(link).pathname);
  let matches = latestItems.filter(i => paths.includes(new URL(i.job.url).pathname));
  if (!matches.length) matches = latestItems.filter(i => i.job.company && i.job.title && identity.headers.some(header => {
    const text = searchNormalize(header);
    return text.includes(searchNormalize(i.job.company)) && text.includes(searchNormalize(i.job.title));
  }));
  if (!matches.length) throw new Error('助手中未找到这个聊天岗位，可能尚未采集或名称不一致。可输入公司或岗位名称搜索全部记录。');
  selectedJobs.clear(); locatedJobs = new Set(matches.map(i => i.job.id));
  $('job-search').value = ''; $('result-filter').value = 'everything';
  $('results-details').open = true; syncResultsToggle();
  await refresh();
  const article = $('results').querySelector('article');
  article?.scrollIntoView({block:'center',behavior:'smooth'}); article?.focus({preventScroll:true});
  $('locate-status').textContent = matches.length === 1 ? `已定位：${matches[0].job.company} · ${matches[0].job.title}` : `找到 ${matches.length} 个同名或相近岗位，已全部列出，请核对；没有选中投递。`;
  $('chat-choices').replaceChildren();
}
async function locateCurrentChat() {
  if (running || sending || batchRunning) return;
  $('locate-status').textContent = '正在读取已打开的BOSS聊天页…';
  try {
    const tabs = (await chrome.tabs.query({url:'https://www.zhipin.com/*'})).filter(isChatTab)
      .sort((a,b) => (b.lastAccessed||0)-(a.lastAccessed||0));
    if (!tabs.length) throw new Error('未找到BOSS消息页。请先打开你正在聊的那个BOSS，再回助手定位。');
    if (tabs.length === 1) {await locateChat(tabs[0].id); return;}
    $('locate-status').textContent = '有多个消息页，请选择要定位的聊天（只读取公司和岗位，不发送消息）：';
    $('chat-choices').replaceChildren();
    for (const tab of tabs) {
      const identity = await runScript(tab.id, readChatIdentity).catch(() => null);
      const label = identity?.headers.join(' · ').replace(/\s+/g,' ').slice(0,160) || '尚未选中聊天';
      const button = element('button', `窗口 ${tab.windowId}：${label}`, 'secondary');
      button.addEventListener('click', () => locateChat(tab.id).catch(e => {$('locate-status').textContent=e.message;}));
      $('chat-choices').append(button);
    }
  } catch(error) {$('locate-status').textContent=error.message;}
}
function syncResultsToggle() {
  $('toggle-results').textContent = $('results-details').open ? '收起所有岗位' : '展开岗位列表';
}
$('toggle-results').addEventListener('click', () => {
  $('results-details').open = !$('results-details').open;
  syncResultsToggle(); $('results-section').scrollIntoView({block:'start',behavior:'smooth'});
});
$('results-details').addEventListener('toggle', syncResultsToggle);
$('locate-chat').addEventListener('click', locateCurrentChat);
function searchChanged() {
  locatedJobs.clear(); selectedJobs.clear(); $('locate-status').textContent=''; $('chat-choices').replaceChildren();
  if ($('job-search').value.trim()) $('result-filter').value='everything';
  $('results-details').open=true;
  refresh().catch(e => {$('locate-status').textContent=e.message;});
}
$('job-search').addEventListener('input', searchChanged);
$('clear-job-search').addEventListener('click', () => {$('job-search').value=''; searchChanged();});
$('pair-file').addEventListener('change', async event => {
  try {
    const file = event.target.files[0];
    if (!file || file.size > 4096) throw new Error('请选择服务生成的连接文件');
    const data = JSON.parse(await file.text());
    if (!/^http:\/\/127\.0\.0\.1:\d{4,5}$/.test(data.endpoint) || typeof data.token !== 'string' || data.token.length < 32) throw new Error('连接文件格式不正确');
    pairing = data; await chrome.storage.local.set({pairing});
    await api('/health');
    applyPreferences(await api('/settings')); $('pairing-details').open = false;
    $('connection').textContent = '已连接本地服务'; await flushOutbox(); await refresh();
  } catch (error) {$('connection').textContent = error.message;}
});
$('login').addEventListener('click', () => openJobTab('https://www.zhipin.com/').catch(e => progress(e.message)));
$('search').addEventListener('click', () => execute(false));
$('current').addEventListener('click', () => execute(true));
$('stop').addEventListener('click', () => {stopped = true; resumeAction?.(); progress('正在停止，保留已采集结果…');});
$('resume').addEventListener('click', () => resumeAction?.());
$('retry').addEventListener('click', async () => {try {const result = await api('/retry', {}); progress(`已重新排队 ${result.queued} 个岗位，无需重新采集。`); await refresh();} catch (error) {progress(error.message);}});
$('refresh').addEventListener('click', () => flushOutbox().then(refresh).catch(e => progress(e.message)));
$('check-status').addEventListener('click', refreshJobStatuses);
$('auto-send').addEventListener('click', automaticDelivery);
$('select-all').addEventListener('click', () => {
  if (running || sending || batchRunning) return;
  for (const item of latestItems) if (visibleInFilter(item) && !selectionBlock(item)) selectedJobs.add(item.job.id);
  updateSelection();
});
$('clear-selection').addEventListener('click', () => {
  if (running || sending || batchRunning) return;
  selectedJobs.clear(); updateSelection();
});
$('save-settings').addEventListener('click', async () => {try {
  if (running || sending || batchRunning) throw new Error('请先停止当前任务再修改条件');
  await savePreferences(); await refresh();
} catch(e) {$('settings-status').textContent = e.message;}});
$('result-filter').addEventListener('change', () => {locatedJobs.clear(); selectedJobs.clear(); updateSelection(); refresh().catch(e => progress(e.message));});
async function bulkArchive(archived) {
  const ids = latestItems.filter(i => archived ? i.job.metadata.eligibility === 'excluded' : i.job.metadata.archived).map(i => i.job.id);
  await api('/archive', {job_ids:ids,archived}); await refresh();
}
$('archive-excluded').addEventListener('click', () => bulkArchive(true).catch(e => progress(e.message)));
$('restore-archived').addEventListener('click', () => bulkArchive(false).catch(e => progress(e.message)));
$('diagnose-chat').addEventListener('click', async () => {
  const button = $('diagnose-chat'), status = $('diagnose-status');
  button.disabled = true; status.textContent = '正在检查聊天页面…';
  try {
    const tabs = (await chrome.tabs.query({url: 'https://www.zhipin.com/*'})).filter(t => /\/(chat|message)(\/|\?|$)/.test(t.url));
    if (tabs.length !== 1) throw new Error('请只保留一个BOSS完整消息页，再检查聊天入口');
    const structure = await runScript(tabs[0].id, inspectChatStructure);
    await api('/diagnostics', structure);
    status.textContent = '检查成功，聊天页面结构已保存到本机。未上传图片或发送消息。';
    progress(status.textContent);
  } catch (error) {status.textContent = '检查失败：' + error.message; progress(status.textContent);}
  finally {button.disabled = false;}
});
$('stop-send').addEventListener('click', () => {batchStopped = true; progress('当前岗位处理结束后停止，不再开始下一个岗位。');});
$('open-paused').addEventListener('click',async()=>{
  if (pausedTabId===null) return;
  try {await activateJobTab(pausedTabId);}
  catch {progress('待处理标签页已关闭，请停止本次采集后重新开始；已采集结果保留。');}
});
function showEmergency(value) {
  emergencyStopped=!!value;
  $('reset-emergency').hidden=!emergencyStopped;
  if (emergencyStopped) {
    batchStopped=true; stopped=true; selectedJobs.clear();
    $('emergency-status').textContent=emergencyMessage;
    $('auto-progress').textContent=emergencyMessage; progress(emergencyMessage);
    if (resumeAction) resumeAction();
  } else $('emergency-status').textContent='已解除停止。不会自动续发，请先核对待核验记录，再手动选择下一次任务。';
  updateSelection();
}
$('emergency-stop').addEventListener('click', async () => {
  showEmergency(true);
  try {
    const result=await chrome.runtime.sendMessage({type:'delivery-emergency'});
    if (!result?.ok) throw new Error();
  } catch {$('emergency-status').textContent='停止信号未能完整送达。请关闭助手面板阻止后续队列；已提交的图片需在BOSS核对。';}
});
$('reset-emergency').addEventListener('click', async () => {
  if (running || sending || batchRunning) {$('emergency-status').textContent='正在退出当前操作，请稍候再解除停止。'; return;}
  const result=await chrome.runtime.sendMessage({type:'delivery-reset'});
  if (!result?.ok) {$('emergency-status').textContent=result?.error || '解除失败'; return;}
  showEmergency(false); await refresh();
});
chrome.storage.onChanged.addListener((changes,area) => {
  if (area==='session' && changes.emergencyStopped) showEmergency(changes.emergencyStopped.newValue);
});
if ((await chrome.storage.session.get('emergencyStopped')).emergencyStopped) showEmergency(true);
await chrome.storage.local.setAccessLevel({accessLevel: 'TRUSTED_CONTEXTS'});
pairing = (await chrome.storage.local.get('pairing')).pairing;
if (pairing) try {await api('/health'); applyPreferences(await api('/settings')); await refresh();} catch {$('connection').textContent = '已记住连接文件，等待本地服务启动后自动重连。';}
else {$('pairing-details').open = true; $('connection').textContent = '首次使用请选择一次连接文件。';}
setInterval(async () => {if (pairing && !sending) try {
  if (!savedPreferences) applyPreferences(await api('/settings'));
  await refresh();
} catch {}}, 4000);

async function loadAutostart() {
 try {const s=await api('/autostart');$('autostart-service').checked=s.enabled;$('autostart-status').textContent=s.enabled?'已开启开机启动':'已关闭开机启动';}
 catch {$('autostart-status').textContent='请启动新版本地服务后设置。';}
}
$('autostart-service').addEventListener('change',async()=>{
 const box=$('autostart-service');box.disabled=true;
 try {const s=await api('/autostart',{enabled:box.checked});box.checked=s.enabled;$('autostart-status').textContent=s.enabled?'已开启，下次登录Windows时后台启动服务。':'已关闭，下次开机不会启动服务。';}
 catch(e){box.checked=!box.checked;$('autostart-status').textContent=e.message;}
 finally{box.disabled=false;}
});
$('pair-file').addEventListener('change',()=>setTimeout(loadAutostart,1500));
if(pairing) await loadAutostart();
