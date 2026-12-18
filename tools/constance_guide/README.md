# Constance settings guide builder

`build_guide.py` merges the list of Constance settings with the plain-language
explanations and writes the data that the Constance tab reads
(`{"settings": [...], "categories": [...]}`).

## Inputs and output stay outside the repo

The settings list and explanations describe the internal management app. They are
not part of this repository, and neither is the generated file. Keep the inputs in a
private folder and pass their paths. Do not commit them.

| Argument | What it is |
|---|---|
| `--rows` | JSON list with one object per setting (name, title, category, help, default, reads, links, and so on). |
| `--explanations` | Folder of `out_*.json` files. Each file maps a setting name to `{"plain": ..., "impact": ...}`. |
| `--out` | Where the guide JSON is written. |
| `--report` | Optional. Lists settings with no explanation yet, and explanations whose setting is gone. |

## Run it

```bash
python3 tools/constance_guide/build_guide.py \
  --rows /path/to/private/rows.json \
  --explanations /path/to/private/explanations \
  --out /path/to/private/constance-settings.json \
  --report /path/to/private/guide-report.txt
```

The script prints one line with the counts. Check the report before you copy the
output to the server.

## Keeping it current

- **New setting in the management app:** a new name appears in `rows.json` after the
  settings list is exported again. It shows in the guide right away with its help text
  as the explanation. The report lists it under "no plain explanation yet".
- **Writing the explanation:** add the name to an explanation file with `plain` and
  `impact`, then run the script again. The report entry goes away.
- **Setting removed:** its explanation shows in the report as "not in the rows". Delete
  the explanation to clear the report.
- **Category icons and descriptions** live in `categories.py`. A setting in a new
  category stops the script with a message until that category is added there.

The tab reads a file that is copied to the server (`/var/lib/automation-dashboard/constance-settings.json`).
Copy the new file there after each run.

## Tests

```bash
python3 -m unittest discover -s tools/constance_guide -p 'test_*.py'
```
