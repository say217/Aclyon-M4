/**
 * ACLYON — Research Intelligence Platform
 * app.js
 *
 * Architecture:
 *  - ResearchLibrary: data store + filtering
 *  - SidebarController: renders paper cards, handles selection
 *  - ViewerController: controls PDF workspace
 *  - CopilotController: chat UI, AI responses
 *  - App: orchestrates all controllers
 */

'use strict';

/* ══════════════════════════════════════════════════════════
   RESEARCH DATA STORE (Populated dynamically on initialization)
   ══════════════════════════════════════════════════════════ */
let PAPERS = [];

/* Quick access lookup helper */
function getPaperMap() {
  return Object.fromEntries(PAPERS.map(p => [p.id, p]));
}


/* ══════════════════════════════════════════════════════════
   CHIP PROMPTS — quick-action buttons map to real questions
   sent to the LangGraph research agent
   ══════════════════════════════════════════════════════════ */
const CHIP_PROMPTS = {
  summarize: (paper) => `Summarize this paper${paper ? ` ("${paper.title}")` : ''} for me \u2014 core contribution, methods, and key results.`,
  compare: () => `Compare the papers in my library \u2014 highlight methodological differences, performance benchmarks, and conceptual similarities.`,
  limitations: (paper) => `What are the limitations and weaknesses of this paper${paper ? ` ("${paper.title}")` : ''}?`,
  insights: (paper) => `Extract the key insights and takeaways from this paper${paper ? ` ("${paper.title}")` : ''}.`,
  citations: (paper) => `Give me a proper APA citation for this paper${paper ? ` ("${paper.title}")` : ''}.`,
  related: (paper) => `What related work or papers in the library are most relevant to this paper${paper ? ` ("${paper.title}")` : ''}?`,
  equations: (paper) => `Explain the key equations or formulas used in this paper${paper ? ` ("${paper.title}")` : ''}.`,
};

/* ══════════════════════════════════════════════════════════
   MARKDOWN — wrapper/renderer for agent responses
   ══════════════════════════════════════════════════════════ */
