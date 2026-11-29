# Task package v1: compatibility within inLUMEN 1.x

This rule covers `inlumen.task.json` with `"version": 1`, described by
`schema.json` in this folder. (`README.md` here is generated from the guide
that is also given to the code generation model, so the rule is kept in this
separate file.)

## The rule

- Within v1, a later 1.x release may only add optional fields. It does not
  remove a field, rename it, make an optional field required, change its type,
  or narrow its allowed values.
- Any of those changes needs a new version: `"version": 2` with its own schema
  in `contracts/task-package-v2/`. Releases of 1.x keep reading v1.
- `schema.json` sets `additionalProperties: false`. A reader therefore rejects
  every field it does not know, including an optional field that a later
  release added.

## What this means

- A package that uses only the fields of 1.0.0 is valid in every 1.x release.
- A package that uses an optional field added in, for example, 1.2 is valid in
  1.2 and later. A 1.0.x or 1.1.x installation refuses it with a validation
  error that names the unknown field. It does not ignore the field.
- To move such a package to an older installation, remove the new fields. If
  the package needs the behaviour of a new field, the older installation must
  be upgraded first.
- The release notes name each optional field that a release adds, and the
  first release that accepts it.
