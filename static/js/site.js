window.va = window.va || function () { (window.vaq = window.vaq || []).push(arguments); };

(() => {
  'use strict';

  const $ = (sel, root = document) => root.querySelector(sel);
  const PAGES = ['accueil', 'cours', 'prepa'];
  const reduceMotion = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  const wide = window.matchMedia('(min-width: 761px)');
  const ZOOMS = [0.75, 1, 1.25, 1.5, 2];
  const PDFJS = '/static/vendor/pdfjs/';
  const READER = { 'X-Reader': '1' };            // le serveur ne sert les fichiers qu'au lecteur du site
  const state = { levels: [], level: null, courses: [], courseId: null, lastFocus: null, zoom: loadZoom(), applyZoom: null, cleanup: null };
  const coursesCache = new Map();
  const courseCache = new Map();

  /* ── Utilitaires ─────────────────────────────────────────── */
  function el(tag, attrs = {}, ...children) {
    const node = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs)) {
      if (k === 'class') node.className = v;
      else if (k === 'text') node.textContent = v;
      else if (v === true) node.setAttribute(k, '');
      else if (v !== false && v != null) node.setAttribute(k, v);
    }
    node.append(...children.filter(c => c != null));
    return node;
  }

  async function api(url) {
    const res = await fetch(url, { headers: { Accept: 'application/json' } });
    if (!res.ok) throw new Error('HTTP ' + res.status);
    return res.json();
  }

  const shortDash = s => String(s || '').replace(/[—–]/g, '-');
  const fmtDate = iso => new Date(iso).toLocaleDateString('fr-FR', { day: 'numeric', month: 'long', year: 'numeric' });
  const kindIconClass = kind => (
    kind === 'pdf' ? 'fa-solid fa-file-pdf'
      : kind === 'image' ? 'fa-solid fa-image'
        : kind === 'other' ? 'fa-solid fa-paperclip'
          : 'fa-solid fa-file-lines'
  );
  const LEVEL_ICONS = {
    '6eme': 'fa-solid fa-6',
    '5eme': 'fa-solid fa-5',
    '4eme': 'fa-solid fa-4',
    '3eme': 'fa-solid fa-3',
    '2nd': 'fa-solid fa-2',
    '1L': 'fa-solid fa-book-open',
    '1S': 'fa-solid fa-flask',
    'TA': 'fa-solid fa-scroll',
    'TDC': 'fa-solid fa-square-root-variable',
  };
  function levelIconNode(lv) {
    const cls = LEVEL_ICONS[lv.id] || (lv.icon && lv.icon.startsWith('fa-') ? lv.icon : '');
    return cls ? el('i', { class: cls, 'aria-hidden': 'true' }) : document.createTextNode(lv.icon || '');
  }

  let toastTimer;
  function showToast(msg) {
    const t = $('#toast');
    t.textContent = msg;
    t.classList.add('show');
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => t.classList.remove('show'), 2600);
  }

  /* ── Niveaux déjà consultés (IndexedDB, local à l'appareil) ─ */
  let db = null;
  function openDB() {
    return new Promise(resolve => {
      if (!window.indexedDB) return resolve(null);
      const req = indexedDB.open('schoolDB', 1);
      req.onupgradeneeded = e => e.target.result.createObjectStore('visited', { keyPath: 'id' });
      req.onsuccess = e => { db = e.target.result; resolve(db); };
      req.onerror = () => resolve(null);
    });
  }
  function markVisited(id) {
    if (db) db.transaction('visited', 'readwrite').objectStore('visited').put({ id, ts: Date.now() });
  }
  function getVisited() {
    return new Promise(resolve => {
      if (!db) return resolve(new Set());
      const req = db.transaction('visited', 'readonly').objectStore('visited').getAllKeys();
      req.onsuccess = e => resolve(new Set(e.target.result));
      req.onerror = () => resolve(new Set());
    });
  }

  /* ── Pages (accueil / cours / prépa) ─────────────────────── */
  function parseHash() {
    const [page, arg] = location.hash.replace(/^#/, '').split('/');
    return { page: PAGES.includes(page) ? page : 'accueil', arg };
  }

  function showPage(page) {
    document.querySelectorAll('.page').forEach(p => p.classList.toggle('active', p.id === 'page-' + page));
    document.querySelectorAll('.nav-link').forEach(a => a.classList.toggle('active', a.dataset.page === page));
    closeMenu();
    if (page === 'cours') loadLevels();
  }

  async function handleHash() {
    const { page, arg } = parseHash();
    const wasActive = $('#page-' + page).classList.contains('active');
    showPage(page);
    if (!wasActive) window.scrollTo({ top: 0, behavior: reduceMotion ? 'auto' : 'smooth' });

    const id = Number(arg);
    if (page === 'cours' && id) {
      if (state.courseId !== id || !$('#modal-overlay').classList.contains('open')) {
        try {
          let course = courseCache.get(id);
          if (!course) {
            course = await api('/api/courses/' + id);
            courseCache.set(id, course);
          }
          await openLevel(course.level_id, course.id);
        } catch { showToast('Ce cours est introuvable.'); history.replaceState(null, '', '#cours'); }
      }
    } else if ($('#modal-overlay').classList.contains('open')) {
      closeModal(false);
    }
  }

  function closeMenu() {
    $('#main-nav').classList.remove('open');
    $('#burger').setAttribute('aria-expanded', 'false');
  }

  /* ── Grille des niveaux ──────────────────────────────────── */
  async function loadLevels(force = false) {
    const grid = $('#levels-grid');
    if (state.levels.length && !force) {
      renderLevels(await getVisited());
      return;
    }
    if (!state.levels.length) grid.replaceChildren(el('p', { class: 'grid-state', text: 'Chargement…' }));
    try {
      state.levels = await api('/api/levels');
    } catch {
      grid.replaceChildren(el('div', { class: 'grid-state' },
        el('p', { text: 'Impossible de charger les niveaux.' }),
        el('button', { class: 'viewer-btn retry', type: 'button', text: 'Réessayer' })));
      $('.retry', grid).addEventListener('click', () => loadLevels(true));
      return;
    }
    renderLevels(await getVisited());
  }

  function renderLevels(visited) {
    const grid = $('#levels-grid');
    const nodes = [];
    let lastCat = '';
    for (const lv of state.levels) {
      if (lv.cat !== lastCat) {
        nodes.push(el('div', { class: 'cat-label', text: lv.cat }));
        lastCat = lv.cat;
      }
      const label = lv.count === 0 ? 'Bientôt' : lv.count === 1 ? '1 cours' : lv.count + ' cours';
      const card = el('button', { class: 'level-card', type: 'button', 'data-id': lv.id, 'data-name': shortDash(lv.name) },
        el('div', { class: 'level-icon' }, levelIconNode(lv)),
        el('div', { class: 'level-name', text: shortDash(lv.name) }),
        el('div', { class: 'level-count' + (lv.count ? '' : ' empty'), text: label }));
      card.addEventListener('click', () => { openLevel(lv.id); });
      nodes.push(card);
    }
    grid.replaceChildren(...nodes);
    filterLevels();
  }

  function filterLevels() {
    const q = $('#level-search').value.trim().toLowerCase();
    $('#search-clear').style.display = q ? 'flex' : 'none';
    document.querySelectorAll('.level-card').forEach(c => {
      c.style.display = c.dataset.name.toLowerCase().includes(q) ? '' : 'none';
    });
  }

  /* ── Fenêtre : liste des cours + lecteur ─────────────────── */
  async function openLevel(levelId, courseId = null) {
    if (!state.levels.length) state.levels = await api('/api/levels');
    const lv = state.levels.find(l => l.id === levelId);
    if (!lv) return;
    state.level = lv;
    state.courseId = null;
    markVisited(lv.id);

    $('#modal-icon').replaceChildren(levelIconNode(lv));
    $('#modal-title').textContent = 'Cours - ' + shortDash(lv.name);
    $('#modal-sub').textContent = shortDash(lv.sub.includes(lv.cat) ? lv.sub : lv.sub + ' · ' + lv.cat);
    $('#course-layout').classList.remove('has-selection', 'is-empty');
    $('#course-viewer').replaceChildren();

    if (!$('#modal-overlay').classList.contains('open')) {
      state.lastFocus = document.activeElement;
      $('#modal-overlay').classList.add('open');
      document.body.style.overflow = 'hidden';
      $('#modal-close').focus();
    }
    history.replaceState(null, '', '#cours');

    const list = $('#course-list');
    if (coursesCache.has(lv.id)) {
      state.courses = coursesCache.get(lv.id);
    } else {
      list.replaceChildren(el('div', { class: 'list-state' }, el('div', { class: 'spinner', style: 'margin:0 auto 10px' }), 'Chargement…'));
      try {
        state.courses = await api(`/api/levels/${encodeURIComponent(lv.id)}/courses`);
        coursesCache.set(lv.id, state.courses);
      } catch {
        list.replaceChildren(el('div', { class: 'list-state' },
          el('p', { text: 'Impossible de charger les cours.' }),
          el('button', { class: 'viewer-btn retry', type: 'button', text: 'Réessayer' })));
        $('.retry', list).addEventListener('click', () => openLevel(levelId, courseId));
        return;
      }
    }
    if (state.courses.some(c => c.file_kind === 'pdf')) loadPdfJs().catch(() => {});
    renderCourseList();
    // Affichage direct : le cours demandé, sinon le premier (sur mobile la liste d'abord,
    // sauf s'il n'y a qu'un seul cours)
    if (courseId) openCourse(courseId);
    else if (state.courses.length && (wide.matches || state.courses.length === 1)) openCourse(state.courses[0].id);
  }

  function renderCourseList() {
    const list = $('#course-list');
    $('#course-layout').classList.toggle('is-empty', !state.courses.length);
    if (!state.courses.length) {
      list.replaceChildren(el('div', { class: 'list-state', text: 'Aucun cours n’est encore publié pour ce niveau. Revenez bientôt !' }));
      return;
    }
    list.replaceChildren(...state.courses.map(c => {
      const btn = el('button', { class: 'course-item', type: 'button', 'data-id': c.id, 'aria-current': String(c.id === state.courseId) },
        el('span', { class: 'course-item-icon kind-' + (c.file_kind || 'text'), 'aria-hidden': 'true' },
          el('i', { class: kindIconClass(c.file_kind), 'aria-hidden': 'true' })),
        el('span', {},
          el('span', { class: 'course-item-title', text: shortDash(c.title) }),
          el('span', { class: 'course-item-date', text: fmtDate(c.created_at) })));
      btn.addEventListener('click', () => openCourse(c.id));
      return btn;
    }));
  }

  async function openCourse(id) {
    teardownViewer();
    state.courseId = id;
    $('#course-layout').classList.add('has-selection');
    document.querySelectorAll('.course-item').forEach(b => b.setAttribute('aria-current', String(Number(b.dataset.id) === id)));
    const viewer = $('#course-viewer');
    viewer.scrollTop = 0;
    history.replaceState(null, '', '#cours/' + id);
    const cached = courseCache.get(id);
    if (cached) {
      renderViewer(cached);
      return;
    }
    const meta = state.courses.find(c => c.id === id);
    if (meta && meta.file_kind === 'pdf') loadPdfJs().catch(() => {});
    viewer.replaceChildren(el('div', { class: 'viewer-empty' }, el('div', { class: 'spinner', style: 'margin:0 auto 10px' }), 'Chargement du cours…'));
    try {
      const course = await api('/api/courses/' + id);
      courseCache.set(id, course);
      renderViewer(course);
    } catch {
      if (state.courseId !== id) return;
      viewer.replaceChildren(el('div', { class: 'viewer-empty' },
        el('p', { text: 'Ce cours n’est plus disponible.' }),
        el('button', { class: 'viewer-btn retry', type: 'button', text: 'Fermer' })));
      $('.retry', viewer).addEventListener('click', () => {
        state.courseId = null;
        $('#course-layout').classList.remove('has-selection');
        $('#course-viewer').replaceChildren();
        openLevel(state.level.id);
      });
    }
  }

  /* ── Lecteur : le cours s'affiche dans la page (pas de téléchargement) ── */
  function loadZoom() {
    try { const z = parseFloat(localStorage.getItem('viewerZoom')); if (ZOOMS.includes(z)) return z; } catch { /* ignoré */ }
    return 1;
  }

  function teardownViewer() {
    if (state.cleanup) { state.cleanup(); state.cleanup = null; }
    state.applyZoom = null;
  }

  let pdfjsPromise = null;
  function loadPdfJs() {
    if (!pdfjsPromise) {
      pdfjsPromise = import(PDFJS + 'pdf.min.js').then(lib => {
        lib.GlobalWorkerOptions.workerSrc = PDFJS + 'pdf.worker.min.js';
        return lib;
      }).catch(err => { pdfjsPromise = null; throw err; });
    }
    return pdfjsPromise;
  }

  function zoomControls() {
    const label = el('span', { class: 'zoom-label', 'aria-live': 'polite' });
    const minus = el('button', { class: 'zoom-btn', type: 'button', 'aria-label': 'Réduire la taille', text: '−' });
    const plus = el('button', { class: 'zoom-btn', type: 'button', 'aria-label': 'Agrandir la taille', text: '+' });
    const refresh = () => {
      label.textContent = Math.round(state.zoom * 100) + ' %';
      minus.disabled = state.zoom <= ZOOMS[0];
      plus.disabled = state.zoom >= ZOOMS[ZOOMS.length - 1];
    };
    const step = dir => {
      const i = ZOOMS.indexOf(state.zoom) + dir;
      if (i < 0 || i >= ZOOMS.length) return;
      state.zoom = ZOOMS[i];
      try { localStorage.setItem('viewerZoom', String(state.zoom)); } catch { /* ignoré */ }
      refresh();
      if (state.applyZoom) state.applyZoom();
    };
    minus.addEventListener('click', () => step(-1));
    plus.addEventListener('click', () => step(1));
    refresh();
    return el('div', { class: 'zoom', role: 'group', 'aria-label': 'Taille d’affichage' }, minus, label, plus);
  }

  // Dessine le PDF page par page dans la page. Seules les pages proches de l'écran sont
  // dessinées, les autres sont libérées : fonctionne aussi pour de très longs cours.
  function mountPdf(container, url, courseId) {
    let doc = null, observer = null, resizeObs = null, resizeTimer = 0, destroyed = false, lastWidth = 0;
    const pages = new Map();                       // n° de page -> { slot, canvas, task, busy }
    const holder = el('div', { class: 'pdf-pages' });
    holder.addEventListener('contextmenu', e => e.preventDefault());
    const status = el('div', { class: 'viewer-empty' }, el('div', { class: 'spinner', style: 'margin:0 auto 10px' }), 'Chargement du cours…');
    container.append(status, holder);

    const scroller = () => container.closest('.viewer-body') || container;
    const pageWidth = () => Math.max(240, Math.min(scroller().clientWidth - 40, 1000) * state.zoom);

    function release(n) {
      const p = pages.get(n);
      if (!p || !p.canvas) return;
      if (p.task) { try { p.task.cancel(); } catch { /* ignoré */ } p.task = null; }
      p.canvas.width = p.canvas.height = 0;
      p.canvas.remove();
      p.canvas = null;
    }

    async function draw(n) {
      const p = pages.get(n);
      if (!p || p.canvas || p.busy || destroyed) return;
      p.busy = true;
      try {
        const page = await doc.getPage(n);
        if (destroyed || !p.visible) return;
        const base = page.getViewport({ scale: 1 });
        const cssWidth = pageWidth();
        const dpr = Math.min(window.devicePixelRatio || 1, 2);
        const viewport = page.getViewport({ scale: (cssWidth / base.width) * dpr });
        const canvas = el('canvas', { 'aria-label': 'Page ' + n, draggable: 'false' });
        canvas.width = Math.floor(viewport.width);
        canvas.height = Math.floor(viewport.height);
        p.slot.style.height = (cssWidth * base.height / base.width) + 'px';
        p.canvas = canvas;
        p.slot.append(canvas);
        p.task = page.render({ canvasContext: canvas.getContext('2d'), viewport });
        await p.task.promise;
        p.task = null;
      } catch (err) {
        if (!(err && err.name === 'RenderingCancelledException')) console.error(err);
      } finally {
        p.busy = false;
        if (!p.visible && p.canvas) release(n);
      }
    }

    function build() {
      if (!doc) return;
      if (observer) observer.disconnect();
      for (const n of pages.keys()) release(n);
      pages.clear();
      holder.replaceChildren();
      lastWidth = scroller().clientWidth;
      const w = pageWidth();
      const ratio = state.ratio || 1.414;
      observer = new IntersectionObserver(entries => {
        for (const e of entries) {
          const n = Number(e.target.dataset.n);
          const p = pages.get(n);
          p.visible = e.isIntersecting;
          if (e.isIntersecting) draw(n); else release(n);
        }
      }, { root: scroller(), rootMargin: '1400px 0px' });
      for (let n = 1; n <= doc.numPages; n++) {
        const slot = el('div', { class: 'pdf-page', 'data-n': n, style: `width:${w}px;height:${w * ratio}px` });
        pages.set(n, { slot, canvas: null, task: null, busy: false, visible: false });
        holder.append(slot);
        observer.observe(slot);
      }
    }

    state.applyZoom = build;
    state.cleanup = () => {
      destroyed = true;
      clearTimeout(resizeTimer);
      if (resizeObs) resizeObs.disconnect();
      if (observer) observer.disconnect();
      for (const n of pages.keys()) release(n);
      pages.clear();
      if (doc) doc.destroy();
    };

    (async () => {
      try {
        const lib = await loadPdfJs();
        const task = lib.getDocument({
          url, cMapUrl: PDFJS + 'cmaps/', cMapPacked: true,
          standardFontDataUrl: PDFJS + 'standard_fonts/', isEvalSupported: false, httpHeaders: READER,
        });
        const loaded = await task.promise;
        if (destroyed || state.courseId !== courseId) { loaded.destroy(); return; }
        doc = loaded;
        const first = await doc.getPage(1);
        const v = first.getViewport({ scale: 1 });
        state.ratio = v.height / v.width;
        status.remove();
        build();
        resizeObs = new ResizeObserver(() => {
          clearTimeout(resizeTimer);
          resizeTimer = setTimeout(() => { if (Math.abs(scroller().clientWidth - lastWidth) > 12) build(); }, 200);
        });
        resizeObs.observe(scroller());
      } catch (err) {
        if (destroyed) return;
        console.error(err);
        status.replaceChildren(el('p', { text: 'Impossible d’afficher ce cours pour le moment.' }),
          el('button', { class: 'viewer-btn retry', type: 'button', text: 'Réessayer' }));
        $('.retry', status).addEventListener('click', () => openCourse(courseId));
      }
    })();
  }

  function renderViewer(c) {
    if (state.courseId !== c.id) return;               // l'utilisateur a changé de cours entre-temps
    teardownViewer();
    const back = el('button', { class: 'viewer-back', type: 'button' },
      el('i', { class: 'fa-solid fa-arrow-left', 'aria-hidden': 'true' }), ' Tous les cours');
    back.addEventListener('click', () => {
      teardownViewer();
      state.courseId = null;
      $('#course-layout').classList.remove('has-selection');
      document.querySelectorAll('.course-item').forEach(b => b.setAttribute('aria-current', 'false'));
      history.replaceState(null, '', '#cours');
    });

    const head = el('div', { class: 'viewer-head' }, back,
      el('div', { class: 'viewer-headrow' },
        el('div', { class: 'viewer-headtext' },
          el('h3', { class: 'viewer-title', text: shortDash(c.title) }),
          el('div', { class: 'viewer-meta', text: 'Publié le ' + fmtDate(c.created_at) })),
        zoomControls()));
    const body = el('div', { class: 'viewer-body' });

    let textNode = null;
    if (c.content) {
      textNode = el('article', { class: 'viewer-text', text: c.content });
      body.append(textNode);
    }
    let img = null;
    if (c.file_url && c.file_kind === 'image') {
      img = el('img', { class: 'viewer-img', alt: c.title, draggable: 'false' });
      img.addEventListener('contextmenu', e => e.preventDefault());
      body.append(el('div', { class: 'viewer-imgwrap' }, img));
      let blobUrl = null, gone = false;
      state.cleanup = () => { gone = true; if (blobUrl) URL.revokeObjectURL(blobUrl); };
      fetch(c.file_url, { headers: READER }).then(r => { if (!r.ok) throw new Error(r.status); return r.blob(); })
        .then(blob => { if (!gone) { blobUrl = URL.createObjectURL(blob); img.src = blobUrl; } })
        .catch(() => { if (!gone) img.replaceWith(el('p', { class: 'viewer-empty', text: 'Impossible d’afficher cette image.' })); });
    } else if (c.file_url && c.file_kind === 'other') {
      body.append(el('div', { class: 'viewer-empty' }, el('p', { text: 'Ce format de fichier ne peut pas être affiché dans la page.' })));
    }

    $('#course-viewer').replaceChildren(head, body);
    const applyTextImg = () => {
      if (textNode) textNode.style.fontSize = (1.15 * state.zoom) + 'rem';
      if (img) img.style.width = Math.round(state.zoom * 100) + '%';
    };
    applyTextImg();
    state.applyZoom = applyTextImg;
    if (c.file_url && c.file_kind === 'pdf') {
      const pdfBox = el('div', { class: 'pdf-box' });
      body.append(pdfBox);
      mountPdf(pdfBox, c.file_url, c.id);
      const pdfBuild = state.applyZoom;
      state.applyZoom = () => { applyTextImg(); pdfBuild(); };
    }
  }

  async function closeModal(updateHash = true) {
    if (!$('#modal-overlay').classList.contains('open')) return;
    $('#modal-overlay').classList.remove('open');
    document.body.style.overflow = '';
    teardownViewer();
    state.courseId = null;
    $('#course-viewer').replaceChildren();               // arrête le PDF en cours d'affichage
    if (updateHash && parseHash().page === 'cours') history.replaceState(null, '', '#cours');
    if (state.lastFocus && state.lastFocus.isConnected) state.lastFocus.focus();
    if (state.levels.length) renderLevels(await getVisited());   // met à jour les pastilles sans re-fetch
  }

  /* ── Animations de l'accueil ─────────────────────────────── */
  function animateCounters() {
    document.querySelectorAll('.stat-num').forEach(node => {
      const target = parseInt(node.dataset.target, 10);
      const suffix = node.dataset.suffix || '';
      if (reduceMotion) { node.textContent = target + suffix; return; }
      let cur = 0;
      const step = Math.max(1, Math.ceil(target / 30));
      const timer = setInterval(() => {
        cur = Math.min(cur + step, target);
        node.textContent = cur + suffix;
        if (cur >= target) clearInterval(timer);
      }, 45);
    });
  }

  function initReveal() {
    if (reduceMotion || !('IntersectionObserver' in window)) return;
    const obs = new IntersectionObserver(entries => entries.forEach(e => {
      if (e.isIntersecting) { e.target.style.opacity = '1'; e.target.style.transform = 'translateY(0)'; obs.unobserve(e.target); }
    }), { threshold: 0.15 });
    document.querySelectorAll('.feat-card').forEach(node => {
      node.style.opacity = '0';
      node.style.transform = 'translateY(20px)';
      node.style.transition = 'opacity .5s ease, transform .5s ease';
      obs.observe(node);
    });
  }

  /* ── Démarrage ───────────────────────────────────────────── */
  $('#burger').addEventListener('click', () => {
    const open = $('#main-nav').classList.toggle('open');
    $('#burger').setAttribute('aria-expanded', String(open));
  });
  $('#level-search').addEventListener('input', filterLevels);
  $('#search-clear').addEventListener('click', () => { $('#level-search').value = ''; filterLevels(); $('#level-search').focus(); });
  $('#modal-close').addEventListener('click', () => closeModal());
  $('#modal-overlay').addEventListener('click', e => { if (e.target === e.currentTarget) closeModal(); });
  document.addEventListener('keydown', e => { if (e.key === 'Escape') closeModal(); });
  window.addEventListener('hashchange', handleHash);

  openDB().then(() => {
    handleHash();
    setTimeout(animateCounters, 400);
    initReveal();
  });

  if ('serviceWorker' in navigator) {
    window.addEventListener('load', async () => {
      try {
        const reg = await navigator.serviceWorker.getRegistration('/');
        const existing = reg && (reg.active || reg.installing || reg.waiting);
        if (!existing || !existing.scriptURL.endsWith('/sw.js')) {
          await navigator.serviceWorker.register('/sw.js', { scope: '/' });
        }
      } catch { /* ignoré */ }
    });
  }
})();