function formatInlineMarkdown(raw) {
  let s = raw;

  // Protect inline code spans from bold/italic/link parsing
  const codeSpans = [];
  s = s.replace(/`([^`]+)`/g, (_, code) => {
    const idx = codeSpans.length;
    codeSpans.push(`<code>${code}</code>`);
    return `__INLINE_CODE_${idx}__`;
  });

  // Bold + italic ***text***
  s = s.replace(/\*\*\*(.+?)\*\*\*/g, '<strong><em>$1</em></strong>');

  // Bold **text**
  s = s.replace(/\*\*(.+?)\*\*/g, '<strong>$1</strong>');

  // Strikethrough ~~text~~
  s = s.replace(/~~(.+?)~~/g, '<del>$1</del>');

  // Italics *text* (avoid matching inside strong/words)
  s = s.replace(/(^|[^*\w])\*([^*\n]+?)\*([^*\w]|$)/g, '$1<em>$2</em>$3');

  // Markdown links [text](url)
  s = s.replace(/\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/g,
    '<a href="$2" target="_blank" rel="noopener noreferrer">$1</a>');

  // Bare URLs (not already inside an href attribute)
  s = s.replace(/(^|[\s(])(https?:\/\/[^\s<)]+)/g,
    '$1<a href="$2" target="_blank" rel="noopener noreferrer">$2</a>');

  // Highlight bracketed numeric citations like [1], [5]
  s = s.replace(/\[(\d+)\](?!\()/g, '<span class="md-cite">[$1]</span>');

  // Restore inline code spans
  codeSpans.forEach((html, idx) => {
    s = s.replace(`__INLINE_CODE_${idx}__`, html);
  });

  return s;
}

function renderMarkdown(raw) {
  let text = raw == null ? '' : String(raw).replace(/\r\n/g, '\n');

  // 1. Extract Display Math (Blocks)
  const displayMathBlocks = [];
  text = text.replace(/\$\$([\s\S]+?)\$\$/g, (_, math) => {
    const placeholder = `__MATH_DISPLAY_${displayMathBlocks.length}__`;
    displayMathBlocks.push(math);
    return `\n\n${placeholder}\n\n`;
  });
  text = text.replace(/\\\[([\s\S]+?)\\\]/g, (_, math) => {
    const placeholder = `__MATH_DISPLAY_${displayMathBlocks.length}__`;
    displayMathBlocks.push(math);
    return `\n\n${placeholder}\n\n`;
  });

  // 2. Extract Inline Math
  const inlineMathBlocks = [];
  text = text.replace(/(?<!\\)\$((?!\s)[^$\n]+?(?<!\s))(?<!\\)\$/g, (_, math) => {
    const placeholder = `__MATH_INLINE_${inlineMathBlocks.length}__`;
    inlineMathBlocks.push(math);
    return placeholder;
  });
  text = text.replace(/\\\(([\s\S]+?)\\\)/g, (_, math) => {
    const placeholder = `__MATH_INLINE_${inlineMathBlocks.length}__`;
    inlineMathBlocks.push(math);
    return placeholder;
  });

  // 3. Extract fenced code blocks before escaping/line-splitting
  const codeBlocks = [];
  text = text.replace(/```([a-zA-Z0-9_+-]*)\n?([\s\S]*?)```/g, (_, lang, code) => {
    const escapedCode = code
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .trimEnd();
    const langAttr = lang ? ` data-lang="${lang}"` : '';
    const idx = codeBlocks.length;
    codeBlocks.push(`<pre class="code-block"${langAttr}><code>${escapedCode}</code></pre>`);
    return `\n\n__CODE_BLOCK_${idx}__\n\n`;
  });

  // 4. Escape remaining HTML
  text = text
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;');

  // 5. Parse block-level markdown line by line
  const lines = text.split('\n');
  const out = [];
  let listType = null; // 'ul' | 'ol' | null
  let inBlockquote = false;
  let paragraphLines = [];

  const flushParagraph = () => {
    if (paragraphLines.length > 0) {
      out.push(`<p>${paragraphLines.map(formatInlineMarkdown).join('<br>')}</p>`);
      paragraphLines = [];
    }
  };

  const closeList = () => {
    if (listType) {
      out.push(`</${listType}>`);
      listType = null;
    }
  };

  const closeBlockquote = () => {
    if (inBlockquote) {
      out.push('</blockquote>');
      inBlockquote = false;
    }
  };

  const parseTableRow = (row) => {
    let trimmed = row.trim();
    if (trimmed.startsWith('|')) trimmed = trimmed.slice(1);
    if (trimmed.endsWith('|')) trimmed = trimmed.slice(0, -1);
    return trimmed.split('|').map(cell => cell.trim());
  };

  const isTableSeparator = (row) => /^\s*\|?\s*:?-{3,}:?\s*(\|\s*:?-{3,}:?\s*)+\|?\s*$/.test(row);

  for (let i = 0; i < lines.length; i++) {
    const line = lines[i];
    const trimmed = line.trim();

    // Blank line ends open blocks cleanly (no extra <br> spam)
    if (trimmed === '') {
      flushParagraph();
      closeList();
      closeBlockquote();
      continue;
    }

    // Code block placeholder
    const codeMatch = trimmed.match(/^__CODE_BLOCK_(\d+)__$/);
    if (codeMatch) {
      flushParagraph();
      closeList();
      closeBlockquote();
      out.push(codeBlocks[Number(codeMatch[1])]);
      continue;
    }

    // Display math placeholder
    if (/^__MATH_DISPLAY_\d+__$/.test(trimmed)) {
      flushParagraph();
      closeList();
      closeBlockquote();
      out.push(`<div class="md-math-block">${trimmed}</div>`);
      continue;
    }

    // Horizontal rule (---, ***, ___)
    if (/^(?:-{3,}|\*{3,}|_{3,})$/.test(trimmed)) {
      flushParagraph();
      closeList();
      closeBlockquote();
      out.push('<hr class="md-hr">');
      continue;
    }

    // Heading (# .. ######)
    const headingMatch = trimmed.match(/^(#{1,6})\s+(.*)$/);
    if (headingMatch) {
      flushParagraph();
      closeList();
      closeBlockquote();
      const level = headingMatch[1].length;
      out.push(`<h${level} class="md-h${level}">${formatInlineMarkdown(headingMatch[2].trim())}</h${level}>`);
      continue;
    }

    // Table (header row followed by separator row)
    if (trimmed.includes('|') && i + 1 < lines.length && isTableSeparator(lines[i + 1])) {
      flushParagraph();
      closeList();
      closeBlockquote();
      const headers = parseTableRow(trimmed);
      let tableHtml = '<div class="md-table-wrap"><table class="md-table"><thead><tr>';
      headers.forEach(h => { tableHtml += `<th>${formatInlineMarkdown(h)}</th>`; });
      tableHtml += '</tr></thead><tbody>';
      i += 2;
      while (i < lines.length && lines[i].trim().includes('|') && lines[i].trim() !== '') {
        const cells = parseTableRow(lines[i]);
        tableHtml += '<tr>';
        headers.forEach((_, colIdx) => {
          tableHtml += `<td>${formatInlineMarkdown(cells[colIdx] || '')}</td>`;
        });
        tableHtml += '</tr>';
        i++;
      }
      i--; // compensate for loop increment
      tableHtml += '</tbody></table></div>';
      out.push(tableHtml);
      continue;
    }

    // Blockquote (> ...)
    const quoteMatch = trimmed.match(/^&gt;\s?(.*)$/);
    if (quoteMatch) {
      flushParagraph();
      closeList();
      if (!inBlockquote) {
        out.push('<blockquote class="md-blockquote">');
        inBlockquote = true;
      }
      out.push(`<p>${formatInlineMarkdown(quoteMatch[1])}</p>`);
      continue;
    } else if (inBlockquote) {
      closeBlockquote();
    }

    // Bullet list (-, *, •)
    const bulletMatch = trimmed.match(/^[-*\u2022]\s+(.*)$/);
    if (bulletMatch) {
      flushParagraph();
      if (listType !== 'ul') {
        closeList();
        out.push('<ul class="md-list">');
        listType = 'ul';
      }
      out.push(`<li>${formatInlineMarkdown(bulletMatch[1])}</li>`);
      continue;
    }

    // Numbered list (1. ...)
    const numberedMatch = trimmed.match(/^\d+\.\s+(.*)$/);
    if (numberedMatch) {
      flushParagraph();
      if (listType !== 'ol') {
        closeList();
        out.push('<ol class="md-list">');
        listType = 'ol';
      }
      out.push(`<li>${formatInlineMarkdown(numberedMatch[1])}</li>`);
      continue;
    }

    // Regular paragraph text
    closeList();
    paragraphLines.push(trimmed);
  }

  flushParagraph();
  closeList();
  closeBlockquote();

  let html = out.join('\n');

  // 6. Restore Display Math
  displayMathBlocks.forEach((math, idx) => {
    html = html.replace(`__MATH_DISPLAY_${idx}__`, `$$$$${math}$$$$`);
  });

  // 7. Restore Inline Math
  inlineMathBlocks.forEach((math, idx) => {
    html = html.replace(`__MATH_INLINE_${idx}__`, `$$${math}$$`);
  });

  return html;
}


function renderMath(element) {
  if (window.renderMathInElement) {
    try {
      window.renderMathInElement(element, {
        delimiters: [
          { left: '$$', right: '$$', display: true },
          { left: '$', right: '$', display: false },
          { left: '\\(', right: '\\)', display: false },
          { left: '\\[', right: '\\]', display: true },
          { left: '\\begin{equation}', right: '\\end{equation}', display: true },
          { left: '\\begin{align}', right: '\\end{align}', display: true },
          { left: '\\begin{gather}', right: '\\end{gather}', display: true }
        ],
        throwOnError: false
      });
    } catch (e) {
      console.error("KaTeX math rendering failed:", e);
    }
  }
}



/* ══════════════════════════════════════════════════════════
   UTILITY
   ══════════════════════════════════════════════════════════ */
function qs(sel, ctx = document) { return ctx.querySelector(sel); }
function qsa(sel, ctx = document) { return [...ctx.querySelectorAll(sel)]; }

function truncate(str, max) {
  return str.length > max ? str.slice(0, max - 1) + '…' : str;
}

function shortAuthors(authors) {
  if (!authors) return '—';
  const parts = authors.split(',');
  if (parts.length <= 2) return authors;
  return parts[0].trim() + ' et al.';
}

function formatTime() {
  const now = new Date();
  return now.toLocaleTimeString('en-US', { hour: '2-digit', minute: '2-digit', hour12: true });
}

function showToast(msg) {
  const el = document.createElement('div');
  el.className = 'toast';
  el.textContent = msg;
  document.body.appendChild(el);
  setTimeout(() => el.remove(), 3000);
}

function sleep(ms) { return new Promise(r => setTimeout(r, ms)); }


/* ══════════════════════════════════════════════════════════
   SIDEBAR CONTROLLER
   ══════════════════════════════════════════════════════════ */
class SidebarController {
  constructor(onSelectPaper, onResearchComplete) {
    this.onSelectPaper = onSelectPaper;
    this.onResearchComplete = onResearchComplete;
    this.selectedId = null;
    this.searchQuery = '';
    this.currentCollection = 'all';
    this.researchLoaderTimer = null;
    this.researchAbortController = null;
    this.researchRunning = false;

    this.recentList = qs('#recentPapersList');
    this.favoritesList = qs('#favoritesPapersList');
    this.uploadedList = qs('#uploadedPapersList');
    this.searchInput = qs('#searchInput');
    this.collapseBtn = qs('#sidebarCollapseBtn');
    this.sidebar = qs('#sidebar');
    this.navItems = qsa('#collectionsList .nav-item');
    this.researchBtn = qs('#researchTopicBtn');
    this.researchPopover = qs('#researchPopover');
    this.researchBackdrop = null;
    this.researchCloseBtn = qs('#closeResearchPopoverBtn');
    this.researchForm = qs('#researchPromptForm');
    this.researchInput = qs('#researchTopicInput');
    this.researchLoader = qs('#researchLoader');
    this.researchCancelBtn = qs('#researchCancelBtn');
    this.researchResult = qs('#researchResult');
    this.researchEnterBtn = qs('#researchEnterBtn');

    this._bindEvents();
    this.render();
  }

  _bindEvents() {
    this.searchInput.addEventListener('input', (e) => {
      this.searchQuery = e.target.value.toLowerCase();
      this.render();
    });

    this.collapseBtn.addEventListener('click', () => {
      const isCollapsed = this.sidebar.classList.toggle('collapsed');
      this.collapseBtn.classList.toggle('is-collapsed', isCollapsed);
      const label = isCollapsed ? 'Expand sidebar' : 'Collapse sidebar';
      this.collapseBtn.setAttribute('aria-label', label);
      this.collapseBtn.setAttribute('title', label);
      this.collapseBtn.setAttribute('aria-expanded', String(!isCollapsed));
    });

    this.navItems.forEach(item => {
      item.addEventListener('click', () => {
        this.navItems.forEach(n => n.classList.remove('active'));
        item.classList.add('active');
        this.currentCollection = item.dataset.collection || 'all';
        this.render();
      });
    });

    if (this.researchBtn && this.researchPopover) {
      this.researchBtn.addEventListener('click', () => this._openResearchPopover());
    }

    const researchBackdrop = qs('#researchPopoverBackdrop');
    if (researchBackdrop) {
      researchBackdrop.addEventListener('click', () => this._closeResearchPopover());
    }

    if (this.researchCloseBtn) {
      this.researchCloseBtn.addEventListener('click', () => this._closeResearchPopover());
    }

    if (this.researchForm) {
      this.researchForm.addEventListener('submit', (e) => {
        e.preventDefault();
        this._submitResearchTopic();
      });
    }

    if (this.researchCancelBtn) {
      this.researchCancelBtn.addEventListener('click', () => this._cancelResearchTopic(false));
    }

    document.addEventListener('keydown', (e) => {
      if (e.key === 'Escape') {
        this._closeResearchPopover();
      }
    });

    document.addEventListener('pointerdown', (e) => {
      if (!this.researchPopover?.classList.contains('open')) return;
      if (this.researchPopover.contains(e.target) || this.researchBtn?.contains(e.target)) return;
      this._closeResearchPopover();
    }, true);

    qs('#uploadPdfBtn').addEventListener('click', () => {
      const fileInput = document.getElementById('pdfFileInput');
      if (fileInput) fileInput.click();
    });

    qs('#createCollectionBtn').addEventListener('click', () => showToast('Collection created'));
    qs('#settingsBtn').addEventListener('click', () => showToast('Settings panel coming soon'));
  }

  _openResearchPopover() {
    if (!this.researchPopover) return;
    this.researchPopover.classList.add('open');
    this.researchPopover.setAttribute('aria-hidden', 'false');
    if (this.researchBtn) this.researchBtn.setAttribute('aria-expanded', 'true');

    this._resetResearchUI();

    if (this.researchInput) {
      requestAnimationFrame(() => this.researchInput.focus());
    }
  }

  _closeResearchPopover() {
    if (!this.researchPopover) return;

    if (this.researchRunning) {
      this._cancelResearchTopic(true);
      return;
    }

    this.researchPopover.classList.remove('open');
    this.researchPopover.setAttribute('aria-hidden', 'true');
    if (this.researchBtn) this.researchBtn.setAttribute('aria-expanded', 'false');

    this._resetResearchUI();
  }

  _resetResearchUI() {
    if (this.researchLoaderTimer) {
      clearTimeout(this.researchLoaderTimer);
      this.researchLoaderTimer = null;
    }

    this.researchRunning = false;
    this.researchAbortController = null;

    if (this.researchLoader) this.researchLoader.hidden = true;
    if (this.researchResult) this.researchResult.hidden = true;
    if (this.researchResult) this.researchResult.innerHTML = '';
    if (this.researchEnterBtn) this.researchEnterBtn.disabled = false;
    if (this.researchInput) this.researchInput.disabled = false;
    if (this.researchCancelBtn) this.researchCancelBtn.hidden = true;
  }

  async _submitResearchTopic() {
    const topic = this.researchInput?.value.trim();
    if (!topic || !this.researchLoader || !this.researchResult || !this.researchEnterBtn || !this.researchInput || this.researchRunning) {
      return;
    }

    let completed = false;
    this.researchRunning = true;
    this.researchAbortController = new AbortController();
    this.researchLoader.hidden = false;
    this.researchResult.hidden = true;
    this.researchResult.innerHTML = '';
    this.researchEnterBtn.disabled = true;
    this.researchInput.disabled = true;
    if (this.researchCancelBtn) this.researchCancelBtn.hidden = false;

    try {
      const response = await fetch('/app3/api/research/collect', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        signal: this.researchAbortController.signal,
        body: JSON.stringify({
          topic,
          max_results: 10,
        }),
      });

      let payload = {};
      try {
        payload = await response.json();
      } catch (_) {
        payload = {};
      }

      if (!response.ok) {
        throw new Error(payload.error || 'Failed to collect related papers');
      }

      this.researchInput.value = '';
      if (typeof this.onResearchComplete === 'function') {
        await this.onResearchComplete(payload);
      }
      this._showResearchResults(payload, topic);
      if (payload.warning) {
        showToast(payload.warning);
      } else {
        showToast(`Library updated with ${payload.counts?.collected || 0} papers for ${topic}`);
      }
      completed = true;
    } catch (error) {
      if (error.name === 'AbortError') {
        if (this.researchPopover.classList.contains('open')) {
          this.researchResult.hidden = false;
          this.researchResult.innerHTML = '<div class="research-result-title">Research cancelled</div><div class="research-result-copy">The request was cancelled.</div>';
        }
        showToast('Research cancelled');
        return;
      }

      this.researchResult.hidden = false;
      this.researchResult.innerHTML = `
        <div class="research-result-title">Unable to load related papers</div>
        <div class="research-result-copy">${this._escapeHtml(error.message || 'The research pipeline could not complete. Please try again.')}</div>
      `;
    } finally {
      this.researchRunning = false;
      this.researchLoader.hidden = true;
      this.researchEnterBtn.disabled = false;
      this.researchInput.disabled = false;
      if (this.researchCancelBtn) this.researchCancelBtn.hidden = true;
      this.researchLoaderTimer = null;

      if (!completed) {
        this.researchAbortController = null;
      }
    }
  }

  _cancelResearchTopic(fromClose = false) {
    if (this.researchAbortController) {
      this.researchAbortController.abort();
      this.researchAbortController = null;
    }

    this.researchRunning = false;
    if (this.researchLoader) this.researchLoader.hidden = true;
    if (this.researchEnterBtn) this.researchEnterBtn.disabled = false;
    if (this.researchInput) this.researchInput.disabled = false;
    if (this.researchCancelBtn) this.researchCancelBtn.hidden = true;

    if (fromClose) {
      this.researchResult.hidden = true;
      this.researchResult.innerHTML = '';
      this.researchPopover.classList.remove('open');
      this.researchPopover.setAttribute('aria-hidden', 'true');
      if (this.researchBtn) this.researchBtn.setAttribute('aria-expanded', 'false');
    }
  }

  _showResearchResults(payload, topic) {
    if (!this.researchResult) return;
    const papers = Array.isArray(payload.papers) ? payload.papers : [];
    const count = Number(payload.counts?.collected ?? papers.length) || 0;
    const cards = papers.map((paper) => {
      const title = this._escapeHtml(paper.title || 'Untitled paper');
      const authors = this._escapeHtml(Array.isArray(paper.authors) ? paper.authors.join(', ') : (paper.authors || ''));
      const year = this._escapeHtml(paper.year || '');
      const venue = this._escapeHtml(paper.venue || '');
      const url = this._safeResearchUrl(paper.paper_url || paper.url);
      const heading = url ? `<a href="${url}" target="_blank" rel="noopener noreferrer">${title}</a>` : title;
      const meta = [authors, year, venue].filter(Boolean).map(value => `<span>${value}</span>`).join('');
      return `<article class="research-paper-card"><div class="research-paper-title">${heading}</div>${meta ? `<div class="research-paper-meta">${meta}</div>` : ''}</article>`;
    }).join('');

    this.researchResult.innerHTML = `<div class="research-result-title">${count} paper${count === 1 ? '' : 's'} found for “${this._escapeHtml(topic)}”</div>${payload.message ? `<div class="research-result-copy">${this._escapeHtml(payload.message)}</div>` : ''}${cards ? `<div class="research-result-list">${cards}</div>` : '<div class="research-empty-state">No paper details were returned. Check the library for newly collected papers.</div>'}${payload.warning ? `<div class="research-result-copy research-warning">${this._escapeHtml(payload.warning)}</div>` : ''}`;
    this.researchResult.hidden = false;
  }

  _safeResearchUrl(value) {
    try {
      const url = new URL(String(value || ''), window.location.href);
      return ['http:', 'https:'].includes(url.protocol) ? this._escapeHtml(url.href) : '';
    } catch (_) {
      return '';
    }
  }

  _filter(papers) {
    let filtered = papers;
    if (this.currentCollection && this.currentCollection !== 'all') {
      filtered = filtered.filter(p => p.collection === this.currentCollection);
    }
    if (this.searchQuery) {
      filtered = filtered.filter(p =>
        String(p.title || '').toLowerCase().includes(this.searchQuery) ||
        String(p.authors || '').toLowerCase().includes(this.searchQuery) ||
        (Array.isArray(p.tags) && p.tags.some(t => String(t).toLowerCase().includes(this.searchQuery)))
      );
    }
    return filtered;
  }

  _escapeHtml(str) {
    return String(str)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');
  }

  _makeCard(paper) {
    const li = document.createElement('li');
    li.className = 'paper-card' + (String(paper.id) === String(this.selectedId) ? ' active' : '');
    li.dataset.id = paper.id;
    li.innerHTML = `
      <div class="paper-card-title">${this._escapeHtml(paper.title || 'Untitled')}</div>
      <div class="paper-card-meta">
        <span class="paper-card-year">${this._escapeHtml(paper.year || '')}</span>
        <span class="paper-card-authors">${this._escapeHtml(shortAuthors(paper.authors))}</span>
      </div>
    `;
    li.addEventListener('click', () => this._select(paper.id));
    return li;
  }

  resetFilters() {
    this.currentCollection = 'all';
    this.searchQuery = '';
    if (this.searchInput) this.searchInput.value = '';
    this.navItems.forEach(item => {
      item.classList.toggle('active', (item.dataset.collection || 'all') === 'all');
    });
  }

  _renderList(container, papers, emptyText) {
    container.innerHTML = '';
    const filtered = this._filter(papers);
    if (filtered.length === 0) {
      const li = document.createElement('li');
      li.className = 'paper-list-empty';
      li.textContent = this.searchQuery ? 'No matches' : emptyText;
      container.appendChild(li);
      return;
    }
    filtered.forEach(p => container.appendChild(this._makeCard(p)));
  }

  render() {
    const allPapers = PAPERS;
    const favs = PAPERS.filter(p => p.favorite);
    const uploaded = PAPERS.filter(p => p.uploaded);

    this._renderList(this.recentList, allPapers, 'No papers in library');
    this._renderList(this.favoritesList, favs, 'No favorites yet');
    this._renderList(this.uploadedList, uploaded, 'No uploads yet');

    // Update nav item badges dynamically
    this.navItems.forEach(item => {
      const coll = item.dataset.collection;
      const badge = item.querySelector('.nav-badge');
      if (badge) {
        if (coll === 'all') badge.textContent = PAPERS.length;
        else badge.textContent = PAPERS.filter(p => p.collection === coll).length;
      }
    });

    // Update the uploaded section badge at the header
    const uploadedNavHeader = qsa('#sidebar .nav-section-header').find(el => {
      const label = el.querySelector('.nav-section-label');
      return label && label.textContent.includes('Uploaded');
    });
    if (uploadedNavHeader) {
      const badge = uploadedNavHeader.querySelector('.nav-badge');
      if (badge) badge.textContent = uploaded.length;
    }
  }

  _select(id) {
    this.selectedId = id;
    // Update active state class on all cards
    qsa('.paper-card').forEach(card => {
      card.classList.toggle('active', card.dataset.id === id);
    });
    const paper = getPaperMap()[id];
    if (paper) {
      this.onSelectPaper(paper);
    }
  }

  setSelected(id) {
    this.selectedId = id;
    this.render();
  }
}


/* ══════════════════════════════════════════════════════════
   VIEWER CONTROLLER
   ══════════════════════════════════════════════════════════ */
class ViewerController {
  constructor(onToggleSave) {
    this.onToggleSave = onToggleSave;
    this.currentPaper = null;
    this.pdfDoc = null;
    this.baseScale = 1;
    this.renderGeneration = 0;
    this.zoom = 100;
    this.zoomStep = 10;
    this.minZoom = 50;
    this.maxZoom = 250;
    this.darkMode = false; // white theme by default
    this.handMode = false;
    this.isDragging = false;
    this.dragStartX = 0;
    this.dragStartY = 0;
    this.dragScrollLeft = 0;
    this.dragScrollTop = 0;

    this.empty = qs('#viewerEmpty');
    this.container = qs('#pdfContainer');
    this.pdfFrame = qs('#pdfFrame');
    this.pdfScroll = qs('#pdfScroll');
    this.pdfPages = qs('#pdfPages');
    this.iframe = qs('#pdfIframe');
    this.pdfThemeBtn = qs('#pdfThemeToggleBtn');
    this.handToolBtn = qs('#handToolBtn');
    this.bookmarkBtn = qs('#bookmarkBtn');
    this.toolbarTitle = qs('#toolbarTitle');
    this.toolbarAuthors = qs('#toolbarAuthors');
    this.zoomLevelEl = qs('#zoomLevel');
    this.infoPage = qs('#infoPage');
    this.infoYear = qs('#infoYear');
    this.infoReadTime = qs('#infoReadTime');
    this.progressFill = qs('#progressFill');

    if (window.pdfjsLib && window.pdfjsLib.GlobalWorkerOptions) {
      window.pdfjsLib.GlobalWorkerOptions.workerSrc =
        'https://cdn.jsdelivr.net/npm/pdfjs-dist@3.11.174/build/pdf.worker.min.js';
    }

    this._bindEvents();
  }

  _bindEvents() {
    qs('#zoomInBtn').addEventListener('click', () => this._setZoom(this.zoom + this.zoomStep));
    qs('#zoomOutBtn').addEventListener('click', () => this._setZoom(this.zoom - this.zoomStep));
    this.zoomLevelEl.addEventListener('click', () => this._setZoom(100));

    qs('#downloadBtn').addEventListener('click', () => {
      if (this.currentPaper) {
        window.open(`/app3/pdfs/${this.currentPaper.id}.pdf`, '_blank');
      }
    });
    if (this.bookmarkBtn) {
      this.bookmarkBtn.addEventListener('click', async () => {
        if (!this.currentPaper) {
          showToast('Please select a paper first');
          return;
        }
        if (typeof this.onToggleSave === 'function') {
          await this.onToggleSave(this.currentPaper);
        }
      });
    }
    qs('#searchPaperBtn').addEventListener('click', () => showToast('Search inside PDF tool active'));

    if (this.pdfThemeBtn && this.pdfFrame) {
      this.pdfThemeBtn.addEventListener('click', () => {
        this.darkMode = !this.darkMode;
        this.pdfFrame.classList.toggle('dark-mode', this.darkMode);
        this.pdfThemeBtn.classList.toggle('active', this.darkMode);
        this.pdfThemeBtn.setAttribute('aria-pressed', String(this.darkMode));
        showToast(this.darkMode ? 'PDF dark mode on' : 'PDF white theme on');
      });
    }

    if (this.handToolBtn && this.pdfScroll) {
      this.handToolBtn.addEventListener('click', () => {
        this.handMode = !this.handMode;
        this.pdfScroll.classList.toggle('hand-mode', this.handMode);
        this.handToolBtn.classList.toggle('active', this.handMode);
        this.handToolBtn.setAttribute('aria-pressed', String(this.handMode));
        showToast(this.handMode ? 'Hand tool on — drag to move paper' : 'Hand tool off');
      });

      this.pdfScroll.addEventListener('pointerdown', (e) => {
        if (!this.handMode || e.button !== 0) return;
        this.isDragging = true;
        this.dragStartX = e.clientX;
        this.dragStartY = e.clientY;
        this.dragScrollLeft = this.pdfScroll.scrollLeft;
        this.dragScrollTop = this.pdfScroll.scrollTop;
        this.pdfScroll.classList.add('is-dragging');
        this.pdfScroll.setPointerCapture(e.pointerId);
        e.preventDefault();
      });

      this.pdfScroll.addEventListener('pointermove', (e) => {
        if (!this.isDragging) return;
        const dx = e.clientX - this.dragStartX;
        const dy = e.clientY - this.dragStartY;
        this.pdfScroll.scrollLeft = this.dragScrollLeft - dx;
        this.pdfScroll.scrollTop = this.dragScrollTop - dy;
      });

      const stopDrag = (e) => {
        if (!this.isDragging) return;
        this.isDragging = false;
        this.pdfScroll.classList.remove('is-dragging');
        if (e && e.pointerId != null && this.pdfScroll.hasPointerCapture?.(e.pointerId)) {
          this.pdfScroll.releasePointerCapture(e.pointerId);
        }
      };

      this.pdfScroll.addEventListener('pointerup', stopDrag);
      this.pdfScroll.addEventListener('pointercancel', stopDrag);

      this.pdfScroll.addEventListener('wheel', (e) => {
        if (!e.ctrlKey && !e.metaKey) return;
        e.preventDefault();
        const delta = e.deltaY < 0 ? this.zoomStep : -this.zoomStep;
        this._setZoom(this.zoom + delta);
      }, { passive: false });

      this.pdfScroll.addEventListener('scroll', () => this._updateScrollInfo());
    }

    if (this.iframe && this.pdfFrame) {
      this.iframe.addEventListener('load', () => {
        if (this.currentPaper && !this.pdfDoc) {
          this.pdfFrame.classList.remove('is-loading');
        }
      });
    }
  }

  _updateScrollInfo() {
    if (!this.pdfDoc || !this.pdfScroll || !this.pdfPages) return;
    const total = this.pdfDoc.numPages;
    const scrollTop = this.pdfScroll.scrollTop;
    const maxScroll = Math.max(1, this.pdfScroll.scrollHeight - this.pdfScroll.clientHeight);
    const progress = Math.min(1, Math.max(0, scrollTop / maxScroll));
    this.progressFill.style.width = `${Math.round(progress * 100)}%`;

    const viewMid = scrollTop + this.pdfScroll.clientHeight * 0.35;
    let currentPage = 1;
    const slots = this.pdfPages.children;
    for (let i = 0; i < slots.length; i++) {
      if (slots[i].offsetTop <= viewMid) {
        currentPage = i + 1;
      } else {
        break;
      }
    }
    this.infoPage.textContent = `Page ${currentPage} of ${total}`;
  }

  async _renderAllPages() {
    if (!this.pdfDoc || !this.pdfPages || !this.pdfScroll) return;

    const gen = ++this.renderGeneration;
    const total = this.pdfDoc.numPages;
    const prevScrollRatioY = this.pdfScroll.scrollHeight > 0
      ? this.pdfScroll.scrollTop / this.pdfScroll.scrollHeight
      : 0;
    const prevScrollRatioX = this.pdfScroll.scrollWidth > 0
      ? this.pdfScroll.scrollLeft / this.pdfScroll.scrollWidth
      : 0;

    const scale = this.baseScale * (this.zoom / 100);
    const dpr = Math.min(window.devicePixelRatio || 1, 2);

    this.pdfPages.innerHTML = '';

    // Pre-size slots so scrollbars & layout stay steady while pages paint
    const viewports = [];
    for (let num = 1; num <= total; num++) {
      const page = await this.pdfDoc.getPage(num);
      if (gen !== this.renderGeneration) return;
      const vp = page.getViewport({ scale });
      viewports.push({ page, vp });

      const slot = document.createElement('div');
      slot.className = 'pdf-page-slot';
      slot.style.width = `${Math.floor(vp.width)}px`;
      slot.style.height = `${Math.floor(vp.height)}px`;
      this.pdfPages.appendChild(slot);
    }

    if (prevScrollRatioY > 0 || prevScrollRatioX > 0) {
      this.pdfScroll.scrollTop = Math.round(prevScrollRatioY * this.pdfScroll.scrollHeight);
      this.pdfScroll.scrollLeft = Math.round(prevScrollRatioX * this.pdfScroll.scrollWidth);
    }

    for (let i = 0; i < viewports.length; i++) {
      if (gen !== this.renderGeneration) return;
      const { page, vp } = viewports[i];
      const slot = this.pdfPages.children[i];
      if (!slot) continue;

      const canvas = document.createElement('canvas');
      canvas.width = Math.floor(vp.width * dpr);
      canvas.height = Math.floor(vp.height * dpr);
      const ctx = canvas.getContext('2d');
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);

      await page.render({ canvasContext: ctx, viewport: vp }).promise;
      if (gen !== this.renderGeneration) return;
      slot.appendChild(canvas);

      if (i === 0 && this.pdfFrame) {
        this.pdfFrame.classList.remove('is-loading');
      }
    }

    this._updateScrollInfo();
  }

  _setZoom(level) {
    const next = Math.min(this.maxZoom, Math.max(this.minZoom, level));
    if (next === this.zoom && this.pdfPages && this.pdfPages.children.length > 0) return;
    this.zoom = next;
    this.zoomLevelEl.textContent = `${this.zoom}%`;

    if (this.pdfDoc) {
      this._renderAllPages();
    } else if (this.iframe && this.currentPaper) {
      this.iframe.style.transformOrigin = 'top left';
      this.iframe.style.transform = `scale(${this.zoom / 100})`;
    }
  }

  syncBookmarkState(isSaved) {
    if (!this.bookmarkBtn) return;
    this.bookmarkBtn.classList.toggle('active', Boolean(isSaved));
    this.bookmarkBtn.setAttribute('aria-pressed', String(Boolean(isSaved)));
    const label = isSaved ? 'Remove from Favorites' : 'Save to Favorites';
    this.bookmarkBtn.setAttribute('aria-label', label);
    this.bookmarkBtn.setAttribute('title', label);
  }

  async loadPaper(paper) {
    this.currentPaper = paper;
    this.zoom = 100;
    this.zoomLevelEl.textContent = '100%';
    this.renderGeneration++;
    this.pdfDoc = null;
    this.syncBookmarkState(Boolean(paper.favorite));

    // Update toolbar
    this.toolbarTitle.textContent = paper.title;
    this.toolbarAuthors.textContent = `${shortAuthors(paper.authors)} · ${paper.venue}`;

    // Info bar defaults while loading
    this.infoPage.textContent = `Loading…`;
    this.infoYear.textContent = paper.year;
    this.infoReadTime.textContent = `~${paper.readTime} min read`;
    this.progressFill.style.width = '0%';

    // Show container
    this.empty.style.display = 'none';
    this.container.style.display = 'flex';
    if (this.pdfFrame) {
      this.pdfFrame.classList.add('is-loading');
    }

    const pdfUrl = `/app3/pdfs/${paper.id}.pdf`;

    if (window.pdfjsLib && this.pdfScroll && this.pdfPages) {
      if (this.iframe) {
        this.iframe.style.display = 'none';
        this.iframe.src = '';
      }
      this.pdfScroll.style.display = 'block';
      this.pdfPages.innerHTML = '';
      this.pdfScroll.scrollTop = 0;
      this.pdfScroll.scrollLeft = 0;

      const loadGen = this.renderGeneration;
      try {
        if (!window.pdfjsLib.GlobalWorkerOptions.workerSrc) {
          window.pdfjsLib.GlobalWorkerOptions.workerSrc =
            'https://cdn.jsdelivr.net/npm/pdfjs-dist@3.11.174/build/pdf.worker.min.js';
        }
        const doc = await window.pdfjsLib.getDocument(pdfUrl).promise;
        if (loadGen !== this.renderGeneration) return;
        this.pdfDoc = doc;

        const firstPage = await doc.getPage(1);
        if (loadGen !== this.renderGeneration) return;
        const naturalVp = firstPage.getViewport({ scale: 1 });
        const availWidth = Math.max(320, this.pdfScroll.clientWidth - 48);
        this.baseScale = availWidth / naturalVp.width;

        this.infoPage.textContent = `Page 1 of ${doc.numPages}`;
        await this._renderAllPages();
        return;
      } catch (err) {
        if (loadGen !== this.renderGeneration) return;
        console.warn('PDF.js failed, falling back to native iframe viewer:', err);
      }
    }

    // Fallback to native iframe if PDF.js is unavailable
    if (this.pdfScroll) this.pdfScroll.style.display = 'none';
    if (this.iframe) {
      this.iframe.style.display = 'block';
      this.iframe.style.transform = '';
      this.iframe.src = `${pdfUrl}#toolbar=0&navpanes=0&view=FitH`;
    }
    this.infoPage.textContent = `Page 1 of ${paper.pages || 1}`;
  }

  showEmpty() {
    this.currentPaper = null;
    this.pdfDoc = null;
    this.renderGeneration++;
    this.syncBookmarkState(false);
    this.empty.style.display = 'flex';
    this.container.style.display = 'none';
    if (this.pdfFrame) {
      this.pdfFrame.classList.remove('is-loading');
    }
    if (this.pdfPages) {
      this.pdfPages.innerHTML = '';
    }
    if (this.iframe) {
      this.iframe.src = '';
    }
    this.toolbarTitle.textContent = 'No paper selected';
    this.toolbarAuthors.textContent = '—';
    this.infoPage.textContent = '—';
    this.infoYear.textContent = '—';
    this.infoReadTime.textContent = '—';
    this.progressFill.style.width = '0%';
  }
}


