# App change: slides for a History Check

For the session building the Too Many Cars iPhone app. In addition to
`docs/ios-app.md`, and built on the welcome slides in `docs/ios-welcome.md`:
the same screen, buttons, type, colours and movement. Build that first, then
this is a few new things for a slide to hold.

George has seen the site's and wants the app's to be very similar. Match the
site's natively: `garagesystem/templates/cars/_welcome.html` for the layout,
the `.cw-` rules in `garagesystem/static/car.css` for look and movement.

## Where they come from

`GET /cars/<car>/reports/<id>` now has two more fields:

- `slides`: a list, empty for every report but a finished History Check.
- `greet`: true for the report's first 14 days.

Show the slides when a report with `greet` true is opened for the first time
on this phone (keep the ids already shown), over the report. That includes a
report that was still being prepared and has just arrived. Whenever `slides`
isn't empty, put a "See It As Slides" button at the top of the report. The
last slide's button says "Full Report" and closes them.

## What a slide can hold

`key` and `title` are always there. Everything else can be missing. Go by which
fields are there, not by `key`, and skip what the app doesn't know. Draw them in this order:

```json
{"key": "verdict", "title": "The Big Three Are Clear", "tone": "good",
 "checks": [{"label": "Finance owed", "value": "None", "tone": "good"},
            {"label": "Written off", "value": "Never", "tone": "good"},
            {"label": "Mileage", "value": "Not stated", "tone": null}]}
```

- `hello` is drawn as on the welcome slides: picture, plate, title, text.
- `tone` on the slide: a 104 pt ring above the title, 6 pt line, round ends.
  `good` is `#5ee0a0` with a tick, `bad` is `#ff9c8f` with an exclamation
  mark. The ring draws itself in 0.7 s, then the mark in 0.4 s, with a small
  bounce. Success haptic for `good`, warning haptic for `bad`. No `tone`: no ring.
- `text`, `numbers`, `rows`: as before. A number can have a `prefix` ("€")
  that goes before it and doesn't count up.
- `checks`: full-width rows with a thin line between. Icon, label, and the
  value in bold on the right. The icon is a filled tick, a filled exclamation
  mark or, with no tone, an outlined question mark in `#a9d6f0`. **Never draw a tick for a missing tone.**
- `chart`: mileage over time. `x` and `y` run from 0 to 100, `y` upwards. A
  5 pt `#5cc0f5` line with round ends, the same blue at 16% below it, and a
  white-ringed dot at each point. The line draws left to right in 1.3 s, the
  dots appear as it reaches them, then the fill fades in.
- `bar`: who had the car, as one 26 pt bar with 8 pt corners. Each piece has
  `left` and `width` in percent and a `colour`; at least 3 pt wide. They grow
  from their left edge, one after another. Tapping one shows its `label`, `when` and `length`.
- `ticks`: years under a chart or bar, at `left` percent.
- `years`: a 44 pt square with 10 pt corners for each year, wrapped and
  centred, marked '24 and so on. With a `colour`: filled, dark text, popping in one after another
  60 ms apart. With `what` but no `colour` ("Not due"): blue at 28%. With neither: an outline only.
- `legend`: a dot and a name each. No `colour` means an outlined dot.
- `points`: short lines, each in its own box, white at 10%, 12 pt corners.

With Reduce Motion on, show everything finished. VoiceOver reads `checks` as
"Finance owed, None", `years` as "2024, NCT", and a chart as its number and text.

## Checking it

- Open a History Check bought in the last 14 days: they run once, then only from the button.
- One with something wrong: the ring is red and the problem is the title.
- An old History Check: the button, but nothing opens by itself. Any other report: neither.
- Put the app beside the site at phone width and compare each slide, moving and still.
