# Answer keys

An answer key lists, per question, the fields a correct answer must contain.
`scripts/accuracy_report.py` scores a run's `answers.json` against it and
reports exact-field accuracy and precision / recall / F1. Every count is
shown with its denominator. The key format and the scoring rules are in
that script's docstring.

```sh
.venv/Scripts/python -I scripts/accuracy_report.py --answers out/<ticket>/<run>/answers.json \
    --key docs/answer_keys/<name>.key.json --out <report>.md
```

**A key is only a measurement if it is independent.** It must be written
from the source documents, **before** the system's answers are seen, by
someone other than whoever tunes the system. Set `"independent": true` only
then. The report prints this field next to every result.

Keys here:

| Key | Email | Independent | Note |
|---|---|---|---|
| `route_review_pdf.key.json` | `Synthetic_Route_Review_PDF.eml` | **no** | Written by Claude after seeing the answers. It shows the report working; it does not measure accuracy. |
