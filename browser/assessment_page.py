"""Bounded assessment DOM readers and a writer for known native controls."""
import json
import re
import time
from browser.assessment_metadata import FILE_REQUIREMENT, OPTIONAL_FILE
from browser.assessment_route import EXAM_ORIGIN


_DOM_SCRIPT = r"""
(() => {
  if (location.origin !== request.origin) return {error: '请在当前雨课堂站点内打开题页。'};
  if (document.readyState === 'loading') return {error: '题页还在加载，请稍后重试。'};
  // DOM references are local to this document. A replacement node receives a
  // new identifier even when its visible text and position look the same.
  if (!Object.hasOwn(window, request.registry)) {
    let count = 0;
    const ids = new WeakMap();
    Object.defineProperty(window, request.registry, {value: node => {
      if (!ids.has(node)) ids.set(node, String(++count));
      return ids.get(node);
    }});
  }
  const nodeId = window[request.registry];
  const visible = el => el.getClientRects().length &&
    (el.checkVisibility ? el.checkVisibility({visibilityProperty: true, opacityProperty: true}) :
      !['hidden', 'collapse'].includes(el.ownerDocument.defaultView.getComputedStyle(el).visibility));
  const excluded = 'input, textarea, select, [contenteditable], script, style, template, noscript, iframe, [aria-hidden=true]';
  const stripQueries = value => value.replace(/(?:https?:\/\/|www\.)[^\s<>"'，。；）】]+/giu, url => url.split(/[?#]/, 1)[0])
    .replace(/(?:[./][^\s<>"'，。；）】]*)[?#][^\s<>"'，。；）】]*/gu, '[链接]')
    .replace(/[?#][\w.%+-]+=[^\s<>"'，。；）】]*/gu, '[链接]');
  const cleanText = value => stripQueries(value).replace(/\s+/gu, ' ').trim();
  // Word pastes can leave a spacer pointing to a file on the author's PC.
  // Only tolerate it in a labelled header above a complete, readable data column.
  const wordHeaderPlaceholder = img => {
    if (!img.matches('img[word_img]') || !/^file:\/\//i.test(img.getAttribute('word_img')) ||
        !/\/ueditor\/themes\/default\/images\/spacer\.gif$/i.test(img.getAttribute('src') || '')) return false;
    const cell = img.closest('td,th'), table = cell?.closest('table');
    if (!table || !cell.innerText.trim() || cell.parentElement !== table.rows[0] || table.rows.length < 2) return false;
    const col = cell.cellIndex, width = table.rows[0].cells.length;
    return Array.from(table.rows).every(row => row.cells.length === width &&
      Array.from(row.cells).every(c => c.colSpan === 1 && c.rowSpan === 1) &&
      visible(row.cells[col]) && row.cells[col].innerText.trim());
  };
  const text = (el, limit, excludeLabels = false, blanks = null, tables = false) => {
    if (!el || el.closest(excluded)) return '';
    const walker = el.ownerDocument.createTreeWalker(el, blanks || tables || el.querySelector('img[word_img]') ? 5 : 4);
    const parts = [];
    let length = 0;
    for (let n = 0, node; n < 4000 && (node = walker.nextNode()); n++) {
      if (tables && node.parentElement?.closest('table') && el.contains(node.parentElement.closest('table'))) continue;
      if (node.nodeType === 1) {
        if (tables && node.matches('table') && visible(node) && !node.closest(excluded)) {
          for (const row of node.rows) {
            if (!visible(row)) continue;
            const cells = Array.from(row.cells, cell => text(cell, limit, excludeLabels, blanks));
            const line = cells.join(' | ');
            parts.push('\n' + line);
            length += line.length + 1;
            if (length > limit) break;
          }
          if (length > limit) break;
          parts.push('\n');
        } else if (node.matches('img[word_img]') && wordHeaderPlaceholder(node)) {
          parts.push('〔原符号未显示〕');
        } else if (blanks?.has(node)) parts.push('【空' + blanks.get(node) + '】');
        continue;
      }
      const parent = node.parentElement;
      if (!parent || parent.closest(excluded) || (excludeLabels && parent.closest('label')) || !visible(parent)) continue;
      const link = parent.closest('a[href]');
      if (link && /[?#]\s*[\w.%+-]+\s*=/u.test((link.textContent || '').slice(0, 1000))) continue;
      const value = request.mode === 'surface' && parent.closest('[class*="encrypted-font"]')
        ? '〔专用字体，请使用 read_questions〕' : cleanText(node.data.slice(0, limit + 100));
      if (value) {
        parts.push(value);
        length += value.length + 1;
        if (length > limit + 1) break;
      }
    }
    return parts.join(' ').slice(0, limit + 1);
  };
  const stemText = el => el?.querySelector('table') ? text(el, 4000, false, null, true) : el && !el.closest(excluded) && !el.querySelector(excluded + ', a[href]') &&
    typeof el.innerText === 'string' ? stripQueries(el.innerText.slice(0, 4100)).trim().slice(0, 4001) : text(el, 4000);
  const fillStem = (stem, controls) => {
    if (!stem || !controls.some(el => stem.contains(el))) return stemText(stem);
    const blanks = new Map(controls.map((el, index) => [el, index + 1]));
    return text(stem, 4000, false, blanks);
  };
  const media = el => Boolean(el?.querySelector('img, svg, canvas, math, video, audio'));
  // The exercise frame uses .subject-item for both the numbered sidebar and the question.
  const questionsSelector = '[data-question-id], fieldset, .subject-item:not(.J_order):has(.item-body), .question-item:has(.question-stem)';
  const stemsSelector = '[data-question-stem], [data-role="question-stem"], .question-stem, .question-title, legend, ' +
    '.item-body .problem-body, .item-body > h4, .item-body > .exam-font';
  const editable = '[contenteditable=true], [contenteditable=""], [contenteditable=plaintext-only]';
  const formSelector = 'input:not([type=hidden]), textarea, select, [role=radio], [role=checkbox], [role=textbox], ' + editable;
  const buttonSelector = 'button, [role=button], input[type=button], input[type=submit], input[type=reset], input[type=image]';
  const actionSelector = buttonSelector + ', a[href]';
  const label = el => [...(el.labels || [])].find(visible) ||
    (el.matches('input[type=radio],input[type=checkbox]') &&
      el.closest('.el-radio,.el-checkbox,.option-item,.choice-item,[role=radio],[role=checkbox]')) || null;
  const shown = el => visible(el) || Boolean(label(el));
  const kindOf = el => {
    if (el.matches(editable) && el.isContentEditable) return 'text';
    if (el.tagName === 'TEXTAREA') return 'textarea';
    if (el.tagName === 'INPUT') return el.type;
    return el.getAttribute('role') || el.tagName.toLowerCase();
  };
  const available = el => el.isConnected && shown(el) && !el.matches(':disabled, [readonly]') &&
    !el.closest('[inert], [aria-disabled=true]') && (!el.closest('[aria-hidden=true]') ||
      (el.matches('input.el-radio__original[type=radio][aria-hidden=true]') &&
       label(el)?.matches('label.homeworkElRadio[role=radio]:not(.is-disabled)') &&
       !el.parentElement.closest('[aria-hidden=true]')));
  const answerControls = root => [...root.querySelectorAll(formSelector + ', .ueditor-content iframe, .edui-editor-iframeholder iframe')].map(el => {
    if (el.tagName !== 'IFRAME') return el;
    const body = el.contentDocument?.body;
    return visible(el) && body?.matches(editable) && body.isContentEditable ? body : null;
  }).filter(el => el && el.type !== 'file' &&
    shown(el) && !['button', 'submit', 'reset', 'image'].includes(kindOf(el)) &&
    !(el.matches('[role=radio], [role=checkbox]') && el.querySelector('input[type=radio], input[type=checkbox]')));
  const docs = [document];
  let unreadableFrames = 0;
  for (const doc of docs) {
    for (const frame of doc.querySelectorAll('iframe')) {
      if (!visible(frame)) continue;
      const child = frame.contentDocument;
      if (child?.body && docs.length < 16 &&
          (child.location.origin === request.origin || ['about:blank', 'about:srcdoc'].includes(child.URL))) {
        docs.push(child);
      } else {
        unreadableFrames++;
      }
    }
  }

  const controlId = el => 'c' + nodeId(el);
  const groupId = el => 'g' + nodeId(el);
  const groupContext = (el, limit) => text(el, limit).slice(0, limit);
  const contextCache = new WeakMap();
  const labelText = el => text(label(el), 1000);
  const controlLabel = el => (labelText(el) || cleanText((el.getAttribute('aria-label') || '').slice(0, 400)) ||
    text(el, 180)).slice(0, 180);
  const groupsFor = el => {
    const groups = [];
    for (let root = el.parentElement, depth = 0; root && depth < 6 && groups.length < 3;
         root = root.parentElement, depth++) {
      if (root.matches('html, body, form') || root.querySelector(buttonSelector)) break;
      if (!contextCache.has(root)) contextCache.set(root, groupContext(root, 320));
      const context = contextCache.get(root);
      if (context && (!root.matches('label') || ['text', 'textarea'].includes(kindOf(el)))) {
        groups.push({id: groupId(root), text: context});
      }
    }
    return groups;
  };

  const observe = () => {
    const controls = [];
    const pages = [];
    for (const doc of docs) {
      pages.push(groupContext(doc.body, 4200));
      for (const el of doc.querySelectorAll(formSelector + ', ' + actionSelector)) {
        if (!shown(el)) continue;
        const type = kindOf(el);
        const groups = ['radio', 'checkbox', 'text', 'textarea'].includes(type) ? groupsFor(el) : [];
        controls.push({id: controlId(el), type, label: controlLabel(el), groups});
        if (controls.length === 60) break;
      }
      if (controls.length === 60) break;
    }
    return {title: cleanText(document.title.slice(0, 480)).slice(0, 180),
      text: pages.join('\n').slice(0, 6000), controls};
  };

  const radioGroup = el => [...el.getRootNode().querySelectorAll('input[type=radio]')].filter(other =>
    other.name === el.name && other.form === el.form);
  const sameControls = (left, right) =>
    left.length === right.length && left.every(control => right.includes(control));
  const examRadioComponents = (root, controls) => {
    if (!root.matches('.subject-item') || controls.length < 2) return null;
    const radios = controls.map(el => {
      const wrapper = el.closest('label.el-radio[role=radio]');
      const vm = wrapper?.__vue__;
      return vm?.$options?.name === 'ElRadio' && vm.$el === wrapper &&
        (root.contains(vm.$parent?.$el) || (wrapper.matches('.homeworkElRadio') &&
          vm.$parent?.$el?.contains(root) && root.contains(wrapper.closest('ul.list-unstyled-radio')))) &&
        ['string','number'].includes(typeof vm.label) ? vm : null;
    });
    return radios.every(vm => vm && vm.$parent === radios[0].$parent) &&
      new Set(radios.map(vm => vm.label)).size === radios.length ? radios : null;
  };
  // UEditor renders an untouched answer as <p>zero-width space<br></p>.
  const readValue = el => el.isContentEditable ? (el.innerText || '').replace(/^[\u200b\ufeff]+|[\u200b\ufeff]+$/g,'').replace(/\r\n?/g,'\n').trimEnd() : el.value;
  const classify = (root, stem, stemNode, controls, id, adapted = false, slot = null) => {
    const options = [];
    const issues = [];
    let kind = '';
    const type = controls[0] && kindOf(controls[0]);
    let examRadios = null;
    if (['radio', 'checkbox'].includes(type) && controls.every(el => el.tagName === 'INPUT' && el.type === type)) {
      kind = type === 'radio' ? 'single' : 'multiple';
      if (kind === 'single') examRadios = examRadioComponents(root, controls);
      if (type === 'radio' && !examRadios && (!controls[0].name || !sameControls(controls, radioGroup(controls[0])))) {
        issues.push('单选组跨题或不完整');
      }
      if (controls.length > 20) issues.push('选项数量超出读取范围');
      for (const el of controls.slice(0, 20)) {
        const icon = label(el)?.querySelector('.radioInput svg use')?.getAttribute('xlink:href');
        const truth = controls.length === 2 && examRadios && !labelText(el) &&
          (el.value === 'true' && icon === '#icon--tiankongtizhengque' ? '正确' :
           el.value === 'false' && icon === '#icon--tiankongticuowu' ? '错误' : '');
        const option = truth || labelText(el) || (adapted ? cleanText((el.getAttribute('aria-label') || '').slice(0, 1001)) : '');
        if (!option || (!truth && media(label(el)))) issues.push('选项缺少可读文字或包含图片');
        options.push({id: String(options.length + 1), text: option});
      }
    } else if (!controls.length && root.querySelector('.problem-remark') &&
               stemNode?.querySelector('span.blank-item-dynamic')) {
      kind = 'text';
      issues.push('已提交，仅供查看');
    } else if (controls.length === 1 && ['text','textarea'].includes(type)) {
      kind = 'text';
    } else {
      issues.push('题型或控件尚未适配');
    }
    const unresolved = [...root.querySelectorAll('img, canvas, math, video, audio')].some(node =>
      !node.closest('.edui-editor, .attachment-upload, .editor-tips') &&
      !(stemNode?.contains(node) && wordHeaderPlaceholder(node)));
    if (unresolved || [...(stemNode?.querySelectorAll('svg') || [])].some(svg=>!svg.closest('.blank-item-dynamic'))) {
      issues.push('需要核对图片、公式或其他媒体');
    }
    const question = {id, kind, stem: slot ? stem + ' 【第 ' + (slot.index + 1) + ' / ' + slot.total + ' 空】' : stem, options, issues};
    if (kind === 'text' && !slot && (controls[0].tagName === 'TEXTAREA' || controls[0].isContentEditable))
      question.response_mode = 'written';
    let passage = null;
    if (root.matches('.subject-item')) {
      passage = [...root.parentElement.children].find(el => el.matches('.dict_description') && visible(el));
      if (passage) {
        question.material = text(passage, 12000);
        if (!question.material || media(passage)) issues.push('共享阅读材料需要核对');
      }
    }
    return {question, controls, root, stemNode, adapted, examRadios, slot, passage,
      identity: [groupId(root), stemNode && nodeId(stemNode), controls.map(controlId)]};
  };

  const adapt = proposals => {
    const candidates = new Map();
    for (const doc of docs) {
      for (const el of doc.querySelectorAll(formSelector)) {
        if (shown(el) && ['radio', 'checkbox', 'text', 'textarea'].includes(kindOf(el))) {
          candidates.set(controlId(el), el);
        }
      }
    }
    const adopted = [];
    const used = new Set();
    for (const item of proposals) {
      const selected = item.controls.map(id => candidates.get(id));
      if (selected.some(el => !el || used.has(el))) return null;
      let root = selected[0].parentElement;
      while (root && groupId(root) !== item.group) root = root.parentElement;
      if (!root || !groupsFor(selected[0]).some(group => group.id === item.group && group.text === item.context)) return null;
      const controls = answerControls(root);
      if (!sameControls(selected, controls)) return null;
      if (!selected.every((el, index) => controlLabel(el) === item.labels[index])) return null;
      const result = classify(root, item.stem, null, controls, String(adopted.length + 1), true);
      if (!result.question.kind) return null;
      if (result.question.kind !== 'text' && !text(root, 320, true).includes(item.stem)) return null;
      adopted.push(result);
      controls.forEach(el => used.add(el));
    }
    return adopted;
  };

  const scan = proposals => {
    if (proposals) {
      const rows = adapt(proposals);
      return rows && {rows, truncated: false};
    }
    const rows = [];
    for (const doc of docs) {
      for (const root of doc.querySelectorAll(questionsSelector)) {
        if (!visible(root) || root.parentElement?.closest(questionsSelector)) continue;
        const stem = [...root.querySelectorAll(stemsSelector)].find(visible) ||
          [...root.querySelectorAll('.item-body > div:has(.blank-item-dynamic)')].find(visible);
        if (!stem && !root.hasAttribute('data-question-id')) continue;
        const controls = answerControls(root);
        if (root.matches('.subject-item, .question-item') && !controls.length &&
            !(root.querySelector('.problem-remark') && stem?.querySelector('span.blank-item-dynamic'))) continue;
        const split = controls.length > 1 && controls.every(el => ['text','textarea'].includes(kindOf(el)));
        const prompt = fillStem(stem, controls);
        for (const [index, group] of (split ? controls.map(el => [el]) : [controls]).entries()) {
          if (rows.length === 80) return {rows, truncated: true};
          rows.push(classify(root, prompt, stem || null, group, String(rows.length + 1),
            false, split ? {index, total:controls.length} : null));
        }
      }
    }
    return {rows, truncated: false};
  };
  // Keep the raw DOM snapshot for identity checks. Only read rendered text from
  // marked regions; never capture the browser, surrounding profile or editor.
  const visual = [];
  if (request.mode === 'capture') nodeId.regions = new Map();
  const region = (row, el, field, index = null) => {
    const marker = '[class*="encrypted-font"]';
    if (!el || !(el.matches(marker) || el.querySelector(marker) || el.querySelector('span.blank-item-dynamic'))) return;
    const id = nodeId(el);
    visual.push({id, question:row.question.id, field, index,
      suffix:field === 'stem' && row.slot ? ' 【第 ' + (row.slot.index+1) + ' / ' + row.slot.total + ' 空】' : ''});
    if (request.mode === 'capture' && !el.querySelector('[contenteditable], iframe, input[type=password], input[type=file]'))
      nodeId.regions.set(id, el);
  };
  const snapshot = result => ({
    questions: result.rows.map(row => row.question), identities: result.rows.map(row => row.identity),
    truncated: result.truncated, unreadableFrames, documentStarted: performance.timeOrigin, visual,
  });

  const fileRequirement = new RegExp(request.fileRequirement, 'i');
  const optionalFile = new RegExp(request.optionalFile, 'gi');
  const fileRequired = docs.some(doc => doc.querySelector('input[type=file][required]:not(:disabled)') ||
    [...doc.querySelectorAll(questionsSelector + ', .homework-description, .assignment-instructions, .homework-content')].some(el => visible(el) &&
      (fileRequirement.test(text(el,4000).replace(optionalFile, '')) ||
       (el.querySelector('input[type=file]') && /上传|提交附件/.test(text(el,4000)) &&
        !answerControls(el).some(c => ['text','textarea','radio','checkbox'].includes(kindOf(c)))))));
  if (request.mode === 'eligibility') return {requires_file: fileRequired};
  if (fileRequired) return {error:'此任务要求提交文件，请手动完成。'};
  if (request.mode === 'surface') return observe();
  if (request.mode === 'fill' && Date.now() > request.deadline) return {error: '填写请求已超时，请重新确认。'};
  const current = scan(request.proposals);
  if (!current) return {error: '题页布局已变化或控件分组无效，请重新观察。'};
  for (const row of current.rows) {
    region(row, row.stemNode, 'stem');
    region(row, row.passage, 'material');
    row.question.options.forEach((_,i) => region(row, label(row.controls[i]), 'options', i));
  }
  const actual = snapshot(current);
  if (request.mode === 'capture') return actual;
  const canonical = value => {
    if (Array.isArray(value)) return value.map(canonical);
    if (value && typeof value === 'object') {
      return Object.fromEntries(Object.keys(value).sort().map(key => [key, canonical(value[key])]));
    }
    return value;
  };
  if (JSON.stringify(canonical(actual)) !== JSON.stringify(canonical(request.expected))) {
    return {error: '题页内容或答题控件已变化，请重新读取。'};
  }
  const occupied = row => row.controls.some(el => el.indeterminate) || (
    row.examRadios ? row.examRadios.some(vm => vm.model != null && vm.model !== '') :
    row.controls.some(el => ['radio', 'checkbox'].includes(kindOf(el)) ? el.checked :
      ['text', 'textarea'].includes(kindOf(el)) &&
        (Boolean(readValue(el)) || (el.isContentEditable && el.querySelector('img, video, table'))))
  );
  if (request.mode === 'question-states') {
    return {items: Object.fromEntries(current.rows.map(row => [row.question.id, {
      occupied: occupied(row),
      can_write: !row.question.issues.length && row.controls.length > 0 && row.controls.every(available),
    }]))};
  }
  if (request.mode === 'locate') {
    const row = current.rows.find(item => item.question.id === request.questionId);
    if (!row || !row.root.isConnected || !visible(row.root)) {
      return {error: '没有找到可定位的原题，请重新读取。'};
    }
    const target = row.slot && shown(row.controls[0]) && visible(row.controls[0])
      ? row.controls[0] : row.stemNode || row.root;
    target.scrollIntoView({block: 'center', inline: 'nearest', behavior: 'instant'});
    target.animate?.([{outline: '3px solid #b08519', outlineOffset: '4px'},
      {outline: '3px solid transparent', outlineOffset: '4px'}], {duration: 1400});
    return {located: row.question.id};
  }
  if (request.mode === 'verify') {
    if (request.complete) {
      const bound = new Set(current.rows.flatMap(row => row.controls));
      const omitted = docs.some(doc => answerControls(doc.body).some(el => !bound.has(el) &&
        !el.matches('input[type=search]') && !el.closest('[role=search], [role=dialog], dialog, .el-message-box, .el-dialog')));
      const hidden = docs.some(doc => [...doc.querySelectorAll(questionsSelector)].some(el =>
        !visible(el) && el.querySelector(formSelector)));
      if (omitted || hidden || actual.truncated || actual.unreadableFrames) {
        return {error: '页面还有未纳入读取范围的答题控件或隐藏题目，不能提交。'};
      }
    }
    const filled = current.rows.filter(row => {
      const answer = request.answers[row.question.id];
      if (row.question.issues.length || !Object.hasOwn(request.answers, row.question.id)) return false;
      if (row.question.kind === 'text') return row.controls.length === 1 && readValue(row.controls[0]) === answer;
      const selected = row.examRadios ? row.examRadios.map(vm => vm.model === vm.label) : row.controls.map(el => el.checked);
      const choices = Array.isArray(answer) ? answer : [answer];
      return choices.length > 0 && choices.every(id => row.question.options.some(option => option.id === id)) &&
        row.controls.every((el, i) => !el.indeterminate && selected[i] === choices.includes(row.question.options[i].id));
    }).map(row => row.question.id);
    return {filled};
  }

  const errors = {};
  const filled = [];
  const preserved = [];
  const pending = {};
  const plans = [];
  const valuesOf = (row, property) => property === 'exam-radio'
    ? row.examRadios.map(vm => vm.model === vm.label)
    : row.controls.map(el => property === 'value' ? readValue(el) : el[property]);
  const plan = (row, property, values) => {
    const id = row.question.id;
    const original = valuesOf(row, property);
    if (occupied(row) && (request.onlyEmpty || row.controls.some(el => el.indeterminate) ||
        !original.some(Boolean) || original.some((value, index) => value !== values[index]))) {
      errors[id] = '已保留页面上的现有答案。';
    } else {
      plans.push({row, property, values, original, id});
    }
  };
  for (const row of current.rows) {
    const {id, kind, issues, options} = row.question;
    if (!Object.hasOwn(request.answers, id)) continue;
    const answer = request.answers[id];
    if (issues.length || row.controls.some(el => !available(el))) {
      errors[id] = '答题控件不可编辑或题目需人工核对。';
      continue;
    }
    if (kind === 'text') {
      const el = row.controls[0];
      if (typeof answer !== 'string' || !answer.trim() || answer.length > 1000 || /[\r\u0000]/u.test(answer) ||
          (el.tagName === 'INPUT' && answer.includes('\n')) || (el.maxLength >= 0 && answer.length > el.maxLength)) {
        errors[id] = '短文本答案格式或长度不符合控件要求。';
        continue;
      }
      plan(row, 'value', [answer]);
    } else if (kind === 'single' || kind === 'multiple') {
      const choices = kind === 'single' && typeof answer === 'string' ? [answer] : answer;
      if (!Array.isArray(choices) || !choices.length || (kind === 'single' && choices.length !== 1) ||
          new Set(choices).size !== choices.length || !choices.every(value => options.some(option => option.id === value))) {
        errors[id] = '选项编号无效。';
        continue;
      }
      plan(row, row.examRadios ? 'exam-radio' : 'checked', options.map(option => choices.includes(option.id)));
    }
  }
  for (const {row, property, values, original, id} of plans) {
    if (Date.now() > request.deadline) {
      errors[id] = '填写请求已超时，请重新确认。';
      continue;
    }
    const {controls, root, question, stemNode, adapted} = row;
    const allControls = answerControls(root);
    const liveControls = row.slot ? allControls.slice(row.slot.index, row.slot.index+1) : allControls;
    const liveStem = adapted ? question.stem : fillStem(stemNode, allControls);
    const live = classify(root, liveStem, stemNode, liveControls, id, adapted, row.slot);
    if (controls.some(el => !available(el)) || liveControls.length !== controls.length ||
        liveControls.some((el, index) => el !== controls[index]) ||
        (stemNode && (!stemNode.isConnected || !root.contains(stemNode) || !visible(stemNode))) ||
        (adapted && groupContext(root, 320) !== request.proposals[Number(id) - 1].context) ||
        (property === 'exam-radio' && (!live.examRadios || live.examRadios.some((vm, i) => vm !== row.examRadios[i]))) ||
        JSON.stringify(live.question) !== JSON.stringify(question)) {
      errors[id] = '填写期间答题控件已变化。';
      continue;
    }
    const currentValues = valuesOf(live, property);
    if (request.onlyEmpty && occupied(live)) {
      errors[id] = '已保留页面上的现有答案。';
      continue;
    }
    if (currentValues.every((value, index) => value === values[index])) {
      filled.push(id);
      preserved.push(id);
      continue;
    }
    if (controls.some(el => el.indeterminate) || currentValues.some((value, index) => value !== original[index])) {
      errors[id] = '已保留页面上的现有答案。';
      continue;
    }
    if (property === 'value' && controls[0].maxLength >= 0 && values[0].length > controls[0].maxLength) {
      errors[id] = '短文本答案长度不符合控件要求。';
      continue;
    }
    try {
      if (property === 'exam-radio') {
        // The exam reuses native radio names across questions. Its Vue change
        // handler selects the question-local model and saves that answer.
        const index = values.indexOf(true);
        const el = controls[index];
        const Event = el.ownerDocument.defaultView.Event;
        if (el.closest('label.homeworkElRadio')) el.click();
        else el.dispatchEvent(new Event('change', {bubbles: true, composed: true}));
        pending[id] = question.options[index].id;
        continue;
      }
      const changed = [];
      for (const [index, el] of controls.entries()) {
        if (currentValues[index] === values[index]) continue;
        const view = el.ownerDocument.defaultView;
        if (el.isContentEditable) {
          el.focus();
          if (el.querySelector('img,video,table')) throw new Error('编辑器已有内容');
          const lines = values[index].split('\n');
          for (const [lineIndex, line] of lines.entries()) {
            if (lineIndex && !el.ownerDocument.execCommand('insertLineBreak', false))
              throw new Error('编辑器未接受换行');
            if (line && !el.ownerDocument.execCommand('insertText', false, line))
              throw new Error('编辑器未接受文字');
          }
          el.dispatchEvent(new view.KeyboardEvent('keyup', {bubbles:true}));
          el.blur();
          changed.push(el);
          continue;
        }
        const proto = el.tagName === 'TEXTAREA' ? view.HTMLTextAreaElement.prototype : view.HTMLInputElement.prototype;
        Object.getOwnPropertyDescriptor(proto, property).set.call(el, values[index]);
        changed.push(el);
      }
      for (const el of changed) {
        if (!el.isConnected) break;
        const Event = el.ownerDocument.defaultView.Event;
        el.dispatchEvent(new Event('input', {bubbles: true, composed: true}));
        if (el.isConnected) el.dispatchEvent(new Event('change', {bubbles: true}));
      }
      if (controls.every((el, index) => el.isConnected && (property === 'value' ? readValue(el) : el[property]) === values[index])) {
        if (property === 'value' && controls[0].isContentEditable) pending[id] = values[0];
        else filled.push(id);
      }
      else errors[id] = '页面未保留全部答案，请人工核对。';
    } catch {
      errors[id] = '答题控件未确认写入，请人工核对。';
    }
  }
  const result = {filled, errors};
  if (Object.keys(pending).length) result.pending = pending;
  if (request.trackExisting && preserved.length) result.preserved = preserved;
  return result;
})()
"""
_UNREADABLE = re.compile(r'[\ue000-\uf8ff\ufffd\U000f0000-\U0010fffd]|(?:锟斤拷|烫烫烫)')


