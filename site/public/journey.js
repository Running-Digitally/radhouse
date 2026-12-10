"use strict";
/* Interactive hero conversation scene & containment boundary diagram. Runs locally with zero network requests. */
(() => {
  const reducedMotion = window.matchMedia('(prefers-reduced-motion: reduce)');

  function scrollTabIntoStrip(strip, tab) {
    if (!strip || !tab || strip.scrollWidth <= strip.clientWidth) return;
    const stripRect = strip.getBoundingClientRect();
    const tabRect = tab.getBoundingClientRect();
    const pad = 12;
    if (tabRect.left >= stripRect.left + pad && tabRect.right <= stripRect.right - pad) return;
    const targetLeft = Math.max(0, strip.scrollLeft + (tabRect.left - stripRect.left) - (strip.clientWidth - tabRect.width) / 2);
    strip.scrollTo({ left: targetLeft, behavior: reducedMotion.matches ? 'auto' : 'smooth' });
  }

  function bindStage({
    rootId,
    statusId,
    artDescId,
    actions,
    descriptions,
    announcementPrefix,
    eventName
  }) {
    const stage = document.getElementById(rootId);
    if (!stage) return;
    const tabStrip = stage.querySelector('[role="tablist"]');
    const tabs = [...stage.querySelectorAll('[role="tab"]')];
    const panels = tabs.map(tab => document.getElementById(tab.getAttribute('aria-controls')));
    const next = stage.querySelector('.journey-next');
    const status = document.getElementById(statusId);
    const artDesc = document.getElementById(artDescId);
    let selected = 0;

    function select(index, focus = false, source = 'step') {
      const changed = selected !== index;
      selected = index;
      stage.dataset.step = String(index);
      tabs.forEach((tab, i) => {
        tab.setAttribute('aria-selected', String(i === index));
        tab.tabIndex = i === index ? 0 : -1;
        if (panels[i]) panels[i].hidden = i !== index;
      });
      if (next) {
        const label = next.querySelector('.action-label');
        const arrow = next.querySelector('[aria-hidden]');
        if (label) label.textContent = actions[index];
        if (arrow) arrow.textContent = index === tabs.length - 1 ? '↺' : '→';
      }
      if (artDesc && descriptions[index]) artDesc.textContent = descriptions[index];
      if (changed) {
        const heading = panels[index]?.querySelector('h2, h3')?.textContent || '';
        if (status) status.textContent = `${announcementPrefix} ${index + 1} of ${tabs.length}. ${heading}`;
        window.dispatchEvent(new CustomEvent('radhouse:interaction', {
          detail: {
            name: eventName,
            properties: { step: tabs[index]?.dataset.stepName || String(index), source }
          }
        }));
      }
      if (changed || focus) scrollTabIntoStrip(tabStrip, tabs[index]);
      if (focus) tabs[index]?.focus({ preventScroll: true });
    }

    const controls = stage.querySelector('.journey-controls');
    if (controls) controls.hidden = false;
    if (next) {
      next.hidden = false;
      next.addEventListener('click', () => select((selected + 1) % tabs.length, false, 'next'));
    }

    tabs.forEach((tab, index) => {
      tab.addEventListener('click', () => select(index, false, 'tab'));
      tab.addEventListener('keydown', event => {
        const nextIndex = {
          ArrowRight: (index + 1) % tabs.length,
          ArrowLeft: (index + tabs.length - 1) % tabs.length,
          Home: 0,
          End: tabs.length - 1
        }[event.key];
        if (nextIndex !== undefined) {
          event.preventDefault();
          select(nextIndex, true, 'keyboard');
        }
      });
    });

    select(0);
  }

  bindStage({
    rootId: 'conversation-example',
    statusId: 'journey-status',
    artDescId: 'journey-art-desc',
    actions: ['See the reply', 'Step away', 'Come back', 'Start again'],
    descriptions: [
      'A notebook holds your question about a small garden. The day begins, and your private conversation has a place to stay.',
      'The assistant reply appears beneath your question in the notebook. The earlier thought and the answer stay together.',
      'Day turns to night. A note says Back tomorrow. The notebook stays open with the same question and reply, illustrating retained context.',
      'Daylight returns. The same notebook still holds the exchange, with a new note asking about a shady corner.'
    ],
    announcementPrefix: 'Stage',
    eventName: 'conversation_example_step_selected'
  });

  bindStage({
    rootId: 'boundary-diagram',
    statusId: 'boundary-status',
    artDescId: 'boundary-art-desc',
    actions: [
      'Inspect Private Takeover',
      'Inspect Public-Only Egress',
      'Inspect Calm Governance',
      'Start again'
    ],
    descriptions: [
      'Stock Hermes Agent v1.0 connects through a standard plugin and fail-closed policy supervisor across a hard isolation boundary to the isolated browser.',
      'Private takeover activates a shield around the isolated browser: live frames, page structure, and downloads stay hidden from Hermes while your local vault fills passwords with zero secret bytes in model context.',
      'The isolated browser runs on an internal-only Docker network or microVM with no direct gateway; a public-only egress proxy blocks private LAN, localhost, and cloud metadata endpoints.',
      'Standing responsibilities in the Radhouse workspace show their exact read scope and coverage caveats, respect quiet hours, and wait for human confirmation.'
    ],
    announcementPrefix: 'Layer',
    eventName: 'boundary_step_selected'
  });
})();
