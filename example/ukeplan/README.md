# Example: weekly homework from the "Ukeplan" PDF

Many schools send a weekly plan ("Ukeplan") as a PDF in a Vigilo message. This example parses that PDF with [pyscript](https://github.com/custom-components/pyscript) and puts the homework in a sensor per child. [Vigilo Ukeplan Card](https://github.com/jkaberg/vigilo-ukeplan-card) shows those sensors on a dashboard. Neither is part of the integration.

It runs every Monday at 12:00, and only then. For each child it asks `vigilo.get_messages` for the newest 10 threads, and takes the newest ones with a title starting with "Ukeplan". It downloads the PDF, the plan for the current week if there is one, parses it and writes `sensor.ukeplan_<name>`.

pyscript's sensors don't survive a restart, so each run also saves its result to `ukeplan_lib/ukeplan_cache.json`. At startup the sensors come back from that file. That reads the file only, nothing is fetched from Vigilo.

No AI is involved. The PDFs have a real text layer, which [pdfminer.six](https://pypi.org/project/pdfminer.six/) reads.

## Files

| File | Goes to |
|---|---|
| `ukeplan.py` | `/config/pyscript/scripts/ukeplan.py` |
| `ukeplan_parser.py` | `/config/pyscript/ukeplan_lib/ukeplan_parser.py` |
| `requirements.txt` | add its line to `/config/pyscript/requirements.txt` |

The parser is outside pyscript's `scripts/`, `apps/` and `modules/` folders on purpose, so pyscript doesn't load it as a script. `ukeplan.py` imports it as plain Python and runs it in an executor, off the event loop.

## Setup

1. Set `allow_all_imports: true` and `hass_is_global: true` in the pyscript configuration.
2. Copy the files as in the table above. pyscript installs `pdfminer.six` from `requirements.txt` when it loads. If you install packages another way, eg a startup script calling `homeassistant.util.package.install_package`, add `pdfminer.six` there instead.
3. In `ukeplan.py`, set `CHILDREN`: a name for the sensor, and any entity on that child's Vigilo device. The calendar is the easiest:

   ```python
   CHILDREN = {
       "testbarn": "calendar.vigilo_testbarn",
       "provebarn": "calendar.vigilo_provebarn",
   }
   ```

4. Reload pyscript (**Settings** > **Devices & services** > **pyscript** > **Reload**), or run the `pyscript.reload` action. Then run `pyscript.ukeplan_refresh` once to fill the sensors right away.
5. Keep the large attributes out of the history database:

   ```yaml
   recorder:
     exclude:
       entity_globs:
         - sensor.ukeplan_*
   ```
6. Add [Vigilo Ukeplan Card](https://github.com/jkaberg/vigilo-ukeplan-card) to a dashboard, as described under [Dashboard](#dashboard).

## The sensor

State: the week number. Attributes:

| Attribute | Content |
|---|---|
| `title`, `posted` | The Vigilo thread title, and when its last message came |
| `grade` | For example `3. trinn` |
| `lekser_due` | Day the homework is due (`torsdag`), when the plan says so |
| `goals` | `{subject: goal}`, the learning goals for the week |
| `homework` | `{subject: homework text}`, for example `{"norsk": "Les ...", "matte": "..."}`. Separate items are on separate lines. A table in the plan becomes one line per column (`Multiplikasjon: 1. 3 · 4 =, 2. ...`, `breathtaking: imponerende`) |
| `warnings` | Text the parser couldn't place, and mismatches against the title. Check it when the layout changes |
| `updated` | When this was parsed |

## Dashboard

[Vigilo Ukeplan Card](https://github.com/jkaberg/vigilo-ukeplan-card) shows these sensors: the week's homework per child, a Monday–Friday strip with each child's due day, and a dialog with the full text when you tap a child. It has no dependencies.

On Home Assistant 2026.11 or later, install it from Settings > Marketplace > Add from link with `https://github.com/jkaberg/vigilo-ukeplan-card`, type Dashboard. On older versions, add the same link in HACS as a custom repository. Then add the card:

```yaml
type: custom:vigilo-ukeplan-card
children:
  - entity: sensor.ukeplan_testbarn
```

Add one `- entity:` line per child. The card's README has the other options, such as names and colours.

### Without custom cards

A Markdown card per child shows the same data with nothing to install:

```yaml
type: markdown
content: >-
  {% set e = 'sensor.ukeplan_testbarn' %}
  ## Uke {{ states(e) }}{% if state_attr(e, 'lekser_due') %}: lekser til {{ state_attr(e, 'lekser_due') }}{% endif %}

  {% for subject, text in (state_attr(e, 'homework') or {}).items() %}
  **{{ subject | capitalize }}**: {{ text | replace('\n', '  \n') }}

  {% endfor %}
  ### Mål for uken

  {% for subject, goal in (state_attr(e, 'goals') or {}).items() %}
  **{{ subject | capitalize }}**: {{ goal | replace('\n', '  \n') }}

  {% endfor %}
```

## When a plan doesn't parse well

The parser picks a template by the text it finds in the PDF. There are two, made from two teachers' layouts. A new layout usually still parses, and anything it can't place goes to `warnings` instead of being dropped. To tune it, add a block to `TEMPLATES` in `ukeplan_parser.py` and test it on the PDF from the command line:

```sh
pip install pdfminer.six
python ukeplan_parser.py plan.pdf --title "Ukeplan 50, 3. trinn"
```

## Notes

- `get_messages` opens the threads it returns. Vigilo only marks a thread read through a separate call, which neither the integration nor this script makes.
- The attachment link expires after a few hours, so the script downloads it in the same run.
- A scanned plan (an image with no text) can't be parsed this way. `warnings` says so.
