// ==UserScript==
// @name         飞书多维表格 · 视频任务认领助手
// @namespace    https://github.com/Se1F9527/feishu-video-claim
// @version      0.2.5
// @description  在飞书多维表格里逐行打开附件视频读取时长，挑出短视频并把姓名回填到标注者列。纯前端模拟人工操作，不调用开放平台接口，不需要企业授权。
// @author       Se1F9527
// @match        https://*.feishu.cn/*
// @match        https://*.larksuite.com/*
// @match        https://*.f.mioffice.cn/*
// @grant        none
// @run-at       document-idle
// ==/UserScript==

/*
 * 设计取舍
 * 1. 不依赖易变的类名：行/单元格优先用 data-row-id / data-field-id 这类语义属性，
 *    取不到时退化为结构推断，把推断结果写进「诊断」输出，便于按真实页面校准。
 * 2. 时长一律读 <video> 元素的 duration，不解析界面文字；流式视频 duration 为
 *    Infinity 时用 seek 兜底。
 * 3. 扫描与写入分成两段：先把所有空行的时长量完，再统一写入，把「可能覆盖别人」
 *    的时间窗压到最短；写入前重新定位该行并复核标注者仍为空，写完回读校验。
 * 4. 虚拟滚动：不缓存 DOM 节点，只缓存 rowKey 与文字快照，后续按 key 重新滚动定位。
 */

