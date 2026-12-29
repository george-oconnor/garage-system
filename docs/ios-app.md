# Too Many Cars for iPhone: the brief

This is everything a session needs to build the iPhone app. The website
(this repository, live at https://toomanycars.ie) is finished and stays the
source of truth; the app is a companion that talks to it over the JSON
interface described below.

Where this brief and the code disagree, the code wins: the interface lives in
`garagesystem/api/` and its tests in `tests/test_api.py`.

## Starting with a plate

Someone with no account starts in the app the way they do on the front page:
with their car's registration. The app's own screens do it, over five calls
that answer without a key. They keep the pages' limits and the same robot
check, and are tested in `tests/test_visitor_lookup.py`.

`GET /api/v1/start` says what can be offered:

```json
{"sign_up": true, "lookup": true, "robot_check": "https://toomanycars.ie/api/v1/robot-check",
 "reports": [{"key": "history_check", "name": "History Check", "about": "...", "price": 19.99},
             {"key": "valuation", "name": "Valuation", "about": "...", "price": 4.99}]}
```

`sign_up` false means no new accounts just now; `lookup` false means an
account can be made but a plate can't be looked up first. `robot_check` is
null when the site asks for no robot check. `reports` is what someone with
no account can buy for a car they have looked up, and is empty when nothing
is being sold (see "A report before an account" below).

**The robot check.** `robot_check` is a page that holds the site's robot
check and nothing else. Load it in a `WKWebView` with a script message
handler named `robot`, kept out of sight but always in the window at a real
size (all but transparent will do): a web view that is in no window, or has
no size, is out of sight to iOS, which slows its timers until the check
never finishes. The page posts `{"token": "..."}`
when it has an answer, `{"token": null}` when that answer has expired, and
`{"asking": true}` / `{"asking": false}` around the times it wants a
tap. The app shows the box only when it is asking and someone is waiting on
the answer: an answer is fetched ahead of time, and a box nobody has a use
for yet is left out of sight (one not tapped in time starts afresh by
itself). The box is as wide as the web view. Send the latest token as
`robot` with each call below. A token is good for one call: afterwards run
`again()` in the page for a fresh one. A missing or refused token is answered
with 403 `robot`.

A message may also carry `error`: the check's own code for what last went
wrong (Cloudflare's client-side error codes, or `timeout`, `unsupported`,
`no answer`), for the app to show beside its own words. The page looks after
itself: a check that has given no answer in twelve seconds, and isn't
waiting for a tap, is thrown away and started afresh. Keep the web view's
cookies and storage between launches (`WKWebsiteDataStore.default()`):
Cloudflare asks for that, and a check that starts from nothing every time
fails more.

Nothing crashes when the check fails, so the site says it out loud, as a
warning in its log and in Sentry: an answer it turned down, with
Cloudflare's reason, and whatever the page reports to
`POST /api/v1/robot-check/trouble` (that it gave no answer, or can't run).
The page makes that call itself; the app has nothing to do.

`POST /api/v1/lookup` with `{"registration": "201D12345", "robot": "..."}`
answers with as much of the car as a visitor is shown:

```json
{"car": {"registration": "201D12345", "found": true, "name": "2020 Skoda Octavia",
         "year": 2020, "county": "Dublin", "picture": "https://...",
         "facts": [{"label": "Colour", "value": "Grey"}, {"label": "NCT due", "value": "March 2031"}]}}
```

`stock_picture` is true when the picture is a stock photo of the model
rather than anything of this car. Put a small "Wrong car?" on such a
picture: `POST /api/v1/lookup/picture/wrong` with `{"registration":
"201D12345", "picture": "<the link shown>"}` notes it and answers
`{"picture": "https://..." or null, "stock_picture": false}`, the picture to
show instead. 404 `not_found` if the link isn't a stock photo on show, 429
when one phone asks too often.

`found` is false, with no facts, when there was nothing to show (no such
car, or the day's look-ups are used up); `year` and `county` are still read
from the plate where they can be. Show the facts in the order given. 400
`invalid` (field `registration`) for something that isn't a plate, 403
`closed` when look-ups are off, 429 when one phone asks too often.

**A report before an account.** Someone who looked a car up doesn't have
to make an account to get a report on it: they pay first and make the
account to read it, as on the website (`shop.check`, `shop.valuation`).
`POST /api/v1/lookup/order` with `{"registration": "201D12345", "report":
"history_check", "purchase_token": "..."}` answers `{"url": "...",
"expires_in": 60}`: an address to open at once in the app's browser, which
lands on that report's order page for that car. `report` is a `key` from
`reports` in `/start`; anything else is a 404. The car must have been looked
up a moment ago (404 with `field` `registration` otherwise): nothing is
looked up here, so no robot check is asked for. The link signs nobody in.
What is bought in that browser is the app's sale, reported to Apple against
`purchase_token`, so the selling rules below apply in full: show Apple's
notice first, and offer nothing where the app may not sell. The site's own
page then has them make an account, or log in to one, to read the report;
after that they sign in to the app and find it under Reports. Tested in
`tests/test_checks.py`.

`POST /api/v1/register` with `first_name`, `last_name`, `email`, `password`
(8 to 72 characters), `accept_terms` true, `robot`, and `registration` when a
car was just looked up. With a car, ask for its current mileage too and send
it as `mileage` and `unit` (`km` or `miles`): ask as if an answer is
expected, without calling it optional, but let it be left empty. It answers 201 `{"email": "..."}` and sends the
confirmation email; a car that was found goes into the new garage. The answer
is the same when the address already has an account (its owner is told by
email), so show "check your email" either way. Nothing is signed in: the
account has to be confirmed first. 400 `invalid` names the `field` at fault;
403 `closed` when sign-up is off.

**Back to the app.** A confirmation link asked for from the app (by
`/register`, or by `/login` on an unconfirmed account) ends on a page that
opens `toomanycars://signin`, with an "Open the App" button for when the
phone doesn't go by itself. The app registers the `toomanycars` scheme and
shows its sign-in screen for that address. The address carries nothing about
the person; the app remembers which email it signed up with.

**An older site.** A site without these calls answers 404. The app then
hands the plate to the front page instead, by opening
`https://toomanycars.ie/#plate=201D12345` in the in-app browser (letters and
digits only; the page fills its plate box from what follows the `#` and
sends it), and shows the sign-in screen when the browser closes.

## Decisions already made

- A native app in Swift and SwiftUI, in its own repository, built on a Mac.
- iPhone only for the first version. EU App Store storefronts only (see Selling).
- People sign in with the email and password they use on the site. There is
  no sign-up in the app for the first version: "Create an account" opens
  https://toomanycars.ie/register in the browser. Someone new starts with
  their plate instead (see Starting with a plate).
- Things are sold in the app through the site's own Stripe checkout, not
  Apple In-App Purchase (see Selling). This fixes the minimum iOS version, so
  read that section before setting the deployment target.

## What the site is

A service for keeping track of your cars: service history, mileage, fuel,
what is due (NCT or commercial test, motor tax, insurance, the next service,
a schedule of your own), documents, a whiteboard of jobs, and paid reports
about a car (history check, valuation, dealer service history and others).

Plans: One Car (free, one car), A Few (five cars) and Too Many (no limit,
shared garages). A garage belongs to one person and can have members.

## The first version

1. **Sign in.** Email and password. Keep the key in the Keychain.
2. **Garage.** The cars, each with its picture, registration and the most
   pressing thing due. A "Needs attention" list across all cars on top.
3. **A car.** Everything tracked for it with dates and distances left,
   recent events, mileage and fuel logs, fuel economy, its documents.
4. **Log something in a few taps.** A mileage reading, a fill-up, or a job
   (with photos of the receipt from the camera or the library).
5. **Notifications.** Ask for permission after the first sign-in, register
   the token with the site. The site sends the reminders.
6. **Reports and plans.** A list of what can be bought, opening the site's
   own pages inside the app (see Selling).
7. **Account.** Name and email, the plan, sign out, and "Delete account"
   (Apple requires this in the app). Deleting asks for the password again.

Later, not now: adding a car in the app, scanning a plate or VIN with the
camera, scanning an NCT certificate, a home-screen widget.
Until then "Add a car" opens the site's page for it inside the app.

Tone: the site is plain and uncluttered. Short labels, no explanatory
filler, title-case headings, no onboarding carousel.

## The interface

Base address: `https://toomanycars.ie/api/v1`. Always this exact host (no
`www`). Everything is JSON unless a file is being sent or fetched.

- Dates are `YYYY-MM-DD`; times are UTC, `2026-12-25T09:30:00Z`.
- Distances are kilometres. Money is euro, as a decimal number.
- Send `Authorization: Bearer <key>` on everything except `/status` and `/login`.
- A failure is `{"error": {"code": "...", "message": "...", "field": "..."}}`
  with a matching status. `message` is written for the person and can be
  shown as it is. `field` is there when one input was at fault.
- `401` with code `signed_out` means the key no longer works (signed out
  from the site, password changed, account deleted): drop it and show sign-in.
- Answers are private: don't cache them anywhere shared. Pictures of cars
  may be cached on the phone.

| Status | Codes |
|---|---|
| 400 | `missing`, `invalid` |
| 401 | `wrong_login`, `signed_out` |
| 403 | `unconfirmed`, `wrong_password`, `not_allowed` |
| 404 | `not_found` (also for anything that belongs to another garage) |
| 409 | `linked`, `cannot_delete` |
| 413 | `too_big`, `storage_full` |
| 429 | `slow_down` |
| 503 | `try_again` |

### Signing in

`GET /status` → `{"name": "Too Many Cars", "api": 1}`. No key needed.

`POST /login`

```json
{"email": "a@b.ie", "password": "...", "device_name": "iPhone", "device_model": "iPhone17,1", "app_version": "1.0"}
```

→ `201 {"key": "tmc_...", "device": {...}, "user": {...}, "garage": {...}}`

The key is shown this once. `403 unconfirmed` means the address hasn't been
confirmed yet; the site has just sent the link again. Ten tries a minute.

`POST /logout` → `204`. The key stops working.

The site serves `/.well-known/apple-app-site-association` naming the app
(`R24JGBG8AK.com.georgeoc.toomanycars`) under `webcredentials`. With
`webcredentials:toomanycars.ie` in the app's Associated Domains, iOS treats
the two as one account: a password saved for the site is offered above the
keyboard in the app, one typed into the app is saved under the site's name,
and sign-up can be offered a strong password. Mark the fields `.username`,
`.password` and `.newPassword`.

`GET /me` → `{"user": {...}, "garage": {...}, "device": {...}}`

```json
"user":   {"id": 1, "first_name": "Sam", "last_name": "Byrne", "email": "a@b.ie",
           "units": {"distance": "km", "economy": "l_per_100km"}, "reminder_emails": true,
           "notifications": {"push": {"reminders": true, "reports": true, "gifts": true}, "email": {"reminders": true, "reports": true}}}
"garage": {"id": 1, "name": "Sam's garage", "role": "owner", "cars": 2,
           "plan": {"key": "few", "name": "A Few", "cars": 5, "renews": "2027-01-25T00:00:00Z", "ending": false}}
"device": {"id": 3, "name": "iPhone", "model": "iPhone17,1", "app_version": "1.0", "notifications": true,
           "signed_in": "...", "last_seen": "...", "this_phone": true}
```

`plan.cars` is how many cars the plan allows; `null` is no limit.

`units` is how this person wants to be shown distances (`km` or `miles`) and
fuel economy (`l_per_100km` or `mpg`, imperial gallons); see `PUT /account/units`.

### This phone

`PUT /device` with any of `push_token` (hex string from APNs; empty to stop
notifications), `sandbox` (true for a build run from Xcode, false for
TestFlight and the App Store), `device_name`, `app_version` → `{"device": {...}}`.
Send it at every launch once notifications are allowed: tokens change.

`GET /devices` → `{"devices": [...]}`. `DELETE /devices/<id>` → `204` signs
another phone out.

### The garage

`GET /garage` → the first screen in one call:

```json
{"garage": {...},
 "cars": [{"id": 7, "registration": "201D12345", "make": "Skoda", "model": "Octavia", "variant": null,
           "year": 2020, "colour": "Grey", "fuel_type": "Diesel", "transmission": "Manual",
           "engine_size": "2.0", "mileage": 81234, "picture": "https://...", "own_picture": false,
           "watching": false, "changed": "2026-12-20T10:00:00Z",
           "due": [{"key": "tax:7|2026-01-31", "kind": "tax", "title": "Motor tax due", "car_id": 7,
                    "stage": "soon", "due_date": "2026-01-31", "days_left": 37,
                    "due_mileage": null, "km_left": null, "first": "date", "notes": null}]}],
 "attention": [ ...the same shape as "due", only what is overdue or due soon, most pressing first... ],
 "gifts": [{"id": 3, "key": "history_check", "name": "History Check", "about": "...", "given": "2026-12-25",
            "cars": [{"car_id": 7, "needs": null, "path": "/cars/7/reports/order/history_check"}]}],
 "garages": [{"id": 1, "name": "Sam's garage", "here": true}],
 "can": ["account", "board", "cars", "events", "lines", "orders", "papers", "people", "plan", "plan-free", "reports", "watching"]}
```

- `garages` are the ones this person can work in, their own first; `here` is the
  one they are in. Offer a switch only when there is more than one.

- `gifts` are free reports George has given this person and they haven't used:
  see **Gifts** below. Usually empty.

- `can` names what the interface has calls for beyond the first version:
  `cars` (adding, changing and deleting a car), `events` (changing and
  deleting an event), `reports` (reading a report), `board` (the whiteboard).
  Anything not named is
  still done on the site's own page.

- `due` is everything tracked for the car, most pressing first. `stage` is
  `overdue`, `soon` or `later`. `kind` is `service`, `nct`, `tax`,
  `insurance` or `schedule`. Something can be due by date, by distance, or both.
  `first` is which of those is likely to come first at the rate the car is
  driven, `date` or `distance` (null when it is due by neither): show that one
  where there is only room for one. `due_date` and `days_left` are already the
  earlier of the two, so with `distance` they are when the car should reach it.
  A test with no date on record is `later` with no `due_date`: show its title
  ("CVRT: none on record") and `notes`, and never call it overdue.
- `attention` leaves out anything the person has dismissed on the site.
- `picture` may be a link to the site (send the key to fetch it) or to
  somewhere else (don't send the key). It can be `null`. A picture from
  elsewhere can stop working after a few days, so don't keep it forever.
- `stock_picture` is true when the picture is a stock photo of the model,
  on loan for a few days. Put a small "Wrong car?" on such a picture:
  `POST /cars/<id>/picture/wrong` takes it off the car at once, notes it,
  and answers `{"car": {...}}` with the picture to show instead (maybe `null`).
- `watching` cars are ones the person is thinking of buying: show them
  apart, with nothing due.
- `locked` cars are more than the garage's plan covers (**Locked cars** below).
  Their `mileage` is `null` and nothing is due.

`GET /cars/<id>` → `{"car": {...}}`: the same, plus `vin`, `notes`, `bought`,
`paid`, `bought_mileage`, `events` (newest first, up to 100; `events_in_all` is the real count),
`mileage_log`, `fuel_log`, `fuel`, `spent_on_upkeep`, `schedule`, `documents`,
`found` and `welcome` (below).

```json
"events":      [{"id": 31, "car_id": 7, "title": "Front brake pads", "type": "Repair", "date": "2026-11-02",
                 "mileage": 90100, "cost": 189.5, "done_by": "garage", "garage_name": "Main Street Motors",
                 "notes": null, "expires": null, "result": null, "next_due": null, "schedule": [],
                 "files": [{"kind": "receipt", "title": "Receipt", "pdf": true, "url": "https://.../files/receipt"}],
                 "covers": ["Brake fluid"], "garage_address": null, "invoice_number": "INV-204", "commercial": false,
                 "cards": ["Fix the brakes"], "takes_lines": false,
                 "lines": [{"id": 4, "description": "Alternator", "kind": "Parts", "part_number": "YLE500400",
                            "quantity": 1, "unit_cost": 180, "shipping": 9.5, "total": 189.5, "from_shelf": false}]}]
"mileage_log": [{"id": 12, "date": "2026-11-02", "mileage": 90100, "notes": null, "from": "event"}]
"fuel_log":    [{"id": 5, "date": "2026-12-01", "mileage": 91000, "litres": 41.2, "cost": 68.5,
                 "full_tank": true, "station": "Circle K", "notes": null, "l_per_100km": 5.4}]
"fuel":        {"average_l_per_100km": 5.6, "last_l_per_100km": 5.4, "spent": 812.4, "fills": 14}
"schedule":    [{"id": 2, "name": "Timing belt", "every_km": 100000, "every_months": 60, "is_service": false}]
"documents":   [{"kind": "receipt", "title": "Receipt", "pdf": true, "url": "...", "event_id": 31,
                 "event_title": "Front brake pads", "date": "2026-11-02"}]
```

`from` on a reading is `reading`, `event`, `fuel` or `purchase`: only a plain
`reading` can be deleted on its own. A file's `url` needs the key. File kinds
are `receipt`, `test_report` and `certificate`; all but some certificates are PDFs.

`found` is everything the register said about the car, in groups to draw as
they come: `[{"group": "Its History", "facts": [{"label": "Owners", "value": "3"}]}]`.
Empty when nothing is known. `welcome` is the slides that greet a car just
added, empty after 14 days, for a car being watched, and when there is too
little to say; `docs/ios-welcome.md` has what is in them and how to show them.
Adding a car (`POST /cars`) answers with both.

#### The people in the garage

Where `can` lists `people`. `GET /garage/people` →

```json
{"garage": {...},
 "people": [{"id": 1, "name": "Sam Byrne", "role": "owner", "you": true}],
 "invites": [{"id": 4, "email": "a@b.ie", "sent": "2026-12-28"}],
 "can_invite": true,
 "garages": [{"id": 1, "name": "Sam's garage", "here": true}]}
```

Each of these answers with the same thing as it then stands:

- `PUT /garage` `{"name": "..."}` renames it.
- `POST /garage/invites` `{"email": "..."}` emails an invitation, `201`. `403 plan`
  when the plan doesn't include sharing; `409 not_invited` with the reason.
- `DELETE /garage/invites/<id>` cancels one, `DELETE /garage/people/<id>` removes someone.
- `POST /garage/leave` for someone who isn't the owner; they are back in their own garage.
- `POST /garage/switch` `{"id": 1}` works in another of `garages`. Everything held
  on the phone belongs to the garage it was read in, so drop it and read again.

Renaming, inviting, cancelling and removing are the owner's: `403 not_allowed` for anyone else.
`invites` is empty for them. An invitation is accepted on the site, from its email.

#### The garage's plan

Where `can` lists `plan`. All of it is the owner's: `403 not_allowed` for anyone else. `GET /membership` →

```json
{"garage": {...}, "member": true, "interval": "year", "late": false, "credit": 17.0,
 "plans": [{"key": "few", "name": "A Few", "month": 3.99, "year": 35.0, "cars": 5, "current": true,
            "includes": ["Up to five cars"], "loses": ["Mary Murphy won't be able to open your garage."]}]}
```

`plans` includes the free one, which has a call of its own (`/membership/free`). `credit` is what comes off the next
bills, null when there is none. `late` is a renewal the bank refused: only the card can be changed.
Somebody who isn't a `member` joins on the site's pricing page (`plans_path`), with Apple's notice first.

- `POST /membership/quote` `{"plan": "many", "interval": "year"}` changes nothing and says what it would come to:
  `{"plan", "name", "interval", "price": 69.0, "charge": 17.0, "credit": 0, "renews": "...", "card": "Visa ending 4242",
  "loses": [], "ticket": "...", "path": "/membership/switch/many/year"}`. `charge` is taken from the card at once;
  `credit` is what is then left for later bills. Good for 15 minutes.
- `POST /membership/switch` `{"ticket": "...", "purchase_token": "..."}` makes that change at that price. `409 no_change`
  when it can't be, with the reason: ask for a new quote. `402 card` when the bank refused: nothing has changed, and
  `path` opens the same change on Stripe's page, where the bank can ask for approval or another card be used.
  Show Apple's notice before a switch with a `charge`.
- `POST /membership/cancel` ends it when what is paid for runs out; `POST /membership/keep` takes that back.
- `POST /membership/free` (`plan-free` in `can`) goes down to the free plan. For a `member` it is the same as
  cancelling. A plan that was given ends there and then, and only paying brings it back: say so first.
- `/membership/card`, through `/web-link`, is where the card is changed.
- `path` and `/membership/card` are Stripe's own pages. Opening one from the app notes it on the subscription, so a
  dearer plan agreed there within two hours counts as sold in the app, whether the person comes back or only
  Stripe's webhook says so.

Switching, cancelling and keeping answer as `GET /membership` does.

#### Locked cars

When a plan ends or is changed for a smaller one, as many cars as it covers stay open and the rest are `locked`.
Nothing is deleted. `GET /cars/<id>` says what is held without sending it, and has four more fields:

```json
{"car": {"id": 8, "locked": true, "mileage": null, "events": [], "...": "...",
         "locked_why": "One Car covers one car, so this one is locked.",
         "hidden": [{"name": "Details", "held": null}, {"name": "Service History", "held": "12 events"}],
         "instead_of": [7]}}
```

Show each `hidden` row with a lock in place of the detail. Anything else about the car answers `403 car_locked`,
except deleting it, its picture, and ordering and reading reports. Its jobs and events leave `/board` and `/events`.

`POST /cars/<id>/open` `{"instead_of": 7}` → `{"car": {...}}`: opens it and locks car 7 in its place. Only the owner can.
`instead_of` lists the cars that can make way. A car opened like this stays: each place is chosen once until the plan
next changes. Once there is nothing left to choose `instead_of` is empty, and opening one is `409 chosen_already`.

#### Adding and changing a car

`POST /cars/lookup` `{"registration": "201-D-12345"}` → what the register
holds, to start a new car from. It comes off the person's look-up allowance,
as the site's Add Car page does, and takes a VIN in place of a plate.

```json
{"found": true, "said": null, "lookups_left": 4,
 "car": {"registration": "201-D-12345", "make": "Skoda", "model": "Octavia", "variant": "1.6 TDI AMBITION",
         "year": 2020, "colour": "Grey", "fuel_type": "Diesel", "engine_size": "1.6",
         "transmission": "Manual", "vin": "TMBAG7NE0L0000001"}}
```

`found` false is a plate to fill in by hand: `said` says why, and `car` still
carries the plate and the year read from it. `lookups_left` is `null` when
there is no limit. Once the plan's look-ups are used up, `more_lookups` says
what the next plan gives ("A Few comes with 10 every 30 days."): show it with
a button to the plans. It is `null` otherwise.

`POST /cars` → `201 {"car": {...}}`, the car in full.
`PUT /cars/<id>` → `{"car": {...}}`. `DELETE /cars/<id>` → `204`: the car and
everything logged against it.

| Field | |
|---|---|
| `registration`, `make`, `model` | needed |
| `variant`, `year`, `colour`, `vin`, `engine_size`, `notes` | |
| `fuel_type` | `Petrol`, `Diesel`, `Electric`, `Hybrid Petrol`, `Hybrid Diesel`, `Other` |
| `transmission` | `Manual`, `Automatic`, `Semi-Automatic`, `Other` |
| `mileage`, `unit` | what it reads today. Adding: ask for it first, without calling it optional, but let it be left empty; kept as its first reading. Changing: left out, the car's reading stays as it is. |
| `bought`, `paid`, `bought_mileage` | the day, the price in euro and the reading when it was bought |

`PUT` replaces the car's details, so send every field: one left out is
cleared. A plate another car in the garage has is `409 taken`. With no room
left on the plan, `POST /cars/lookup` and `POST /cars` answer `403 plan` with
a message to show ("One Car covers one car. A Few is the next step up."):
offer the plans. The site finds the car's picture itself.

**Watching a car.** `can` in `/garage` lists `watching` when the site has these.

`POST /cars/watch` `{"registration": "201D12345"}` → `201 {"car": {...}}`: a car
just looked up through `/shop/plate` is kept with `watching` true, free. It
takes none of the plan's room. One already in the garage is answered as it is,
with `200`; one not looked up lately is `404`: look it up again.

`POST /cars/<id>/bought` → `{"car": {...}}`: a watched car is now theirs, and
gets a service schedule like any other. `403 plan` when the plan has no room.

#### The reports a car holds

`/shop` lists them (`kept`), each with a `path` of `/cars/<car>/reports/<id>`.

`GET /cars/<car>/reports/<id>` → `{"report": {...}}`: the report laid out as
blocks to draw, so the app needs to know nothing about any one kind of report.
Everything in it is text ready to show.

```json
{"id": 12, "car_id": 7, "key": "valuation", "name": "Valuation", "date": "2026-12-01", "mileage": 80000,
 "status": "ready", "notice": null, "lead": null,
 "blocks": [{"kind": "tiles", "title": "Average of Brego and Cartell",
             "rows": [{"title": "To buy from a dealer", "value": "€21,900*"}]},
            {"kind": "compare", "sets": [{"title": "To buy from a dealer",
             "average": {"title": "Average", "value": "€21,900", "at": 76.8},
             "points": [{"title": "Brego", "value": "€22,767", "at": 86}, {"title": "Cartell", "value": "€21,000", "at": 67.2}]}]}],
 "action": null, "link": null, "footnote": "* A guide based on market data from Brego and Cartell, not an offer or guaranteed valuation."}
```

- A finished History Check also has `slides`, and `greet` true for its first 14
  days; `docs/ios-check-slides.md` has what is in them and how to show them.
- `status` is `ready`, `pending`, `failed` or `expired`. Anything but `ready`
  has no blocks: show `notice` (`{"text", "tone"}`). Asking for a `pending`
  report checks on it, and refunds it if it has failed, as opening its page does.
  A History Check is also finished in the background, and a notification says so.
- A block is `{"kind", "title", "note", "rows", ...}`. `open` false means it
  starts folded away, except a `Timeline`, which opens as a page of its own. `strip`, on a `rows` block, is a square for each year
  (`{"label", "tone"}`).

| `kind` | |
|---|---|
| `tiles` | a few headline figures: rows of `title`, `value`, `detail`, `tone` |
| `facts` | label and value pairs: rows of `title`, `value`, `tone`, `note` |
| `rows` | a list: rows of `title`, `detail`, `value`, `when`, `pill`, `tone`, `colour`, `group`, `note`, `link`, and `lists` (`[{"title", "items": [...]}]`, folded away) |
| `notes` | things to read: rows of `title`, `detail` |
| `compare` | two valuers side by side: `sets`, one for each price, of `{"title", "average", "points": [{"title", "value", "at"}]}`. `at` is 0 to 100 along a line both sets share; `average` is shaped like a point, or null when the two can't be averaged |
| `figures` | no longer sent: how a valuation came before `compare` |
| `chart` | mileage over the car's life: `line` of `{"date", "km", "source"}` and `marks` of `{"title", "colour", "points": [{"date", "km", "what", "detail"}]}` |
| `table` | the provider's own tables: `tables` of `{"title", "columns", "groups": [{"title", "rows", "flags"}]}` |
| `text` | a sentence, in `note` |

- A `tone` is `good`, `bad` or `warn`; a `colour` is a hex colour. Rows that
  share a `group` sit under it as a heading. A key that has nothing to say is
  left out of a row.
- `action` (`{"label", "about"}`) is on a schedule or a dealer history:
  `POST /cars/<car>/reports/<id>/use` adds its items to the car's schedule,
  or its visits to the car's events → `{"said": "...", "car": {...}}`.
- `link` (`{"label", "url"}`) is the provider's own copy, to open in a browser.

`GET /events` → `{"events": [{...}], "in_all": 240}`: every car's events as
one list, newest first, each in the same shape as a car's `events` (its
`car_id` says whose it is). `?limit=` (100 by default, at most 300) and
`?offset=` page through it; `in_all` is the real count.

### Logging

Every one of these answers with what was made and the car as it now stands
(`"car": {...}`, the short shape), so the screen can update without another call.

`POST /cars/<id>/mileage` `{"mileage": 91000, "unit": "km", "date": "2026-12-25", "notes": "..."}`
→ `201 {"reading": {...}, "car": {...}}`. `unit` is `km` (default) or `miles`;
`date` defaults to today and can't be in the future.

`DELETE /cars/<id>/mileage/<log_id>` → `204`, or `409 linked` when the
reading came from an event or a fill-up.

`POST /cars/<id>/fuel` `{"litres": 41.2, "cost": 68.5, "mileage": 91000, "unit": "km", "full_tank": true, "station": "...", "date": "...", "notes": "..."}`
→ `201 {"fill": {...}, "car": {...}}`. Only `litres` is needed. For an
electric car `litres` holds kWh.

`DELETE /cars/<id>/fuel/<fuel_id>` → `204`.

`POST /cars/<id>/events` → `201 {"event": {...}, "car": {...}}`

| Field | |
|---|---|
| `title` | needed |
| `type` | `Service`, `Repair`, `Maintenance` (default), `NCT`, `Tax`, `Insurance`, `Inspection`, `Modification`, `Purchase`, `Other` |
| `date` | default today |
| `mileage`, `unit` | optional |
| `cost` | euro |
| `done_by` | `me` (default) or `garage` |
| `garage_name` | implies `garage` |
| `notes` | |
| `expires` | for `Tax` and `Insurance`: when the cover runs out. This is what sets the next due date. |
| `result`, `next_due` | for `NCT`: `Pass` or `Fail`, and the date on the certificate |
| `schedule` | ids from the car's `schedule` that this job covers |
| `receipt` | files; see below |

Send JSON when there is no receipt. With a receipt, send
`multipart/form-data` with the same fields as text parts and the receipt as
one or more parts named `receipt`: either one PDF, or up to six photos (JPEG,
PNG or WebP), which the site keeps as one PDF. **The whole request must be
under 5 MB**, so shrink photos first: 2000 px on the long edge and JPEG
quality around 0.7 is plenty. A `Service` event counts towards the car's
service automatically.

`PUT /events/<id>/receipt` (multipart, `receipt` parts) adds or replaces the
receipt of an event already logged.

`lines` on an event are the parts and work it lists, `covers` the names of the
schedule's lines it covers, `cards` the whiteboard cards it finished, and
`commercial` is true for a CVRT. Where `takes_lines` is true (and `can` has
`lines`), `POST /events/<id>/lines` adds one: `description`, `kind` (`Parts`,
`Labour`, `Consumables` or `Other`), `part_number`, `quantity`, `unit_cost`,
`shipping`, and `shelf_id` to take it off the shelf, which fills in whatever is
left out; `400 not_enough` when the shelf hasn't that many. `DELETE
/events/<id>/lines/<id>` removes one, and what came from the shelf goes back.
Both answer `{"event": {...}, "car": {...}}`. An event also takes
`garage_address` and `invoice_number`.

`PUT /events/<id>/files/<kind>` (multipart, `file` parts: one PDF, or up to six
photos), where `kind` is `certificate` or `test_report`, adds or replaces that
paper on a test → `{"event": {...}, "car": {...}, "said": ["Added 2 readings
from it to the mileage history: ..."]}`. The odometer readings printed on it are
logged; `said` is what to tell the owner about that. Only a passed test takes a
`certificate`. `DELETE` on the same address → `{"event": {...}, "car": {...}}`
removes the paper; readings logged from it stay. `can` has `papers` where the
site takes these.

`PUT /cars/<id>/picture` (multipart, one part named `photo`) sets the car's
own photo → `{"car": {...}}`.

`PUT /events/<id>` → `{"event": {...}, "car": {...}}` takes the fields
`POST /cars/<id>/events` does, apart from the receipt, and replaces what the
event says: send every field (a `date` left out is kept). Its receipt stays,
and doesn't say who did the job: only `done_by` does. A cost itemised on the site is left
as it is. `DELETE /events/<id>` → `204`: the event, the reading it made, and
the files kept with it.

### The shelf

The parts kept in stock: oil, filters, bulbs. It belongs to the garage, so
everyone in the garage sees the same shelf.

`GET /shelf` →

```json
{"items": [{"id": 4, "name": "5W-30", "category": "Oil", "part_number": "229.51", "quantity": 4.5,
            "unit": "L", "cost_each": 10.0, "restock_at": 2.0, "low": false, "location": "Top shelf",
            "fits": "Octavia", "notes": null, "restocked": "2026-12-25T09:30:00Z"}],
 "categories": ["Oil", "Filters", "Bulbs", "Fluids", "Brakes", "Wipers", "Fixings", "Other"],
 "units": ["pcs", "L", "ml", "kg", "set", "pair"],
 "worth": 45.0}
```

`items` come in the order to show them: by category in the order of
`categories`, then by name. `low` is true when `quantity` is at or under
`restock_at`; the site puts a card on the whiteboard for it. `worth` is what
the shelf cost, in euro. Offer `categories` and `units` as the choices rather
than a list of your own.

`POST /shelf` → `201 {"item": {...}}` and `PUT /shelf/<id>` → `{"item": {...}}`
take the same fields. `PUT` replaces all of them, so send the whole item.

| Field | |
|---|---|
| `name` | needed |
| `quantity` | needed; `0` is fine |
| `category` | one of `categories`; default `Other` |
| `unit` | one of `units`; default `pcs` |
| `cost_each` | euro |
| `restock_at` | at or under this it is `low` |
| `part_number`, `location`, `fits`, `notes` | |

`POST /shelf/<id>/adjust` `{"by": 1}` → `{"item": {...}}`. Adds to the
quantity, or takes from it with a negative number; it never goes below `0`.

`GET /shelf/<id>` → `{"item": {...}, "used": [{"event_id": 12, "car_id": 7, "title": "Oil change", "date": "2026-11-02", "car": "Skoda Octavia", "quantity": 1.0}]}`:
the last twenty jobs that took some of it.

`DELETE /shelf/<id>` → `204`. Jobs that used it keep their line.

Taking something from the shelf while logging a job isn't in the interface
yet: that is still done on the event's page on the site.

### The whiteboard

The garage's list of jobs, for its cars and for the garage itself. Reminders
for what is due add themselves. `can` has `board` where the site has these.

`GET /board` →

```json
{"jobs": [{"id": 12, "car_id": 7, "title": "Rear wiper", "notes": null, "status": "parts", "priority": "high",
           "due_date": "2027-01-10", "due_mileage": null, "urgency": "soon", "reminder": null, "done": null,
           "event_id": null, "schedule_id": null, "log_as": "Maintenance",
           "parts": [{"id": 3, "description": "Wiper blade", "part_number": "A950S", "quantity": 1.0,
                      "unit_cost": 18.5, "shipping": null, "total": 18.5, "status": "ordered", "shelf": null}]}],
 "done": [ ...the same shape, ticked off in the last two weeks, newest first... ]}
```

`jobs` come in the order to show them, most pressing first. `car_id` is `null`
for a job of the garage's own. `status` is `todo`, `parts` (waiting on parts),
`doing` or `done`; `priority` is `normal`, `high` or `low`; `urgency` is
`overdue`, `soon` or `null`. `reminder` is `null` for a job someone wrote up,
else what raised it: `service`, `schedule`, `nct`, `tax`, `insurance` or
`stock`. A part's `status` is `needed`, `ordered` or `arrived`, and `shelf` is
the shelf item it comes off (`id`, `name`, `quantity`, `unit`).

`POST /board/jobs` → `201 {"job": {...}}` and `PUT /board/jobs/<id>` →
`{"job": {...}}` take `title` (needed), `car_id`, `status`, `priority`,
`due_date`, `due_mileage` with `unit`, and `notes`. `PUT` replaces all of them
but the status, which stays when it is left out. The parts stay.

`POST /board/jobs/<id>/done` and `/reopen` → `{"job": {...}}`. `DELETE
/board/jobs/<id>` → `204`; a reminder stays away until the next time it's due.
`POST /board/wipe` → `{"wiped": 2}` takes the finished jobs off.

`POST /board/jobs/<id>/parts` → `201`, `PUT /board/parts/<id>` and `DELETE
/board/parts/<id>` answer `{"job": {...}}`, the first two with `said`, a list of
things to tell the person. A part takes `description`, `part_number`,
`quantity`, `unit_cost`, `shipping` and `status`; a new one also `shelf_id`,
which fills in what is left out. Ordering a part moves its job to `parts`, and
the last one arriving moves it back to `todo`.

To log a job as an event, send its id as `job` to `POST /cars/<id>/events`. The
job is ticked off, and its parts go on the event and come off the shelf, unless
the event has a `cost` of its own. `said` in the answer says what the shelf was
short of.

### The account

`PUT /account/units` `{"distance": "miles", "economy": "mpg"}`, either or both →
`{"user": {...}}`. It is one setting for the person, so the site and the reminder
emails follow it too.

**Every number the interface sends stays in km and in litres per 100 km**: the app
converts what it draws. Text the site has worded for the app (report rows, notes,
the slides' figures with their own `unit`) already comes in the person's units, so
read the garage again after changing them. A reading typed in miles goes up with
`"unit": "miles"`. When something is edited and a reading goes back as it was shown,
the site keeps the km it had.

`PUT /account/reminders` `{"emails": true}` → `{"user": {...}}`, with `reminder_emails` in it. For an app that knows no
others; it is the same switch as `email.reminders` below.

`PUT /account/notifications` `{"push": {"gifts": false}, "email": {"reports": true}}`, any of the switches in
`user.notifications` → `{"user": {...}}`. They are one setting for the person, on every phone they have, and the
phone's own permission comes first. A report that couldn't be fetched is emailed whatever they say, since it is
about their money, and so is a changed password.

Where `can` lists `account`:

- `PUT /account/name` `{"first_name": "Sam", "last_name": "Byrne"}`, both needed → `{"user": {...}}`.
- `PUT /account/password` `{"current": "...", "password": "..."}` → `{"user": {...}}`. 8 to 72 characters. This
  phone stays signed in and every other one is signed out. `403 wrong_password` when `current` isn't it.

`DELETE /account` `{"password": "..."}` → `204`. Deletes the account and, if
nobody else is in it, the garage and everything in it, and cancels a paid
plan. `403 wrong_password`; `409 cannot_delete` with the reason in `message`.
Say plainly that it can't be undone before sending it.

## Gifts

George can give someone a free report from the site's Admin page. The app
tells them once, the next time they open it or sign in.

- After signing in, and whenever `GET /garage` is read, look at `gifts`. For
  one this phone hasn't shown yet, show a sheet over the garage: "You've been
  gifted a free History Check", the `about` line, a button "Get it" and a
  "Later". Use `name`, not fixed words: it may be another report one day.
- Remember on the phone the `id`s already shown, for each account, so the
  sheet appears once. The site doesn't keep this. One that is used, or taken
  back, drops out of `gifts` by itself.
- "Get it": with one car in `cars`, open its `path` through `POST /web-link`;
  with several, ask which car first; with none, go to Add Car. It is free, so
  don't show Apple's notice about paying outside the app and don't ask for a
  `purchase_token`.
- `needs` is a sentence when the car lacks something. For a History Check that
  is its mileage. Open the page all the same: it asks for it there. (Asking in
  the app first with `POST /cars/<id>/mileage` is nicer, if it is easy.)
- After "Later" it isn't lost: the report's `price` in `/shop` is 0. Show
  "Free" there and on the car's own screen, never "€0.00".
- When the browser closes, read `/garage` and the car again.
- A notification is sent when a gift is given: `{"gift": 3, "car_id": 7}`,
  without `car_id` when they have several cars or none. Tapping it opens the
  sheet for that gift, even if it has been shown. If that `id` is no longer
  in `gifts`, open the garage.
- `gifts` may be missing from an older answer: treat that as empty.

## Notifications

The site sends them through Apple's push service; the app only has to
register. After the first sign-in, ask for permission; with it, call
`registerForRemoteNotifications`, turn the token into a hex string and
`PUT /device` it, with `sandbox` true for a debug build.

A notification carries `{"car_id": 7, "kind": "tax"}` beside the usual
`aps` alert: open that car. When a lot comes due at once there is one
notification with no `car_id`: open the garage. One that says a report is
ready carries `{"car_id": 7, "kind": "report", "name": "History Check",
"report_id": 12}`: open that report (`GET /cars/7/reports/12`), with its car
behind it. Without `report_id` it couldn't be fetched, and opens the car. The
bundle identifier is the push topic, so tell George what it is; he adds the
push key to the server.

`POST /device/test` sends this phone a notification straight away →
`{"sent": true}`. `409 no_token` if the phone hasn't registered a token,
`503 not_set_up` while the site has no push key, `502 not_sent` if Apple
didn't take it. Use it to prove the chain; don't ship a button for it.

## Selling

Apple's rules decide a lot here. Check them again before building, because
they changed in 2026 and the documentation was still catching up when this
was written (25 December 2026).

**What Apple requires.** Things bought on the website may be used in the
app only if they can also be bought in the app (App Review Guideline
3.1.3(b)). In EU storefronts an app may meet that with its own payment
provider inside the app instead of Apple In-App Purchase, at a lower
commission (10% in the Small Business Program). That is the route chosen.
Outside the EU this isn't allowed, so the app is offered in EU storefronts
only.

**What the app does.**

1. Before anything else, check `AppStore.canMakePayments` and
   `ExternalPurchaseCustomLink.isEligible`. If either is false, hide
   everything that sells.
2. Get the person's external purchase token for payments inside the app
   (`ExternalPurchaseCustomLink.token(for: .withinApp)`) and send its
   `value` to the site whenever it is new (see `purchase_token` below). The
   site reports every sale to Apple against that token, and has to report
   tokens that never bought anything too, so send it even if nothing is bought.
3. When the person taps something that leads to paying, show Apple's notice
   first (`ExternalPurchaseCustomLink.showNotice(for:)`, or the older
   `showNotice(type: .withinApp)` where that is what the SDK has) and go on
   only if they continue.
4. Then open the page inside the app, signed in. For a report ordered on the
   app's own screen that is Stripe's payment page ("Ordering a report"
   below). For a plan it is the site's own page, which takes it from there.

The entitlement is `com.apple.developer.storekit.custom-purchase-link.allowed-regions`,
an array of lower-case country codes: the 27 EU countries (`ie`, `fr`, `de`,
and so on). Apple grants it on request once the developer agreement of
August 2026 is accepted.

**Minimum iOS.** Apple's pages disagree: one says the entitlement needs iOS
26.2 and the reporting interface 26.4; another says the in-app token type
arrives in the EU with iOS 27.2. Settle this from the SDK in Xcode before
choosing a deployment target, and tell George the answer.

**Opening a page signed in.** The app's browser doesn't share the phone's
key, so ask for a link:

`POST /web-link` `{"path": "/pricing", "purchase_token": "<token value, if there is one>"}`
→ `{"url": "https://toomanycars.ie/app/open/...", "expires_in": 60}`

Open `url` in the in-app browser at once. It works once, signs that browser
in as the person and goes to `path`. Anything bought in that browser session
is recorded as bought in the app. `path` must be a path on the site. In
that browser the site hides its own navigation bar, footer and cookie
question, so give the browser a Done button of the app's own.

**What to offer.** `GET /shop` lists it, with the path of each page:

```json
{"selling": true,
 "plans":   [{"key": "few", "name": "A Few", "month": 3.99, "year": 35.0, "cars": 5, "current": false,
              "includes": ["Up to five cars", "..."]}],
 "plans_path": "/pricing",
 "reports": [{"car_id": 7, "key": "valuation", "name": "Valuation", "about": "What the car is worth today.",
              "price": 2.99, "needs": null, "have": null, "path": "/cars/7/reports/order/valuation"}],
 "bought":  [{"id": 4, "name": "Valuation", "car_id": 7, "date": "2026-12-24", "price": 2.99,
              "status": "delivered", "report_id": 9, "path": "/cars/7/reports/9"}],
 "kept":    [{"id": 9, "car_id": 7, "key": "valuation", "name": "Valuation", "date": "2026-12-24",
              "mileage": 91000, "says": "€14,500 retail · €12,100 trade", "status": "ready",
              "path": "/cars/7/reports/9"}],
 "by_plate": {"key": "history_check", "name": "History Check", "about": "...", "price": 19.99, "path": "/check"}}
```

- `needs` is a sentence when something is missing before it can be ordered
  (a VIN, a mileage reading); the site's page says the same and how to fix it.
- A `price` of 0 in `reports` is a free one this person has been given: show
  "Free", and open its `path` as usual, without Apple's notice about paying
  outside the app, since nothing is paid.
- `have` is the path of the newest one already held for that car, if any.
- `bought[].status` is `paid` (being fetched), `delivered`, `refunded` or
  `refund_due`; `path` is there once it is delivered.
- `bought` is what this person paid for; `kept` is every report the garage's
  cars hold, newest first within each car, however it was come by (paid for by
  someone else in the garage, or ordered without a payment). **List reports
  from `kept`**, as the car's page on the site does, and use `bought` for
  payments that have no report to show (a refund, one still being fetched).
  `kept[].status` is `ready`, `pending` (still being prepared) or `expired`
  (shown for a day, no longer held); `path` is there for the first two. `says`
  is one line on what it found. A report that failed is never listed.

- `by_plate` is the History Check on any car by its plate, the person's own
  or one they are thinking of buying; null when it isn't sold to them. Take a
  plate in the app, and if it isn't one of the garage's cars open
  `path + "?registration=" + plate` (letters and digits only) through
  `/web-link`: the page looks the car up and takes the order. For a car in
  the garage, use that car's own entry in `reports`.

`selling` false means the site isn't selling just now: show what was bought
and nothing to buy. Show prices from this list, never hard-coded ones.
After the browser closes, call `/shop` and `/garage` again.

`/shop` also says what a bigger plan would save: `saving` is
`{"plan": "Too Many", "percent": 20, "month": 7.99}`, or null when the person
has the discount or can't buy a plan, and each report's `plan_price` is what
it would cost there (null for the History Check, which no plan discounts).
`needs_mileage` is true when a reading is all a report is waiting for, and
`at_mileage` is the reading it will be asked for at. `site_credit` true is an
administrator, who can also have a report on the site's own One Auto credit:
each report's `site_cost` is what that takes from it (null for everyone else).

`POST /cars/<id>/reports` `{"report": "dealer_history", "cost": 3.0}` orders one
that way, at once and with no card → `201 {"report": 9, "status": "ready",
"path": "/cars/7/reports/9"}`. `status` can be `pending`: opening the report
asks again. `404` for anyone but an administrator, `409 price` when `cost` isn't
what it costs now, `409 refused` past the day's spending limit, and `502
not_fetched` when the supplier had nothing. Confirm it first: it spends money.

**Ordering a report.** `can` in `/garage` lists `orders` when the site has these.

`POST /shop/plate` `{"registration": "201D12345"}` looks a car up to choose a
report for it. It comes off the look-up allowance; one looked up lately is free.

```json
{"car_id": null, "lookups_left": 2,
 "car": {"registration": "201D12345", "found": true, "name": "Skoda Octavia", "...": "as in /lookup"},
 "reports": [{"key": "valuation", "name": "Valuation", "about": "...", "price": 2.99, "plan_price": 2.39,
              "asks_distance": false, "needs_mileage": true}],
 "later": [],
 "saving": {"plan": "Too Many", "percent": 20, "month": 7.99}}
```

`car_id` is set, and nothing else, when the car is one of the garage's own.
`reports` has the Dealer Service History and the Factory Build Sheet too when
the register gave the car's VIN; `later` names them when it didn't. Ask for the
mileage only when `needs_mileage` is true. With no look-ups left the
answer is `403`: code `plan` when a bigger plan has more (offer the plans),
`lookups` when none does. The message says which.

`POST /orders` → `201 {"order": 12, "url": "...", "expires_in": 60}`

| Field | |
|---|---|
| `report` | its `key` |
| `price` | what the app showed. If it has changed the answer is `409 price` and nothing is ordered |
| `agree` | true: they accepted the terms, on a screen that says it is delivered straight away and can't be cancelled after |
| `car_id` | for one of the garage's cars |
| `registration`, `mileage`, `unit` | for any other, looked up through `/shop/plate` |
| `annual` | how far it is driven in a year, in the same `unit`, when `asks_distance` |
| `purchase_token` | Apple's, if there is one |
| `sheet` | true from an app with a card form of its own (below) |

**Paying in the app.** To an order with `sheet`, a site with its publishable key set answers
`201 {"order": 12, "url": null, "sheet": {"key": "pk_live_...", "secret": "pi_..._secret_...", "email": "..."}}`.
Open Stripe's card form (PaymentSheet) with those: `key` is the publishable
key, `secret` the payment's client secret. Never store or log the secret.

- Completed: `GET /orders/<id>`, as after the browser closes. The site asks
  Stripe itself, so the app's word is never taken for it. Stripe's webhook and
  a job every two minutes deliver it if the app never gets that far.
- Closed without paying, or it failed to open: `POST /orders/<id>/cancel`,
  which answers as `GET` does. The payment can't be made after that. If it had
  gone through after all, `status` says so.

Without `sheet` in the answer, go on with `url` as below.

**Paying on Stripe's page.** Open `url` at once: it goes to Stripe's page. Nothing is charged before that.
Coming back from it, a page says how it went, with a button to
`toomanycars://done`: close the browser. Then `GET /orders/<id>` →
`{"order": 12, "status": "delivered", "car_id": 7, "path": "/cars/7/reports/9"}`.
`status` is `created` (not paid), `paid` (being fetched: ask again in a few
seconds), `delivered`, `refunded`, `refund_due` or `expired`. For the two
refunds, `title`, `why` and `money` say what happened in words to show as they
are, and `again` is false when the supplier has nothing for that car, so there
is no use in ordering it again: the report also leaves `/shop` for that car.
It comes back if the car's VIN (or plate) is corrected.

With `order-watch` in `can`, ask `GET /orders/<id>?watch=1` every couple of
seconds while the browser is open, and close it once `status` is no longer
`created`: how it went is then the app's own to show. This asks nothing of
Stripe, so ask once more without `watch` after the browser closes.

A car that wasn't in the garage is put under "Cars I'm Looking At", whichever report it was.

A report is a rich page (charts, timelines), so the first version shows
reports in the in-app browser, not natively.

**Review notes.** Apple shows its own "External Purchases" label on the
store page. The App Store listing must not mention buying outside Apple. No
offers to anyone under 13, and a parental gate for 13 to 17; how the app is
meant to know someone's age isn't settled in Apple's pages, so raise it with
George before submitting.

## Needed from George

- An Apple developer account, with the August 2026 agreement accepted.
- Enrolment in the App Store Small Business Program.
- The entitlement above, requested from Apple.
- A test account on the site for App Review.
- Two keys from the developer account, each a `.p8` file copied to the
  server's `instance/apple/` folder (never into a repository), and these
  settings added with `scripts/set_secret.py NAME` on the server:

| Setting | What it is |
|---|---|
| `APPLE_BUNDLE_ID` | the app's bundle identifier |
| `APPLE_TEAM_ID` | the developer team's id |
| `APPLE_PUSH_KEY_ID` | the id of a key with Apple Push Notifications enabled (Certificates, Identifiers & Profiles > Keys) |
| `APPLE_PUSH_KEY_FILE` | that key's file, for example `apple/AuthKey_ABC123.p8` |
| `APPLE_ISSUER_ID` | the issuer id (App Store Connect > Users and Access > Integrations > In-App Purchase) |
| `APPLE_KEY_ID` | the id of an In-App Purchase key made there |
| `APPLE_KEY_FILE` | that key's file |

The first three are for notifications; the bundle identifier and the last
three are for telling Apple what was sold. Tell the session working on the
site the bundle identifier and team id as soon as they are chosen.

## Trying it without the phone

```bash
curl -s https://toomanycars.ie/api/v1/status
```

```bash
curl -s -X POST https://toomanycars.ie/api/v1/login -H 'Content-Type: application/json' -d '{"email":"you@example.com","password":"...","device_name":"curl"}'
```

```bash
curl -s https://toomanycars.ie/api/v1/garage -H 'Authorization: Bearer tmc_...'
```

The site sits behind Cloudflare. If requests from the app are challenged or
blocked while the same call works from a browser, say so: the fix is a rule
on Cloudflare for `/api/`, which George makes.

## Not yet live

When this brief was last updated, everything above was built on the site's
side, in four changes that may not all be deployed yet. A `404` from a
route here means its change hasn't landed. Notifications and the reports
to Apple stay off until George adds the keys above, and neither has been
tried against Apple itself: expect to find things to fix on the site, and
say what you find.