def _script(origin, registry, mode, **options):
    request = json.dumps(dict(origin=origin, registry=registry, mode=mode, exam=origin == EXAM_ORIGIN,
                              fileRequirement=FILE_REQUIREMENT, optionalFile=OPTIONAL_FILE, **options))
    return f'(() => {{ const request = {request}; return ({_DOM_SCRIPT}); }})()'


def question_script(origin, registry='_rain_assessment_v1', proposals=None):
    return _script(origin, registry, 'capture', proposals=proposals)


def surface_script(origin, registry):
    return _script(origin, registry, 'surface')


def eligibility_script(origin, registry):
    return _script(origin, registry, 'eligibility')


def fill_script(origin, registry, proposals, expected, answers, *, only_empty=False, track_existing=False):
    deadline = int(time.time() * 1000) + 6500
    return _script(origin, registry, 'fill', proposals=proposals, expected=expected, answers=answers,
                   deadline=deadline, onlyEmpty=only_empty, trackExisting=track_existing)


def question_states_script(origin, registry, proposals, expected):
    return _script(origin, registry, 'question-states', proposals=proposals, expected=expected)


def locate_question_script(origin, registry, proposals, expected, question_id):
    return _script(origin, registry, 'locate', proposals=proposals, expected=expected, questionId=question_id)


