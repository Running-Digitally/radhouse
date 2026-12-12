'use strict';

(() => {
  const find = selector => document.querySelector(selector);
  const reduced = matchMedia('(prefers-reduced-motion: reduce)');
  const menu = find('#nav-menu-btn');
  const nav = menu.closest('nav');
  const mobile = matchMedia('(max-width: 760px)');
  function toggleMenu(open) {
    menu.setAttribute('aria-expanded', String(open));
  }
  function resize() {
    toggleMenu(false);
    menu.hidden = !mobile.matches;
  }
  resize();
  mobile.addEventListener('change', resize);
  menu.addEventListener('click', () => toggleMenu(menu.getAttribute('aria-expanded') !== 'true'));
  document.addEventListener('click', event => {
    if (!menu.contains(event.target)) toggleMenu(false);
  });
  nav.addEventListener('focusout', event => {
    if (!nav.contains(event.relatedTarget)) toggleMenu(false);
  });
  nav.addEventListener('keydown', event => {
    if (event.key === 'Escape' && menu.getAttribute('aria-expanded') === 'true') {
      toggleMenu(false);
      menu.focus();
    }
  });

  function label(button, text) {
    button.title = text;
    button.setAttribute('aria-label', text);
  }
  function track(name, step, source) {
    window.dispatchEvent(new CustomEvent('radhouse:interaction', {detail: {name, properties: {step, source}}}));
  }

  find('.scene-controls').hidden = false;
  new IntersectionObserver(([entry]) => {
    document.body.toggleAttribute('data-away', !entry.isIntersecting);
  }).observe(find('.opening'));
  const lights = find('.lighting');
  const motion = find('#motion');
  lights.addEventListener('click', () => {
    const night = document.body.toggleAttribute('data-night');
    lights.setAttribute('aria-pressed', String(night));
    find('meta[name="theme-color"]').content = night ? '#001d24' : '#fceacb';
  });
  motion.addEventListener('click', () => {
    const paused = document.body.toggleAttribute('data-still');
    label(motion, paused ? 'Play scenery' : 'Pause scenery');
  });

  // Keep deep links working and the whole story readable without scripting.
  const tour = find('#workspace');
  const tabs = [...tour.querySelectorAll('[role=tab]')];
  const panels = tabs.map(tab => document.getElementById(tab.getAttribute('aria-controls')));
  const player = find('#play-tour');
  const duration = parseInt(getComputedStyle(tour).getPropertyValue('--step-duration'), 10) || 10000;
  let index = 0;
  let timer;
  function playback(on) {
    clearTimeout(timer);
    tour.toggleAttribute('data-playing', on);
    label(player, on ? 'Pause tour' : 'Play tour');
    if (on) {
      timer = setTimeout(() => {
        if (index === panels.length - 1) playback(false);
        else select(index + 1, 'play');
      }, duration);
    }
  }

  function revealTour() {
    if (tour.getBoundingClientRect().top > 40) tour.scrollIntoView({block: 'start'});
  }

  function select(next, source) {
    index = next;
    tabs.forEach((tab, i) => {
      const active = i === index;
      tab.setAttribute('aria-selected', String(active));
      tab.tabIndex = active ? 0 : -1;
      panels[i].hidden = !active;
      panels[i].setAttribute('role', 'tabpanel');
      panels[i].setAttribute('aria-labelledby', tab.id);
    });
    playback(source === 'play');
    const current = panels[index];
    if (source !== 'init') {
      find('#tour-status').textContent = `${index + 1} of ${tabs.length}. ${current.querySelector('h2').textContent}`;
      track('conversation_example_step_selected', current.id, source);
    }
    if (source === 'key') tabs[index].focus();
    if (source === 'tab' || source === 'key') revealTour();
    if (source === 'next') {
      tabs[index].focus({preventScroll: true});
      tour.scrollIntoView({block: 'start'});
    }
  }

  const highlight = new IntersectionObserver(entries => {
    for (const entry of entries) {
      entry.target.closest('.tour-step').toggleAttribute('data-in-view', entry.intersectionRatio >= 0.25);
    }
  }, {threshold: 0.25});
  tour.querySelectorAll('.screen').forEach(screen => highlight.observe(screen));

  function showLinkedStep() {
    const detail = document.getElementById(location.hash.slice(1));
    if (detail instanceof HTMLDetailsElement && !detail.closest('#characters')) detail.open = true;
    const linked = panels.findIndex(panel => '#' + panel.id === location.hash);
    if (linked >= 0) {
      select(linked, 'init');
      tour.scrollIntoView({behavior: 'instant'});
    }
    return linked >= 0;
  }

  tabs.forEach((tab, i) => {
    tab.addEventListener('click', () => select(i, 'tab'));
    tab.addEventListener('keydown', event => {
      const key = event.key;
      if (!['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(key)) return;
      event.preventDefault();
      const target = key === 'Home' ? 0 : key === 'End' ? tabs.length - 1 :
        (i + (key === 'ArrowRight' ? 1 : -1) + tabs.length) % tabs.length;
      select(target, 'key');
    });
    const next = panels[i].querySelector('.next');
    next.hidden = false;
    next.addEventListener('click', () => select((i + 1) % panels.length, 'next'));
  });
  find('.tour-bar').hidden = false;
  if (!showLinkedStep()) select(0, 'init');
  window.addEventListener('hashchange', showLinkedStep);
  find('#tour-link').addEventListener('click', event => {
    if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    select(0, reduced.matches ? 'link' : 'play');
  });
  player.addEventListener('click', () => {
    if (tour.hasAttribute('data-playing')) playback(false);
    else {
      revealTour();
      select(index === panels.length - 1 ? 0 : index, 'play');
    }
  });
  reduced.addEventListener('change', () => playback(false));
  document.addEventListener('visibilitychange', () => {
    if (document.hidden) playback(false);
  });
  new IntersectionObserver(([entry]) => {
    if (!entry.isIntersecting) playback(false);
  }).observe(tour);
  tour.addEventListener('focusin', event => {
    if (event.target.closest('.tour-step')) playback(false);
  });

  const modal = find('#enlarged');
  if (modal.showModal) {
    const image = modal.querySelector('img');
    const frame = find('#zoom-image');
    const zoom = find('#zoom');
    function magnify(on, x = .5, y = .5) {
      modal.toggleAttribute('data-zoom', on);
      zoom.textContent = on ? 'Fit to screen' : 'Zoom in';
      if (on) {
        frame.scrollLeft = x * image.width - frame.clientWidth / 2;
        frame.scrollTop = y * image.height - frame.clientHeight / 2;
        frame.focus({preventScroll: true});
      }
    }
    zoom.addEventListener('click', () => magnify(!modal.hasAttribute('data-zoom')));
    image.addEventListener('click', event => {
      magnify(!modal.hasAttribute('data-zoom'), event.offsetX / image.width, event.offsetY / image.height);
    });
    modal.addEventListener('close', () => magnify(false));
    for (const link of tour.querySelectorAll('.screen')) {
      link.setAttribute('aria-haspopup', 'dialog');
      link.addEventListener('click', event => {
        if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
        event.preventDefault();
        playback(false);
        const screen = link.querySelector('img');
        image.src = screen.currentSrc || screen.src;
        image.alt = screen.alt;
        modal.showModal();
      });
    }
    modal.addEventListener('click', event => {
      if (event.target === modal) modal.close();
    });
  }

  const copy = find('#copy');
  const feedback = find('#copy-status');
  const command = find('.terminal code');
  const caption = copy.lastElementChild;
  let reset;
  copy.hidden = false;
  copy.addEventListener('click', async () => {
    clearTimeout(reset);
    try {
      await navigator.clipboard.writeText(command.textContent);
      feedback.textContent = 'Commands copied';
      caption.textContent = 'Copied';
      track('quickstart_copied', 'docker', 'button');
    } catch {
      const range = document.createRange();
      range.selectNodeContents(command);
      window.getSelection().removeAllRanges();
      window.getSelection().addRange(range);
      feedback.textContent = 'Clipboard unavailable. Copy the selected commands manually.';
      caption.textContent = 'Copy selection';
    }
    reset = setTimeout(() => {
      caption.textContent = 'Copy';
      feedback.textContent = '';
    }, 2500);
  });
})();
