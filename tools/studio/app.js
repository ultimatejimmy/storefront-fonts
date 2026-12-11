(() => {
  const state = {
    fonts: [],
    stats: { totalDownloads: 0, lowPerformingCount: 0 },
    category: 'all',
    sort: 'downloads_desc',
    search: '',
    lowPerformingOnly: false,
    previewSize: 24,
    editingFont: null,
    selected: new Set(),
  };

  const DEFAULT_CATEGORIES = ['Serif', 'Sans-Serif', 'Display', 'Dyslexia', 'Slab Serif', 'Speed-Reading'];

  const loadedFaces = new Set();
  const styleEl = document.createElement('style');
  document.head.appendChild(styleEl);

  const $ = (id) => document.getElementById(id);

  function showToast(msg, type = 'info') {
    const container = $('toast-container');
    const div = document.createElement('div');
    div.className = `toast ${type}`;
    div.textContent = msg;
    container.appendChild(div);
    setTimeout(() => div.remove(), 4000);
  }

  function registerFontFace(familyKey, url) {
    if (!url || loadedFaces.has(familyKey)) return;
    loadedFaces.add(familyKey);
    styleEl.appendChild(
      document.createTextNode(`@font-face { font-family: '${familyKey}'; src: url('${url}'); font-display: swap; }\n`)
    );
  }

  let progressTimer = null;
  let pendingWrites = 0;

  // Rebuilding takes a minute or two, so show how far it has got.
  function startProgress() {
    if (pendingWrites++ > 0) return;
    const started = Date.now();
    const bar = $('progress-bar');
    bar.removeAttribute('value');
    $('progress-message').textContent = 'Saving...';
    $('progress-elapsed').textContent = '0s';
    $('progress-panel').classList.remove('hidden');
    progressTimer = setInterval(async () => {
      $('progress-elapsed').textContent = `${Math.round((Date.now() - started) / 1000)}s`;
      try {
        const p = await (await fetch('/api/progress')).json();
        if (!pendingWrites || !p.message) return;
        $('progress-message').textContent = p.message;
        if (p.total) {
          bar.max = p.total;
          bar.value = p.current;
        } else {
          bar.removeAttribute('value');
        }
      } catch {
        // Keep the last message; the main request reports real failures.
      }
    }, 500);
  }

  function stopProgress() {
    if (--pendingWrites > 0) return;
    clearInterval(progressTimer);
    $('progress-panel').classList.add('hidden');
  }

  async function api(url, opts = {}) {
    const writes = Boolean(opts.method && opts.method !== 'GET');
    if (writes) startProgress();
    try {
      return await request(url, opts);
    } finally {
      if (writes) stopProgress();
    }
  }

  async function request(url, opts) {
    const res = await fetch(url, {
      headers: { 'Content-Type': 'application/json' },
      ...opts,
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      throw new Error(data.error || data.log || `HTTP ${res.status}`);
    }
    return data;
  }

  // Primary category first, then any additional ones.
  function categoriesOf(font) {
    return [...new Set([font.category || 'Serif', ...(font.categories || [])])];
  }

  function allCategories() {
    return [...new Set([...DEFAULT_CATEGORIES, ...state.fonts.flatMap(categoriesOf)])];
  }

  function fillSelect(select, options) {
    select.replaceChildren(...options.map(([value, label]) => new Option(label, value)));
  }

  function fillChecks(container, checked = []) {
    container.replaceChildren(...allCategories().map((cat) => {
      const label = document.createElement('label');
      const box = document.createElement('input');
      box.type = 'checkbox';
      box.value = cat;
      box.checked = checked.includes(cat);
      label.append(box, ` ${cat}`);
      return label;
    }));
  }

  function checkedValues(id) {
    return [...$(id).querySelectorAll('input:checked:not(:disabled)')].map((box) => box.value);
  }

  // The primary category is always included, so it can't be ticked as an extra.
  function lockPrimaryCheck() {
    const primary = $('field-category').value;
    $('field-categories').querySelectorAll('input').forEach((box) => {
      box.disabled = box.value === primary;
    });
  }

  async function loadFonts(forceRatings = false) {
    const data = await api(`/api/fonts${forceRatings ? '?force_ratings=1' : ''}`);
    state.fonts = data.fonts || [];
    state.stats = data.stats || { totalDownloads: 0, lowPerformingCount: 0 };
    const ids = new Set(state.fonts.map((f) => f.id));
    state.selected.forEach((id) => { if (!ids.has(id)) state.selected.delete(id); });
    updateStats();
    renderGrid();
  }

  function updateStats() {
    $('nav-fonts-count').textContent = state.fonts.length;
    $('stat-total').textContent = state.fonts.length;
    const cats = new Set(state.fonts.flatMap(categoriesOf));
    $('stat-categories').textContent = cats.size;
    $('stat-downloads').textContent = state.stats.totalDownloads.toLocaleString();
    $('stat-low-performing').textContent = state.stats.lowPerformingCount;
    $('stat-low-performing-pill').textContent = state.stats.lowPerformingCount;
  }

  function getFilteredFonts() {
    let list = state.fonts.slice();
    if (state.category !== 'all') {
      const wanted = state.category.toLowerCase();
      list = list.filter((f) => categoriesOf(f).some((c) => c.toLowerCase() === wanted));
    }
    if (state.lowPerformingOnly) {
      list = list.filter((f) => (f.downloads || 0) <= 5);
    }
    const q = state.search.trim().toLowerCase();
    if (q) {
      list = list.filter((f) =>
        [f.name, f.font_family, f.author, f.owner, ...categoriesOf(f), f.description, String(f.id)]
          .some((v) => String(v || '').toLowerCase().includes(q))
      );
    }

    list.sort((a, b) => {
      if (state.sort === 'downloads_desc') {
        return (b.downloads - a.downloads) || (b.likes - a.likes) || a.name.localeCompare(b.name);
      }
      if (state.sort === 'likes_desc') {
        return (b.likes - a.likes) || (b.downloads - a.downloads) || a.name.localeCompare(b.name);
      }
      if (state.sort === 'id_desc') {
        return (b.id || 0) - (a.id || 0);
      }
      return a.name.localeCompare(b.name);
    });
    return list;
  }

  function updateBulkBar() {
    const count = state.selected.size;
    const shown = new Set(getFilteredFonts().map((f) => f.id));
    const hidden = [...state.selected].filter((id) => !shown.has(id)).length;
    $('bulk-count').textContent = `${count} selected${hidden ? ` (${hidden} not shown)` : ''}`;
    $('bulk-clear').disabled = count === 0;
    $('bulk-edit').disabled = count === 0;
  }

  function renderGrid() {
    updateBulkBar();
    const grid = $('fonts-grid');
    grid.innerHTML = '';
    const list = getFilteredFonts();

    if (list.length === 0) {
      const empty = document.createElement('div');
      empty.style.color = '#98a2b3';
      empty.textContent = 'No fonts match the current filters.';
      grid.appendChild(empty);
      return;
    }

    const frag = document.createDocumentFragment();
    for (const font of list) {
      const faceKey = `studio-font-${font.id}`;
      registerFontFace(faceKey, font.preview_url);

      const card = document.createElement('article');
      card.className = 'font-card';
      card.classList.toggle('selected', state.selected.has(font.id));

      const select = document.createElement('input');
      select.type = 'checkbox';
      select.className = 'font-select';
      select.checked = state.selected.has(font.id);
      select.setAttribute('aria-label', `Select ${font.name}`);
      select.onchange = () => {
        if (select.checked) state.selected.add(font.id);
        else state.selected.delete(font.id);
        card.classList.toggle('selected', select.checked);
        updateBulkBar();
      };

      const header = document.createElement('div');
      header.className = 'font-card-header';

      const title = document.createElement('h3');
      title.className = 'font-card-title';
      title.style.fontFamily = `'${faceKey}', serif`;
      title.textContent = font.name;

      const badges = document.createElement('div');
      badges.className = 'category-badges';
      for (const cat of categoriesOf(font)) {
        const badge = document.createElement('span');
        badge.className = 'category-badge';
        badge.textContent = cat;
        badges.appendChild(badge);
      }

      const heading = document.createElement('div');
      heading.className = 'font-card-heading';
      heading.append(select, title);

      header.append(heading, badges);

      const specimen = document.createElement('div');
      specimen.className = 'font-specimen';
      specimen.style.fontFamily = `'${faceKey}', serif`;
      specimen.style.fontSize = `${state.previewSize}px`;
      specimen.textContent = 'The quick brown fox jumps over the lazy dog';

      const desc = document.createElement('p');
      desc.className = 'font-card-desc';
      desc.textContent = font.description || '';

      const meta = document.createElement('div');
      meta.className = 'font-card-meta';

      const info = document.createElement('span');
      info.textContent = `${font.owner || 'community'} · ${font.file_count} files · ${font.package_kb} KB · ↓ ${font.downloads} · 👍 ${font.likes}`;

      const actions = document.createElement('div');
      actions.className = 'font-card-actions';

      const editBtn = document.createElement('button');
      editBtn.type = 'button';
      editBtn.className = 'btn btn-secondary btn-xs';
      editBtn.textContent = 'Edit';
      editBtn.onclick = () => openFontModal(font);

      const delBtn = document.createElement('button');
      delBtn.type = 'button';
      delBtn.className = 'btn btn-danger btn-xs';
      delBtn.textContent = 'Remove';
      delBtn.onclick = () => deleteFont(font);

      actions.append(editBtn, delBtn);
      meta.append(info, actions);
      card.append(header, specimen, desc, meta);
      frag.appendChild(card);
    }
    grid.appendChild(frag);
  }

  function updateModalSpecimen() {
    const sel = $('modal-weight-select');
    const url = sel.value;
    const render = $('modal-specimen-render');
    render.textContent = $('modal-specimen-input').value || 'The quick brown fox jumps over the lazy dog.';
    if (url) {
      const key = `modal-face-${btoa(unescape(encodeURIComponent(url))).replace(/[^a-zA-Z0-9]/g, '')}`;
      registerFontFace(key, url);
      render.style.fontFamily = `'${key}', serif`;
    } else {
      render.style.fontFamily = 'serif';
    }
  }

  function openFontModal(font = null) {
    state.editingFont = font;
    $('font-form').reset();
    $('field-id').value = font ? font.id : '';
    $('modal-title').textContent = font ? `Edit Font — ${font.name}` : 'Add New Font';
    $('btn-delete-font').classList.toggle('hidden', !font);

    $('field-name').value = font ? font.name : '';
    $('field-family').value = font ? (font.font_family || font.name) : '';
    fillSelect($('field-category'), allCategories().map((c) => [c, c]));
    $('field-category').value = font ? (font.category || 'Serif') : 'Serif';
    fillChecks($('field-categories'), font ? categoriesOf(font).slice(1) : []);
    lockPrimaryCheck();
    $('field-font-file').value = font ? (font.font_file || '') : '';
    $('field-author').value = font ? (font.author || '') : '';
    $('field-owner').value = font ? (font.owner || '') : '';
    $('field-description').value = font ? (font.description || '') : '';
    $('field-license').value = font ? (font.license || 'SIL Open Font License') : 'SIL Open Font License';
    $('field-source-url').value = font ? (font.source_url || '') : '';

    const weightSel = $('modal-weight-select');
    weightSel.innerHTML = '';
    if (font && font.files && font.files.length > 0) {
      for (const f of font.files) {
        const opt = document.createElement('option');
        opt.value = f.url;
        opt.textContent = `${f.name} (${f.size_kb} KB)`;
        if (f.name === font.font_file) opt.selected = true;
        weightSel.appendChild(opt);
      }
      $('modal-specimen-box').classList.remove('hidden');
      updateModalSpecimen();
    } else {
      $('modal-specimen-box').classList.add('hidden');
    }

    $('font-modal').classList.remove('hidden');
  }

  function closeFontModal() {
    $('font-modal').classList.add('hidden');
    state.editingFont = null;
  }

  async function readFilesAsBase64(fileList) {
    const out = [];
    for (const file of fileList || []) {
      const b64 = await new Promise((resolve, reject) => {
        const reader = new FileReader();
        reader.onload = () => resolve(reader.result);
        reader.onerror = reject;
        reader.readAsDataURL(file);
      });
      out.push({ name: file.name, content_b64: b64 });
    }
    return out;
  }

  async function saveFont(e) {
    e.preventDefault();
    const saveBtn = $('modal-save-btn');
    saveBtn.disabled = true;
    saveBtn.textContent = 'Saving & Building...';

    try {
      const id = $('field-id').value;
      const files = await readFilesAsBase64($('field-files').files);
      const payload = {
        name: $('field-name').value.trim(),
        font_family: $('field-family').value.trim(),
        category: $('field-category').value,
        categories: [$('field-category').value, ...checkedValues('field-categories')],
        font_file: $('field-font-file').value.trim(),
        author: $('field-author').value.trim(),
        owner: $('field-owner').value.trim(),
        description: $('field-description').value.trim(),
        license: $('field-license').value.trim(),
        source_url: $('field-source-url').value.trim(),
        files,
      };

      if (id) {
        await api(`/api/fonts/${id}`, { method: 'PUT', body: JSON.stringify(payload) });
        showToast(`Updated ${payload.name} & rebuilt catalog`, 'success');
      } else {
        await api('/api/fonts', { method: 'POST', body: JSON.stringify(payload) });
        showToast(`Added ${payload.name} & rebuilt catalog`, 'success');
      }
      closeFontModal();
      await loadFonts();
    } catch (err) {
      showToast(err.message, 'error');
    } finally {
      saveBtn.disabled = false;
      saveBtn.textContent = 'Save & Rebuild';
    }
  }

  async function deleteFont(font) {
    if (!confirm(`Remove "${font.name}" from the catalog and delete its files?`)) return;
    try {
      await api(`/api/fonts/${font.id}`, { method: 'DELETE' });
      showToast(`Removed ${font.name} & rebuilt catalog`, 'success');
      closeFontModal();
      await loadFonts();
    } catch (err) {
      showToast(err.message, 'error');
    }
  }

  function openBulkModal() {
    const names = state.fonts.filter((f) => state.selected.has(f.id)).map((f) => f.name);
    $('bulk-form').reset();
    $('bulk-title').textContent = `Bulk Edit — ${names.length} font${names.length === 1 ? '' : 's'}`;
    $('bulk-names').textContent = names.join(', ');
    fillChecks($('bulk-add-categories'));
    fillChecks($('bulk-remove-categories'));
    fillSelect($('bulk-primary'), [['', 'No change'], ...allCategories().map((c) => [c, c])]);
    $('bulk-modal').classList.remove('hidden');
  }

  function closeBulkModal() {
    $('bulk-modal').classList.add('hidden');
  }

  async function saveBulk(e) {
    e.preventDefault();
    const saveBtn = $('bulk-save-btn');
    saveBtn.disabled = true;
    saveBtn.textContent = 'Saving & Building...';
    try {
      const data = await api('/api/fonts/bulk', {
        method: 'POST',
        body: JSON.stringify({
          ids: [...state.selected],
          add_categories: checkedValues('bulk-add-categories'),
          remove_categories: checkedValues('bulk-remove-categories'),
          primary_category: $('bulk-primary').value,
          license: $('bulk-license').value.trim(),
          author: $('bulk-author').value.trim(),
          owner: $('bulk-owner').value.trim(),
        }),
      });
      showToast(`Updated ${data.updated} fonts & rebuilt catalog`, 'success');
      closeBulkModal();
      state.selected.clear();
      await loadFonts();
    } catch (err) {
      showToast(err.message, 'error');
    } finally {
      saveBtn.disabled = false;
      saveBtn.textContent = 'Apply & Rebuild';
    }
  }

  async function openBackupsModal() {
    $('backups-modal').classList.remove('hidden');
    const listEl = $('backups-list');
    listEl.textContent = 'Loading backups...';
    try {
      const data = await api('/api/backups');
      listEl.innerHTML = '';
      if (!data.backups || data.backups.length === 0) {
        listEl.textContent = 'No manifest backups found yet.';
        return;
      }
      for (const b of data.backups) {
        const row = document.createElement('div');
        row.className = 'backup-row';
        const label = document.createElement('span');
        label.textContent = `${b.name} (${b.size_kb} KB)`;
        const btn = document.createElement('button');
        btn.type = 'button';
        btn.className = 'btn btn-secondary btn-xs';
        btn.textContent = 'Restore';
        btn.onclick = async () => {
          if (!confirm(`Restore ${b.name} and rebuild catalog?`)) return;
          try {
            await api('/api/backups/restore', { method: 'POST', body: JSON.stringify({ name: b.name }) });
            showToast(`Restored ${b.name}`, 'success');
            $('backups-modal').classList.add('hidden');
            await loadFonts();
          } catch (err) {
            showToast(err.message, 'error');
          }
        };
        row.append(label, btn);
        listEl.appendChild(row);
      }
    } catch (err) {
      listEl.textContent = err.message;
    }
  }

  function wireEvents() {
    $('catalog-search').addEventListener('input', (e) => {
      state.search = e.target.value;
      $('clear-search-btn').classList.toggle('hidden', !state.search);
      renderGrid();
    });
    $('clear-search-btn').addEventListener('click', () => {
      state.search = '';
      $('catalog-search').value = '';
      $('clear-search-btn').classList.add('hidden');
      renderGrid();
    });

    document.addEventListener('keydown', (e) => {
      if (e.key === '/' && document.activeElement.tagName !== 'INPUT' && document.activeElement.tagName !== 'TEXTAREA') {
        e.preventDefault();
        $('catalog-search').focus();
      } else if (e.key === 'Escape') {
        closeFontModal();
        closeBulkModal();
        $('backups-modal').classList.add('hidden');
        $('stats-popover-menu').classList.add('hidden');
        $('sync-popover-menu').classList.add('hidden');
      }
    });

    $('category-pills').addEventListener('click', (e) => {
      const btn = e.target.closest('.pill');
      if (!btn) return;
      document.querySelectorAll('#category-pills .pill').forEach((p) => p.classList.remove('active'));
      btn.classList.add('active');
      state.category = btn.dataset.category;
      state.lowPerformingOnly = false;
      renderGrid();
    });

    $('sort-select').addEventListener('change', (e) => {
      state.sort = e.target.value;
      renderGrid();
    });

    $('preview-size-slider').addEventListener('input', (e) => {
      state.previewSize = Number(e.target.value);
      $('preview-size-label').textContent = `${state.previewSize}px`;
      renderGrid();
    });

    $('btn-stats-popover').addEventListener('click', () => {
      $('stats-popover-menu').classList.toggle('hidden');
      $('sync-popover-menu').classList.add('hidden');
    });
    $('stat-low-performing-btn').addEventListener('click', () => {
      state.lowPerformingOnly = !state.lowPerformingOnly;
      $('stats-popover-menu').classList.add('hidden');
      renderGrid();
    });

    $('btn-sync-menu-toggle').addEventListener('click', () => {
      $('sync-popover-menu').classList.toggle('hidden');
      $('stats-popover-menu').classList.add('hidden');
    });

    $('btn-sync-all').addEventListener('click', async () => {
      const msg = prompt('Commit message (leave blank for default):', '');
      if (msg === null) return;
      showToast('Building, verifying, and pushing to GitHub...');
      try {
        await api('/api/sync', { method: 'POST', body: JSON.stringify({ message: msg }) });
        showToast('Catalog built, verified, and pushed!', 'success');
        await loadFonts();
      } catch (err) {
        showToast(err.message, 'error');
      }
    });

    $('menu-build-verify').addEventListener('click', async () => {
      $('sync-popover-menu').classList.add('hidden');
      showToast('Running build_fonts.py & verify_fonts_catalog.py...');
      try {
        await api('/api/build', { method: 'POST', body: '{}' });
        showToast('Build & verification passed!', 'success');
        await loadFonts();
      } catch (err) {
        showToast(err.message, 'error');
      }
    });

    $('menu-sync-downloads').addEventListener('click', async () => {
      $('sync-popover-menu').classList.add('hidden');
      await loadFonts(true);
      showToast('Live downloads refreshed', 'success');
    });

    $('menu-backups').addEventListener('click', () => {
      $('sync-popover-menu').classList.add('hidden');
      openBackupsModal();
    });

    $('bulk-select-all').addEventListener('click', () => {
      getFilteredFonts().forEach((f) => state.selected.add(f.id));
      renderGrid();
    });
    $('bulk-clear').addEventListener('click', () => {
      state.selected.clear();
      renderGrid();
    });
    $('bulk-edit').addEventListener('click', openBulkModal);
    $('bulk-close-btn').addEventListener('click', closeBulkModal);
    $('bulk-cancel-btn').addEventListener('click', closeBulkModal);
    $('bulk-form').addEventListener('submit', saveBulk);
    $('field-category').addEventListener('change', lockPrimaryCheck);

    $('btn-add-font').addEventListener('click', () => openFontModal(null));
    $('modal-close-btn').addEventListener('click', closeFontModal);
    $('modal-cancel-btn').addEventListener('click', closeFontModal);
    $('backups-close-btn').addEventListener('click', () => $('backups-modal').classList.add('hidden'));
    $('font-form').addEventListener('submit', saveFont);
    $('btn-delete-font').addEventListener('click', () => state.editingFont && deleteFont(state.editingFont));
    $('modal-weight-select').addEventListener('change', updateModalSpecimen);
    $('modal-specimen-input').addEventListener('input', updateModalSpecimen);
  }

  wireEvents();
  loadFonts().catch((err) => showToast(err.message, 'error'));
})();