def save_feedback_script(registry, probe, control_ids=None):
    if control_ids is None:
        return f'window[{json.dumps(probe)}]?.close() || {{message: ""}}'
    request = json.dumps({'registry': registry, 'probe': probe, 'controls': list(control_ids)})
    return r"""(request => {
      const nodeId = window[request.registry];
      if (typeof nodeId !== 'function') return {ready: false};
      const controls = new Set(request.controls);
      const selector = '[role=status], [role=alert], [aria-live=polite], [aria-live=assertive], .el-message--success';
      const question = '[data-question-id], fieldset, .subject-item, .question-item, .question, [contenteditable], [role=textbox]';
      const values = () => [...document.querySelectorAll(selector)].flatMap(el => {
        if (el.closest(question + ', [hidden], [aria-hidden=true]') ||
            el.querySelector('input, textarea, select, [contenteditable]')) return [];
        const text = el.textContent.replace(/\s+/gu, ' ').trim();
        return /^(?:答案|答题记录|答题进度)(?:保存成功|已保存)[。！!]?$/u.test(text) ? [[el, text]] : [];
      });
      let baseline = null;
      let message = '';
      const check = () => {
        if (!message && baseline) {
          for (const [el, text] of values()) {
            if (baseline.get(el) === text || !el.getClientRects().length ||
                (el.checkVisibility ? !el.checkVisibility({visibilityProperty: true, opacityProperty: true}) :
                  ['hidden', 'collapse'].includes(getComputedStyle(el).visibility))) continue;
            message = text;
            break;
          }
        }
        return message;
      };
      // Arm on the first input event from a reviewed, bound answer control.
      // Announcements already present at that point belong to an earlier action.
      const arm = event => {
        if (!baseline && controls.has('c' + nodeId(event.target))) baseline = new Map(values());
      };
      const observer = new MutationObserver(check);
      observer.observe(document.body, {subtree: true, childList: true, characterData: true, attributes: true});
      document.addEventListener('input', arm, true);
      document.addEventListener('change', arm, true);
      window[request.probe] = {check, close: () => {
        check();
        observer.disconnect();
        document.removeEventListener('input', arm, true);
        document.removeEventListener('change', arm, true);
        delete window[request.probe];
        return {message};
      }};
      return {ready: true};
    })(""" + request + ')'


