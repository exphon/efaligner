/* WaveSurfer 7.12.12; independent players with revision-checked partial alignment. */
(() => {
  'use strict';
  const players = new Set();
  const cards = [...document.querySelectorAll('[data-review-card][data-valid="true"]')];
  const CONCURRENT_LOADS = 2;
  const BUSY_MESSAGE = 'This file cannot be collapsed while a realignment is in progress. Try again shortly.';
  const DIRTY_MESSAGE = 'The transcript you are typing will be lost. Collapse this file?';
  const seconds = value => Number(value).toFixed(3);
  async function mount(card) {
    const get = selector => card.querySelector(selector);
    const status = get('[data-status]'), viewport = get('[data-viewport]');
    const canvas = get('[data-canvas]'), cursor = get('[data-cursor]');
    const play = get('[data-play]'), zoom = get('[data-zoom]');
    const feedback = get('[data-edit-feedback]'), transcript = get('[data-transcript]');
    let player, regions, grid, duration = 0, selected = null, selectedButton = null;
    let observer, renderedWidth = 0, activeRegion = null, syncingRegion = false;
    let stopSelecting = null, busy = false, transcriptDirty = false;
    // The card may be collapsed (and its body rebuilt) while we are still loading: bail out quietly then.
    const token = Symbol('mount'); card._reviewToken = token;
    const live = () => card._reviewToken === token;
    const closed = () => Object.assign(new Error('collapsed'), {name: 'AbortError'});
    card._reviewState = () => ({busy, dirty: transcriptDirty && Boolean(transcript.value.trim())});
    const fail = error => {
      if (error.name === 'AbortError') return;
      status.textContent = `Could not load: ${error.message || error}. Check the file or reload this page.`;
      status.className = 'review-status error'; card.dataset.ready = 'error';
    };
    try {
      if (!window.WaveSurfer?.Regions) throw new Error('WaveSurfer could not be loaded');
      const response = await fetch(card.dataset.gridUrl, {credentials: 'same-origin', cache: 'no-store'});
      if (!live()) throw closed();
      if (!response.ok || !response.headers.get('content-type')?.includes('application/json')) {
        throw new Error('Cannot load TextGrid. Check your login session and file');
      }
      grid = await response.json();
      if (!live()) throw closed();
      player = WaveSurfer.create({
        container: get('[data-wave]'), height: 128, waveColor: '#92b3e4',
        progressColor: '#346ad3', cursorColor: '#e04d59', cursorWidth: 1,
        normalize: true, hideScrollbar: true, autoScroll: false, autoCenter: false,
        fillParent: true, minPxPerSec: 0, dragToSeek: true,
      });
      regions = player.registerPlugin(WaveSurfer.Regions.create());
      players.add(player);
      player.on('error', fail);
      player.on('play', () => {
        players.forEach(other => { if (other !== player) other.pause(); });
        play.textContent = 'Pause';
      });
      player.on('pause', () => { play.textContent = 'Play'; });
      player.on('finish', () => { play.textContent = 'Play'; });
      player.on('timeupdate', time => {
        get('[data-time]').textContent = `${seconds(time)} / ${seconds(duration)} s`;
        if (!duration) return;
        cursor.style.left = `${100 * time / duration}%`;
        if (player.isPlaying()) {
          const position = canvas.clientWidth * time / duration;
          if (position < viewport.scrollLeft || position > viewport.scrollLeft + viewport.clientWidth) {
            viewport.scrollLeft = Math.max(0, position - viewport.clientWidth * .25);
          }
        }
      });
      await player.load(card.dataset.audioUrl);
      if (!live()) throw closed();
      duration = player.getDuration();
      if (!(duration > 0)) throw new Error('Cannot determine audio duration');

      function timeline() {
        const target = get('[data-timeline]'); target.replaceChildren();
        const count = Math.min(200, Math.max(2, Math.floor(canvas.clientWidth / 100)));
        for (let i = 0; i < count; i++) {
          const tick = document.createElement('span'); tick.className = 'time-tick';
          tick.style.left = `${100 * i / count}%`;
          tick.textContent = (duration * i / count).toFixed(duration < 10 ? 2 : 1);
          target.append(tick);
        }
      }
      function resize() {
        const width = viewport.clientWidth * Number(zoom.value);
        if (width === renderedWidth || width <= 0) return;
        renderedWidth = width; canvas.style.width = `${width}px`;
        player.setOptions({width}); timeline();
      }
      function editActions() {
        get('[data-realign]').disabled = busy || !selected || selected.end - selected.start < .1 || Number(get('[data-start]').value) !== selected.start || Number(get('[data-end]').value) !== selected.end || !transcript.value.trim();
        get('[data-undo]').disabled = busy || !grid.can_undo;
        get('[data-original]').hidden = !grid.has_original;
      }
      const isUtteranceTier = tier => ['utterance', 'utterances', '발화'].includes(tier.name.toLowerCase().trim());
      function suggestTranscript(source = null) {
        if (!selected) return;
        // A clicked utterance interval offers its own label, so the whole utterance can be edited.
        if (source && isUtteranceTier(source.tier) && source.interval.text.trim()) {
          transcript.value = source.interval.text; return;
        }
        const tier = grid.tiers.find(t => ['word', 'words', '단어'].includes(t.name.toLowerCase().trim()))
          || grid.tiers.find(isUtteranceTier);
        if (tier) {
          transcript.value = tier.intervals.filter(i => i.end > selected.start && i.start < selected.end)
            .map(i => i.text).filter(t => !['', 'sil', 'sp'].includes(t.trim().toLowerCase())).join(' ');
        }
      }
      function updateSelection(start, end, suggest = true, source = null) {
        if (!Number.isFinite(start) || !Number.isFinite(end) || end < start) return;
        const lower = Math.max(0, grid.xmin), upper = Math.min(duration, grid.xmax);
        start = Math.min(upper, Math.max(lower, start));
        end = Math.min(upper, Math.max(lower, end));
        selected = {start, end};
        get('[data-start]').value = String(start); get('[data-end]').value = String(end);
        get('[data-detail]').textContent = `Selection ${seconds(start)}–${seconds(end)} s · duration ${seconds(end - start)} s`;
        get('[data-play-selection]').disabled = end <= start;
        syncingRegion = true;
        if (activeRegion) activeRegion.setOptions({start, end});
        else activeRegion = regions.addRegion({start, end, color: '#2563eb25', drag: true, resize: true});
        syncingRegion = false;
        if (suggest && !transcriptDirty) suggestTranscript(source);
        editActions();
      }
      regions.on('region-created', region => {
        if (syncingRegion) return;
        regions.getRegions().forEach(other => { if (other !== region) other.remove(); });
        activeRegion = region;
        transcriptDirty = false;
        player.pause();
        if (selectedButton) selectedButton.classList.remove('selected');
        updateSelection(region.start, region.end);
      });
      regions.on('region-updated', region => {
        if (syncingRegion || busy) return;
        activeRegion = region;
        if (selectedButton) selectedButton.classList.remove('selected');
        updateSelection(region.start, region.end);
      });
      regions.on('region-clicked', (region, event) => event.stopPropagation());
      function selectInterval(interval, tier, button) {
        if (busy) return;
        if (selectedButton) selectedButton.classList.remove('selected');
        selectedButton = button; button.classList.add('selected');
        transcriptDirty = false;
        updateSelection(interval.start, interval.end, true, {interval, tier});
        get('[data-detail]').textContent = `${tier.name} · ${interval.text || '(empty)'} · ${seconds(interval.start)}–${seconds(interval.end)} s · duration ${seconds(interval.end - interval.start)} s`;
        if (selected.end > selected.start) player.play(selected.start, selected.end).catch(fail);
        else { player.pause(); player.setTime(selected.start); }
      }
      function drawGrid() {
        get('[data-tiers]').replaceChildren();
        get('[data-labels]').querySelectorAll('.tier-label').forEach(label => label.remove());
        selectedButton = null;
        for (const tier of grid.tiers) {
          const label = document.createElement('div');
          label.className = 'tier-label'; label.textContent = tier.name; label.title = tier.name;
          get('[data-labels]').append(label);
          const row = document.createElement('div'); row.className = 'tier-row'; row.setAttribute('aria-label', tier.name);
          for (const interval of tier.intervals) {
            if (interval.end < 0 || interval.start > duration) continue;
            const start = Math.max(0, interval.start), end = Math.min(duration, interval.end);
            const button = document.createElement('button'); button.type = 'button';
            button.className = `tier-interval${tier.kind === 'point' ? ' point' : ''}${interval.text ? '' : ' empty'}`;
            button.textContent = interval.text || '·';
            button.title = `${tier.name}: ${interval.text || '(empty)'} [${seconds(interval.start)}–${seconds(interval.end)} s]`;
            button.setAttribute('aria-label', button.title);
            button.style.left = `${100 * start / duration}%`;
            button.style.width = `${100 * Math.max(0, end - start) / duration}%`;
            button.addEventListener('click', () => selectInterval(interval, tier, button));
            row.append(button);
          }
          get('[data-tiers]').append(row);
        }
        editActions();
      }
      function selectionMode(enabled) {
        if (stopSelecting) { stopSelecting(); stopSelecting = null; }
        if (enabled) stopSelecting = regions.enableDragSelection({color: '#2563eb25', minLength: .1});
        player.setOptions({interact: !enabled, dragToSeek: !enabled});
        get('[data-select-mode]').setAttribute('aria-pressed', String(enabled));
      }
      get('[data-select-mode]').addEventListener('click', () => selectionMode(!stopSelecting));
      function manualRange() {
        const startInput = get('[data-start]'), endInput = get('[data-end]');
        const start = Number(startInput.value), end = Number(endInput.value);
        if (!startInput.value || !endInput.value || !Number.isFinite(start) || !Number.isFinite(end)
            || end - start < .1 || start < Math.max(0, grid.xmin) || end > Math.min(duration, grid.xmax)) {
          get('[data-realign]').disabled = true;
          feedback.className = 'realign-feedback error';
          feedback.textContent = 'Select a range of at least 0.1 seconds within both the audio and TextGrid.';
          return null;
        }
        return {start, end};
      }
      for (const name of ['start', 'end']) {
        const input = get(`[data-${name}]`);
        input.min = String(Math.max(0, grid.xmin)); input.max = String(Math.min(duration, grid.xmax));
        input.addEventListener('change', () => {
          const range = manualRange();
          if (range) {
            feedback.className = 'realign-feedback'; feedback.textContent = 'Check the transcript for the selected range.';
            updateSelection(range.start, range.end);
          }
        });
        input.addEventListener('input', () => { get('[data-realign]').disabled = true; });
      }
      transcript.addEventListener('input', () => { transcriptDirty = true; editActions(); });
      async function mutate(url, payload, undo = false) {
        if (busy) return;
        busy = true; player.pause(); selectionMode(false);
        get('[data-edit-fields]').disabled = true; get('[data-select-mode]').disabled = true;
        if (activeRegion) activeRegion.setOptions({drag: false, resize: false});
        feedback.className = 'realign-feedback';
        feedback.textContent = undo ? 'Undoing the last edit…' : 'Realigning only the selected audio…';
        editActions();
        try {
          const response = await fetch(url, {method: 'POST', credentials: 'same-origin',
            headers: {'Content-Type': 'application/json', 'X-CSRFToken': document.querySelector('meta[name=csrf-token]').content},
            body: JSON.stringify({revision: grid.revision, ...payload})});
          if (!response.headers.get('content-type')?.includes('application/json')) throw new Error('Check your login session and reload this page.');
          const result = await response.json();
          if (!response.ok) throw new Error(result.error || 'Could not save the realignment.');
          grid = result; drawGrid(); transcriptDirty = false;
          if (selected) updateSelection(selected.start, selected.end, false);
          if (undo) { transcriptDirty = false; suggestTranscript(); }
          feedback.className = 'realign-feedback success';
          feedback.textContent = undo ? 'The last edit has been undone.' : 'Selection realigned and saved. Boundaries and labels outside the selection are unchanged.';
          card.dataset.revision = grid.revision;
        } catch (error) {
          feedback.className = 'realign-feedback error'; feedback.textContent = error.message;
        } finally {
          busy = false; get('[data-edit-fields]').disabled = false; get('[data-select-mode]').disabled = false;
          if (activeRegion) activeRegion.setOptions({drag: true, resize: true});
          editActions();
        }
      }
      get('[data-edit-form]').addEventListener('submit', event => {
        event.preventDefault();
        const range = manualRange();
        if (range && !busy) mutate(card.dataset.realignUrl, {...range, transcript: transcript.value});
      });
      get('[data-undo]').addEventListener('click', () => mutate(card.dataset.undoUrl, {}, true));
      drawGrid();
      cursor.hidden = false; cursor.style.left = '0%'; play.disabled = false;
      get('[data-reset]').disabled = false; get('[data-rate]').disabled = false; zoom.disabled = false;
      get('[data-edit-fields]').disabled = false; get('[data-select-mode]').disabled = false;
      get('[data-time]').textContent = `0.000 / ${seconds(duration)} s`;
      play.addEventListener('click', () => player.playPause().catch(fail));
      get('[data-play-selection]').addEventListener('click', () => { if (selected) player.play(selected.start, selected.end).catch(fail); });
      get('[data-reset]').addEventListener('click', () => { player.pause(); player.setTime(0); viewport.scrollLeft = 0; });
      get('[data-rate]').addEventListener('change', event => player.setPlaybackRate(Number(event.target.value), true));
      zoom.addEventListener('input', () => { get('[data-zoom-value]').textContent = `${zoom.value}×`; resize(); });
      observer = new ResizeObserver(resize); observer.observe(viewport); resize();
      if (Math.abs(grid.xmax - duration) > .05 || grid.xmin < 0) {
        status.className = 'review-status warning';
        status.textContent = `Check time range: WAV ${seconds(duration)} s / TextGrid ${seconds(grid.xmin)}–${seconds(grid.xmax)} s. Original timestamps are preserved; intervals outside the audio are clipped for display.`;
      } else status.textContent = `${grid.tiers.length} tiers · Click an interval to listen · Zoom and scroll horizontally`;
      card.dataset.ready = 'true'; card.dataset.revision = grid.revision;
      card._reviewPlayer = player;
      card._reviewCleanup = () => { observer.disconnect(); if (stopSelecting) stopSelecting(); player.destroy(); };
    } catch (error) {
      fail(error);
      if (player) { players.delete(player); player.destroy(); }
      if (observer) observer.disconnect();
    }
  }
  // Cards are <details>: open ones load their waveform (at most CONCURRENT_LOADS at a time),
  // collapsed ones release their player and get their pristine markup back.
  const queue = [], pristine = new Map();
  let loading = 0;
  function pump() {
    while (loading < CONCURRENT_LOADS && queue.length) {
      loading++;
      mount(queue.shift()).finally(() => { loading--; pump(); });
    }
  }
  function requestMount(card) {
    if (card._reviewToken || queue.includes(card)) return;
    queue.push(card); pump();
  }
  function unmount(card) {
    const queued = queue.indexOf(card);
    if (queued >= 0) queue.splice(queued, 1);
    card._reviewToken = null; card._reviewState = null; card._reviewPlayer = null;
    card._reviewCleanup?.(); card._reviewCleanup = null;
    delete card.dataset.ready; delete card.dataset.revision;
    card.querySelector('[data-body]').innerHTML = pristine.get(card);
  }
  for (const card of cards) {
    const panel = card.querySelector('[data-panel]');
    pristine.set(card, card.querySelector('[data-body]').innerHTML);
    panel.addEventListener('toggle', () => {
      if (panel.open) { requestMount(card); return; }
      const state = card._reviewState?.();
      if (state?.busy) {
        panel.open = true;
        const feedback = card.querySelector('[data-edit-feedback]');
        if (feedback) { feedback.className = 'realign-feedback error'; feedback.textContent = BUSY_MESSAGE; }
        return;
      }
      if (state?.dirty && !window.confirm(DIRTY_MESSAGE)) { panel.open = true; return; }
      unmount(card);
    });
    if (panel.open) requestMount(card);
  }
  function openHashTarget() {
    const target = location.hash.length > 1 ? document.getElementById(decodeURIComponent(location.hash.slice(1))) : null;
    const panel = target?.closest('[data-review-card]')?.querySelector('[data-panel]');
    if (panel && !panel.open) panel.open = true;
  }
  openHashTarget();
  window.addEventListener('hashchange', openHashTarget);
  document.querySelector('[data-collapse-all]')?.addEventListener('click', () => {
    for (const card of document.querySelectorAll('[data-review-card]')) {
      const panel = card.querySelector('[data-panel]'), state = card._reviewState?.();
      if (panel?.open && !state?.busy && !state?.dirty) panel.open = false;
    }
  });
  window.addEventListener('pagehide', event => {
    if (event.persisted) { players.forEach(player => player.pause()); return; }
    cards.forEach(card => card._reviewCleanup?.());
  });
})();
