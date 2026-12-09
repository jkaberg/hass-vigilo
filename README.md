![Vigilo](https://raw.githubusercontent.com/jkaberg/hass-vigilo/main/docs/images/brand/logo.png#gh-light-mode-only)
![Vigilo](https://raw.githubusercontent.com/jkaberg/hass-vigilo/main/docs/images/brand/dark_logo.png#gh-dark-mode-only)

[![HACS: custom](https://img.shields.io/badge/HACS-custom-41BDF5.svg)](https://hacs.xyz/docs/faq/custom_repositories/)
[![Home Assistant 2026.8 or newer](https://img.shields.io/badge/Home%20Assistant-2026.8%2B-18BCF2.svg)](https://www.home-assistant.io/)
[![Buy me a coffee](https://img.shields.io/badge/Buy%20me%20a%20coffee-FFDD00?logo=buymeacoffee&logoColor=black)](https://buymeacoffee.com/jkaberg)

[Vigilo](https://www.vigilo.no/) in Home Assistant. Vigilo is the app Norwegian schools and kindergartens use to talk with parents. Each child gets a calendar with meetings and svarfrister, unread counters like the badges in the app, and events for new messages and news.

Not official. It talks to Vigilo the same way the Android app does, with the app's client credentials and headers, so there's nothing to configure. The flip side is that an app update can break it.

## What it does

- A calendar per child with meetings and registration deadlines
- A timetable calendar per school child, with every lesson
- Unread counters for messages and news
- An event per new message thread and news item
- Two actions that hand messages, news and attachment links to scripts and automations
- Never marks anything as read in the app

## Requirements

- Home Assistant 2026.8 or newer
- A Vigilo parent account and an ID-porten login (BankID or similar)
- A desktop browser for the login, see [Setup](#setup)

## Installation

### Marketplace (Home Assistant 2026.11 and newer)

1. Go to **Settings** > **Marketplace** and select **Add from link**.
2. Paste `https://github.com/jkaberg/hass-vigilo`, type **Integration**.
3. Install **Vigilo** and restart Home Assistant.

Add from link needs a GitHub account connected in the Marketplace.

### HACS (older versions)

[![Open your Home Assistant instance and open Vigilo in HACS.](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=jkaberg&repository=hass-vigilo&category=integration)

Select the button, or add `https://github.com/jkaberg/hass-vigilo` as a custom repository of type **Integration**. Download **Vigilo** and restart Home Assistant.

### Manual

Copy `custom_components/vigilo/` from the latest [release](https://github.com/jkaberg/hass-vigilo/releases) into `custom_components/` in your config folder, and restart. Manual installs don't update, so repeat this for each release.

## Setup

[![Open your Home Assistant instance and start setting up Vigilo.](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start/?domain=vigilo)

The login is the awkward part. ID-porten hands the login back to the phone app, which a desktop browser can't open, so you copy a code by hand:

1. Select the button above, or add **Vigilo** under **Settings** > **Devices & services**.
2. Open the login link from the form in a new tab, pick your municipality and log in.
3. You end up on an almost blank page. Press **Ctrl+U** (view source) and find the hidden field named `code`. Copy its `value`.
4. Paste it in the form. The whole page source, or a URL with `code=` in it, works aswell.

The code works once and expires within minutes. If it fails, the form gives you a new link.

Vigilo is polled every 6 hours. Change it under **Configure**, anywhere from 15 minutes to 24 hours. The timetable changes rarely, so it has its own interval: every 7 days, from 1 to 28. It's saved, so restarting Home Assistant doesn't fetch it again before the interval is up. A failed fetch is retried after an hour.

### When the login stops working

It shows up under **Settings** > **Repairs**. The fix tries the saved login once more first, since Vigilo sometimes rejects it for a moment. If that fails too, log in again as above.

If only one part of the API refuses access, that part keeps its last data and the rest keeps updating. That's not a dead login.

## Entities

One device per child, named after the first name:

| Entity | Default | |
|---|---|---|
| `calendar.vigilo_<child>` | on | Meetings and registration deadlines, see below |
| `calendar.vigilo_<child>_timetable` | on | School children only: every lesson, see below |
| `sensor.vigilo_<child>_unread_messages` | on | Unread message threads, counted like the app |
| `sensor.vigilo_<child>_unread_news` | on | Unread news |
| `sensor.vigilo_<child>_unread_absence_messages` | off | Unread absence threads |
| `sensor.vigilo_<child>_latest_message` | off | Time of the newest message |
| `event.vigilo_<child>_message` | on | `new_message` per thread with something new. Title, time, last sender, `sender_type` and `has_attachment`, no message text |
| `event.vigilo_<child>_news` | on | `post`, `pedagogical_plan`, `routine`, `check_in` or `check_out` per new item. Title, posted time and by, attachment count |

Events fire on the poll that finds the item, so with the default interval up to 6 hours late. The first poll after setup only records what's there. Items that arrive while Home Assistant is down fire after the restart. Your own replies fire `new_message` too, filter on `sender_type` if you don't want them.

### Calendar

| In Vigilo | In the calendar |
|---|---|
| Meeting you have answered | The time slot you picked, with location, description and school or kindergarten |
| Meeting with one time slot, not answered | That time slot |
| Meeting with several slots, not answered | `Svarfrist: <title>` at the reply deadline |
| Registration form | `Svarfrist: <title>` at the deadline, 15 minutes long. Skipped if there's no deadline |

Times show in your Home Assistant time zone. Every event has a stable UID from Vigilo.

### Timetable

Every lesson from the school's timetable, titled with the subject and with the class in the description. It holds this week and the next two (more with a longer interval), as the school planned them: holiday weeks are empty. Teacher and room are left out, Vigilo had them empty. Kindergarten and after-school (SFO) have no timetable. The calendar shows up once a child has lessons, so a kindergarten child already listed at their coming school gets one when school starts.

The timetable comes from Vigilo's parent web portal, not the app's API, with the same login. If it can't be fetched the rest of the integration works as before, and the calendar keeps the last timetable it had.

To copy the events to Google Calendar, see [docs/google-calendar.md](docs/google-calendar.md).

## Actions

`vigilo.get_messages` and `vigilo.get_news` return content as a response, for scripts and automations. The fields are Vigilo's own query parameters passed straight through, nothing invented on top. Both take an optional config entry and devices (children).

| Action | Field | Vigilo parameter | Default |
|---|---|---|---|
| `get_messages` | `from_date`, `to_date` | `fromDate`, `toDate` | none |
| | `page_size` | `pageSize`, threads per page (1-50) | 10 |
| | `page_id` | `pageId`, from 1 | first page |
| | `include_after_school_messages` | `includeAfterSchoolMessages` | true, like the app |
| | `messages_page_size` | `pageSize` when opening each thread | 20 |
| `get_news` | `last_date` | `lastDate`, items up to this date, newest first | tomorrow |
| | `min_page_size` | `minPageSize` | 10 |

Vigilo takes one child per call, so both call once per child and return `{children: [{child_id, child_name, ...}]}`.

- `get_messages` opens every thread on the page and returns `page_id` and `threads`, each with its messages oldest first. Ask for `page_id + 1` for the next page.
- `get_news` returns `items`: posts (text as HTML and plain), pedagogical plans, routines, check-ins and check-outs. Pass an older `last_date` to go further back.

Attachments have `name`, `mime_type` and `url`. The url downloads without a login, but expires after a few hours (`url_expires`). Download it right away, or call again for a fresh link.

```yaml
action: vigilo.get_messages
data:
  from_date: "2026-12-01"
response_variable: vigilo
```

For a full use, see [example/ukeplan](example/ukeplan). A pyscript turns the weekly "Ukeplan" PDF into a homework sensor per child, and [Vigilo Ukeplan Card](https://github.com/jkaberg/vigilo-ukeplan-card) shows the week's homework on a dashboard, with the full text a tap away.

## Privacy

Data only goes between Home Assistant and Vigilo.

- The config entry keeps a refresh token and your Vigilo user id (`sub`). Nothing else from the login.
- The access token also carries your national ID number. It's never stored, logged or shown, and no tokens are logged.
- Calendar events show titles, descriptions, places and the school or kindergarten name. Timetable events show the subject and class.
- Message events carry the sender's name, not the text. News events carry the title. Both end up in the recorder history.
- Message text, news and attachment links only leave the integration through the actions.

## Not verified yet

- Meetings, pedagogical plans and routines: none had arrived when this was written, so their shape comes from the app's data model. Check the calendar or `get_news` the first time one shows up.
- That opening an unread thread keeps it unread is checked against the app's code, not live.

## Documentation

- [Google Calendar](docs/google-calendar.md): copy the Vigilo events to another calendar
- [Ukeplan](example/ukeplan): homework from the weekly plan PDF, with pyscript and a dashboard card
- [API](docs/API.md): the Vigilo API as far as it's known, every route in the Android app and which are checked live

## Help and feedback

### Debug logging

Go to **Settings** > **Devices & services** > **Vigilo** and select **Enable debug logging** in the menu. Reproduce the problem, then **Disable debug logging** and the log downloads. Or in `configuration.yaml`:

```yaml
logger:
  logs:
    custom_components.vigilo: debug
```

### Issues

Bugs and feature requests go under [Issues](https://github.com/jkaberg/hass-vigilo/issues). Attach a debug log and the diagnostics (**Download diagnostics** in the entry's menu), or there isn't much to go on.

This is a spare-time project, so pull requests help the most. Run the checks first:

```sh
uv sync
uv run ruff format --check . && uv run ruff check . && uv run pytest
```

If you'd like to support it, you can [buy me a coffee](https://buymeacoffee.com/jkaberg) :-)