def verify_fill_script(origin, registry, proposals, expected, answers, *, complete=False):
    return _script(origin, registry, 'verify', proposals=proposals, expected=expected, answers=answers, complete=complete)


def adapt_groups(surface, groups):
    """Turn a proposed grouping into an allowlisted DOM request."""
    if not isinstance(groups, list) or not 1 <= len(groups) <= 30:
        raise ValueError('题目分组数量无效。')
    observed = {item['id']: item for item in surface['controls']}
    proposals = []
    used = set()
    for item in groups:
        if not isinstance(item, dict) or item.keys() != {'group', 'controls', 'stem'}:
            raise ValueError('题目分组格式无效。')
        group, controls, stem = item['group'], item['controls'], item['stem']
        if (not isinstance(group, str) or not isinstance(controls, list) or not 1 <= len(controls) <= 20
                or not all(isinstance(cid, str) and cid in observed and cid not in used for cid in controls)
                or len(set(controls)) != len(controls) or not isinstance(stem, str) or not stem.strip()):
            raise ValueError('题目分组引用了无效或重复的控件。')
        context = [next((entry['text'] for entry in observed[cid]['groups'] if entry['id'] == group), '')
                   for cid in controls]
        if not context[0] or any(value != context[0] for value in context) or stem not in context[0]:
            raise ValueError('题干或分组与页面观测不一致。')
        proposals.append(dict(group=group, controls=list(controls), stem=stem,
                              context=context[0], labels=[observed[cid]['label'] for cid in controls]))
        used.update(controls)
    return proposals


