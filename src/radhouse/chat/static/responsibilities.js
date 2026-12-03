"use strict";
(() => {
  const STALE_COVERAGE_SECONDS = 7200;
  const REVIEW_STATES = {
    quiet: "Checked; nothing needs your attention.",
    ready: "Suggestions or follow-up preparation ready.",
    running: "Review in progress.",
    failed: "The last review failed.",
    interrupted: "The last review was interrupted.",
    stale: "New conversation arrived; a fresh review is needed.",
    revoked: "An earlier review was stopped by a scope change.",
  };
  const ERROR_MESSAGES = {
    followup_capacity_reached: "You already have the maximum active commitments (10). Complete or stop one before starting another.",
    followup_changed: "This commitment changed before your update saved. Showing the latest state.",
    followup_already_started: "Follow-up already started for this commitment. Showing the latest state.",
    followup_requires_current_confirmation: "This saved commitment belongs to an earlier conversation scope. Showing the latest state.",
    commitment_already_decided: "A decision was already recorded for this commitment. Showing the latest state.",
    responsibility_paused: "Checks are paused. Resume checks before updating progress, snoozing, or starting public research.",
    invalid_public_research_question: "Enter a public research question (5 to 300 characters) without control characters.",
    invalid_followup_action: "Enter a progress note (1 to 2,000 characters) or refresh before trying again.",
    assistant_maintenance: "Responsibilities are temporarily unavailable during assistant maintenance. Please try again shortly.",
    responsibility_authority_revoked: "Follow-up permission is paused or revoked.",
    network_error: "Network error while contacting Radhouse. Check your connection and try again.",
  };
  const REFRESH_ON_ERROR = new Set([
    "followup_changed",
    "commitment_already_decided",
    "followup_already_started",
    "followup_requires_current_confirmation",
  ]);
  const UNHEALTHY_STATES = new Set([
    "budget_wait",
    "worker_upgrade_required",
    "failed",
    "interrupted",
    "stale",
    "revoked",
    "review_evidence_too_large",
  ]);
  const ARCHIVED_FOLLOWUP_STATES = new Set(["completed", "stopped", "scope_changed"]);

  function el(tag, text, className) {
    const node = document.createElement(tag);
    if (text) node.textContent = text;
    if (className) node.className = className;
    return node;
  }

  function formatDate(epochSeconds) {
    if (!Number.isFinite(epochSeconds) || epochSeconds <= 0) return "unknown time";
    return new Date(epochSeconds * 1000).toLocaleString();
  }

  function formatErrorMessage(error, isMutation) {
    const code = typeof error?.message === "string" ? error.message : "";
    if (ERROR_MESSAGES[code]) return ERROR_MESSAGES[code];
    if (error?.status === 503 || code === "service_unavailable") {
      return isMutation
        ? "This change could not be saved right now. Please try again."
        : "Responsibilities could not be loaded. They may not be enabled on this server.";
    }
    return isMutation
      ? "This change could not be saved. Please try again."
      : "Responsibilities could not be loaded right now.";
  }

  function isArchived(item) {
    return item.state === "dismissed" || Boolean(item.followup && ARCHIVED_FOLLOWUP_STATES.has(item.followup.state));
  }

  function needsAttention(item) {
    if (isArchived(item)) return false;
    if (item.state === "suggested") return true;
    if (item.state === "confirmed" && !item.followup) return true;
    return item.followup?.needs_attention === true;
  }

  function classifySuggestions(items) {
    const attention = [];
    const watching = [];
    const archived = [];
    for (const item of items || []) {
      if (isArchived(item)) archived.push(item);
      else if (needsAttention(item)) attention.push(item);
      else watching.push(item);
    }
    return {attention, watching, archived};
  }

  function buildCoverageAlerts(value) {
    const alerts = [];
    const seen = new Set();
    const addAlert = (key, message) => {
      if (!seen.has(key)) {
        seen.add(key);
        alerts.push(message);
      }
    };
    const active = Boolean(value.active);
    const coverage = value.coverage;
    const last = value.last_review;
    if (active && (!coverage || !coverage.checked_at || (Date.now() / 1000 - coverage.checked_at) > STALE_COVERAGE_SECONDS)) {
      addAlert("stale_coverage", "Recent coverage has not been established yet or is more than two hours old.");
    }
    const candidates = [coverage?.outcome, last?.state, last?.error];
    for (const candidate of candidates) {
      if (!UNHEALTHY_STATES.has(candidate)) continue;
      if (candidate === "budget_wait") addAlert(candidate, "Waiting for the shared review budget to renew.");
      else if (candidate === "worker_upgrade_required") addAlert(candidate, "Worker upgrade required before automated checks can continue.");
      else if (candidate === "review_evidence_too_large") addAlert(candidate, "Review input exceeded the size limit; shorten progress notes.");
      else if (REVIEW_STATES[candidate]) addAlert(candidate, REVIEW_STATES[candidate]);
    }
    return alerts;
  }

  function safeHttpsUrl(rawUrl) {
    try {
      const parsed = new URL(rawUrl);
      if (parsed.protocol !== "https:" || parsed.username || parsed.password) return null;
      return parsed;
    } catch {
      return null;
    }
  }

  class ResponsibilitiesWorkspace {
    constructor({container, request, openMessage = null, onAuthRequired = null, onAttentionChange = null}) {
      this.container = container;
      this.request = request;
      this.openMessage = openMessage;
      this.onAuthRequired = onAuthRequired;
      this.onAttentionChange = onAttentionChange;
      this.epoch = 0;
      this.attentionEpoch = 0;
      this.controller = null;
      this.attentionController = null;
      this.data = null;
      this.expandedIds = new Set();
      this.archiveOpen = false;
      this.pendingFocusId = null;
      this.mutationToken = null;
      this.cleared = false;

      this.banner = el("p", null, "resp-error-banner");
      this.banner.setAttribute("role", "alert");
      this.banner.hidden = true;
      this.statusHost = el("div", null, "resp-status-host");
      this.bandsHost = el("div", null, "resp-bands");
      this.container.replaceChildren(this.banner, this.statusHost, this.bandsHost);
    }

    cancel() {
      this.epoch++;
      this.attentionEpoch++;
      this.controller?.abort();
      this.controller = null;
      this.attentionController?.abort();
      this.attentionController = null;
    }

    clear() {
      this.cancel();
      this.cleared = true;
      this.mutationToken = null;
      this.data = null;
      this.expandedIds.clear();
      this.archiveOpen = false;
      this.pendingFocusId = null;
      this.hideError();
      this.statusHost.replaceChildren();
      this.bandsHost.replaceChildren();
      this.onAttentionChange?.(0);
    }

    renderDisabled() {
      this.clear();
      const card = el("section", null, "resp-consent-card");
      card.append(
        el("h2", "Responsibilities are not enabled on this server"),
        el("p", "Ask your administrator to configure responsibility review before enabling background checks here.", "resp-muted")
      );
      this.statusHost.replaceChildren(card);
    }

    hideError() {
      this.banner.textContent = "";
      this.banner.hidden = true;
    }

    showError(error, isMutation = false) {
      this.banner.textContent = formatErrorMessage(error, isMutation);
      this.banner.hidden = false;
    }

    async load(hash = "") {
      this.cancel();
      this.cleared = false;
      const myEpoch = ++this.epoch;
      this.controller = new AbortController();
      const signal = this.controller.signal;
      this.pendingFocusId = hash && hash.startsWith("#commitment-") ? hash.slice("#commitment-".length) : null;
      try {
        const value = await this.request("/chat/responsibilities/commitments", undefined, false, signal);
        if (myEpoch !== this.epoch || this.cleared) return;
        this.hideError();
        this.applyData(value);
        if (this.pendingFocusId) this.focusCommitment(this.pendingFocusId);
      } catch (error) {
        if (error?.name === "AbortError" || signal.aborted || myEpoch !== this.epoch || this.cleared) return;
        if (error?.status === 401) { this.onAuthRequired?.(); return; }
        this.showError(error, false);
      } finally {
        if (this.controller?.signal === signal) this.controller = null;
      }
    }

    async refreshAttention() {
      this.attentionController?.abort();
      this.cleared = false;
      const myEpoch = ++this.attentionEpoch;
      this.attentionController = new AbortController();
      const signal = this.attentionController.signal;
      try {
        const value = await this.request("/chat/responsibilities/commitments", undefined, false, signal);
        if (myEpoch !== this.attentionEpoch || this.cleared) return;
        const {attention} = classifySuggestions(value.suggestions);
        this.onAttentionChange?.(attention.length);
      } catch (error) {
        if (error?.name === "AbortError" || signal.aborted || myEpoch !== this.attentionEpoch || this.cleared) return;
        if (error?.status === 401) this.onAuthRequired?.();
      } finally {
        if (this.attentionController?.signal === signal) this.attentionController = null;
      }
    }

    focusHash(hash) {
      if (!hash || !hash.startsWith("#commitment-")) {
        this.pendingFocusId = null;
        return;
      }
      const id = hash.slice("#commitment-".length);
      this.pendingFocusId = id;
      if (this.data) this.focusCommitment(id);
    }

    focusCommitment(id) {
      if (!id || !this.data) return;
      this.pendingFocusId = null;
      const {watching, archived} = classifySuggestions(this.data.suggestions);
      const isWatched = watching.some(item => item.id === id);
      const isArchivedItem = archived.some(item => item.id === id);
      if (isWatched && !this.expandedIds.has(id)) {
        this.expandedIds.add(id);
        this.renderBands(this.data);
      } else if (isArchivedItem && !this.archiveOpen) {
        this.archiveOpen = true;
        const archiveEl = document.getElementById("responsibilities-archive");
        if (archiveEl) archiveEl.open = true;
      }
      const target = document.getElementById("commitment-" + id);
      if (target) {
        target.tabIndex = -1;
        target.focus({preventScroll: true});
        target.scrollIntoView({block: "start"});
      }
    }

    applyData(value) {
      this.data = value;
      const {attention} = classifySuggestions(value.suggestions);
      this.onAttentionChange?.(attention.length);
      this.renderStatus(value);
      this.renderBands(value);
    }

    async mutate(path, body, button = null) {
      if (this.mutationToken) return;
      const token = Symbol("mutation");
      this.mutationToken = token;
      this.cleared = false;
      if (button) button.disabled = true;
      const myEpoch = this.epoch;
      try {
        await this.request(path, body);
        if (this.cleared || this.mutationToken !== token) return;
        this.mutationToken = null;
        if (myEpoch !== this.epoch) {
          const visible = !document.getElementById("responsibilities-page")?.hidden;
          if (visible) void this.load(typeof location !== "undefined" ? location.hash : "");
          else void this.refreshAttention();
          return;
        }
        this.hideError();
        await this.load();
      } catch (error) {
        if (this.cleared || this.mutationToken !== token) return;
        this.mutationToken = null;
        if (error?.status === 401) { this.onAuthRequired?.(); return; }
        if (myEpoch !== this.epoch) return;
        const errorCode = typeof error?.message === "string" ? error.message : "";
        this.showError(error, true);
        if (REFRESH_ON_ERROR.has(errorCode)) {
          this.controller?.abort();
          const controller = new AbortController();
          this.controller = controller;
          try {
            const refreshed = await this.request("/chat/responsibilities/commitments", undefined, false, controller.signal);
            if (myEpoch === this.epoch && !controller.signal.aborted && !this.cleared) {
              this.applyData(refreshed);
            }
          } catch { /* Keep the conflict alert visible even if the refresh fails. */ }
          finally {
            if (this.controller === controller) this.controller = null;
          }
        }
      } finally {
        if (this.mutationToken === token) this.mutationToken = null;
        if (button && button.isConnected) button.disabled = false;
      }
    }

    actionButton(label, path, bodyOrFn, {tier = "secondary", disabled = false} = {}) {
      const button = el("button", label, tier);
      button.type = "button";
      button.disabled = disabled;
      button.addEventListener("click", () => {
        const payload = typeof bodyOrFn === "function" ? bodyOrFn() : bodyOrFn;
        void this.mutate(path, payload, button);
      });
      return button;
    }

    renderStatus(value) {
      const active = Boolean(value.active);
      const scope = value.scope || {};
      const alerts = buildCoverageAlerts(value);
      const scopeDetails = [
        scope.sources,
        [scope.preparation, scope.confirmation].filter(Boolean).join(". ") + (scope.preparation || scope.confirmation ? "." : ""),
        scope.excluded ? "Outside this scope: " + scope.excluded + "." : null,
        "Up to 10 active commitments, 4 reviews and 2 new notifications per day. Follow-ups check after 1 day, then back off to 3 days and weekly when unanswered.",
      ].filter(Boolean);

      if (!active) {
        const card = el("section", null, "resp-consent-card");
        card.setAttribute("aria-label", "Responsibility permission and scope");
        const hadPriorActivity = Boolean(value.last_review || value.coverage || (value.suggestions && value.suggestions.length));
        card.append(
          el("span", "Checks paused", "resp-status-pill resp-status-pill--paused"),
          el("h2", hadPriorActivity ? "Private follow-up checks are paused" : "Allow private follow-up checks")
        );
        for (const textLine of scopeDetails) card.append(el("p", textLine, "resp-scope-line"));
        if (alerts.length) card.append(this.buildAlertList(alerts));
        const actions = el("div", null, "resp-consent-actions");
        actions.append(this.actionButton(hadPriorActivity ? "Resume checks" : "Enable checks", "/chat/responsibilities/commitments", {active: true}, {tier: "primary"}));
        card.append(actions);
        this.statusHost.replaceChildren(card);
        return;
      }

      const strip = el("section", null, "resp-status-strip");
      strip.setAttribute("aria-label", "Responsibility status and limits");
      const topRow = el("div", null, "resp-status-row");
      const summaryBox = el("div", null, "resp-status-summary");
      summaryBox.append(el("span", "Permission enabled", "resp-status-pill resp-status-pill--active"));
      const last = value.last_review;
      const summaryText = last
        ? (last.error === "review_evidence_too_large"
          ? "Review input exceeded the size limit."
          : REVIEW_STATES[last.state] || "Review status recorded.") + " " + formatDate(last.created_at)
        : "No completed review yet.";
      summaryBox.append(el("p", summaryText, "resp-status-meta"));

      const pauseBtn = this.actionButton("Pause all checks", "/chat/responsibilities/commitments", {active: false}, {tier: "secondary"});
      topRow.append(summaryBox, pauseBtn);
      strip.append(topRow);
      if (alerts.length) strip.append(this.buildAlertList(alerts));

      const disclosure = document.createElement("details");
      disclosure.className = "resp-scope-disclosure";
      disclosure.append(el("summary", "Scope & limits"));
      const body = el("div", null, "resp-scope-body");
      for (const textLine of scopeDetails) body.append(el("p", textLine, "resp-scope-line"));
      disclosure.append(body);
      strip.append(disclosure);
      this.statusHost.replaceChildren(strip);
    }

    buildAlertList(alerts) {
      const list = el("ul", null, "resp-inline-alerts");
      list.setAttribute("aria-live", "polite");
      for (const message of alerts) list.append(el("li", message, "resp-inline-alert"));
      return list;
    }

    renderSourceLink(item) {
      const link = document.createElement("a");
      link.className = "resp-source-link";
      link.href = "/?message=" + encodeURIComponent(item.source_request_id);
      link.textContent = "Return to conversation";
      if (this.openMessage) {
        link.addEventListener("click", event => {
          if (event.button !== 0 || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
          event.preventDefault();
          this.openMessage(item.source_request_id);
        });
      }
      return link;
    }

    renderCitations(note) {
      const list = [];
      for (const citation of note.citations || []) {
        const parsed = safeHttpsUrl(citation.url);
        if (!parsed) continue;
        const aside = el("aside", null, "resp-citation");
        const link = document.createElement("a");
        link.href = parsed.href;
        link.target = "_blank";
        link.rel = "noopener noreferrer";
        link.textContent = citation.title || parsed.hostname;
        aside.append(link);
        if (citation.quote) aside.append(el("blockquote", citation.quote, "resp-citation-quote"));
        aside.append(el("small", "Checked " + formatDate(citation.retrieved_at), "resp-muted"));
        list.push(aside);
      }
      return list;
    }

    renderResearchSection(item, live) {
      const research = item.followup?.research;
      if (!research) return null;
      const box = el("section", null, "resp-research");
      const headingRow = el("div", null, "resp-research-head");
      headingRow.append(el("h4", "Public-web research"));
      if (research.enabled) headingRow.append(el("span", "Public web (Keenable)", "resp-badge resp-badge--keen"));
      box.append(headingRow);

      if (research.enabled && !live) {
        box.append(el("p", "Research is inactive because this follow-up has ended.", "resp-muted"));
        return box;
      }

      if (research.coverage) {
        const cov = research.coverage;
        const text = (cov.coverage === "unavailable"
          ? "Sources could not be checked."
          : "Limited research: " + cov.source_count + " source(s) checked.") +
          " " + formatDate(cov.checked_at) + ". Search does not cover the whole web.";
        box.append(el("p", text, "resp-muted"));
      } else if (research.enabled && live) {
        box.append(el("p", "Awaiting its first public-web check. Search does not cover the whole web.", "resp-muted"));
      }
      if (!live) return box;

      const label = el("label", "Public research question");
      const inputId = "research-" + item.id;
      label.htmlFor = inputId;
      const question = document.createElement("textarea");
      question.id = inputId;
      question.rows = 2;
      question.maxLength = 300;
      question.value = research.question || "";
      question.placeholder = "A public question that would help this commitment";
      const disclosure = el("p",
        "Only this question is sent to Keenable for search. Leave out private details. Radhouse reads up to two public pages; it cannot use your browser logins or act on the results.",
        "resp-keen-disclosure");
      const actions = el("div", null, "resp-actions");
      const postPath = "/chat/responsibilities/commitments/" + encodeURIComponent(item.id);
      const rev = item.followup.revision;
      actions.append(
        this.actionButton(research.enabled ? "Update public question" : "Start public research", postPath,
          () => ({action: "research", revision: rev, question: question.value}), {tier: "secondary", disabled: !this.data?.active})
      );
      if (research.enabled) {
        actions.append(
          this.actionButton("Stop public research", postPath, {action: "research", revision: rev, question: ""}, {tier: "rh-ghost", disabled: false})
        );
      }
      box.append(label, disclosure, question, actions);
      return box;
    }

    renderFollowupBody(item) {
      const followup = item.followup;
      const frag = document.createDocumentFragment();
      if (!followup) return frag;

      const live = ["active", "snoozed"].includes(followup.state);
      const activeConsent = Boolean(this.data?.active);
      const scheduleBits = [];
      if (live) {
        const label = followup.state === "snoozed" && followup.snoozed_until
          ? "Snoozed until " + formatDate(followup.snoozed_until)
          : "Next check: " + formatDate(followup.next_review_at);
        scheduleBits.push(label + ". Checks may wait for the shared review budget.");
      }
      scheduleBits.push(followup.last_review_at ? "Last reviewed: " + formatDate(followup.last_review_at) : "Awaiting its first follow-up review.");
      for (const bit of scheduleBits) frag.append(el("p", bit, "resp-muted"));

      if (followup.latest_note) {
        const note = followup.latest_note;
        frag.append(
          el("h4", note.action === "completion_check" ? "Does this mean it is complete?" : "Latest preparation"),
          el("p", note.reason),
          el("p", note.preparation)
        );
        if (note.quote) frag.append(el("blockquote", note.quote, "resp-quote"));
        for (const citationEl of this.renderCitations(note)) frag.append(citationEl);
      }

      const researchSection = this.renderResearchSection(item, live);
      if (researchSection) frag.append(researchSection);
      if (!live) return frag;

      const postPath = "/chat/responsibilities/commitments/" + encodeURIComponent(item.id);
      const rev = followup.revision;
      const label = el("label", "Progress or a correction");
      label.htmlFor = "progress-" + item.id;
      const progress = document.createElement("textarea");
      progress.id = label.htmlFor;
      progress.rows = 3;
      progress.maxLength = 2000;
      progress.value = followup.progress || "";
      progress.placeholder = "What has changed?";

      const controls = el("div", null, "resp-actions");
      controls.append(
        this.actionButton("Save progress", postPath, () => ({action: "progress", revision: rev, progress: progress.value}), {tier: "primary", disabled: !activeConsent})
      );
      if (followup.state === "snoozed") {
        controls.append(this.actionButton("Resume", postPath, {action: "resume", revision: rev}, {tier: "secondary", disabled: !activeConsent}));
      }

      const menu = document.createElement("details");
      menu.className = "resp-menu";
      menu.append(el("summary", "More actions", "secondary resp-menu-summary"));
      const list = el("div", null, "resp-menu-list");
      list.append(
        this.actionButton("Snooze 1 day", postPath, {action: "snooze", revision: rev, days: 1}, {tier: "rh-ghost", disabled: !activeConsent}),
        this.actionButton("Snooze 3 days", postPath, {action: "snooze", revision: rev, days: 3}, {tier: "rh-ghost", disabled: !activeConsent}),
        this.actionButton("Snooze 1 week", postPath, {action: "snooze", revision: rev, days: 7}, {tier: "rh-ghost", disabled: !activeConsent}),
        this.actionButton("Mark complete", postPath, {action: "complete", revision: rev}, {tier: "rh-ghost", disabled: false}),
        this.actionButton("Stop following up", postPath, {action: "stop", revision: rev}, {tier: "rh-ghost", disabled: false})
      );
      menu.append(list);
      controls.append(menu);
      frag.append(label, progress, controls);
      return frag;
    }

    renderAttentionCard(item) {
      const card = el("article", null, "resp-card resp-card--attention");
      card.id = "commitment-" + item.id;
      const activeConsent = Boolean(this.data?.active);
      const postPath = "/chat/responsibilities/commitments/" + encodeURIComponent(item.id);
      let badgeLabel = "Needs attention";
      if (item.state === "suggested") badgeLabel = "For confirmation";
      else if (item.state === "confirmed" && !item.followup) badgeLabel = "Saved only";
      else if (item.followup?.latest_note?.action === "completion_check") badgeLabel = "Completion check";

      const head = el("div", null, "resp-card-head");
      head.append(el("span", badgeLabel, "resp-badge"));
      if (item.followup?.research?.enabled) head.append(el("span", "Public web (Keenable)", "resp-badge resp-badge--keen"));
      card.append(head, el("h3", item.title));
      if (item.quote) card.append(el("blockquote", item.quote, "resp-quote"));
      card.append(el("p", item.reason));
      if (item.preparation && !(item.followup?.latest_note)) {
        card.append(el("h4", "A possible next step"), el("p", item.preparation));
      }
      card.append(this.renderSourceLink(item));

      if (item.state === "suggested") {
        const actions = el("div", null, "resp-actions");
        actions.append(
          this.actionButton("Confirm and follow up", postPath, {decision: "confirmed_followup"}, {tier: "primary", disabled: !activeConsent}),
          this.actionButton("Not a commitment", postPath, {decision: "dismissed"}, {tier: "secondary", disabled: false})
        );
        card.append(actions, el("small",
          "Confirmation starts private ongoing review. Radhouse can prepare next steps and ask about progress; you control snooze, completion and stop. No external action is authorized.",
          "resp-trust-note"));
      } else if (item.state === "confirmed" && !item.followup) {
        card.append(el("p", "Saved only. Ongoing follow-up has not started.", "resp-muted"));
        const actions = el("div", null, "resp-actions");
        actions.append(
          this.actionButton("Start follow-up", postPath, {decision: "confirmed_followup"}, {tier: "primary", disabled: !activeConsent})
        );
        card.append(actions);
      } else if (item.followup) {
        card.append(this.renderFollowupBody(item));
      }
      return card;
    }

    renderWatchingRow(item) {
      const expanded = this.expandedIds.has(item.id);
      const card = el("article", null, "resp-card resp-watch-row");
      card.id = "commitment-" + item.id;
      const detailId = "resp-detail-" + item.id;

      const toggle = el("button", null, "resp-row-toggle");
      toggle.type = "button";
      toggle.setAttribute("aria-expanded", String(expanded));
      toggle.setAttribute("aria-controls", detailId);

      const summary = el("span", null, "resp-row-summary");
      summary.append(el("span", item.title, "resp-row-title"));
      const followup = item.followup;
      const metaText = followup.state === "snoozed" && followup.snoozed_until
        ? "Snoozed until " + formatDate(followup.snoozed_until)
        : "Next check " + formatDate(followup.next_review_at);
      summary.append(el("span", metaText, "resp-row-meta"));

      if (followup.research?.enabled) {
        const researchLine = el("span", null, "resp-row-badges");
        researchLine.append(
          el("span", "Public web (Keenable)", "resp-badge resp-badge--keen"),
          el("span", "Search does not cover the whole web.", "resp-coverage-caveat")
        );
        summary.append(researchLine);
      }

      const chevron = el("span", expanded ? "Hide details" : "Show details", "resp-row-chevron");
      toggle.append(summary, chevron);

      const detail = el("div", null, "resp-watch-detail");
      detail.id = detailId;
      detail.hidden = !expanded;
      if (item.quote) detail.append(el("blockquote", item.quote, "resp-quote"));
      if (item.reason) detail.append(el("p", item.reason));
      if (item.preparation && !followup.latest_note) detail.append(el("h4", "A possible next step"), el("p", item.preparation));
      detail.append(this.renderSourceLink(item), this.renderFollowupBody(item));

      toggle.addEventListener("click", () => {
        const nextExpanded = !this.expandedIds.has(item.id);
        if (nextExpanded) this.expandedIds.add(item.id);
        else this.expandedIds.delete(item.id);
        toggle.setAttribute("aria-expanded", String(nextExpanded));
        chevron.textContent = nextExpanded ? "Hide details" : "Show details";
        detail.hidden = !nextExpanded;
      });

      card.append(toggle, detail);
      return card;
    }

    renderArchiveCard(item) {
      const card = el("article", null, "resp-card resp-card--archived");
      card.id = "commitment-" + item.id;
      let label = "Stopped";
      if (item.state === "dismissed") label = "Not a commitment";
      else if (item.followup?.state === "completed") label = "Completed";
      else if (item.followup?.state === "scope_changed") label = "Scope changed";

      card.append(el("span", label, "resp-badge"), el("h3", item.title));
      if (item.quote) card.append(el("blockquote", item.quote, "resp-quote"));
      if (item.followup?.state === "scope_changed") {
        card.append(el("p", "Follow-up ended because the conversation or review scope changed.", "resp-muted"));
      }
      if (item.followup?.research?.enabled) {
        card.append(el("p", "Research is inactive because this follow-up has ended.", "resp-muted"));
      }
      card.append(this.renderSourceLink(item));
      return card;
    }

    renderBands(value) {
      const {attention, watching, archived} = classifySuggestions(value.suggestions);
      const fragment = document.createDocumentFragment();

      if (attention.length > 0) {
        const band = el("section", null, "resp-band");
        band.setAttribute("aria-labelledby", "resp-attention-heading");
        const heading = el("h2", "Needs your attention");
        heading.id = "resp-attention-heading";
        band.append(heading);
        for (const item of attention) band.append(this.renderAttentionCard(item));
        fragment.append(band);
      }

      if (watching.length > 0) {
        const band = el("section", null, "resp-band");
        band.setAttribute("aria-labelledby", "resp-watching-heading");
        const heading = el("h2", "Watching quietly");
        heading.id = "resp-watching-heading";
        band.append(heading);
        for (const item of watching) band.append(this.renderWatchingRow(item));
        fragment.append(band);
      }

      if (archived.length > 0) {
        const archive = document.createElement("details");
        archive.id = "responsibilities-archive";
        archive.className = "resp-archive";
        archive.open = this.archiveOpen;
        archive.addEventListener("toggle", () => { this.archiveOpen = archive.open; });
        archive.append(el("summary", "Completed & stopped (" + archived.length + ")", "resp-archive-summary"));
        const list = el("div", null, "resp-archive-list");
        for (const item of archived) list.append(this.renderArchiveCard(item));
        archive.append(list);
        fragment.append(archive);
      }

      if (!attention.length && !watching.length && !archived.length) {
        fragment.append(el("p",
          value.active
            ? "No responsibilities are waiting for attention or being watched yet."
            : "Enable checks when you want Radhouse to look for follow-through in recent messages.",
          "resp-empty"));
      }

      this.bandsHost.replaceChildren(fragment);
    }
  }

  window.RadhouseResponsibilities = ResponsibilitiesWorkspace;
})();