(function () {
  'use strict';

  const STORAGE_KEY = 'fvc:config';
  const LOG_KEY = 'fvc:log';
  const RESULT_KEY = 'fvc:result';
  const VERSION = '0.2.5';

  // 注入标记：用来在控制台快速确认脚本是否在本页生效
  document.documentElement.setAttribute('data-fvc', VERSION);
  console.log(`[FVC] 脚本已注入 v${VERSION}，地址：${location.href}`);

  const DEFAULTS = {
    name: '',
    mode: 'shortest',      // shortest | range
    minSeconds: 2,         // shortest 模式下作为地板，排除空片
    maxSeconds: 12,        // range 模式的上限
    topN: 10,
    maxClaims: 10,
    colAttachment: 2,      // 1-based，视频附件列
    colAnnotator: 4,       // 1-based，标注员列
    colLabel: 1,           // 1-based，任务标识列
    dryRun: true,
    delayMin: 700,
    delayMax: 1400,
    maxRows: 400,
  };

  let cfg = loadConfig();
  let running = false;
  let paused = false;
  let hitRowCap = false;

  // ------------------------------------------------------------------ 基础工具

  const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
  const rand = (min, max) => min + Math.random() * (max - min);
  const jitter = () => sleep(rand(cfg.delayMin, cfg.delayMax));
  const fmt = (seconds) => (seconds === null || seconds === undefined ? '未知' : `${Math.round(seconds * 100) / 100}s`);

  function loadConfig() {
    try {
      return Object.assign({}, DEFAULTS, JSON.parse(localStorage.getItem(STORAGE_KEY) || '{}'));
    } catch (err) {
      return Object.assign({}, DEFAULTS);
    }
  }

  function saveConfig() {
    try {
      localStorage.setItem(STORAGE_KEY, JSON.stringify(cfg));
    } catch (err) {
      /* 隐私模式下可能不可写，忽略 */
    }
  }

  function isVisible(el) {
    if (!el || !el.getBoundingClientRect) return false;
    const rect = el.getBoundingClientRect();
    return rect.width > 0 && rect.height > 0;
  }

  function textOf(el) {
    return (el && el.innerText ? el.innerText : '').replace(/\s+/g, ' ').trim();
  }

  // ------------------------------------------------------------------ 行与单元格

  let workDoc = document;

  function allRoots() {
    const roots = [];
    const queue = [document];
    const seen = new Set();
    while (queue.length) {
      const root = queue.shift();
      if (!root || seen.has(root)) continue;
      seen.add(root);
      roots.push(root);
      let nodes;
      try {
        nodes = root.querySelectorAll('*');
      } catch (err) {
        continue;
      }
      nodes.forEach((el) => {
        try {
          if (el.shadowRoot) queue.push(el.shadowRoot);
        } catch (err) {
          /* 忽略 */
        }
        if (el.tagName === 'IFRAME') {
          try {
            if (el.contentDocument) queue.push(el.contentDocument);
          } catch (err) {
            /* 跨域 */
          }
        }
      });
    }
    return roots;
  }

  function allVideos() {
    const found = [];
    allRoots().forEach((root) => {
      try {
        Array.from(root.querySelectorAll('video')).forEach((video) => {
          if (isVisible(video)) found.push(video);
        });
      } catch (err) {
        /* 忽略 */
      }
    });
    return found;
  }

  function activeEl() {
    return (workDoc && workDoc.activeElement) || document.activeElement;
  }

  function findScroller() {
    const rows = findRows();
    if (!rows.length) return null;
    let node = rows[0].parentElement;
    while (node) {
      const view = (node.ownerDocument && node.ownerDocument.defaultView) || window;
      const style = view.getComputedStyle(node);
      if (/(auto|scroll)/.test(style.overflowY) && node.scrollHeight > node.clientHeight + 20) return node;
      node = node.parentElement || (node.parentNode && node.parentNode.host) || null;
    }
    return null;
  }

  function findRows() {
    for (const root of allRoots()) {
      let rows = [];
      try {
        rows = Array.from(root.querySelectorAll('[data-row-id]'));
        if (!rows.length) rows = Array.from(root.querySelectorAll('[role="row"]'));
        if (!rows.length) {
          // 结构推断：含多个子元素、且内部出现 data-field-id 的容器
          rows = Array.from(root.querySelectorAll('div')).filter(
            (el) => el.children.length >= 3 && el.querySelector('[data-field-id]')
          );
        }
      } catch (err) {
        continue;
      }
      const visible = rows.filter(isVisible);
      if (visible.length) {
        workDoc = root;
        return visible;
      }
    }
    return [];
  }

  function cellsOf(row) {
    if (!row) return [];
    const byField = Array.from(row.querySelectorAll('[data-field-id]')).filter(
      (el) => el.closest('[data-row-id]') === row || !row.hasAttribute('data-row-id')
    );
    if (byField.length >= 3) return byField;
    return Array.from(row.children).filter((el) => el.nodeType === 1);
  }

  function rowKey(row) {
    if (!row) return '';
    return (
      row.getAttribute('data-row-id') ||
      row.getAttribute('data-record-id') ||
      row.getAttribute('data-index') ||
      row.id ||
      ''
    );
  }

  function cellText(cells, index) {
    const cell = cells[index - 1];
    return textOf(cell);
  }

  function hasMedia(cell) {
    if (!cell) return false;
    return !!(cell.querySelector('img') || cell.querySelector('video') || /附件|视频/.test(cell.getAttribute('class') || ''));
  }

  async function collectRows(onProgress) {
    const seen = new Map();
    hitRowCap = false;
    const scroller = findScroller();
    if (scroller) scroller.scrollTop = 0;
    await sleep(400);

    let stagnant = 0;
    for (let screen = 0; screen < 300; screen++) {
      let added = 0;
      for (const row of findRows()) {
        const key = rowKey(row);
        if (!key || seen.has(key)) continue;
        const cells = cellsOf(row);
        seen.set(key, {
          key,
          label: cellText(cells, cfg.colLabel) || key,
          annotator: cellText(cells, cfg.colAnnotator),
          hasMedia: hasMedia(cells[cfg.colAttachment - 1]),
        });
        added++;
        if (seen.size >= cfg.maxRows) {
          hitRowCap = true;
          break;
        }
      }

      onProgress && onProgress(`已收集 ${seen.size} 行（第 ${screen + 1} 屏，本屏新增 ${added}）`);
      if (hitRowCap || !scroller) break;
      stagnant = added ? 0 : stagnant + 1;
      if (stagnant >= 3) break;

      const before = scroller.scrollTop;
      scroller.scrollTop = before + Math.max(240, scroller.clientHeight * 0.8);
      await sleep(320);
      if (scroller.scrollTop === before && stagnant >= 1) break;
    }
    return Array.from(seen.values());
  }

  async function locateRow(key, maxScreens = 60) {
    const scroller = findScroller();
    if (scroller) scroller.scrollTop = 0;
    await sleep(280);

    for (let screen = 0; screen < maxScreens; screen++) {
      const hit = findRows().find((row) => rowKey(row) === key);
      if (hit) return hit;
      if (!scroller) return null;
      const before = scroller.scrollTop;
      scroller.scrollTop = before + Math.max(240, scroller.clientHeight * 0.7);
      await sleep(300);
      if (scroller.scrollTop === before) return null;
    }
    return null;
  }

  // ------------------------------------------------------------------ 视频时长

  async function openPreview(cell) {
    const target = cell.querySelector('img') || cell.querySelector('[class*="attach"]') || cell;
    target.scrollIntoView({ block: 'center' });
    await sleep(180);

    target.dispatchEvent(new MouseEvent('click', { bubbles: true, cancelable: true, view: window }));
    if (await waitForVideo(1500)) return true;

    // 单击只是选中时，用双击兜底
    target.dispatchEvent(new MouseEvent('dblclick', { bubbles: true, cancelable: true, view: window }));
    return !!(await waitForVideo(4000));
  }

  async function waitForVideo(timeout) {
    const start = Date.now();
    while (Date.now() - start < timeout) {
      const video = allVideos()[0];
      if (video) return video;
      await sleep(150);
    }
    return null;
  }

  async function readDuration(video) {
    if (Number.isFinite(video.duration) && video.duration > 0) return video.duration;

    await new Promise((resolve) => {
      const done = () => {
        video.removeEventListener('loadedmetadata', done);
        resolve();
      };
      video.addEventListener('loadedmetadata', done);
      setTimeout(done, 3000);
    });
    if (Number.isFinite(video.duration) && video.duration > 0) return video.duration;

    // 流式视频常见 duration 为 Infinity，seek 到极大值触发浏览器探测真实时长
    try {
      video.currentTime = 1e101;
      await sleep(500);
      if (Number.isFinite(video.duration) && video.duration > 0) return video.duration;
    } catch (err) {
      /* 忽略 */
    }
    return null;
  }

  async function closePreview() {
    for (const type of ['keydown', 'keyup']) {
      allRoots().forEach((root) => {
        try {
          root.dispatchEvent(
            new KeyboardEvent(type, { key: 'Escape', code: 'Escape', keyCode: 27, which: 27, bubbles: true })
          );
        } catch (err) {
          /* 忽略 */
        }
      });
    }
    await sleep(280);
    if (!allVideos().length) return;

    const closers = [];
    allRoots().forEach((root) => {
      try {
        Array.from(root.querySelectorAll('[class*="close"],[aria-label*="关闭"],[aria-label*="Close"]')).forEach((el) => {
          closers.push(el);
        });
      } catch (err) {
        /* 忽略 */
      }
    });
    const button = closers.find(isVisible);
    if (button) {
      button.click();
      await sleep(280);
    }
  }

  // ------------------------------------------------------------------ 写入

  async function typeInto(editor, text) {
    if (!editor) return false;
    const box =
      editor.tagName === 'TEXTAREA' || editor.tagName === 'INPUT'
        ? editor
        : editor.querySelector && editor.querySelector('textarea,input,[contenteditable="true"]');

    if (box && (box.tagName === 'TEXTAREA' || box.tagName === 'INPUT')) {
      const proto = box.tagName === 'TEXTAREA' ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
      Object.getOwnPropertyDescriptor(proto, 'value').set.call(box, text);
      box.dispatchEvent(new Event('input', { bubbles: true }));
      box.dispatchEvent(new Event('change', { bubbles: true }));
      return true;
    }

    const editable = box && box.isContentEditable ? box : editor.isContentEditable ? editor : null;
    if (!editable) return false;
    editable.focus();
    document.execCommand('selectAll', false, null);
    document.execCommand('insertText', false, text);
    return true;
  }

  async function claimRow(key, name) {
    const row = await locateRow(key);
    if (!row) return { ok: false, reason: '重新定位不到该行' };

    let cells = cellsOf(row);
    const cell = cells[cfg.colAnnotator - 1];
    if (!cell) return { ok: false, reason: '找不到标注者单元格' };

    const existing = textOf(cell);
    if (existing) return { ok: false, reason: `已被占用：${existing}` };

    cell.scrollIntoView({ block: 'center' });
    await sleep(150);
    cell.dispatchEvent(new MouseEvent('mousedown', { bubbles: true }));
    cell.dispatchEvent(new MouseEvent('mouseup', { bubbles: true }));
    cell.dispatchEvent(new MouseEvent('click', { bubbles: true }));
    await sleep(200);
    cell.dispatchEvent(new MouseEvent('dblclick', { bubbles: true, cancelable: true, view: window }));
    await sleep(300);

    if (!(await typeInto(activeEl(), name))) {
      return { ok: false, reason: '无法进入单元格编辑态' };
    }

    const target = activeEl();
    target.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', code: 'Enter', keyCode: 13, which: 13, bubbles: true }));
    target.dispatchEvent(new KeyboardEvent('keyup', { key: 'Enter', code: 'Enter', keyCode: 13, which: 13, bubbles: true }));
    await sleep(450);

    cells = cellsOf(row);
    const after = textOf(cells[cfg.colAnnotator - 1] || cell);
    if (after.includes(name)) return { ok: true };
    return { ok: false, reason: `写入后回读不一致：${after || '（空）'}` };
  }

  // ------------------------------------------------------------------ 主流程

  function pickCandidates(records) {
    const usable = records.filter((row) => row.duration !== null && row.duration !== undefined);
    if (cfg.mode === 'shortest') {
      const ordered = usable.filter((row) => row.duration >= cfg.minSeconds).sort((a, b) => a.duration - b.duration);
      return ordered.slice(0, Math.min(cfg.topN, cfg.maxClaims));
    }
    const inRange = usable.filter((row) => row.duration >= cfg.minSeconds && row.duration <= cfg.maxSeconds);
    return inRange.sort((a, b) => a.duration - b.duration).slice(0, cfg.maxClaims);
  }

  async function measureAll(onProgress) {
    const rows = await collectRows(onProgress);
    if (hitRowCap) {
      log(`⚠ 已收集到上限 ${cfg.maxRows} 行仍未到底，说明当前视图行数很多`);
      log('为免把整张表都量一遍（十几分钟起步），已停止。');
      log('请先在表格顶部筛选出要处理的范围（例如「标注者 为空」），保存为个人视图后再扫描。');
      setStatus('请先筛选视图');
      return null;
    }

    const empties = rows.filter((row) => !row.annotator && row.hasMedia);
    log(`共 ${rows.length} 行，标注者为空且有附件 ${empties.length} 行`);

    const measured = [];
    for (let i = 0; i < empties.length; i++) {
      if (paused) {
        log('已暂停');
        break;
      }
      const row = empties[i];
      onProgress && onProgress(`测量中 ${i + 1}/${empties.length}：${row.label}`);

      const el = await locateRow(row.key);
      if (!el) {
        measured.push({ ...row, duration: null, note: '定位失败' });
        log(`✗ ${row.label}：定位失败`);
        continue;
      }
      const cell = cellsOf(el)[cfg.colAttachment - 1];
      if (!cell) {
        measured.push({ ...row, duration: null, note: '附件列缺失' });
        log(`✗ ${row.label}：找不到附件单元格`);
        continue;
      }

      const opened = await openPreview(cell);
      if (!opened) {
        measured.push({ ...row, duration: null, note: '预览未打开' });
        log(`✗ ${row.label}：预览未打开`);
        await closePreview();
        await jitter();
        continue;
      }

      const video = await waitForVideo(4000);
      const duration = video ? await readDuration(video) : null;
      measured.push({ ...row, duration, note: duration === null ? '时长未知' : '' });
      log(`${duration === null ? '?' : '✓'} ${row.label}：${fmt(duration)}`);
      await closePreview();
      await jitter();
    }

    localStorage.setItem(RESULT_KEY, JSON.stringify(measured));
    return measured;
  }

  async function runScan() {
    if (running) return log('已有任务在跑');
    running = true;
    paused = false;
    try {
      const measured = await measureAll((msg) => setStatus(msg));
      if (!measured) {
        log('扫描中止：未写入任何单元格');
        return;
      }
      const candidates = pickCandidates(measured);
      log('');
      log(`== 候选 ${candidates.length} 条（模式：${cfg.mode}）==`);
      candidates.forEach((row) => log(`  ${row.label}｜${fmt(row.duration)}`));
      const unknown = measured.filter((row) => row.duration === null || row.duration === undefined);
      if (unknown.length) log(`另有 ${unknown.length} 条读不出时长，已跳过`);
      log('扫描结束：未写入任何单元格');
      setStatus('扫描完成');
    } catch (err) {
      log(`扫描异常：${err.message}`);
      setStatus('出错');
    } finally {
      running = false;
    }
  }

  async function runClaim() {
    if (running) return log('已有任务在跑');
    if (!cfg.name.trim()) return alert('先在面板里填你的姓名');

    const stored = localStorage.getItem(RESULT_KEY);
    let measured = [];
    try {
      measured = stored ? JSON.parse(stored) : [];
    } catch (err) {
      measured = [];
    }
    if (!measured.length) return log('还没有测量结果，先点「扫描」');

    const candidates = pickCandidates(measured);
    if (!candidates.length) return log('没有符合条件的候选，调一下阈值或模式');

    log('');
    log(`准备写入 ${candidates.length} 条，姓名「${cfg.name}」${cfg.dryRun ? '（只预览，不写入）' : ''}`);
    candidates.forEach((row) => log(`  ${row.label}｜${fmt(row.duration)}`));
    if (cfg.dryRun) return log('已开启「只预览不写入」，本次未改动表格');

    running = true;
    paused = false;
    let ok = 0;
    try {
      for (const row of candidates) {
        if (paused) {
          log('已暂停');
          break;
        }
        const result = await claimRow(row.key, cfg.name.trim());
        if (result.ok) {
          ok++;
          log(`✓ ${row.label}｜${fmt(row.duration)}｜已写入`);
        } else {
          log(`✗ ${row.label}：${result.reason}`);
        }
        await jitter();
      }
      setStatus(`完成：成功 ${ok}/${candidates.length}`);
    } catch (err) {
      log(`认领异常：${err.message}`);
      setStatus('出错');
    } finally {
      running = false;
    }
  }

  // ------------------------------------------------------------------ 诊断

  function describeDocument(doc, name) {
    const lines = [];
    let total = 0;
    let canvas = 0;
    let imgs = 0;
    let videos = 0;
    try {
      total = doc.querySelectorAll('*').length;
      canvas = doc.querySelectorAll('canvas').length;
      imgs = doc.querySelectorAll('img').length;
      videos = doc.querySelectorAll('video').length;
    } catch (err) {
      return [`${name}：不可访问（跨域）`];
    }
    lines.push(`${name}：元素 ${total}｜canvas ${canvas}｜img ${imgs}｜video ${videos}`);

    const attrs = {};
    try {
      doc.querySelectorAll('*').forEach((el) => {
        const list = el.attributes || [];
        for (let i = 0; i < list.length; i++) {
          const attrName = list[i].name;
          if (/row|record|cell|grid|field/i.test(attrName)) {
            attrs[attrName] = (attrs[attrName] || 0) + 1;
          }
        }
      });
    } catch (err) {
      /* 忽略 */
    }
    const sorted = Object.entries(attrs).sort((a, b) => b[1] - a[1]).slice(0, 6);
    lines.push(
      sorted.length ? `语义属性：${sorted.map(([key, count]) => `${key}×${count}`).join(' ')}` : '语义属性：一个都没有'
    );

    let best = null;
    try {
      doc.querySelectorAll('div').forEach((el) => {
        if (el.scrollHeight > el.clientHeight + 40 && el.clientHeight > 80) {
          if (!best || el.scrollHeight > best.scrollHeight) best = el;
        }
      });
    } catch (err) {
      /* 忽略 */
    }
    if (best) {
      const cls = (best.getAttribute('class') || '').slice(0, 50);
      lines.push(`可滚动：scrollH=${best.scrollHeight} clientH=${best.clientHeight} class=${cls || '无'}`);
    } else {
      lines.push('可滚动容器：未找到');
    }
    return lines;
  }

  async function runDiagnose() {
    log('== 诊断 ==');
    describeDocument(document, '主页').forEach((line) => log(line));

    const hosts = [];
    const customs = new Set();
    try {
      document.querySelectorAll('*').forEach((el) => {
        if (el.shadowRoot) hosts.push(el.tagName.toLowerCase());
        const tag = el.tagName.toLowerCase();
        if (tag.includes('-')) customs.add(tag);
      });
    } catch (err) {
      /* 忽略 */
    }
    log(`开放 shadow 宿主：${hosts.length} 个 ${hosts.slice(0, 4).join(',')}`);
    log(`自定义元素：${Array.from(customs).slice(0, 8).join(',') || '无'}`);
    log(`可遍历根数：${allRoots().length}`);

    const frames = Array.from(document.querySelectorAll('iframe'));
    log(`iframe：${frames.length} 个`);
    frames.slice(0, 5).forEach((frame, index) => {
      const src = (frame.getAttribute('src') || '').slice(0, 70);
      let accessible = false;
      try {
        accessible = !!frame.contentDocument;
      } catch (err) {
        accessible = false;
      }
      log(`  #${index + 1} 可访问=${accessible ? '是' : '否'} src=${src}`);
      if (accessible) {
        describeDocument(frame.contentDocument, `  帧${index + 1}`).forEach((line) => log(line));
      }
    });

    const rows = findRows();
    log(`findRows()：${rows.length} 行`);
    log(`生效根：${workDoc === document ? '主页面' : workDoc.host ? 'shadow 内' : 'iframe 内'}`);
    if (!rows.length) {
      log(hosts.length ? '有开放 shadow 但内部无行结构：表格可能在闭合 shadow 或画布内。' : '无开放 shadow：表格很可能在闭合 shadow 或画布内，DOM 方式不可行。');
    }

    const report = { version: VERSION, url: location.href, rows: rows.length, frames: frames.length };
    try {
      await navigator.clipboard.writeText(JSON.stringify(report, null, 2));
      log('已复制摘要到剪贴板；完整结论看上面几行');
    } catch (err) {
      console.log('[FVC诊断]', report);
    }
  }

  // ------------------------------------------------------------------ 面板

  const panel = document.createElement('div');
  const logBox = document.createElement('div');
  let statusEl = null;

  function log(message) {
    const line = document.createElement('div');
    line.textContent = `[${new Date().toLocaleTimeString()}] ${message}`;
    logBox.appendChild(line);
    logBox.scrollTop = logBox.scrollHeight;
    const lines = Array.from(logBox.children);
    if (lines.length > 400) lines.slice(0, lines.length - 400).forEach((node) => node.remove());
    try {
      localStorage.setItem(LOG_KEY, logBox.innerText.slice(-20000));
    } catch (err) {
      /* 忽略 */
    }
  }

  function setStatus(message) {
    if (statusEl) statusEl.textContent = message;
  }

  function field(labelText, input) {
    const wrap = document.createElement('label');
    wrap.style.cssText = 'display:flex;align-items:center;gap:6px;margin:3px 0;font-size:12px;';
    const span = document.createElement('span');
    span.textContent = labelText;
    span.style.cssText = 'min-width:64px;color:#555;';
    wrap.appendChild(span);
    wrap.appendChild(input);
    return wrap;
  }

  function makeInput(key, type, width) {
    const input = document.createElement('input');
    input.type = type;
    input.value = cfg[key];
    input.style.cssText = `flex:1;min-width:0;width:${width || 70}px;font-size:12px;padding:2px 4px;border:1px solid #d0d5dd;border-radius:4px;`;
    input.addEventListener('change', () => {
      cfg[key] = type === 'number' ? Number(input.value) : input.value;
      saveConfig();
    });
    return input;
  }

  function makeButton(text, onClick, primary) {
    const button = document.createElement('button');
    button.textContent = text;
    button.style.cssText = `flex:1;font-size:12px;padding:4px 6px;cursor:pointer;border-radius:4px;border:1px solid ${
      primary ? '#3370ff' : '#d0d5dd'
    };background:${primary ? '#3370ff' : '#fff'};color:${primary ? '#fff' : '#333'};`;
    button.addEventListener('click', onClick);
    return button;
  }

  function buildPanel() {
    panel.style.cssText =
      'position:fixed;right:16px;bottom:16px;width:330px;z-index:2147483647;background:#fff;border:1px solid #d0d5dd;' +
      'border-radius:10px;box-shadow:0 6px 24px rgba(0,0,0,.16);font:12px/1.5 -apple-system,"Segoe UI",sans-serif;overflow:hidden;';

    const head = document.createElement('div');
    head.style.cssText = 'display:flex;align-items:center;justify-content:space-between;padding:8px 10px;background:#f5f7fa;border-bottom:1px solid #e4e7ec;cursor:move;';
    head.innerHTML = '<strong style="font-size:12px;">视频任务认领</strong>';
    const collapse = document.createElement('button');
    collapse.textContent = '—';
    collapse.style.cssText = 'border:0;background:transparent;cursor:pointer;font-size:14px;';
    head.appendChild(collapse);

    const body = document.createElement('div');
    body.style.cssText = 'padding:8px 10px;max-height:70vh;overflow:auto;';

    const modeSelect = document.createElement('select');
    modeSelect.style.cssText = 'flex:1;font-size:12px;padding:2px;border:1px solid #d0d5dd;border-radius:4px;';
    [['shortest', '最短优先'], ['range', '时长区间']].forEach(([value, text]) => {
      const option = document.createElement('option');
      option.value = value;
      option.textContent = text;
      if (cfg.mode === value) option.selected = true;
      modeSelect.appendChild(option);
    });
    modeSelect.addEventListener('change', () => {
      cfg.mode = modeSelect.value;
      saveConfig();
    });

    const dryRun = document.createElement('input');
    dryRun.type = 'checkbox';
    dryRun.checked = cfg.dryRun;
    dryRun.addEventListener('change', () => {
      cfg.dryRun = dryRun.checked;
      saveConfig();
    });
    const dryWrap = document.createElement('label');
    dryWrap.style.cssText = 'display:flex;align-items:center;gap:6px;font-size:12px;margin:3px 0;color:#555;';
    dryWrap.appendChild(dryRun);
    dryWrap.appendChild(document.createTextNode('只预览不写入'));

    body.appendChild(field('姓名', makeInput('name', 'text', 120)));
    body.appendChild(field('模式', modeSelect));
    body.appendChild(field('最小秒', makeInput('minSeconds', 'number')));
    body.appendChild(field('最大秒', makeInput('maxSeconds', 'number')));
    body.appendChild(field('取几条', makeInput('topN', 'number')));
    body.appendChild(field('最多写', makeInput('maxClaims', 'number')));
    body.appendChild(field('附件列', makeInput('colAttachment', 'number')));
    body.appendChild(field('标注列', makeInput('colAnnotator', 'number')));
    body.appendChild(field('标识列', makeInput('colLabel', 'number')));
    body.appendChild(dryWrap);

    const actions = document.createElement('div');
    actions.style.cssText = 'display:flex;gap:6px;margin:8px 0 4px;';
    actions.appendChild(makeButton('诊断', runDiagnose));
    actions.appendChild(makeButton('扫描', runScan));
    actions.appendChild(makeButton('认领', runClaim, true));
    body.appendChild(actions);

    const actions2 = document.createElement('div');
    actions2.style.cssText = 'display:flex;gap:6px;margin-bottom:6px;';
    actions2.appendChild(
      makeButton('暂停', () => {
        paused = true;
        setStatus('已请求暂停');
      })
    );
    actions2.appendChild(
      makeButton('复制日志', () => {
        navigator.clipboard.writeText(logBox.innerText).then(() => setStatus('日志已复制'));
      })
    );
    actions2.appendChild(
      makeButton('清空', () => {
        logBox.textContent = '';
        localStorage.removeItem(LOG_KEY);
        localStorage.removeItem(RESULT_KEY);
      })
    );
    body.appendChild(actions2);

    statusEl = document.createElement('div');
    statusEl.textContent = '就绪';
    statusEl.style.cssText = 'font-size:12px;color:#3370ff;margin-bottom:4px;';
    body.appendChild(statusEl);

    logBox.style.cssText =
      'height:150px;overflow:auto;background:#0f172a;color:#cbd5e1;border-radius:6px;padding:6px;font:11px/1.5 Consolas,monospace;white-space:pre-wrap;';
    try {
      logBox.textContent = localStorage.getItem(LOG_KEY) || '';
    } catch (err) {
      /* 忽略 */
    }
    body.appendChild(logBox);

    collapse.addEventListener('click', () => {
      body.style.display = body.style.display === 'none' ? 'block' : 'none';
    });

    // 拖动
    let dragging = false;
    let offsetX = 0;
    let offsetY = 0;
    head.addEventListener('mousedown', (event) => {
      dragging = true;
      offsetX = event.clientX - panel.getBoundingClientRect().left;
      offsetY = event.clientY - panel.getBoundingClientRect().top;
    });
    document.addEventListener('mousemove', (event) => {
      if (!dragging) return;
      panel.style.left = `${event.clientX - offsetX}px`;
      panel.style.top = `${event.clientY - offsetY}px`;
      panel.style.right = 'auto';
      panel.style.bottom = 'auto';
    });
    document.addEventListener('mouseup', () => {
      dragging = false;
    });

    panel.appendChild(head);
    panel.appendChild(body);
    document.body.appendChild(panel);

    setTimeout(() => {
      if (!findRows().length) {
        setStatus('未识别到表格行：请确认当前是多维表格页面');
        log('未识别到 [data-row-id] 行元素，可能不在多维表格页，或表格尚未加载完成');
      }
    }, 3000);
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', buildPanel);
  } else {
    buildPanel();
  }
})();
