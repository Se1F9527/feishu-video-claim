// ==UserScript==
// @name         飞书多维表格 · 视频任务认领助手
// @namespace    https://github.com/Se1F9527/feishu-video-claim
// @version      0.3.2
// @description  从飞书多维表格自身的数据请求里取出记录与附件地址，在本地测出视频时长并排序，输出「最省力的 N 条」清单。只读，不改表格。
// @author       Se1F9527
// @match        https://*.feishu.cn/base/*
// @match        https://*.feishu.cn/wiki/*
// @match        https://*.larksuite.com/base/*
// @match        https://*.larksuite.com/wiki/*
// @grant        none
// @run-at       document-start
// ==/UserScript==

/*
 * 为什么改成抓请求
 * ----------------
 * 实测该表格是多维表格的「画布渲染」模式：DOM 里没有行、没有单元格、没有任何
 * data-row-id / data-field-id，连 shadow DOM 也没有。所以定位单元格、点开预览、
 * 输入文字这条路在结构上不成立。
 *
 * 但数据总要经过网络。脚本在页面加载前接管 fetch / XHR，把表格自己拉取的记录
 * JSON 留下来，于是能拿到：记录 ID、各字段值（含「标注员」）、视频附件的下载地址。
 * 时长用隐藏的 <video> 元素读元数据，不下载完整视频。
 *
 * 写入仍然手动：因为表格是画布，脚本无法可靠地定位单元格，硬写会有写错行的风险。
 * 而挑短视频才是耗时的部分，填名字只需点几下。
 */

