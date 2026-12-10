# SIPENA public letter workflow

## Intent

Brand the product-facing interface as SIPENA and keep the public portal focused
on making a letter. The existing wizard already guides users through choosing
a letter, finding the person, entering details, and downloading the result;
separate sidebar directories and dashboard counts repeat information or
actions from that flow.

## Approaches

1. **Simplify the public portal and update product branding (selected):** Keep
   the creation wizard, remove the Guru/Staff, Siswa, Jenis Surat, and Kode
   Arsip sidebar entries and the clickable summary strip. Staff can use the
   existing TU workspace for master data.
2. **Hide the controls with CSS:** Rejected because the controls and their
   behaviors would remain in the public page and be easy to expose again.
3. **Remove the wizard's selection steps:** Rejected because users still need
   to choose a letter and identify the person for each request.

## Behavior and boundaries

- Replace product-facing "E-Surat SMADA" labels in the UI and main README with
  "SIPENA". Retain the official school name in school and letter content, and
  retain technical identifiers such as the `esurat` Python package and
  `ESURAT_*` environment variables.
- Public users start in the existing letter-creation wizard and use its
  built-in letter and person selectors.
- The archive-code catalogue remains staff-only. Public forms and previews do
  not reveal codes; the server assigns each letter type's configured default.
- The assigned code remains on the generated official document. Removing it
  from the document would change the school's output format and is not part of
  this change.
- Existing TU workspace, staff master-data tools, and admin permissions remain
  unchanged.

## Non-goals

Do not redesign the wizard, change official letter templates or school
identification, alter archive-code mapping, rename technical identifiers, or
change roles and authorization behavior.
