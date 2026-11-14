/* Submit the current textarea through the clicked button's formaction. */
(() => {
  'use strict';
  document.querySelectorAll('.manual-form').forEach(form => {
    const run = form.querySelector('[data-run-alignment]'), all = form.querySelector('[data-align-all]');
    if (!run) return;
    const status = form.querySelector('[data-alignment-status]');
    const initialStatus = status.textContent;
    const buttons = [...form.querySelectorAll('button[type=submit]')];
    const initiallyDisabled = new Set(buttons.filter(button => button.disabled));
    form.addEventListener('submit', event => {
      if (form.dataset.busy) { event.preventDefault(); return; }
      if (event.submitter !== run && event.submitter !== all) return;
      form.dataset.busy = 'true';
      form.setAttribute('aria-busy', 'true');
      status.textContent = event.submitter === all
        ? 'Saving your transcript and aligning every file… this can take a few minutes depending on the number of files.'
        : 'Saving your transcript and running alignment…';
      // Preserve native submitter/formaction handling before disabling buttons.
      setTimeout(() => { buttons.forEach(button => { button.disabled = true; }); }, 0);
    });
    window.addEventListener('pageshow', () => {
      delete form.dataset.busy;
      form.removeAttribute('aria-busy');
      buttons.forEach(button => { button.disabled = initiallyDisabled.has(button); });
      status.textContent = initialStatus;
    });
  });
})();