/* ══════════════════════════════════════════════════════════
   COPILOT CONTROLLER
   ══════════════════════════════════════════════════════════ */
class CopilotController {
  constructor() {
    this.currentPaper = null;
    this.isThinking = false;

    this.chatArea = qs('#chatArea');
    this.textarea = qs('#chatTextarea');
    this.sendBtn = qs('#sendBtn');
    this.chipsBar = qs('#chipsBar');

    this._bindEvents();
  }

  _bindEvents() {
    // Auto-resize textarea
    this.textarea.addEventListener('input', () => {
      this.textarea.style.height = 'auto';
      this.textarea.style.height = Math.min(this.textarea.scrollHeight, 140) + 'px';
    });

    // Send on Enter (Shift+Enter for newline)
    this.textarea.addEventListener('keydown', (e) => {
      if (e.key === 'Enter' && !e.shiftKey) {
        e.preventDefault();
        this._sendMessage();
      }
    });

    this.sendBtn.addEventListener('click', () => this._sendMessage());

    // Chips
    this.chipsBar.addEventListener('click', (e) => {
      const chip = e.target.closest('.chip');
      if (!chip) return;
      const action = chip.dataset.action;
      this._handleChipAction(action);
    });

    qs('#attachBtn').addEventListener('click', () => showToast('Attachment options ready'));
  }

