/* Submit the current textarea through the clicked button's formaction. */
(() => {
  'use strict';
  document.querySelectorAll('.manual-form').forEach(form => {
    const run = form.querySelector('[data-run-alignment]');
    if (!run) return;
    const status = form.querySelector('[data-alignment-status]');
    const initialStatus = status.textContent;
    const buttons = [...form.querySelectorAll('button[type=submit]')];
    form.addEventListener('submit', event => {
      if (form.dataset.busy) { event.preventDefault(); return; }
      if (event.submitter !== run) return;
      form.dataset.busy = 'true';
      form.setAttribute('aria-busy', 'true');
      status.textContent = 'Saving your transcript and running alignment…';
      // Preserve native submitter/formaction handling before disabling buttons.
      setTimeout(() => { buttons.forEach(button => { button.disabled = true; }); }, 0);
    });
    window.addEventListener('pageshow', () => {
      delete form.dataset.busy;
      form.removeAttribute('aria-busy');
      buttons.forEach(button => { button.disabled = false; });
      status.textContent = initialStatus;
    });
  });
})();
