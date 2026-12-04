# Calendar titles for calls

English · [Русский](calendar.ru.md)

Connect a calendar and each call is named after the meeting in your calendar, instead of the title of the call page (Meet's page title is often just the meeting code). The transcript also lists who was invited and the event's agenda.

pleed reads a calendar through its **secret iCal address**: a private link that most calendar services offer for subscribing from other apps. No sign-in, no account access, and the address grants read access to that one calendar only.

![Calendar section of the settings page: connect a calendar, connected calendars with their next events and a sync error with its fix](img/section-calendar.png)

## What a calendar does and does not do

- **It names the call.** The matched event's title becomes the transcript title (and the `{title}` of the file name). The Markdown front matter and the plain-text header get a `calendar` block: the calendar's name, the event title, the invitees and the agenda.
- **It never names a speaker.** Speakers come only from the call itself. An invitee list says who was invited, not who spoke; it is kept apart from the speakers in every output.
- **Processing never waits for it.** pleed syncs each calendar every 10 minutes while it runs and keeps the last good copy; a call is matched against that copy. A calendar that is down, slow or broken only means no calendar title for the calls in that time.

## How a call is matched to an event

1. **By the call link first.** An event whose location, description, URL or conference data contains the call's meeting link (Google Meet, Zoom, Telemost, Discord and Teams links are recognised) wins. For a recurring meeting, which carries the same link on every instance, the instance that overlaps the call most is taken, else the nearest one within two hours.
2. **By time otherwise.** Events that overlap the call by at least half its length, or by at least 10 minutes, are candidates. Exactly one candidate: it is used. None, or more than one: **no calendar title** (a wrong title is worse than none, so two overlapping meetings never guess).

The code a link carries must equal the code pleed saw in the call: Google Meet: the `abc-defg-hij` code. Telemost: the digits after `/j/` (`telemost.yandex.ru/j/<digits>`; `telemost.360.yandex.ru` links too). Discord: `<server>/<channel>`, the two numbers of a `discord.com/channels/<server>/<channel>` link. Direct and group calls have no such link, so they match by time only. Zoom: the meeting number (`zoom.us/j/<number>`, with or without a subdomain; the `?pwd=` part is ignored).

All-day events are ignored. Cancelled instances of recurring events are skipped, and moved ones count at their new time. Events you declined are ignored too, when pleed knows your address in that calendar (`--email`, or "Your addresses in this calendar" on the settings page; by default the calendar's own name when that is an address, as with Google's main calendar). The same event in two connected calendars counts once.

## The address is a secret

Anyone who has the secret address can read the calendar. pleed treats it like a password:

- It is stored only in the system keychain (service `pleed`, entry `calendar:<id>`), never in the settings file, logs, the API or the settings page. After saving, the settings page and `pleed calendar list` show only the host (`https://calendar.google.com/…`).
- It is asked with hidden input in the terminal and is never accepted as a command-line argument (it would land in your shell history).
- It is sent only to the calendar's own server, over HTTPS (`webcal://` addresses are fetched as `https://`; redirects to plain `http` are refused).
- If it leaks, reset it at the provider (Google: **Reset** next to the address) and connect the new one.

## Connect a calendar

**Settings page:** `pleed settings` → **Calendar** → paste the address, give it a name, **Connect**. It is checked once (downloaded and parsed) before it is saved.

**Terminal:**

```sh
pleed calendar add --label Work --email you@example.com
```

The address is asked with hidden input. The calendar's id is made from its label (`work` here). `--email` is your own address in that calendar (repeat it for several), used to skip events you declined. Then:

```sh
pleed calendar list           # calendars, ids and how the last sync went
pleed calendar test work      # sync now and show the next three events
pleed calendar add --id work  # replace the secret address of an existing calendar
pleed calendar remove work    # remove it, its keychain entry and its cached events
```

**Setup:** `pleed setup` leaves the calendar to the settings page, which it opens at the end; `pleed setup --custom` offers the same in its calendar step. For scripts, `pleed setup --calendar-url-stdin` reads the address from standard input.

## Where to find the secret address

The steps below follow each provider's official help page, read on 2026-12-04; the few steps a help page does not describe are marked in italics. Menus move; if yours differ, the help page linked under each provider is the current one.

### Google Calendar

1. Open [calendar.google.com](https://calendar.google.com) on a computer. In the top right, click the gear icon, then **Settings**.
2. On the left, under **Settings for my calendars**, click the calendar.
3. Click **Integrate calendar**.
4. Copy **Secret address in iCal format**.

In Russian: **Настройки** → **Настройки моих календарей** → **Интеграция календаря** → **Закрытый адрес в формате iCal**. If the address leaked, click **Reset** (**Сбросить**) to make a new one. A work or school account may not show the address when the administrator does not allow sharing calendars.

Source: [Google Calendar Help, "Sync Google Calendar with other calendar apps"](https://support.google.com/calendar/answer/37648?hl=en) ([Russian](https://support.google.com/calendar/answer/37648?hl=ru)).

### Outlook (Outlook.com and Microsoft 365)

Outlook calls this "publishing" a calendar. A published calendar can be viewed by anyone with the link, so treat the ICS link as a secret.

1. In Outlook on the web, open the calendar and select **Settings** (the gear). Outlook.com: **Settings** → **Calendar** → **Shared calendars**. Microsoft 365 (work or school): **Settings** → **Shared calendars**.
2. Under **Publish a calendar**, choose the calendar and how much detail people can see. Pick a level that shows event titles: with free/busy only, every event is just "Busy" and pleed has no title to use. *(Microsoft's page does not name the levels; their names here come from the Outlook screen, not from the help page.)*
3. Select **Publish**.
4. Outlook then shows an HTML link and an ICS link. Copy the **ICS** link (the HTML one is a web page, not a calendar). *(Microsoft's page says a published calendar has both links but not how the publisher copies them: this step is not on the help page.)*

In Russian (Microsoft 365): **Параметры** → **Общие календари** → section **Публикация календаря** → **Опубликовать**, then copy the ICS link.

**Work or school account without "Publish a calendar":** the administrator has turned publishing off for your organization. Ask them to allow it, or connect another calendar that has the same meetings.

Sources: [Microsoft Support, "Share your calendar in Outlook.com"](https://support.microsoft.com/en-us/outlook/share-your-calendar-in-outlook-com), ["Share your calendar in Outlook on the web"](https://support.microsoft.com/en-us/outlook/share-your-calendar-in-outlook-on-the-web) ([Russian](https://support.microsoft.com/ru-ru/outlook/share-your-calendar-in-outlook-on-the-web)).

### iCloud (Apple Calendar)

iCloud has no secret address; it has a **public** one: anyone with the link can view the calendar (they cannot change it). Use it only for a calendar you are fine sharing that way.

1. Go to [icloud.com/calendar](https://www.icloud.com/calendar) and sign in.
2. Hold the pointer over the calendar in the sidebar and click the calendar information button next to it.
3. Turn on **Public Calendar**.
4. Select **Copy** to copy the link (it starts with `webcal://`; pleed fetches it over HTTPS).

On a Mac, the Calendar app has the same switch: hold the pointer over the calendar, click the share button, select **Public Calendar**. Turning **Public Calendar** off again disables the link.

Sources: [iCloud User Guide, "Share a calendar on iCloud.com"](https://support.apple.com/guide/icloud/share-a-calendar-mm6b1a9479/icloud), [Calendar User Guide for Mac, "Share iCloud calendars"](https://support.apple.com/guide/calendar/share-icloud-calendars-icl32362/mac).

### Yandex Calendar

1. Open [calendar.yandex.ru](https://calendar.yandex.ru).
2. In the left panel, hold the pointer over the calendar, click the "more" icon to the right of its name, then **Открыть настройки** (Open settings).
3. Go to the **Экспорт** (Export) tab.
4. Next to iCal, click **Скопировать в буфер обмена** (Copy to clipboard).

Source: [Yandex 360 Help, "Перенести события в другой сервис" (Move events to another service)](https://yandex.ru/support/yandex-360/customers/calendar/web/ru/export) (in Russian).

### Other calendars

Look in the calendar's sharing or export settings for a private, secret or subscription address in iCal (ICS) format, starting with `https://` or `webcal://`. A link that opens a web page instead of downloading a calendar will not work.

## Settings file

Connected calendars appear in `config.toml` without their address:

```toml
[[calendars]]
id = "work"                         # names the keychain entry calendar:work; set when added
label = "Work"
self_emails = ["you@example.com"]   # your addresses in this calendar: events you declined are ignored
enabled = true                      # false: keep it but stop using it
```

You can edit `label`, `self_emails` and `enabled` here or on the settings page. Add and remove calendars with the commands above (or the settings page), never by hand: a `url` line is refused, because it would put the secret in a plain file.

## When a sync fails

The settings page, `pleed calendar list` and `pleed doctor` (check `calendars`) say which calendar is broken and how to fix it. The last good copy keeps naming calls meanwhile. A calendar that answers with an error, a web page or something that is not a calendar usually means the secret link was reset or the calendar is no longer shared: copy the address again and run `pleed calendar add --id <id>`. A timeout or network error usually passes; `pleed calendar test <id>` tries again now. Feeds over 10 MB and servers that take longer than 20 seconds are refused. Details: [troubleshooting.md](troubleshooting.md#calendars).