  setPaper(paper) {
    this.currentPaper = paper;
    if (paper) {
      this._addSystemNote(`Aclyon is now reviewing: "${truncate(paper.title, 60)}"`);
    }
  }

  _handleChipAction(action) {
    if (this.isThinking) return;

    const labels = {
      summarize: 'Summarize this paper',
      compare: 'Compare papers in my library',
      limitations: 'Find limitations of this work',
      insights: 'Extract key insights',
      citations: 'Generate APA citation',
      related: 'Find related work',
      equations: 'Explain key equations'
    };

    const promptFn = CHIP_PROMPTS[action];
    const question = promptFn ? promptFn(this.currentPaper) : (labels[action] || action);
    const displayText = labels[action] || action;

    this._addUserMessage(displayText);
    this._sendToAgent(question);
  }

  async _sendMessage() {
    const text = this.textarea.value.trim();
    if (!text || this.isThinking) return;

    this.textarea.value = '';
    this.textarea.style.height = 'auto';
    this._addUserMessage(text);
    this._sendToAgent(text);
  }

  _addUserMessage(text) {
    const msg = document.createElement('div');
    msg.className = 'message user-message';
    msg.innerHTML = `
      <div class="msg-avatar">You</div>
      <div class="msg-bubble">
        <p>${this._escapeHtml(text)}</p>
      </div>
    `;
    this.chatArea.appendChild(msg);
    this._scrollToBottom();
  }

