"use strict";
/* Interactive Containment Boundary diagram. Runs locally with zero network requests. */
(() => {
  const stage = document.getElementById('boundary-diagram');
  if (!stage) return;
  const tabs = [...stage.querySelectorAll('[role="tab"]')];
  const panels = tabs.map(tab => document.getElementById(tab.getAttribute('aria-controls')));
  const next = stage.querySelector('.journey-next');
  const status = document.getElementById('boundary-status');
  const artDesc = document.getElementById('boundary-art-desc');
  const actions = [
    'Inspect Private Takeover',
    'Inspect Public-Only Egress',
    'Inspect Calm Governance',
    'Start again'
  ];
  const descriptions = [
    'Stock Hermes Agent v1.0 connects through a 0600 Unix socket plugin and fail-closed sidecar supervisor across a hard isolation wall to the browser guest.',
    'Private takeover activates a terracotta fence around the isolated browser guest: frames, DOM snapshots, and downloads are blocked from Hermes while VaultBridge fills credentials with zero secret bytes in model context.',
    'The isolated browser guest runs on an internal Docker network or SPACE microVM with no default gateway; ADR-0005 public_proxy.py blocks private LAN, loopback, and cloud metadata endpoints.',
    'Standing responsibilities in radhouse-web declare exact source scope and coverage caveats, respect quiet hours, and wait for human confirmation.'
  ];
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
    if (artDesc) artDesc.textContent = descriptions[index];
    if (changed) {
      const heading = panels[index]?.querySelector('h2')?.textContent || '';
      if (status) status.textContent = `Layer ${index + 1} of ${tabs.length}. ${heading}`;
      window.dispatchEvent(new CustomEvent('radhouse:interaction', {
        detail: {
          name: 'boundary_step_selected',
          properties: { step: tabs[index]?.dataset.stepName || String(index), source }
        }
      }));
    }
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
})();
