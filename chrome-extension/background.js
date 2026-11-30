chrome.action.onClicked.addListener(async () => {
  const url = chrome.runtime.getURL('panel.html');
  const tabs = await chrome.tabs.query({});
  const existing = tabs.find(t => t.url === url);
  if (existing) await chrome.tabs.update(existing.id, {active: true});
  else await chrome.tabs.create({url});
});

// Panel timers are throttled once the BOSS tab becomes active. Short waits live
// here, not in the hidden document. Also serialize senders across panel tabs.
let deliveryOwner = null;
// Persist ownership across worker suspension; a second panel must not race an
// existing send even if the worker was asleep while waiting for the server.
let ownershipWork = chrome.storage.session.get('deliveryOwner').then(data => {deliveryOwner = data.deliveryOwner ?? null;});
function withOwner(fn) {
  ownershipWork = ownershipWork.then(fn).catch(() => {});
}
chrome.runtime.onMessage.addListener((message, sender, respond) => {
  if (sender.id !== chrome.runtime.id || sender.url !== chrome.runtime.getURL('panel.html')) return;
  const owner = sender.tab?.id;
  if (message.type === 'delivery-emergency') {
    (async () => {
      await chrome.storage.session.set({emergencyStopped:true});
      const tabs = await chrome.tabs.query({url:'https://www.zhipin.com/*'});
      await Promise.allSettled(tabs.map(tab => chrome.scripting.executeScript({target:{tabId:tab.id},func:() => {
        globalThis.__jobclawCancelled = true;
        globalThis.__jobclawAbort?.abort();
      }})));
      respond({ok:true});
    })().catch(() => respond({ok:false}));
    return true;
  }
  if (message.type === 'delivery-reset') {
    withOwner(async () => {
      if (deliveryOwner !== null) {respond({ok:false,error:'上一项操作还在退出，请稍候再解除停止。'}); return;}
      const tabs = await chrome.tabs.query({url:'https://www.zhipin.com/*'});
      await Promise.allSettled(tabs.map(tab => chrome.scripting.executeScript({target:{tabId:tab.id},func:() => {globalThis.__jobclawCancelled=false;}})));
      await chrome.storage.session.set({emergencyStopped:false}); respond({ok:true});
    });
    return true;
  }
  if (message.type === 'jobclaw-wait') {
    const ms = Number(message.ms);
    if (!Number.isFinite(ms) || ms < 0 || ms > 10000) return;
    setTimeout(() => respond({ok:true}), ms);
    return true;
  }
  if (message.type === 'delivery-acquire') {
    withOwner(async () => {
      if ((await chrome.storage.session.get('emergencyStopped')).emergencyStopped) {
        respond({ok:false,error:'紧急停止已生效，请先手动解除停止。'}); return;
      }
      if (deliveryOwner !== null && deliveryOwner !== owner) {
        const previous = await chrome.tabs.get(deliveryOwner).catch(() => null);
        if (previous?.url === chrome.runtime.getURL('panel.html')) {
          respond({ok:false, error:'另一个岗位助手页面正在投递，请等待它完成。'}); return;
        }
      }
      deliveryOwner = owner;
      await chrome.storage.session.set({deliveryOwner});
      respond({ok:true});
    });
    return true;
  }
  if (message.type === 'delivery-release') {
    withOwner(async () => {
      if (deliveryOwner === owner) {deliveryOwner = null; await chrome.storage.session.remove('deliveryOwner');}
      respond({ok:true});
    });
    return true;
  }
});
const clearOwner = id => withOwner(async () => {
  if (deliveryOwner === id) {deliveryOwner = null; await chrome.storage.session.remove('deliveryOwner');}
});
chrome.tabs.onRemoved.addListener(clearOwner);
chrome.tabs.onUpdated.addListener((id, change) => {
  if (change.status === 'loading' || change.url) clearOwner(id);
});
