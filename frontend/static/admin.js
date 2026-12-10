(() => {
  'use strict';

  const form = document.querySelector('.admin-template-form');
  if (!form) return;

  const keyInput = form.querySelector('input[name="key"]');
  const labelInput = form.querySelector('input[name="label"]');
  const categorySelect = form.querySelector('select[name="category"]');
  const personModeSelect = form.querySelector('select[name="person_mode"]');
  const maxPeopleInput = form.querySelector('input[name="max_people"]');
  const signerSelect = form.querySelector('select[name="signer"]');

  let keyTouched = Boolean(keyInput && keyInput.value.trim());

  function slugify(value) {
    return String(value || '')
      .toLowerCase()
      .replace(/[^a-z0-9]+/g, '_')
      .replace(/^_+|_+$/g, '')
      .replace(/^[0-9_]+/, '')
      .slice(0, 50);
  }

  function syncTemplateFormConstraints() {
    if (!categorySelect || !personModeSelect || !maxPeopleInput || !signerSelect) return;

    const category = categorySelect.value;
    const noneOption = personModeSelect.querySelector('option[value="none"]');
    const singleOption = personModeSelect.querySelector('option[value="single"]');
    const multipleOption = personModeSelect.querySelector('option[value="multiple"]');

    if (category === 'umum') {
      if (noneOption) noneOption.disabled = false;
      if (singleOption) singleOption.disabled = true;
      if (multipleOption) multipleOption.disabled = true;
      personModeSelect.value = 'none';
    } else {
      if (noneOption) noneOption.disabled = true;
      if (singleOption) singleOption.disabled = false;
      if (multipleOption) multipleOption.disabled = false;
      if (personModeSelect.value === 'none') personModeSelect.value = 'single';
    }

    const mode = personModeSelect.value;
    const allowMaxPeople = mode === 'multiple';
    maxPeopleInput.disabled = !allowMaxPeople;
    if (!allowMaxPeople) maxPeopleInput.value = '';

    const pemohonOption = signerSelect.querySelector('option[value="pemohon"]');
    const waliOption = signerSelect.querySelector('option[value="wali"]');
    if (pemohonOption) pemohonOption.disabled = mode === 'none';
    if (waliOption) waliOption.disabled = category !== 'murid';

    if ((mode === 'none' && signerSelect.value === 'pemohon') || (category !== 'murid' && signerSelect.value === 'wali')) {
      signerSelect.value = 'kepsek';
    }
  }

  if (keyInput) {
    keyInput.addEventListener('input', () => {
      keyTouched = keyInput.value.trim().length > 0;
    });
  }

  if (labelInput && keyInput) {
    labelInput.addEventListener('input', () => {
      if (keyTouched) return;
      const candidate = slugify(labelInput.value);
      if (candidate.length >= 3) keyInput.value = candidate;
    });
  }

  if (categorySelect) categorySelect.addEventListener('change', syncTemplateFormConstraints);
  if (personModeSelect) personModeSelect.addEventListener('change', syncTemplateFormConstraints);
  syncTemplateFormConstraints();
})();
