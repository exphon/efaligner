/* Submit the manual-transcript form through the Forced Align button (which sits outside the form). */
(() => {
  'use strict';
  document.querySelectorAll('.manual-form').forEach(form => {
    // form.elements also lists buttons that point at this form via the form="" attribute.
    const controls = [...form.elements];
    const all = controls.find(control => control.matches('[data-align-all]'));
    if (!all) return;
    const status = document.querySelector('[data-alignment-status]');
    const initialStatus = status ? status.textContent : '';
    const buttons = controls.filter(control => control.matches('button[type=submit]'));
    const initiallyDisabled = new Set(buttons.filter(button => button.disabled));
    form.addEventListener('submit', event => {
      if (form.dataset.busy) { event.preventDefault(); return; }
      if (event.submitter !== all) return;
      form.dataset.busy = 'true';
      form.setAttribute('aria-busy', 'true');
      if (status) {
        status.textContent = 'Saving your transcript and aligning every file… this can take a few minutes depending on the number of files.';
      }
      // Preserve native submitter/formaction handling before disabling buttons.
      setTimeout(() => { buttons.forEach(button => { button.disabled = true; }); }, 0);
    });
    window.addEventListener('pageshow', () => {
      delete form.dataset.busy;
      form.removeAttribute('aria-busy');
      buttons.forEach(button => { button.disabled = initiallyDisabled.has(button); });
      if (status) status.textContent = initialStatus;
    });
  });
})();