  _addSystemNote(text) {
    const note = document.createElement('div');
    note.style.cssText = `
      font-size: 11px;
      color: var(--text-faint);
      text-align: center;
      padding: 4px 0;
    `;
    note.textContent = text;
    this.chatArea.appendChild(note);
    this._scrollToBottom();
  }

  async _sendToAgent(question) {
    this.isThinking = true;
    this.sendBtn.disabled = true;

    // Show thinking indicator
    const thinkingEl = this._addThinkingIndicator();

    const paper = this.currentPaper;
    const payload = {
      question,
      paper_id: paper ? paper.id : '',
      paper_title: paper ? paper.title : '',
      paper_authors: paper ? paper.authors : '',
      paper_year: paper ? paper.year : '',
      paper_abstract: paper ? paper.abstract : '',
    };

    try {
      const res = await fetch('/app3/api/chat/stream', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
      });

      if (!res.ok) {
        thinkingEl.remove();
        let errMsg = 'The research agent ran into an error.';
        try {
          const errorText = await res.text();
          const contentType = res.headers.get('content-type') || '';
          if (contentType.includes('application/json')) {
            errMsg = JSON.parse(errorText).error || errMsg;
          } else if (errorText) {
            errMsg = errorText;
          }
        } catch (_) { /* Keep the default error message. */ }
        this._addAssistantMessage(errMsg, true);
        return;
      }

      if (!res.body) {
        // Fallback for environments without streaming body support.
        thinkingEl.remove();
        const text = await res.text();
        this._addAssistantMessage(text || 'No response generated.');
        return;
      }

      // Swap the thinking indicator for a live bubble we fill token-by-token.
      thinkingEl.remove();
      const { wrapper, bubbleContent } = this._addAssistantMessageStream();

      const reader = res.body.getReader();
      const decoder = new TextDecoder('utf-8');
      let fullText = '';

      while (true) {
        const { done, value } = await reader.read();
        if (done) break;

        const chunkText = decoder.decode(value, { stream: true });
        if (!chunkText) continue;

        fullText += chunkText;
        bubbleContent.innerHTML = renderMarkdown(fullText);
        this._scrollToBottom();
      }

      if (!fullText.trim()) {
        bubbleContent.innerHTML = renderMarkdown('No response generated.');
      }

      this._finalizeAssistantMessage(wrapper);
    } catch (err) {
      console.error(err);
      thinkingEl.remove();
      this._addAssistantMessage(`Connection error: ${err.message}`, true);
    } finally {
      this.isThinking = false;
      this.sendBtn.disabled = false;
    }
  }

  _addThinkingIndicator() {
    const wrapper = document.createElement('div');
    wrapper.className = 'message assistant-message';
    wrapper.innerHTML = `
      <div class="msg-avatar">
        <svg width="14" height="14" viewBox="0 0 14 14" fill="none">
          <path d="M7 1.5C3.96 1.5 1.5 3.96 1.5 7S3.96 12.5 7 12.5 12.5 10.04 12.5 7 10.04 1.5 7 1.5z" fill="#3B82F6" opacity="0.25"/>
          <path d="M4.5 7.5L6.5 9.5L9.5 5.5" stroke="#3B82F6" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round"/>
        </svg>
      </div>
      <div class="msg-bubble">
        <div class="thinking-indicator">
          <div class="thinking-dot"></div>
          <div class="thinking-dot"></div>
          <div class="thinking-dot"></div>
        </div>
      </div>
    `;
    this.chatArea.appendChild(wrapper);
    this._scrollToBottom();
    return wrapper;
  }

  _addAssistantMessageStream() {
    const wrapper = document.createElement('div');
    wrapper.className = 'message assistant-message';

    wrapper.innerHTML = `
      <div class="msg-avatar">
        <svg width="14" height="14" viewBox="0 0 14 14" fill="none">
          <path d="M7 1.5C3.96 1.5 1.5 3.96 1.5 7S3.96 12.5 7 12.5 12.5 10.04 12.5 7 10.04 1.5 7 1.5z" fill="#3B82F6" opacity="0.25"/>
          <path d="M4.5 7.5L6.5 9.5L9.5 5.5" stroke="#3B82F6" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round"/>
        </svg>
      </div>
      <div class="msg-bubble">
        <div class="agent-answer"></div>
      </div>
    `;

    this.chatArea.appendChild(wrapper);
    this._scrollToBottom();

    const bubbleContent = wrapper.querySelector('.agent-answer');
    return { wrapper, bubbleContent };
  }

  _finalizeAssistantMessage(wrapper) {
    const answerEl = wrapper.querySelector('.agent-answer');
    if (answerEl) {
      renderMath(answerEl);
    }
    const bubble = wrapper.querySelector('.msg-bubble');
    if (bubble && !bubble.querySelector('.msg-time')) {
      const timeEl = document.createElement('div');
      timeEl.className = 'msg-time';
      timeEl.textContent = formatTime();
      bubble.appendChild(timeEl);
    }
    this._scrollToBottom();
  }

  _addAssistantMessage(content, isError = false) {
    const wrapper = document.createElement('div');
    wrapper.className = 'message assistant-message';

    const contentHtml = isError
      ? `<div class="agent-error">${this._escapeHtml(content)}</div>`
      : `<div class="agent-answer">${renderMarkdown(content)}</div>`;

    wrapper.innerHTML = `
      <div class="msg-avatar">
        <svg width="14" height="14" viewBox="0 0 14 14" fill="none">
          <path d="M7 1.5C3.96 1.5 1.5 3.96 1.5 7S3.96 12.5 7 12.5 12.5 10.04 12.5 7 10.04 1.5 7 1.5z" fill="#3B82F6" opacity="0.25"/>
          <path d="M4.5 7.5L6.5 9.5L9.5 5.5" stroke="#3B82F6" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round"/>
        </svg>
      </div>
      <div class="msg-bubble">
        ${contentHtml}
        <div class="msg-time">${formatTime()}</div>
      </div>
    `;

    this.chatArea.appendChild(wrapper);
    if (!isError) {
      const answerEl = wrapper.querySelector('.agent-answer');
      if (answerEl) renderMath(answerEl);
    }
    this._scrollToBottom();
  }

  _escapeHtml(str) {
    return str
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');
  }

  _scrollToBottom() {
    requestAnimationFrame(() => {
      this.chatArea.scrollTop = this.chatArea.scrollHeight;
    });
  }
}


