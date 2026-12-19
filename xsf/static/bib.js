/* ── 共享书目元数据编辑器 ──
 *
 * 依赖页面提供以下全局变量 (由服务端模板注入):
 *   BIB_TYPE_LABELS   — { '@book': '图书', ... }
 *   BIB_TYPE_FIELDS   — { '@book': ['author','title',...], ... }
 *   BIB_FIELD_LABELS  — { 'author': '作者', ... }
 *
 * 调用:
 *   bibEditor.mount(panelElId, { type, data, docId, coll, docTitle, citeKey, readOnlyCiteKey })
 *   bibEditor.getData() → { bib_type, bib_data }
 */

var bibEditor = (function() {

  var _state = {
    type: '',
    data: {},
    docId: 0,
    coll: '',
    docTitle: '',
    citeKey: '',
    readOnlyCiteKey: false,
    defaultAdded: '',
    extraFields: [],
    profile: 'modern',
    panelEl: null,
  };

  function _mf() { return window.BIB_METAFIELDS || null; }

  function _isRegistryKey(k) {
    var mf = _mf();
    return !!(mf && mf.labels && Object.prototype.hasOwnProperty.call(mf.labels, k));
  }

  var _pickData = null;

  function _label(f) {
    return (window.BIB_FIELD_LABELS && window.BIB_FIELD_LABELS[f]) || f;
  }

  function _escape(s) {
    if (!s) return '';
    var div = document.createElement('div');
    div.textContent = s;
    return div.innerHTML;
  }

  /**
   * 挂载 bib 编辑器到指定容器.
   * @param {string} panelId - 容器元素 ID
   * @param {object} opts - { type, data, docId, coll, citeKey, readOnlyCiteKey }
   */
  function mount(panelId, opts) {
    _state.panelEl = document.getElementById(panelId);
    if (!_state.panelEl) return;
    _state.type = opts.type || '';
    _state.data = Object.assign({}, opts.data || {});
    _state.docId = opts.docId || 0;
    _state.coll = opts.coll || '';
    _state.docTitle = opts.docTitle || '';
    _state.citeKey = opts.citeKey || '';
    _state.readOnlyCiteKey = !!opts.readOnlyCiteKey;
    _state.defaultAdded = opts.defaultAdded || '';
    _state.extraFields = [];

    // 文献档 (2026-12-20 Phase 1): 缺省/非法值回落 modern
    var mf = _mf();
    var prof = _state.data._profile || 'modern';
    if (mf && mf.profiles && !Object.prototype.hasOwnProperty.call(mf.profiles, prof)) {
      prof = 'modern';
    }
    _state.profile = prof;

    // 入库日期显式化 (2026-11-13): 面板预填, 保存书目时落库; 已有值不覆盖
    if (!((_state.data.added || '').trim()) && _state.defaultAdded) {
      _state.data.added = _state.defaultAdded;
    }

    var presetFields = (window.BIB_TYPE_FIELDS && window.BIB_TYPE_FIELDS[_state.type]) || [];
    for (var k in _state.data) {
      // 注册表键 (xsf_* / _*) 不走 extraFields: 扩展键由文献档字段组渲染,
      // 内部键 (_profile/_prov_*) 不渲染, 由 collectData 原样保留 (P2)
      if (!_data_has(presetFields, k) && !_isRegistryKey(k)) _state.extraFields.push(k);
    }

    _render();
  }

  function _data_has(arr, v) {
    for (var i = 0; i < arr.length; i++) { if (arr[i] === v) return true; }
    return false;
  }

  function _render() {
    var el = _state.panelEl;
    var html = '';

    // 类型选择
    html += '<div class="bib-row bib-type-row"><label>文献类型</label>';
    html += '<select id="' + el.id + '_typeSel" onchange="bibEditor.onTypeChange()">';
    html += '<option value="">— 未指定 —</option>';
    var labels = window.BIB_TYPE_LABELS || {};
    for (var t in labels) {
      html += '<option value="' + t + '"' + (t === _state.type ? ' selected' : '') + '>' + _escape(labels[t]) + '</option>';
    }
    if (_state.type && !labels[_state.type]) {
      html += '<option value="' + _escape(_state.type) + '" selected>' + _escape(_state.type.replace(/^@/, '') + ' (自定义)') + '</option>';
    }
    html += '</select></div>';

    // 文献档选择 (2026-12-20 Phase 1): 决定显示哪组扩展字段
    var mf = _mf();
    if (mf && mf.profiles) {
      html += '<div class="bib-row bib-type-row"><label>文献档</label>';
      html += '<select id="' + el.id + '_profileSel" onchange="bibEditor.onProfileChange()">';
      for (var p in mf.profiles) {
        html += '<option value="' + _escape(p) + '"' + (p === _state.profile ? ' selected' : '') + '>' + _escape(mf.profiles[p]) + '</option>';
      }
      html += '</select></div>';
    }

    // 字段区
    html += '<div id="' + el.id + '_fields"></div>';

    // 自定义字段添加
    html += '<div class="bib-add-field"><input id="' + el.id + '_newKey" placeholder="自定义字段名（如 keywords）" onkeydown="if(event.key===\'Enter\'){event.preventDefault();bibEditor.addField();}"><button class="bib-save-btn" style="padding:2px 10px;font-size:0.72rem;" onclick="bibEditor.addField()">+</button></div>';

    // cite_key
    var ckClass = _state.readOnlyCiteKey ? 'bib-citekey-readonly' : 'bib-citekey-val';
    html += '<div class="bib-row bib-citekey-row"><label>cite_key</label><span class="' + ckClass + '" id="' + el.id + '_ck">' + _escape(_state.citeKey || '(自动生成)') + '</span></div>';

    // 保存
    html += '<div class="bib-save-row"><button class="bib-save-btn" id="' + el.id + '_saveBtn" onclick="bibEditor.save()">保存元数据</button><span class="bib-saved-msg" id="' + el.id + '_savedMsg"></span></div>';

    el.innerHTML = html;
    _renderFields();
  }

  function _renderFields() {
    var container = document.getElementById(_state.panelEl.id + '_fields');
    if (!container) return;
    var presetFields = (window.BIB_TYPE_FIELDS && window.BIB_TYPE_FIELDS[_state.type]) || [];
    var mf = _mf();
    var profileFields = (mf && mf.fields_by_profile && mf.fields_by_profile[_state.profile]) || [];
    // 三类合并去重 (保序): 类型预设 + 文献档扩展字段 + 未知自定义键
    var all = [];
    var seen = {};
    function _push(f) { if (f && !seen[f]) { seen[f] = true; all.push(f); } }
    for (var i0 = 0; i0 < presetFields.length; i0++) _push(presetFields[i0]);
    for (var i1 = 0; i1 < profileFields.length; i1++) _push(profileFields[i1]);
    for (var i2 = 0; i2 < _state.extraFields.length; i2++) _push(_state.extraFields[i2]);
    var html = '';
    for (var i = 0; i < all.length; i++) {
      var f = all[i];
      var isPreset = _data_has(presetFields, f) || _data_has(profileFields, f);
      var isAdded = (f === 'added');  // 入库日期: 系统事实, 可改不可删
      var cur = _state.data[f];
      if (cur === undefined || cur === null) cur = '';
      cur = String(cur);
      var enumVals = (mf && mf.enums && mf.enums[f]) || null;
      html += '<div class="bib-row"><label>' + _escape(_label(f)) + '</label>';
      if (enumVals) {
        html += '<select data-bibkey="' + _escape(f) + '">';
        html += '<option value="">—</option>';
        var found = false;
        for (var j = 0; j < enumVals.length; j++) {
          var opt = enumVals[j];
          var isSel = (cur === opt);
          if (isSel) found = true;
          html += '<option value="' + _escape(opt) + '"' + (isSel ? ' selected' : '') + '>' + _escape(opt) + '</option>';
        }
        // P1 (G1): 存量非标准值保留 — 追加当前值选项, 防止保存时被清空
        if (cur && !found) {
          html += '<option value="' + _escape(cur) + '" selected>' + _escape(cur) + '（非标准值）</option>';
        }
        html += '</select>';
      } else {
        html += '<input type="text" data-bibkey="' + _escape(f) + '" value="'
          + _escape(cur) + '" placeholder="'
          + _escape(isAdded ? '入库日期 YYYY-MM-DD（保存时自动补）' : _label(f)) + '">';
      }
      if (!isPreset && !isAdded) {
        html += '<span class="bib-field-del" onclick="bibEditor.removeField(\'' + _escape(f) + '\')">&times;</span>';
      }
      html += '</div>';
    }
    container.innerHTML = html;
  }

  function onTypeChange() {
    var sel = document.getElementById(_state.panelEl.id + '_typeSel');
    _state.type = sel.value;
    _renderFields();
  }

  function onProfileChange() {
    var sel = document.getElementById(_state.panelEl.id + '_profileSel');
    if (!sel) return;
    _state.profile = sel.value || 'modern';
    if (_state.profile !== 'modern') {
      _state.data._profile = _state.profile;
    } else {
      delete _state.data._profile;
    }
    _renderFields();
  }

  function addField() {
    var input = document.getElementById(_state.panelEl.id + '_newKey');
    var key = (input.value || '').trim();
    if (!key) return;
    var preset = (window.BIB_TYPE_FIELDS && window.BIB_TYPE_FIELDS[_state.type]) || [];
    if (_data_has(preset, key) || _data_has(_state.extraFields, key)) return;
    _state.extraFields.push(key);
    input.value = '';
    _renderFields();
  }

  function removeField(key) {
    if (key === 'added') return;  // 入库日期不可删
    _state.extraFields = _state.extraFields.filter(function(f) { return f !== key; });
    delete _state.data[key];
    _renderFields();
  }

  function collectData() {
    // 先继承旧键 (2026-12-20 Phase 1): 未渲染的内部键 (_prov_*)、当前档隐藏的
    // 扩展键、切类型后隐藏的标准键不丢; 再用已渲染输入 (input/select) 覆盖
    var data = Object.assign({}, _state.data);
    var els = _state.panelEl.querySelectorAll('[data-bibkey]');
    els.forEach(function(el) {
      var key = el.dataset.bibkey;
      var val = (el.value || '').trim();
      if (val) data[key] = val; else delete data[key];
    });
    // P4 (G4): 默认档 modern 不写 _profile 冗余键
    if (_state.profile && _state.profile !== 'modern') {
      data._profile = _state.profile;
    } else {
      delete data._profile;
    }
    return data;
  }

  function getData() {
    return { bib_type: _state.type, bib_data: collectData() };
  }

  function save() {
    var btnId = _state.panelEl.id + '_saveBtn';
    var msgId = _state.panelEl.id + '_savedMsg';
    var btn = document.getElementById(btnId);
    var msg = document.getElementById(msgId);
    if (btn) { btn.disabled = true; btn.textContent = '保存中…'; }
    if (msg) msg.textContent = '';
    var bibData = collectData();
    var body = new URLSearchParams();
    body.append('bib_type', _state.type);
    body.append('bib_data', JSON.stringify(bibData));
    fetch('/collections/' + encodeURIComponent(_state.coll) + '/doc/' + _state.docId, {
      method: 'PATCH', body: body
    }).then(function(res) {
      return res.json().then(function(result) {
        if (!res.ok || result.error) {
          if (msg) msg.textContent = '✗ ' + (result.error || '保存失败');
          return;
        }
        if (msg) msg.textContent = '✓ 已保存';
        if (result.cite_key) {
          _state.citeKey = result.cite_key;
          var ckEl = document.getElementById(_state.panelEl.id + '_ck');
          if (ckEl) ckEl.textContent = result.cite_key;
        }
        _state.data = bibData;
        setTimeout(function() { if (msg) msg.textContent = ''; }, 3000);
      });
    }).catch(function(e) {
      if (msg) msg.textContent = '✗ ' + e.message;
    }).finally(function() {
      if (btn) { btn.disabled = false; btn.textContent = '保存元数据'; }
    });
  }

  /* ── BibTeX 解析 + 导入 ── */

  var _TYPE_ALIASES = {
    '@conference': '@inproceedings',
    '@electronic': '@online',
    '@www': '@online'
  };

  function _normalizeType(type, data) {
    if (type === '@thesis') {
      var tv = ((data && data.type) || '').toLowerCase();
      if (tv.indexOf('master') >= 0 || tv.indexOf('mathesis') >= 0) return '@mastersthesis';
      return '@phdthesis';
    }
    return _TYPE_ALIASES[type] || type;
  }

  function parseBibtex(text) {
    var atIdx = text.indexOf('@');
    if (atIdx < 0) return null;
    var i = atIdx + 1;
    while (i < text.length && /[a-zA-Z]/.test(text[i])) i++;
    var type = text.slice(atIdx + 1, i).toLowerCase();
    while (i < text.length && /\s/.test(text[i])) i++;
    if (text[i] !== '{') return null;
    var depth = 1, j = i + 1;
    var chars = [];
    while (j < text.length && depth > 0) {
      if (text[j] === '{') depth++;
      else if (text[j] === '}') { depth--; if (depth === 0) break; }
      chars.push(text[j]);
      j++;
    }
    var body = chars.join('');
    var commaIdx = body.indexOf(',');
    if (commaIdx < 0) return null;
    var citeKey = body.slice(0, commaIdx).trim();
    var fieldsStr = body.slice(commaIdx + 1);
    var data = {};
    var fieldRe = /(\w+)\s*=\s*(?:\{([^}]*)\}|"([^"]*)")/g;
    var fm;
    while ((fm = fieldRe.exec(fieldsStr)) !== null) {
      var key = fm[1].toLowerCase();
      var val = (fm[2] !== undefined ? fm[2] : fm[3]).trim();
      if (val) data[key] = val;
    }
    return { bib_type: _normalizeType('@' + type, data), cite_key: citeKey, bib_data: data };
  }

  function _applyResult(result) {
    if (!result || !result.bib_data || Object.keys(result.bib_data).length === 0) {
      _showMsg('✗ 解析失败，请检查 BibTeX 格式');
      return;
    }
    _state.type = result.bib_type;
    // 导入覆盖字段, 但保留当前文献档 (2026-12-20 Phase 1; P2: 注册表键不进 extraFields)
    var keepProfile = (_state.profile && _state.profile !== 'modern') ? _state.profile : '';
    _state.data = Object.assign({}, result.bib_data);
    if (keepProfile) _state.data._profile = keepProfile;
    _state.extraFields = [];
    var preset = (window.BIB_TYPE_FIELDS && window.BIB_TYPE_FIELDS[result.bib_type]) || [];
    for (var k in _state.data) {
      if (!_data_has(preset, k) && !_isRegistryKey(k)) _state.extraFields.push(k);
    }
    _render();
    var freshCk = document.getElementById(_state.panelEl.id + '_ck');
    if (freshCk) freshCk.textContent = result.cite_key || '(自动生成)';
    _showMsg('✓ 导入 ' + Object.keys(result.bib_data).length + ' 字段');
  }

  function _showMsg(text) {
    var msg = document.getElementById(_state.panelEl.id + '_msg');
    if (msg) {
      msg.textContent = text;
      setTimeout(function() { msg.textContent = ''; }, 4000);
    }
  }

  /* ── 导入: 服务端解析 + 多条目比对选择 ── */

  /**
   * 统一导入入口: 走服务端 match-bib 解析.
   * 单条目 → 直接填充; 多条目 → 弹窗让用户比对选择 (与文献列表页行为对齐).
   * 无服务端上下文 (无 docId/coll) 时回退前端单条目解析.
   */
  function _importText(text) {
    text = (text || '').trim();
    if (!text || text.indexOf('@') < 0) {
      _showMsg('✗ 未找到 BibTeX 内容');
      return;
    }
    if (!_state.docId || !_state.coll) {
      _applyResult(parseBibtex(text));
      return;
    }
    _showMsg('解析中…');
    fetch('/collections/' + encodeURIComponent(_state.coll) + '/docs/match-bib', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ bib_text: text, doc_ids: [_state.docId] })
    }).then(function(res) {
      return res.json().then(function(d) {
        if (!res.ok || d.error) {
          _showMsg('✗ ' + (d.error || '解析失败'));
          return;
        }
        var entries = d.entries || [];
        if (entries.length === 1) {
          _applyResult({ bib_type: entries[0].type, cite_key: entries[0].cite_key, bib_data: entries[0].fields });
        } else if (entries.length > 1) {
          _openPicker(d);
        } else {
          _showMsg('✗ 未找到有效条目');
        }
      });
    }).catch(function(e) {
      _showMsg('✗ ' + (e && e.message ? e.message : '请求失败'));
    });
  }

  /* ── 多条目比对弹窗 (bm-* 视觉沿用文献列表页) ── */

  function _ensurePickerStyles() {
    if (document.getElementById('bibPickerStyle')) return;
    var st = document.createElement('style');
    st.id = 'bibPickerStyle';
    st.textContent = ''
      + '.bm-overlay{display:none;position:fixed;top:0;left:0;width:100%;height:100%;background:rgba(0,0,0,0.5);z-index:1600;align-items:center;justify-content:center;}'
      + '.bm-modal{background:var(--card-bg,#fff);border-radius:var(--radius,8px);width:90%;max-width:700px;max-height:80vh;display:flex;flex-direction:column;}'
      + '.bm-header{display:flex;justify-content:space-between;align-items:center;padding:14px 18px;border-bottom:1px solid var(--border,#ddd);}'
      + '.bm-title{font-weight:700;font-size:1rem;}'
      + '.bm-close{background:none;border:none;font-size:1.4rem;cursor:pointer;color:var(--text-muted,#888);}'
      + '.bm-body{padding:18px;overflow-y:auto;flex:1;}'
      + '.bm-doc-head{font-size:0.85rem;color:var(--text-muted,#888);margin-bottom:10px;word-break:break-all;}'
      + '.bm-opt{display:flex;align-items:flex-start;gap:10px;padding:8px 4px;border-bottom:1px solid var(--bg,#f5f5f5);font-size:0.85rem;cursor:pointer;}'
      + '.bm-opt input{margin-top:3px;flex:none;}'
      + '.bm-entry{flex:1;min-width:0;word-break:break-all;}'
      + '.bm-author{color:var(--text-muted,#888);}'
      + '.bm-type{font-family:monospace;font-size:0.72rem;color:var(--text-muted,#888);}'
      + '.bm-footer{display:flex;justify-content:flex-end;gap:10px;padding:12px 18px;border-top:1px solid var(--border,#ddd);}'
      + '.bm-footer button{padding:6px 18px;border-radius:5px;border:1px solid var(--border,#ddd);cursor:pointer;font-size:0.85rem;background:var(--card-bg,#fff);}'
      + '.bm-footer .bm-apply-btn{background:var(--primary,#2563eb);color:#fff;border-color:var(--primary,#2563eb);}';
    document.head.appendChild(st);
  }

  function _openPicker(data) {
    _ensurePickerStyles();
    var ov = document.getElementById('bmPickOverlay');
    if (!ov) {
      ov = document.createElement('div');
      ov.id = 'bmPickOverlay';
      ov.className = 'bm-overlay';
      document.body.appendChild(ov);
    }
    _pickData = data;

    var bestIdx = -1;
    var bestType = '';
    if (data.matched && data.matched.length) {
      bestIdx = data.matched[0].entry_idx;
      bestType = data.matched[0].match_type || '';
    }

    var order = [];
    if (bestIdx >= 0) order.push(bestIdx);
    for (var i = 0; i < data.entries.length; i++) {
      if (i !== bestIdx) order.push(i);
    }

    var rows = '';
    for (var r = 0; r < order.length; r++) {
      var idx = order[r];
      var e = data.entries[idx] || {};
      var f = e.fields || {};
      var title = f.title || e.cite_key || '(无标题)';
      var author = f.author || '';
      var tag = (idx === bestIdx) ? (bestType === 'substring' ? ' ⚠️模糊匹配本文档' : ' ✅匹配本文档') : '';
      rows += '<label class="bm-opt">'
        + '<input type="radio" name="bmPickEntry" value="' + idx + '"' + (idx === bestIdx ? ' checked' : '') + '>'
        + '<span class="bm-entry"><strong>' + _escape(title) + '</strong>'
        + (author ? ' <span class="bm-author">' + _escape(author) + '</span>' : '')
        + ' <span class="bm-type">' + _escape(e.type || '') + (e.cite_key ? ' · ' + _escape(e.cite_key) : '') + '</span>'
        + tag + '</span></label>';
    }

    var head = _state.docTitle || ('文档 #' + _state.docId);
    ov.innerHTML = '<div class="bm-modal">'
      + '<div class="bm-header"><span class="bm-title">选择要导入的条目</span>'
      + '<button type="button" class="bm-close" onclick="bibEditor.closePicker()">&times;</button></div>'
      + '<div class="bm-body">'
      + '<div class="bm-doc-head">' + _escape(head) + ' · 共 ' + data.entries.length + ' 条，请选择一条应用到编辑器：</div>'
      + rows
      + '</div>'
      + '<div class="bm-footer"><button type="button" onclick="bibEditor.closePicker()">取消</button>'
      + '<button type="button" class="bm-apply-btn" onclick="bibEditor.applyPicked()">应用</button></div>'
      + '</div>';
    ov.style.display = 'flex';
    _showMsg('');
  }

  function closePicker() {
    var ov = document.getElementById('bmPickOverlay');
    if (ov) ov.style.display = 'none';
  }

  function applyPicked() {
    var ov = document.getElementById('bmPickOverlay');
    var sel = ov ? ov.querySelector('input[name="bmPickEntry"]:checked') : null;
    if (!sel || !_pickData) {
      _showMsg('✗ 请先选择一个条目');
      return;
    }
    var e = (_pickData.entries || [])[parseInt(sel.value, 10)];
    closePicker();
    if (!e) return;
    _applyResult({ bib_type: e.type, cite_key: e.cite_key, bib_data: e.fields });
    _showMsg('✓ 已填充，请核对后保存');
  }

  function importFile(event) {
    var file = event.target.files[0];
    if (!file) return;
    _showMsg('解析中…');
    var reader = new FileReader();
    reader.onload = function(e) {
      _importText(e.target.result);
    };
    reader.readAsText(file);
    event.target.value = '';
  }

  function onPaste(el) {
    var text = (el.value || '').trim();
    if (!text || text.indexOf('@') < 0) return;
    var ta = _state.panelEl.querySelector('.bib-paste-input');
    if (ta) ta.value = '';
    _importText(text);
  }

  return {
    mount: mount,
    getData: getData,
    onTypeChange: onTypeChange,
    onProfileChange: onProfileChange,
    addField: addField,
    removeField: removeField,
    save: save,
    importFile: importFile,
    onPaste: onPaste,
    parseBibtex: parseBibtex,
    closePicker: closePicker,
    applyPicked: applyPicked,
  };
})();
