"use strict";
/* Pure client-side, zero-network, CSP-safe interactive specimens:
 * 1. <5-Minute Quickstart tabs + acknowledged RadhouseIcons Copy control
 * 2. Private-Takeover Browser Simulator state machine
 * 3. Calm Governance Standing Responsibility specimen
 * 4. Live Warm Paper <-> Evening + 4-Accent Workspace Studio
 */
(() => {
  const icons = window.RadhouseIcons;
  const reducedMotion = window.matchMedia('(prefers-reduced-motion: reduce)');
  const emit = (name, properties = {}) => {
    window.dispatchEvent(new CustomEvent('radhouse:interaction', { detail: { name, properties } }));
  };

  function scrollItemIntoStrip(strip, item) {
    if (!strip || !item || strip.scrollWidth <= strip.clientWidth) return;
    const stripRect = strip.getBoundingClientRect();
    const itemRect = item.getBoundingClientRect();
    const pad = 16;
    if (itemRect.left >= stripRect.left + pad && itemRect.right <= stripRect.right - pad) return;
    const targetLeft = Math.max(0, strip.scrollLeft + (itemRect.left - stripRect.left) - (strip.clientWidth - itemRect.width) / 2);
    strip.scrollTo({ left: targetLeft, behavior: reducedMotion.matches ? 'auto' : 'smooth' });
  }

  /* ------------------------------------------------------------------ */
  /* 0. Responsive Mobile Navigation Sheet (Native Popover Sync)        */
  /* ------------------------------------------------------------------ */
  const menuBtn = document.getElementById('nav-menu-btn');
  const siteMenu = document.getElementById('site-menu');
  if (menuBtn && siteMenu) {
    const wideQuery = window.matchMedia('(min-width: 761px)');
    const isMenuOpen = () => {
      try { return siteMenu.matches(':popover-open'); } catch { return false; }
    };
    const closeMenu = () => {
      if (isMenuOpen() && typeof siteMenu.hidePopover === 'function') {
        try { siteMenu.hidePopover(); } catch { /* ignore */ }
      }
      menuBtn.setAttribute('aria-expanded', 'false');
    };
    const syncNavMode = () => {
      if (wideQuery.matches) {
        closeMenu();
        siteMenu.removeAttribute('popover');
      } else if (!siteMenu.hasAttribute('popover')) {
        siteMenu.setAttribute('popover', 'auto');
      }
    };
    siteMenu.addEventListener('toggle', event => {
      menuBtn.setAttribute('aria-expanded', String(event.newState === 'open'));
    });
    siteMenu.addEventListener('click', event => {
      if (wideQuery.matches) return;
      if (event.target.closest('a[href]')) closeMenu();
    });
    wideQuery.addEventListener('change', syncNavMode);
    syncNavMode();
  }

  /* ------------------------------------------------------------------ */
  /* 1. Quickstart Terminal Tabs & Acknowledged Copy                    */
  /* ------------------------------------------------------------------ */
  const terminal = document.getElementById('quickstart-terminal');
  if (terminal) {
    const qsTabStrip = terminal.querySelector('.qs-tabs');
    const qsTabs = [...terminal.querySelectorAll('[role="tab"]')];
    const qsPanels = qsTabs.map(tab => document.getElementById(tab.getAttribute('aria-controls')));
    const copyBtn = document.getElementById('qs-copy-btn');
    const copyTip = document.getElementById('qs-copy-tip');
    const copyConfig = {
      docker: { codeId: 'qs-code-docker', label: 'Copy Docker Compose Quickstart commands' },
      existing: { codeId: 'qs-code-existing', label: 'Copy Existing Hermes v1.0 Host commands' }
    };
    let activeTabKey = 'docker';
    let copyTimer = null;
    let lastCopyMessage = '';

    function setCopyIdle() {
      const cfg = copyConfig[activeTabKey] || copyConfig.docker;
      if (!copyBtn) return;
      copyBtn.setAttribute('commandfor', cfg.codeId);
      copyBtn.removeAttribute('data-copied');
      copyBtn.removeAttribute('data-failed');
      if (icons) icons.decorate(copyBtn, 'clipboard', 'Copy', { accessibleLabel: cfg.label });
      else {
        copyBtn.textContent = 'Copy';
        copyBtn.setAttribute('aria-label', cfg.label);
      }
      if (copyTip) copyTip.textContent = '';
    }

    function reportCopy(ok) {
      if (!copyBtn || !copyTip) return;
      clearTimeout(copyTimer);
      copyBtn.removeAttribute('data-copied');
      copyBtn.removeAttribute('data-failed');
      const cfg = copyConfig[activeTabKey] || copyConfig.docker;
      let message = ok ? 'Copied' : 'Copy failed';
      if (message === lastCopyMessage) message += '\u00A0';
      lastCopyMessage = message;
      copyTip.textContent = '';
      if (ok) {
        copyBtn.setAttribute('data-copied', '');
        if (icons) icons.decorate(copyBtn, 'check', 'Copied', { accessibleLabel: cfg.label });
        else copyBtn.textContent = 'Copied';
      } else {
        copyBtn.setAttribute('data-failed', '');
      }
      requestAnimationFrame(() => { copyTip.textContent = message; });
      copyTimer = setTimeout(() => { setCopyIdle(); }, 2200);
    }

    async function performCopy(button, target) {
      const text = (target?.innerText || target?.textContent || '').trim();
      if (!text) return;
      try {
        if (!navigator.clipboard?.writeText) throw new Error('clipboard_unavailable');
        await navigator.clipboard.writeText(text);
        reportCopy(true);
        emit('quickstart_copied', { step: activeTabKey, source: 'copy' });
      } catch {
        // Fallback for restricted/non-secure contexts without inline styles.
        const prev = document.activeElement;
        const field = document.createElement('textarea');
        field.value = text;
        field.setAttribute('readonly', '');
        field.className = 'sr-only';
        document.body.append(field);
        field.select();
        let ok = false;
        try { ok = document.execCommand('copy'); } catch { ok = false; }
        field.remove();
        prev?.focus?.({ preventScroll: true });
        reportCopy(ok);
        if (ok) emit('quickstart_copied', { step: activeTabKey, source: 'copy' });
      }
    }

    if ('CommandEvent' in window) {
      document.addEventListener('command', event => {
        if (event.command === '--copy' && event.source === copyBtn) {
          performCopy(event.source, event.target);
        }
      }, true);
    } else if (copyBtn) {
      copyBtn.addEventListener('click', event => {
        if (event.defaultPrevented) return;
        const target = document.getElementById(copyBtn.getAttribute('commandfor'));
        if (target) performCopy(copyBtn, target);
      });
    }

    function selectQsTab(index, focus = false) {
      qsTabs.forEach((tab, i) => {
        tab.setAttribute('aria-selected', String(i === index));
        tab.tabIndex = i === index ? 0 : -1;
        if (qsPanels[i]) qsPanels[i].hidden = i !== index;
      });
      activeTabKey = qsTabs[index]?.dataset.qsTab || 'docker';
      clearTimeout(copyTimer);
      setCopyIdle();
      emit('quickstart_tab_selected', { step: activeTabKey, source: focus ? 'keyboard' : 'click' });
      scrollItemIntoStrip(qsTabStrip, qsTabs[index]);
      if (focus) qsTabs[index]?.focus({ preventScroll: true });
    }

    qsTabs.forEach((tab, index) => {
      tab.addEventListener('click', () => selectQsTab(index, false));
      tab.addEventListener('keydown', event => {
        const nextIndex = {
          ArrowRight: (index + 1) % qsTabs.length,
          ArrowLeft: (index + qsTabs.length - 1) % qsTabs.length,
          Home: 0,
          End: qsTabs.length - 1
        }[event.key];
        if (nextIndex !== undefined) {
          event.preventDefault();
          selectQsTab(nextIndex, true);
        }
      });
    });

    setCopyIdle();
  }

  /* ------------------------------------------------------------------ */
  /* 2. Interactive Private-Takeover Browser Simulator                  */
  /* ------------------------------------------------------------------ */
  const sim = document.getElementById('browser-simulator');
  if (sim) {
    const order = ['agent', 'private', 'vault', 'observe', 'returned'];
    const states = {
      agent: {
        stepIndex: 1,
        title: 'Hermes browses inside its own sandbox.',
        body: 'The assistant navigates public pages inside a separate isolated browser. When it encounters an account sign-in or sensitive form, it pauses—credentials are never handed to the prompt.',
        guarantee: 'Enforced outside the model: the browser runs in a separate container or microVM with browser password saving turned off.',
        ownerBadge: 'Agent browsing',
        url: 'https://billing.example.test/invoices',
        lease: 'Lease #14 · Agent',
        agentIconState: 'working',
        frames: 'Public snapshot',
        secrets: '0 bytes',
        tools: 'Allowed (Lease #14)',
        history: 'No private steps',
        svgDesc: 'The assistant views a public billing page inside the isolated browser and waits for human takeover before sign-in.',
        nextLabel: 'Take control privately',
        nextIcon: 'pointer',
        nextState: 'private'
      },
      private: {
        stepIndex: 2,
        title: 'Taking control starts Private by default.',
        body: 'The moment you take the wheel, a terracotta Private shield separates the browser from Hermes. Live frames, page structure, downloads, and intermediate URLs stay hidden by default.',
        guarantee: 'While you hold control, the policy supervisor rejects every Hermes browser tool call until you choose to share or return control.',
        ownerBadge: 'Private · Human only',
        url: 'https://auth.example.test/sign-in',
        lease: 'Lease #14 · Human Private',
        agentIconState: 'paused',
        frames: 'Hidden (0 frames)',
        secrets: '0 bytes',
        tools: 'Blocked while private',
        history: 'Hidden during takeover',
        svgDesc: 'Private shield active. You see the sign-in form while Hermes is blindfolded from frames, page structure, downloads, and navigation history.',
        nextLabel: 'Fill from Vault',
        nextIcon: 'key',
        nextState: 'vault'
      },
      vault: {
        stepIndex: 3,
        title: 'Exact-origin credentials fill without touching the model.',
        body: 'Your local vault verifies the exact site origin (https://auth.example.test) and fills the password directly into the isolated browser. Zero secret bytes ever enter model context or chat transcripts.',
        guarantee: 'Managed browser policy keeps plaintext password storage disabled, even when your signed-in profile persists across restarts.',
        ownerBadge: 'Private · Vault filled',
        url: 'https://auth.example.test/sign-in',
        lease: 'Lease #14 · Vault Fill',
        agentIconState: 'paused',
        frames: 'Hidden (0 frames)',
        secrets: '0 bytes (exact-origin)',
        tools: 'Blocked while private',
        history: 'Hidden during takeover',
        svgDesc: 'The local vault injects masked exact-origin credentials directly into the isolated browser with zero secret bytes sent to Hermes.',
        nextLabel: 'Let agent observe',
        nextIcon: 'eye',
        nextState: 'observe'
      },
      observe: {
        stepIndex: 4,
        title: 'Choose when Hermes can look—while you keep the keyboard.',
        body: 'After signing in and navigating to your invoice table, you can optionally toggle view-only observation. Hermes sees the current page snapshot, but cannot click, type, or inspect prior private login URLs.',
        guarantee: 'Explicit view-only state keeps keyboard and pointer control locked to you until you deliberately return control.',
        ownerBadge: 'Human · Agent observing',
        url: 'https://billing.example.test/dashboard',
        lease: 'Lease #14 · Human + View',
        agentIconState: 'waiting',
        frames: 'Current page snapshot',
        secrets: '0 bytes',
        tools: 'Input locked to human',
        history: 'Prior login URLs hidden',
        svgDesc: 'You signed in and enabled explicit view-only observation on the invoice table while keeping input control.',
        nextLabel: 'Return to agent',
        nextIcon: 'agent',
        nextState: 'returned'
      },
      returned: {
        stepIndex: 5,
        title: 'Clean handback with private history cleared.',
        body: 'Returning control rotates the browser session token, clears intermediate private navigation history, closes unshared private tabs, and resumes Hermes strictly on the page you chose to share.',
        guarantee: 'Your signed-in browser profile stays ready across restarts, with an explicit Reset browser data control whenever you want a fresh slate.',
        ownerBadge: 'Returned · Session rotated',
        url: 'https://billing.example.test/dashboard',
        lease: 'Lease #15 · Agent Active',
        agentIconState: 'complete',
        frames: 'Returned page only',
        secrets: '0 bytes',
        tools: 'Active (Lease #15)',
        history: 'Private history cleared',
        svgDesc: 'Control returned to Hermes with rotated Lease #15, cleared private history, and only the chosen billing dashboard shared.',
        nextLabel: 'Replay walkthrough',
        nextIcon: 'refresh',
        nextState: 'agent'
      }
    };

    const stepStrip = sim.querySelector('.sim-steps');
    const stepTabs = [...sim.querySelectorAll('[data-sim-step]')];
    const agentIconHost = document.getElementById('sim-agent-icon');
    const ownerBadge = document.getElementById('sim-owner-badge');
    const urlEl = document.getElementById('sim-url');
    const leaseEl = document.getElementById('sim-lease-epoch');
    const svgDesc = document.getElementById('sim-svg-desc');
    const metricFrames = document.getElementById('sim-metric-frames');
    const metricSecrets = document.getElementById('sim-metric-secrets');
    const metricTools = document.getElementById('sim-metric-tools');
    const metricHistory = document.getElementById('sim-metric-history');
    const detailBox = document.getElementById('sim-detail-box');
    const detailTitle = document.getElementById('sim-detail-title');
    const detailBody = document.getElementById('sim-detail-body');
    const detailGuarantee = document.getElementById('sim-detail-guarantee');
    const nextBtn = document.getElementById('sim-next-action');
    const resetBtn = document.getElementById('sim-reset-btn');
    const liveStatus = document.getElementById('sim-status');
    let currentKey = 'agent';

    if (icons && agentIconHost && !agentIconHost.querySelector('.rh-icon')) {
      agentIconHost.append(icons.create('agent'));
    }

    function renderSim(key, { announce = true, focusTab = false, source = 'step' } = {}) {
      const data = states[key] || states.agent;
      const changed = currentKey !== key;
      currentKey = key;
      sim.dataset.simState = key;
      if (icons && agentIconHost) icons.setAgentState(agentIconHost, data.agentIconState);
      if (ownerBadge) ownerBadge.textContent = data.ownerBadge;
      if (urlEl) urlEl.textContent = data.url;
      if (leaseEl) leaseEl.textContent = data.lease;
      if (svgDesc) svgDesc.textContent = data.svgDesc;
      if (metricFrames) metricFrames.textContent = data.frames;
      if (metricSecrets) metricSecrets.textContent = data.secrets;
      if (metricTools) metricTools.textContent = data.tools;
      if (metricHistory) metricHistory.textContent = data.history;
      if (detailTitle) detailTitle.textContent = data.title;
      if (detailBody) detailBody.textContent = data.body;
      if (detailGuarantee) detailGuarantee.textContent = data.guarantee;

      stepTabs.forEach(tab => {
        const isSelected = tab.dataset.simStep === key;
        tab.setAttribute('aria-selected', String(isSelected));
        tab.tabIndex = isSelected ? 0 : -1;
        if (isSelected && detailBox) detailBox.setAttribute('aria-labelledby', tab.id);
      });

      if (nextBtn) {
        if (icons) {
          icons.decorate(nextBtn, data.nextIcon, data.nextLabel, { accessibleLabel: data.nextLabel });
        } else {
          const labelSpan = nextBtn.querySelector('#sim-next-label');
          if (labelSpan) labelSpan.textContent = data.nextLabel;
          else nextBtn.textContent = data.nextLabel;
        }
      }
      if (resetBtn) resetBtn.hidden = key === 'agent';

      if (announce && changed) {
        if (liveStatus) liveStatus.textContent = `Step ${data.stepIndex} of 5. ${data.ownerBadge}. ${data.title}`;
        emit('browser_demo_step_selected', { step: key, source });
      }
      const activeTab = stepTabs.find(tab => tab.dataset.simStep === key);
      if (changed || focusTab) scrollItemIntoStrip(stepStrip, activeTab);
      if (focusTab) {
        activeTab?.focus({ preventScroll: true });
      }
    }

    stepTabs.forEach((tab, index) => {
      tab.addEventListener('click', () => renderSim(tab.dataset.simStep, { source: 'step' }));
      tab.addEventListener('keydown', event => {
        const nextIndex = {
          ArrowRight: (index + 1) % stepTabs.length,
          ArrowDown: (index + 1) % stepTabs.length,
          ArrowLeft: (index + stepTabs.length - 1) % stepTabs.length,
          ArrowUp: (index + stepTabs.length - 1) % stepTabs.length,
          Home: 0,
          End: stepTabs.length - 1
        }[event.key];
        if (nextIndex !== undefined) {
          event.preventDefault();
          renderSim(order[nextIndex], { focusTab: true, source: 'keyboard' });
        }
      });
    });

    if (nextBtn) {
      nextBtn.addEventListener('click', () => {
        const nextKey = states[currentKey]?.nextState || 'agent';
        renderSim(nextKey, { source: 'action' });
      });
    }
    if (resetBtn) {
      resetBtn.addEventListener('click', () => renderSim('agent', { source: 'reset' }));
    }

    renderSim('agent', { announce: false });
  }

  /* ------------------------------------------------------------------ */
  /* 3. Interactive Calm Governance Standing Responsibility Card        */
  /* ------------------------------------------------------------------ */
  const govCard = document.getElementById('governance-specimen');
  if (govCard) {
    const pill = document.getElementById('resp-status-pill');
    const meta = document.getElementById('resp-meta-line');
    const stepText = document.getElementById('resp-next-step');
    const confirmBtn = document.getElementById('resp-confirm-btn');
    const snoozeBtn = document.getElementById('resp-snooze-btn');
    const pauseBtn = document.getElementById('resp-pause-btn');
    const resetBtn = document.getElementById('resp-reset-btn');
    const status = document.getElementById('governance-status');
    let govState = 'pending';

    function setGovState(nextState, announce = true) {
      govState = nextState;
      govCard.dataset.respState = nextState;
      pill.className = 'resp-pill';
      if (nextState === 'confirmed') {
        pill.classList.add('resp-pill--confirmed');
        pill.textContent = 'Confirmed · Ready in chat';
        meta.textContent = 'Confirmed just now · Draft moved to your conversation for manual review.';
        stepText.textContent = 'Confirmed next step: Draft placed in your composer. Still requires your explicit Send.';
        pauseBtn.setAttribute('aria-pressed', 'false');
        pauseBtn.textContent = 'Pause responsibility';
        resetBtn.hidden = false;
      } else if (nextState === 'snoozed') {
        pill.classList.add('resp-pill--snoozed');
        pill.textContent = 'Snoozed · Tomorrow 08:00';
        meta.textContent = 'Snoozed outside quiet hours (21:00–08:00) · Will resurface calmly tomorrow morning.';
        stepText.textContent = 'Prepared next step: Draft held in standby until 08:00 local time.';
        pauseBtn.setAttribute('aria-pressed', 'false');
        pauseBtn.textContent = 'Pause responsibility';
        resetBtn.hidden = false;
      } else if (nextState === 'paused') {
        pill.classList.add('resp-pill--paused');
        pill.textContent = 'Paused · Monitoring stopped';
        meta.textContent = 'Standing review paused by owner · Zero background checks will run until resumed.';
        stepText.textContent = 'Prepared next step: Suspended. Resume anytime without losing saved scope.';
        pauseBtn.setAttribute('aria-pressed', 'true');
        pauseBtn.textContent = 'Resume responsibility';
        resetBtn.hidden = false;
      } else {
        pill.classList.add('resp-pill--active');
        pill.textContent = 'Active · Quiet hours 21:00–08:00';
        meta.textContent = 'Prepared at 08:15 · Waiting for your confirmation before anything is sent.';
        stepText.textContent = 'Prepared next step: Drafted a 3-line check-in note for your review. External email and messaging remain disconnected.';
        pauseBtn.setAttribute('aria-pressed', 'false');
        pauseBtn.textContent = 'Pause responsibility';
        resetBtn.hidden = true;
      }
      if (announce) {
        status.textContent = `${pill.textContent}. ${meta.textContent}`;
        emit('governance_action_clicked', { step: nextState, source: 'button' });
      }
    }

    confirmBtn?.addEventListener('click', () => setGovState('confirmed'));
    snoozeBtn?.addEventListener('click', () => setGovState('snoozed'));
    pauseBtn?.addEventListener('click', () => setGovState(govState === 'paused' ? 'pending' : 'paused'));
    resetBtn?.addEventListener('click', () => setGovState('pending'));
  }

  /* ------------------------------------------------------------------ */
  /* 4. Live Interactive Warm Paper <-> Evening + 4-Accent Studio       */
  /* ------------------------------------------------------------------ */
  const studio = document.getElementById('workspace-theme-studio');
  if (studio) {
    const preview = document.getElementById('studio-preview');
    const status = document.getElementById('studio-status');
    const surfaceButtons = [...studio.querySelectorAll('[data-surface-choice]')];
    const accentButtons = [...studio.querySelectorAll('[data-accent-choice]')];
    const surfaceNames = { paper: 'Warm Paper', night: 'Evening' };
    const accentNames = { fern: 'Fern', clay: 'Clay', tide: 'Tide', plum: 'Plum' };
    let surface = 'paper';
    let accent = 'fern';

    function updateStudio(announce = true) {
      if (!preview) return;
      preview.dataset.surface = surface;
      preview.dataset.accent = accent;
      surfaceButtons.forEach(btn => btn.setAttribute('aria-pressed', String(btn.dataset.surfaceChoice === surface)));
      accentButtons.forEach(btn => btn.setAttribute('aria-pressed', String(btn.dataset.accentChoice === accent)));
      if (announce && status) {
        status.textContent = `${surfaceNames[surface]} surface with ${accentNames[accent]} accent`;
        emit('workspace_theme_selected', { step: `${surface}:${accent}`, source: 'studio' });
      }
    }

    surfaceButtons.forEach(btn => {
      btn.addEventListener('click', () => {
        if (surface !== btn.dataset.surfaceChoice) {
          surface = btn.dataset.surfaceChoice;
          updateStudio(true);
        }
      });
    });
    accentButtons.forEach(btn => {
      btn.addEventListener('click', () => {
        if (accent !== btn.dataset.accentChoice) {
          accent = btn.dataset.accentChoice;
          updateStudio(true);
        }
      });
    });
    updateStudio(false);
  }
})();