/* ══════════════════════════════════════════════════════════
   APP — Root orchestrator
   ══════════════════════════════════════════════════════════ */
class AclyonApp {
  constructor() {
    this.viewer = new ViewerController((paper) => this._toggleSavePaper(paper));
    this.copilot = new CopilotController();
    this.sidebar = null;

    this.init();
  }

  async _toggleSavePaper(paper) {
    if (!paper || !paper.id) return;
    const isCurrentlySaved = Boolean(paper.favorite);

    try {
      if (isCurrentlySaved) {
        const res = await fetch(`/app3/api/papers/save/${encodeURIComponent(paper.id)}`, {
          method: 'DELETE',
        });
        if (!res.ok) {
          const err = await res.json().catch(() => ({}));
          throw new Error(err.error || 'Failed to remove saved paper');
        }
        paper.favorite = false;
        this.viewer.syncBookmarkState(false);
        await this._reloadLibrary({ onlyIfChanged: false, reloadViewer: false });
        showToast('Removed from Favorites');
      } else {
        const res = await fetch('/app3/api/papers/save', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            paper_id: paper.id,
            title: paper.title,
            authors: paper.authors,
            year: paper.year,
            venue: paper.venue,
            abstract: paper.abstract,
            collection: paper.collection,
          }),
        });
        const data = await res.json().catch(() => ({}));
        if (!res.ok) {
          throw new Error(data.error || 'Failed to save paper');
        }
        paper.favorite = true;
        this.viewer.syncBookmarkState(true);
        if (this.sidebar) this.sidebar.render();
        showToast(data.pdf_copied ? 'Saved to Favorites & data/saved' : 'Saved to Favorites');
      }
    } catch (err) {
      console.error('Save paper error:', err);
      showToast(err.message || 'Could not update saved paper');
    }
  }

  async init() {
    try {
      const response = await fetch('/app3/api/papers', { cache: 'no-store' });
      if (!response.ok) {
        throw new Error(`HTTP ${response.status}`);
      }
      const data = await response.json();
      if (!Array.isArray(data)) {
        throw new Error('Invalid papers payload');
      }
      PAPERS.length = 0;
      PAPERS.push(...data);
    } catch (e) {
      console.error("Failed to load papers", e);
      showToast("Error loading paper library metadata");
    }

    this.sidebar = new SidebarController(
      (paper) => this._onPaperSelected(paper),
      () => this._reloadLibrary({ resetFilters: true })
    );

    // Refresh paper list when returning to this tab (picks up CLI-collected papers)
    window.addEventListener('focus', () => {
      this._reloadLibrary({ onlyIfChanged: true });
    });

    // Bind file upload input change handler
    const fileInput = document.getElementById('pdfFileInput');
    if (fileInput) {
      fileInput.addEventListener('change', async (e) => {
        const file = e.target.files[0];
        if (!file) return;

        const formData = new FormData();
        formData.append('file', file);

        showToast('Uploading PDF...');
        try {
          const res = await fetch('/app3/api/upload', {
            method: 'POST',
            body: formData
          });
          if (!res.ok) {
            const err = await res.json();
            throw new Error(err.error || 'Upload failed');
          }
          const newPaper = await res.json();
          PAPERS.unshift(newPaper);
          this.sidebar.render();
          this.sidebar._select(newPaper.id);
          showToast('Upload successful!');
        } catch (err) {
          console.error(err);
          showToast(`Upload failed: ${err.message}`);
        } finally {
          fileInput.value = '';
        }
      });
    }

    // Load first paper by default if available
    if (PAPERS.length > 0) {
      this.sidebar.setSelected(PAPERS[0].id);
      this._onPaperSelected(PAPERS[0]);
    }
  }

  async _reloadLibrary({ resetFilters = false, onlyIfChanged = false, reloadViewer = true } = {}) {
    try {
      const response = await fetch('/app3/api/papers', { cache: 'no-store' });
      if (!response.ok) {
        throw new Error(`HTTP ${response.status}`);
      }
      const data = await response.json();
      if (!Array.isArray(data)) {
        throw new Error('Invalid papers payload');
      }

      if (onlyIfChanged) {
        const prevIds = PAPERS.map(paper => `${paper.id}:${paper.favorite ? 1 : 0}`).join('|');
        const nextIds = data.map(paper => `${paper.id}:${paper.favorite ? 1 : 0}`).join('|');
        if (prevIds === nextIds) {
          return;
        }
      }

      PAPERS.length = 0;
      PAPERS.push(...data);

      if (this.sidebar) {
        if (resetFilters) {
          this.sidebar.resetFilters();
        }
        const stillSelected = this.sidebar.selectedId
          ? PAPERS.find(paper => String(paper.id) === String(this.sidebar.selectedId))
          : null;

        if (stillSelected) {
          this.sidebar.render();
          if (!onlyIfChanged && reloadViewer) {
            this._onPaperSelected(stillSelected);
          } else {
            this.viewer.syncBookmarkState(Boolean(stillSelected.favorite));
          }
        } else if (PAPERS.length > 0) {
          this.sidebar.setSelected(PAPERS[0].id);
          this._onPaperSelected(PAPERS[0]);
        } else {
          this.sidebar.setSelected(null);
          this.viewer.showEmpty();
        }
      }
    } catch (error) {
      console.error('Failed to refresh paper library', error);
      if (!onlyIfChanged) {
        showToast('Research completed, but the library could not refresh');
      }
    }
  }

  _onPaperSelected(paper) {
    this.viewer.loadPaper(paper);
    this.copilot.setPaper(paper);
  }
}


/* ══════════════════════════════════════════════════════════
   BOOT
   ══════════════════════════════════════════════════════════ */
document.addEventListener('DOMContentLoaded', () => {
  new AclyonApp();
});
