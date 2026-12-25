# App change: gifted reports, and three smaller things

For the session building the Too Many Cars iPhone app. Everything here is in
addition to `docs/ios-app.md`, which has the rest of the interface (`/api/v1`)
and says the same things in its own places.

## 1. Tell someone they've been gifted a report

George can give a person a free report (today, a History Check) from the
site's Admin page. The app should tell them once, the next time they open it
or sign in.

**What the site sends.** `GET /garage` has a `gifts` list, usually empty:

```json
"gifts": [{"id": 3, "key": "history_check", "name": "History Check",
           "about": "Cartell history check: outstanding finance, ...",
           "given": "2026-12-25",
           "cars": [{"car_id": 7,
                     "needs": "This needs a mileage reading. Log the current mileage first.",
                     "path": "/cars/7/reports/order/history_check"}]}]
```

If `gifts` is missing, treat it as empty. A gift that is used, or taken back,
drops out of the list by itself.

**What to build**

- After signing in, and whenever `/garage` is read, look for a gift this phone
  hasn't shown yet. Show a sheet over the garage:
  - title: "You've been gifted a free History Check" (use `name`; it may be
    another report one day)
  - the `about` line
  - buttons: **Get it** and **Later**
- Keep the `id`s already shown on the phone, per account, so each sheet
  appears once. The site doesn't keep this.
- **Get it:**
  - one car in `cars`: go on with that car; several: ask which; none: Add Car
  - when `needs` isn't null and the car has no mileage, ask for the mileage
    in the app and save it with `POST /cars/<id>/mileage`
    (`{"mileage": 91000, "unit": "km"}`). A History Check can't be ordered
    without one, and it goes on the car's record with Cartell, so never fill
    in a guess. If this is too much for now, skip it: the page asks too.
  - open `path` through `POST /web-link`. It is free, so don't show Apple's
    notice about paying outside the app and don't send a `purchase_token`.
  - when the browser closes, read `/garage` and the car again
- **Later:** nothing is lost. The report's `price` in `GET /shop` is 0 while
  the gift is unused. Show **Free** there and on the car's own screen, never
  "€0.00".

**The notification.** When a gift is given the site also sends one:

```json
{"aps": {"alert": {"title": "You've been gifted a free History Check",
                   "body": "Open your car in Too Many Cars to get it."}},
 "gift": 3, "car_id": 7}
```

`car_id` is there only when they have exactly one car. There is no `kind`.
Tapping it opens the sheet for that gift, even if it has been shown before; if
the `id` isn't in `gifts` any more, open the garage.

## 2. Ask for the mileage when a car is added

- On sign-up with a looked-up car, and first on Add Car, ask "Current Mileage"
  with km / miles.
- Don't call it optional, and don't stop anyone who leaves it empty.
- Send `mileage` and `unit` (`km` or `miles`) with `POST /register` or
  `POST /cars`.

## 3. A test with nothing on record isn't overdue

A `due` item of kind `nct` can have `stage` `later` and no `due_date`, titled
for example "Commercial test: none on record". Show the title and `notes`
without a colour or the word overdue.

## 4. Looking up plates

Someone with no account can now look up 10 new plates a day. If the app has a
limit or a message of its own about this, change it to match.

## Done when

- Signing in to an account with an unused gift shows the sheet once; opening
  the app again doesn't.
- Get it, on a car with no mileage, ends on the History Check's page saying
  "Free".
- Once it is used, the sheet, the "Free" price and the gift are all gone.
- Tapping the notification opens the sheet, with the app closed and with it open.
- An account with no gift sees nothing new.

**To test:** ask George to press "Give one" beside the test account on the
Admin page (Accounts). Stop at the page that says "Free": pressing the button
there orders a real report, which costs the site €14.40. "Take back" removes
an unused one.
