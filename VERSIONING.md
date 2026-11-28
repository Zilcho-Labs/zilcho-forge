# Versioning

The app version lives in **one place**: `zilcho_forge/__init__.py`. The page footer, the API
and the Python package all read it from there.

Raise it in the same pull request as the change:

| Change | Example | Bump |
|---|---|---|
| Bug fix, wording, small tweak | 0.4.0 → 0.4.1 | last number |
| New feature or visible behavior change | 0.4.1 → 0.5.0 | middle number, last back to 0 |
| 1.0 and anything after it | 0.x → 1.0.0 | **owner decides** |

Notes-only or test-only changes don't need a bump. Add a line for every bump to
`CHANGELOG.md` in plain words.