(function () {
  'use strict';

  const VERSION = '0.3.2';
  const RESULT_KEY = 'fvc:result:v3';

  const MAX_PAYLOADS = 30;
  const payloads = [];
  const requestLog = [];
  let records = [];
  let measured = [];
  let busy = false;

  document.documentElement.setAttribute('data-fvc', VERSION);
  console.log(`[FVC] 已注入 v${VERSION}（抓包模式），地址：${location.href}`);

  // ------------------------------------------------------------------ 抓包

  function looksInteresting(url) {
    return /record|bitable|base_?api|\/api\//i.test(String(url || ''));
  }

  function collectRecordArrays(node, out) {
    if (!node || typeof node !== 'object') return;
    if (Array.isArray(node)) {
      const first = node[0];
      const isRecord =
        first &&
        typeof first === 'object' &&
        (first.record_id || first.recordId) &&
        (first.fields || first.field_values);
      if (node.length && isRecord) out.push(node);
      node.forEach((item) => collectRecordArrays(item, out));
      return;
    }
    Object.keys(node).forEach((key) => collectRecordArrays(node[key], out));
  }

  function noteRequest(entry) {
    requestLog.push(entry);
    if (requestLog.length > 80) requestLog.shift();
  }

  function sniff(url, text) {
    if (!text || typeof text !== 'string') return;
    if (text.length < 40 || text.length > 30 * 1024 * 1024) return;
    if (!looksInteresting(url)) return;
    let json;
    try {
      json = JSON.parse(text);
    } catch (err) {
      return;
    }
    const found = [];
    collectRecordArrays(json, found);
    if (!found.length) return;

    payloads.push({ url: String(url), at: Date.now(), count: found.length, json });
    if (payloads.length > MAX_PAYLOADS) payloads.shift();
    refreshFromPayloads();
    setStatus(`已捕获 ${records.length} 条记录`);
  }

  function patchFetch() {
    if (!window.fetch || window.fetch.__fvc) return;
    const original = window.fetch;
    const wrapped = function (...args) {
      const promise = original.apply(this, args);
      promise
        .then((response) => {
          try {
            const url = typeof args[0] === 'string' ? args[0] : args[0] && args[0].url;
            let type = '';
            try {
              type = (response.headers.get('content-type') || '').split(';')[0];
            } catch (err) {
              type = '';
            }
            noteRequest({ kind: 'fetch', url: String(url), status: response.status, type });
            response
              .clone()
              .text()
              .then((text) => sniff(url, text))
              .catch(() => {});
          } catch (err) {
            /* 忽略 */
          }
        })
        .catch(() => {});
      return promise;
    };
    wrapped.__fvc = true;
    window.fetch = wrapped;
  }

  function patchXhr() {
    const proto = window.XMLHttpRequest && window.XMLHttpRequest.prototype;
    if (!proto || proto.__fvc) return;
    const originalOpen = proto.open;
    const originalSend = proto.send;
    proto.open = function (method, url, ...rest) {
      this.__fvcUrl = url;
      return originalOpen.call(this, method, url, ...rest);
    };
    proto.send = function (...args) {
      this.addEventListener('load', () => {
        try {
          if (this.responseType === '' || this.responseType === 'text') {
            sniff(this.__fvcUrl, this.responseText);
          } else if (this.responseType === 'json') {
            const text = this.response ? JSON.stringify(this.response) : '';
            sniff(this.__fvcUrl, text);
          }
        } catch (err) {
          /* 忽略 */
        }
      });
      return originalSend.apply(this, args);
    };
    proto.__fvc = true;
  }

  function patchWebSocket() {
    const Original = window.WebSocket;
    if (!Original || Original.__fvc) return;
    const Wrapped = function (url, protocols) {
      const socket = protocols ? new Original(url, protocols) : new Original(url);
      try {
        socket.addEventListener('message', (event) => {
          if (typeof event.data === 'string' && event.data.length > 200) {
            noteRequest({ kind: 'ws-text', url: String(url).slice(0, 80), status: 0 });
            sniff(String(url), event.data);
          } else {
            noteRequest({ kind: 'ws-binary', url: String(url).slice(0, 80), status: 0 });
          }
        });
      } catch (err) {
        /* 忽略 */
      }
      return socket;
    };
    Wrapped.prototype = Original.prototype;
    Wrapped.__fvc = true;
    window.WebSocket = Wrapped;
  }

  patchFetch();
  patchXhr();
  patchWebSocket();

  // ------------------------------------------------------------------ 记录归一化

  function cellText(value) {
    if (value === null || value === undefined) return '';
    if (typeof value === 'string') return value.trim();
    if (typeof value === 'number' || typeof value === 'boolean') return String(value);
    if (Array.isArray(value)) return value.map(cellText).filter(Boolean).join(' ');
    if (typeof value === 'object') {
      for (const key of ['text', 'name', 'value', 'en_name']) {
        if (value[key] !== undefined && value[key] !== '') return cellText(value[key]);
      }
      return '';
    }
    return '';
  }

  function pickAttachmentField(fields) {
    return Object.keys(fields).find(
      (key) => Array.isArray(fields[key]) && fields[key].some((item) => item && item.file_token)
    );
  }

  function pickAnnotatorField(fields) {
    const keys = Object.keys(fields);
    const exact = keys.find((key) => /标注员|标注者|标注人|处理人/.test(key));
    if (exact) return exact;
    return keys.find((key) => /标注/.test(key) && !Array.isArray(fields[key]));
  }

  function pickLabelField(fields, exclude) {
    const keys = Object.keys(fields).filter((key) => !exclude.includes(key));
    const text = keys.find((key) => /文本|编号|序号|ID|id/.test(key));
    return text || keys[0] || '';
  }

  function normalize(list) {
    const out = [];
    const seen = new Set();
    list.forEach((item) => {
      const id = item.record_id;
      if (!id || seen.has(id)) return;
      seen.add(id);
      const fields = item.fields || {};
      const attachKey = pickAttachmentField(fields);
      const annotatorKey = pickAnnotatorField(fields);
      const labelKey = pickLabelField(fields, [attachKey, annotatorKey].filter(Boolean));

      const files = (attachKey ? fields[attachKey] : []) || [];
      const usable = files
        .filter((file) => file && file.file_token)
        .map((file) => ({
          name: String(file.name || file.file_name || ''),
          token: String(file.file_token),
          url: String(file.url || file.tmp_url || ''),
        }));

      out.push({
        id,
        label: cellText(fields[labelKey]) || id,
        annotator: annotatorKey ? cellText(fields[annotatorKey]).trim() : '',
        files: usable,
        attachmentField: attachKey || '',
        annotatorField: annotatorKey || '',
        labelField: labelKey,
      });
    });
    return out;
  }

  function refreshFromPayloads() {
    const merged = [];
    payloads.forEach((payload) => {
      const lists = [];
      collectRecordArrays(payload.json, lists);
      lists.forEach((list) => merged.push(...list));
    });
    records = normalize(merged);
  }

  // ------------------------------------------------------------------ 时长

  function measureByVideo(url) {
    return new Promise((resolve) => {
      const video = document.createElement('video');
      video.preload = 'metadata';
      video.muted = true;
      video.style.cssText = 'position:fixed;left:-9999px;width:1px;height:1px;opacity:0;';

      let settled = false;
      const finish = (value) => {
        if (settled) return;
        settled = true;
        try {
          video.removeAttribute('src');
          video.load();
          video.remove();
        } catch (err) {
          /* 忽略 */
        }
        resolve(value);
      };

      video.addEventListener('loadedmetadata', () => {
        if (Number.isFinite(video.duration) && video.duration > 0) finish(Math.round(video.duration * 100) / 100);
        else finish(null);
      });
      video.addEventListener('error', () => finish(null));
      setTimeout(() => finish(null), 20000);

      (document.body || document.documentElement).appendChild(video);
      video.src = url;
    });
  }

  async function measureAll() {
    if (busy) return log('已有任务在跑');
    const targets = records.filter((row) => !row.annotator && row.files.length && row.files[0].url);
    if (!targets.length) {
      log('没有可测量的记录：可能还没抓到数据，或附件没有下载地址。');
      log('先刷新一次表格页（脚本要在页面加载前接管请求），再点「读取记录」。');
      return;
    }

    busy = true;
    measured = [];
    try {
      for (let i = 0; i < targets.length; i++) {
        const row = targets[i];
        setStatus(`测量中 ${i + 1}/${targets.length}：${row.label}`);
        const seconds = await measureByVideo(row.files[0].url);
        measured.push({ ...row, duration: seconds });
        log(seconds === null ? `? ${row.label}：读不出时长` : `${row.label}：${seconds}s`);
        await new Promise((resolve) => setTimeout(resolve, 200));
      }
      localStorage.setItem(RESULT_KEY, JSON.stringify(measured));
      renderResults();
      setStatus(`测量完成：${measured.filter((row) => row.duration !== null).length}/${measured.length} 条有时长`);
    } finally {
      busy = false;
    }
  }

  // ------------------------------------------------------------------ 界面

  const panel = document.createElement('div');
  const logBox = document.createElement('div');
  const resultBox = document.createElement('div');
  let statusEl = null;

  function log(message) {
    const line = document.createElement('div');
    line.textContent = `[${new Date().toLocaleTimeString()}] ${message}`;
    logBox.appendChild(line);
    logBox.scrollTop = logBox.scrollHeight;
  }

  function setStatus(message) {
    if (statusEl) statusEl.textContent = message;
  }

  function sortedResults() {
    return measured
      .filter((row) => row.duration !== null && row.duration !== undefined)
      .sort((a, b) => a.duration - b.duration);
  }

  function renderResults() {
    const rows = sortedResults();
    const unknown = measured.filter((row) => row.duration === null).length;
    resultBox.textContent = '';

    const head = document.createElement('div');
    head.textContent = `空标注 ${records.filter((row) => !row.annotator).length} 条｜测出 ${rows.length} 条${unknown ? `｜读不出 ${unknown} 条` : ''}`;
    head.style.cssText = 'color:#3370ff;margin-bottom:4px;';
    resultBox.appendChild(head);

    rows.slice(0, 30).forEach((row, index) => {
      const line = document.createElement('div');
      line.style.cssText = `padding:2px 4px;border-radius:3px;${index < 10 ? 'background:#eef4ff;' : ''}`;
      line.textContent = `${index + 1}. ${row.duration}s｜${row.label}`;
      resultBox.appendChild(line);
    });
  }

  function makeButton(text, handler, primary) {
    const button = document.createElement('button');
    button.textContent = text;
    button.style.cssText = `flex:1;font-size:12px;padding:4px 6px;cursor:pointer;border-radius:4px;border:1px solid ${
      primary ? '#3370ff' : '#d0d5dd'
    };background:${primary ? '#3370ff' : '#fff'};color:${primary ? '#fff' : '#333'};`;
    button.addEventListener('click', handler);
    return button;
  }

  function buildPanel() {
    panel.style.cssText =
      'position:fixed;right:16px;bottom:16px;width:340px;z-index:2147483647;background:#fff;border:1px solid #d0d5dd;' +
      'border-radius:10px;box-shadow:0 6px 24px rgba(0,0,0,.16);font:12px/1.5 -apple-system,"Segoe UI",sans-serif;overflow:hidden;';

    const head = document.createElement('div');
    head.style.cssText =
      'display:flex;align-items:center;justify-content:space-between;padding:8px 10px;background:#f5f7fa;border-bottom:1px solid #e4e7ec;';
    head.innerHTML = `<strong style="font-size:12px;">视频任务认领 <span style="color:#999;font-weight:400;">v${VERSION}</span></strong>`;

    const body = document.createElement('div');
    body.style.cssText = 'padding:8px 10px;max-height:72vh;overflow:auto;';

    statusEl = document.createElement('div');
    statusEl.textContent = records.length ? `已捕获 ${records.length} 条记录` : '等待表格拉取数据…';
    statusEl.style.cssText = 'font-size:12px;color:#3370ff;margin-bottom:6px;';

    const actions = document.createElement('div');
    actions.style.cssText = 'display:flex;gap:6px;margin-bottom:6px;';
    actions.appendChild(
      makeButton('读取记录', () => {
        refreshFromPayloads();
        renderResults();
        log(`重新解析：${records.length} 条记录，其中标注为空的 ${records.filter((row) => !row.annotator).length} 条`);
        setStatus(`已捕获 ${records.length} 条`);
      })
    );
    actions.appendChild(makeButton('测量时长', measureAll, true));

    const actions2 = document.createElement('div');
    actions2.style.cssText = 'display:flex;gap:6px;margin-bottom:6px;';
    actions2.appendChild(
      makeButton('复制清单', () => {
        const text = sortedResults()
          .map((row, index) => `${index + 1}. ${row.duration}s\t${row.label}`)
          .join('\n');
        navigator.clipboard.writeText(text).then(() => setStatus('清单已复制'));
      })
    );
    actions2.appendChild(
      makeButton('填充诊断', () => {
        const sample = records[0];
        log('== 诊断 ==');
        log(`捕获响应 ${payloads.length} 个，记录 ${records.length} 条`);
        log(`记录到的请求 ${requestLog.length} 个：`);
        const httpCalls = requestLog.filter((entry) => entry.kind === 'fetch');
        const wsCalls = requestLog.length - httpCalls.length;
        log(`HTTP ${httpCalls.length} 个｜WS ${wsCalls} 个`);
        if (httpCalls.length) {
          httpCalls.slice(-28).forEach((entry) => {
            const url = entry.url.replace(/^https?:\/\/[^/]+/, '').slice(0, 52);
            log(`  [${entry.status}|${(entry.type || '?').slice(0, 18)}] ${url}`);
          });
        }
        if (!requestLog.length) {
          log('一个请求都没看到：数据可能来自本地缓存，或脚本注入晚于页面加载。');
          log('请点表格工具栏的刷新按钮，或切换一次视图，再点「读取记录」。');
        }
        if (sample) {
          log(`字段：${sample.attachmentField || '未识别'}（附件）｜${sample.annotatorField || '未识别'}（标注）｜${sample.labelField || '未识别'}（标识）`);
          log(`首个附件：${sample.files[0] ? `${sample.files[0].name} url=${sample.files[0].url ? '有' : '无'}` : '无'}`);
        }
      })
    );
    actions2.appendChild(
      makeButton('清空', () => {
        payloads.length = 0;
        records = [];
        measured = [];
        logBox.textContent = '';
        resultBox.textContent = '';
        localStorage.removeItem(RESULT_KEY);
        setStatus('已清空，请刷新页面重新捕获');
      })
    );

    resultBox.style.cssText = 'font-size:12px;margin:6px 0;max-height:200px;overflow:auto;';

    logBox.style.cssText =
      'height:110px;overflow:auto;background:#0f172a;color:#cbd5e1;border-radius:6px;padding:6px;font:11px/1.5 Consolas,monospace;white-space:pre-wrap;';

    body.appendChild(statusEl);
    body.appendChild(actions);
    body.appendChild(actions2);
    body.appendChild(resultBox);
    body.appendChild(logBox);

    panel.appendChild(head);
    panel.appendChild(body);
    document.body.appendChild(panel);

    try {
      const cached = JSON.parse(localStorage.getItem(RESULT_KEY) || '[]');
      if (Array.isArray(cached) && cached.length) {
        measured = cached;
        renderResults();
      }
    } catch (err) {
      /* 忽略 */
    }
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', buildPanel);
  } else {
    buildPanel();
  }
})();