def normalize_capture(result, visual_text=None):
    """Flag incomplete content instead of asking the model to reconstruct it."""
    if not isinstance(result, dict):
        raise ValueError('题页没有返回可读取的内容，请重试。')
    if result.get('error'):
        raise ValueError('请在当前雨课堂站点中打开并等待题页加载。')
    if not result.get('questions'):
        raise ValueError('没有识别到题目。请打开实际题页，特殊排版需要验证后适配。')
    questions = []
    for raw in result['questions']:
        question = {**raw, 'options': [dict(option) for option in raw['options']]}
        issues = list(question['issues'])
        for region in result.get('visual', []):
            if region['question'] != question['id']:
                continue
            value = (visual_text or {}).get(region['id'], '')
            if not value:
                issues.append('本机未能识别题目专用字体，请检查中文 OCR 或手动核对')
            if region['field'] == 'options':
                question['options'][region['index']]['text'] = value
            else:
                question[region['field']] = value + region['suffix'] if value else ''
        stem, options = question['stem'], question['options']
        if not stem:
            issues.append('题干缺失')
        if len(stem) > 4000 or any(len(option['text']) > 1000 for option in options):
            issues.append('题干或选项超出读取范围')
        material = question.get('material', '')
        if len(material) > 12000:
            issues.append('共享阅读材料超出读取范围')
        if any(_UNREADABLE.search(value) for value in [stem, material, *(option['text'] for option in options)]):
            issues.append('发现乱码或专用字体编码')
        if question['kind'] in ('single', 'multiple') and len(options) < 2:
            issues.append('可读选项不足')
        questions.append({**question, 'issues': list(dict.fromkeys(issues))})
    warnings = []
    if visual_text:
        warnings.append('部分题干或选项由本机 OCR 识别，请核对数字、符号和专有名词。')
    if result.get('truncated'):
        warnings.append('只读取当前页面前 80 道可见题。')
    if result.get('unreadableFrames'):
        warnings.append('存在无法读取的内嵌页面，识别结果可能不完整。')
    return questions, warnings
