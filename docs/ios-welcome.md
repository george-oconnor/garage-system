# App change: show what we found when a car is added

For the session building the Too Many Cars iPhone app. Everything here is in
addition to `docs/ios-app.md`. Someone added their car in the app and told us
they got very little back. The site knew a lot more about the car than it was
sending. It now sends all of it, and the app needs to show it.

Three things to build:

1. Welcome slides when a car is added
2. A "What We Found" section on the car's screen
3. No failed reports, anywhere

## 1. Welcome slides

`GET /cars/<id>`, and the answer to `POST /cars`, now have `welcome`: a list
of up to four slides. The words and the order come from the site, so draw what
is sent and add none of your own.

```json
"welcome": [
  {"key": "hello", "title": "Meet Your Defender", "text": "2015 · Land Rover · 90 2.2 TD XS HARD TOP"},
  {"key": "numbers", "title": "Under The Bonnet",
   "numbers": [{"label": "Power", "value": 122, "unit": "bhp"}, {"label": "Engine", "value": 2198, "unit": "cc"},
               {"label": "Weight", "value": 1865, "unit": "kg"}, {"label": "CO₂", "value": 266, "unit": "g/km"}],
   "chips": ["Van", "Diesel", "Manual", "3 doors", "2 seats", "Black"]},
  {"key": "life", "title": "Its Life So Far", "text": "3 owners",
   "steps": [{"date": "2015-01-29", "when": "29 Jan 2015", "what": "First registered in the United Kingdom"},
             {"date": "2018-04-12", "when": "12 Apr 2018", "what": "Came to Ireland"}]},
  {"key": "next", "title": "What's Next",
   "rows": [{"label": "NCT due", "value": "4 Mar 2027"}],
   "todo": [{"key": "mileage", "what": "Current mileage"}, {"key": "tax", "what": "Motor tax renewal"}]}
]
```

Any slide after the first can be missing, and so can any field but `key` and
`title`. Go by which fields are there, not by `key`, so a new slide needs no
new version of the app. Skip a field the app doesn't know.

**When to show them**

- Full screen, straight after a car is added, once its answer arrives.
- Also the first time a car's screen opens on this phone when `welcome` isn't
  empty. That covers a car added while signing up, on the site, or before this
  version of the app. Keep the ids of cars already greeted on the phone.
- One at a time. If a gift (`docs/ios-gifts.md`) is waiting too, show the
  slides first and the gift's sheet after they close.
- `welcome` is empty after 14 days, for a watched car, and when there is too
  little to say. Then show nothing.

**How they must look and move**

George has seen the site's slides and wants the app's to be very similar.
Treat the site's as the finished design and match them, natively, rather than
designing new ones. They are in this repository: the layout is
`garagesystem/templates/cars/_welcome.html`, the look and the animations are
the `.cw-` rules at the end of `garagesystem/static/car.css`, and the counting
and swiping are `garagesystem/static/welcome.js`. The numbers below are from there.

*Every slide*

- Fills the screen. Background: a diagonal gradient from top left to bottom
  right, `#002041`, `#06386a` at 60%, `#0c5a94`. Text white.
- Content centred both ways, 14 pt apart. Close (a white cross) at the top
  right of every slide.
- Titles in Space Grotesk Bold, 28 to 40 pt. It is a free Google font: bundle
  it. Text under a title is 17 pt, `#cfe6f5`. Small labels are 12 pt semibold
  capitals, slightly spaced, `#a9d6f0`.
- Along the bottom: Back on the left (outlined, not on the first slide), dots
  in the middle, Next on the right (filled `#1c91d4`). Corners 10 pt. The
  current dot is white and stretches from 8 to 24 pt wide over 0.3 s; the others are white at 35%.
- Next on the last slide says "Go to my car". Swiping works both ways too, and so does a tap:
  the left third of the slide goes back, the rest goes on, and the last slide stays.

*What's on them*

- `hello`: the car's `picture` in a 16:10 frame with 16 pt corners, then the
  number plate drawn as it is elsewhere in the app, the title, the text. No
  picture: leave the frame out.
- `numbers`: big figures in Space Grotesk Bold, 32 to 44 pt with fixed-width
  digits, the unit small beside each in `#a9d6f0` and the label below. Two
  across on a phone. Then `chips` as pills, white at 12%, wrapped and centred.
- `steps`: a vertical timeline. A 14 pt `#1c91d4` dot with a 4 pt halo of the
  same blue at 30%, joined by a 2 pt line, white at 30%. `what` in bold, `when` under it in `#a9d6f0`.
- `rows`: like the figures, smaller (26 pt).
- `todo`: an outlined button for each, with a plus, wrapped and centred.
  `mileage` closes the slides and opens the mileage form. The others open Add
  Event with the type chosen: `nct` → `NCT`, `tax` → `Tax`, `insurance` →
  `Insurance`, `service` → `Service`.

*How they move*

- Each time a slide appears, its pieces come in one after another: from 36 pt
  to the right, fading in, 0.55 s each, starting 0.08 s in and 0.09 s apart,
  curve `cubic-bezier(0.2, 0.8, 0.2, 1)`. Going back, they come from the left.
- The picture instead grows from 85% to full size while fading in, 0.8 s.
- Figures count up from 0 in 1.1 s, fast then slowing (ease-out cubic). A light
  haptic as they land.
- The timeline's lines draw downwards, 0.4 s each, following their dots.
- With Reduce Motion on, no movement and no counting: the finished slide.
- VoiceOver reads the final figure, never the ones on the way up.

## 2. "What We Found" on the car's screen

`found` is everything the register said, in groups:

```json
"found": [{"group": "Its History", "facts": [{"label": "First registered", "value": "29 Jan 2015"},
                                              {"label": "Owners", "value": "3"}]},
          {"group": "Engine", "facts": [{"label": "Power", "value": "122 bhp / 91 kW"}]}]
```

- Draw the groups, labels and values as they come, in order. Values can be long: let them wrap.
- While `welcome` isn't empty, put the section at the top of the car's screen,
  above what is due, with a button to see the slides again. After that, put it
  lower down with the car's other details. `found` doesn't run out.
- Empty means nothing is known: leave the section out.

## 3. Failed reports

The site no longer lists a report that failed in `/shop` (`kept`). If the app
draws a "Failed" row anywhere, take it out. One thing stays: someone who opens
a report still being prepared and finds it has failed gets its `notice`, which
says so and says if they were refunded. Show that once, then return to the car.

## Checking it

- Add a car: the slides run straight away, and don't come back on their own.
- Open a car added in the last 14 days on a phone that hasn't greeted it: they run once.
- Put the app beside the site's slides (add a car on the site at phone width) and compare each one, moving and still.
- Turn on Reduce Motion and VoiceOver and go through them again.
- Open a car added long ago: no slides, and "What We Found" further down.
