# Copy Vigilo events to Google Calendar

This automation copies the Vigilo events to another calendar, here a Google Calendar, every 30 minutes. Replace `calendar.vigilo_testbarn` and `calendar.family` with your own entities.

`calendar.get_events` returns summary, start, end, description and location, but not the event UID. So the automation skips an event when the other calendar already has one with the same summary and start time.

```yaml
alias: Vigilo to Google Calendar
triggers:
  - trigger: time_pattern
    minutes: "/30"
actions:
  - action: calendar.get_events
    target:
      entity_id: calendar.vigilo_testbarn
    data:
      duration:
        days: 90
    response_variable: vigilo
  - action: calendar.get_events
    target:
      entity_id: calendar.family
    data:
      start_date_time: "{{ now() - timedelta(days=1) }}"
      duration:
        days: 91
    response_variable: google
  - variables:
      copied: >-
        {% set ns = namespace(keys=[]) %}
        {% for e in google['calendar.family'].events %}
          {% set ns.keys = ns.keys + [e.summary ~ '|' ~ as_timestamp(e.start)] %}
        {% endfor %}
        {{ ns.keys }}
  - repeat:
      for_each: "{{ vigilo['calendar.vigilo_testbarn'].events }}"
      sequence:
        - condition: template
          value_template: >-
            {{ (repeat.item.summary ~ '|' ~ as_timestamp(repeat.item.start)) not in copied }}
        - action: google.create_event
          target:
            entity_id: calendar.family
          data:
            summary: "{{ repeat.item.summary }}"
            start_date_time: "{{ repeat.item.start }}"
            end_date_time: "{{ repeat.item.end }}"
            location: "{{ repeat.item.location | default('', true) }}"
            description: "{{ repeat.item.description | default('', true) }}"
mode: single
```

A meeting that moves to another time shows up as a new event. Delete the old one by hand.

