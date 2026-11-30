export const keywordGroups = [
  {title:'1 · 主投：AI 与 Python 开发', note:'衔接 JobClaw 项目，优先积累编码、接口、数据库与调试经验。', words:['AI应用开发 实习','Agent开发 实习','大模型应用开发 实习','Python开发 实习','Python后端 实习']},
  {title:'2 · 拓展：工程与数据开发', note:'优先选择需要编程、建设工具和参与研发的岗位。', words:['测试开发 实习','自动化测试 实习','工具开发 实习','研发效能 实习','数据开发 实习']},
  {title:'3 · 备选：技术型数据分析', note:'重点看 Python、SQL、建模和业务分析，降低纯报表与数据录入岗位的优先级。', words:['Python 数据分析 实习','SQL 数据分析 实习','数据挖掘 实习','用户画像 实习']},
  {title:'4 · 少量尝试：技术相关产品', note:'优先能参与技术方案、原型和效果评测的岗位。', words:['AI产品 实习','数据产品 实习','开发者工具 产品实习']},
  {title:'行业补充 · 新能源', note:'行业词用于补充搜索，仍需检查实际技术工作内容。', words:['充电平台 数据开发','能源数字化 实习','智能测试 工具开发','车联网 Python 实习']},
];
const ordered = keywordGroups.flatMap(group => group.words);
export function orderKeywords(values) {
  const unique = [...new Set(values.map(value => value.trim()).filter(Boolean))];
  return [...ordered.filter(word => unique.includes(word)), ...unique.filter(word => !ordered.includes(word))];
}
export function mountKeywordPresets(container, textarea, status) {
  const read = () => orderKeywords(textarea.value.split('\n'));
  const boxes = [];
  const count = document.createElement('p'); count.setAttribute('role','status');
  function sync() {
    const selected = read();
    for (const box of boxes) box.checked = selected.includes(box.value);
    count.textContent = `已选 ${selected.length} / 10 个关键词；按优先级搜索，自定义词排在最后。`;
  }
  function set(words) {
    if (words.length > 10) {status.textContent = '一次最多选择10个关键词，请先取消其他词。'; sync(); return;}
    textarea.value = orderKeywords(words).join('\n');
    status.textContent = '关键词已修改，点击“保存条件”生效。'; sync();
  }
  const actions = document.createElement('div'); actions.className = 'actions';
  for (const [label, words] of [['只选主投5项',keywordGroups[0].words],['主投＋拓展10项',ordered.slice(0,10)],['清空选择',[]]]) {
    const button = document.createElement('button'); button.type = 'button'; button.className = 'secondary'; button.textContent = label;
    button.addEventListener('click', () => set(words)); actions.append(button);
  }
  container.append(actions, count);
  for (const group of keywordGroups) {
    const section = document.createElement('div'); section.className = 'keyword-group';
    const title = document.createElement('h3'); title.textContent = group.title;
    const note = document.createElement('p'); note.textContent = group.note;
    const choices = document.createElement('div'); choices.className = 'keyword-choices';
    for (const word of group.words) {
      const label = document.createElement('label'), box = document.createElement('input'); box.type = 'checkbox'; box.value = word;
      box.addEventListener('change', () => set(box.checked ? [...read(),word] : read().filter(value => value !== word)));
      boxes.push(box); label.append(box, document.createTextNode(word)); choices.append(label);
    }
    section.append(title,note,choices); container.append(section);
  }
  textarea.addEventListener('input', () => {sync(); status.textContent = '关键词已修改，点击“保存条件”生效。';});
  sync(); return sync;
}
