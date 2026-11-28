# Datenschutz fact sheet — tetherle.com

**Pages:** `templates/datenschutz.html` (German, binding) and
`templates/privacy.html` (English, sentence-by-sentence translation). Change
both together. Both were adapted from Halfle's pages on 2026-11-27.

Everything the site does with personal data, taken from the code and config
on 2026-11-27. Tetherle runs the same stack as Halfle, on its own droplet,
and logs players in through login.dharamgames.com from day one (no Supabase,
never had one). Use it to answer the questions in a privacy-policy generator
(e.g. datenschutz-generator.de), or hand it to a lawyer. **Update it whenever
a new service is added** (AdSense will be the next big one).

Regions: pick the same ones as Halfle when creating Tetherle's droplet,
R2 bucket and Sentry project, and confirm
them in each dashboard. Everything that
stores data is in the EU; the companies themselves are mostly US-based, so
the generator's standard "USA / Data Privacy Framework" wording still applies.

---

## 1. Controller (Verantwortlicher)

Same as the Impressum:

    Rahul Dharamdasani
    c/o flexdienst – #22111
    Kurt-Schumacher-Straße 74
    67663 Kaiserslautern
    Deutschland
    contact@dharamgames.com

No data protection officer (not required at this size).

## 2. Hosting and delivery

| Service | Role | Data | Location |
|---|---|---|---|
| **Cloudflare, Inc.** | CDN / proxy / DDoS protection in front of the site; DNS | every visitor's IP address, request details | USA (global network); EU–US Data Privacy Framework |
| **DigitalOcean, LLC** | hosts the game server and the database | everything below | Frankfurt (FRA1); USA company → DPF / SCCs. Accept the DPA in the DO account |

## 3. Server log files

- The app writes **no per-request access log**. It logs only failed requests
  (5xx), slow requests, a per-minute traffic count, and rate-limit warnings.
- In those lines the player ID and IP address appear only as a **shortened
  hash**, never in plain form. No email addresses.
- Caddy (the web server) has **no access log** configured.
- Docker keeps the app's log files rotated at 10 MB × 5 files, so old lines
  disappear on their own (typically days to a few weeks, depending on traffic).
- Legal basis: legitimate interest in running the site securely (Art. 6 (1) f).

## 4. Cookies and browser storage

No tracking, advertising or analytics cookies. All are technically necessary
(§ 25 (2) TDDDG), so **no cookie banner is needed** (until ads arrive).

| Name | Type | Purpose | Lifetime |
|---|---|---|---|
| `pid` | cookie | random player ID, keeps today's puzzle progress; renewed about monthly while used | 1 year |
| `ld_user` | cookie | only when logged in: account ID + email, to show "Logged in as …", plus the id of the central login session it came from | 1 year |
| `ld_sso` | cookie | only during the round trip to login.dharamgames.com: random state + the page to return to | 10 minutes |
| `dg_checked` | cookie | the silent "already logged in at dharamgames?" check was done | 12 hours |
| `ld_theme` | localStorage | light/dark mode choice | until cleared |
| `tetherle-help-seen`, `tetherle-pour-intro` | localStorage | How to play / the tether explainer already seen, so they don't pop up again | until cleared |

## 5. Playing without an account

- Stored under the random `pid`: each daily puzzle played and the current
  practice game (the word pair, the guesses, the tether if used, solved or
  not). Anonymous practice games go 30 days after they were last played.
- **Deleted after 30 days** (nightly job at 04:00 UTC).
- No stats or streaks are shown without an account.
- Legal basis: providing the game (Art. 6 (1) b / f).

## 6. Accounts (optional)

Login happens at **login.dharamgames.com** (our own login site for all
games, its own server; described in the hub's privacy policy at
dharamgames.com/datenschutz). No login service provider on this site. The login site sends this site: account ID, email, the
login session's ID; this site asks it about every 12 hours whether that
session still exists.

- Our own database stores: email, the central account ID, status, created /
  last login, plus every puzzle played.
- Kept **until the account is deleted**: by the player on the dharamgames
  account page, or automatically after **1 year unused in every dharamgames
  game**, with an email warning 30 days before. That rule runs at the login
  site, which then tells this site (`/internal/account-deleted`).
- **Self-service:**
  - *Download my data* on `/login` → JSON file (Art. 15, Art. 20)
  - *Delete my account* on login.dharamgames.com/account → deletes the
    dharamgames account and this site's game data at once (Art. 17)
- Legal basis: contract / providing the account (Art. 6 (1) b).

## 7. Contact form and email

- `/contact` form: name (optional), email, message.
- Sent by email via **Resend** (EU, Ireland) to contact@dharamgames.com. **Not stored on the
  website**, nothing logged about it.
- contact@dharamgames.com is forwarded by **Cloudflare Email Routing** to a
  **Gmail** inbox (Google).
- Deleted from the inbox once the request is dealt with (your own habit —
  decide a rule, e.g. after 1 year).
- Legal basis: Art. 6 (1) b (if about the game / an account) or f (other
  enquiries).

## 8. Visitor analytics

- **Umami**, self-hosted on our own DigitalOcean server in Frankfurt
  (stats.dharamgames.com); the script is served from tetherle.com itself.
- No cookies, nothing stored on the device. IP address only used to determine
  the country, not stored. Visitor hash rotates daily (no recognition from one
  day to the next). Counts pageviews and a few events (puzzle started /
  finished, Share pressed, login started).
- Nothing is passed to third parties.
- Legal basis: legitimate interest in privacy-friendly reach measurement
  (Art. 6 (1) f). No consent needed (nothing stored on the device).

## 9. Error tracking

- **Sentry** (Functional Software, Inc.): error reports when the server
  crashes.
- Configured with `send_default_pii=False`; emails and IP addresses are
  scrubbed; player IDs only as hashes. No performance tracing, no session
  replay, nothing in the browser (server-side only).
- Data stored in the **EU** (Sentry's EU region). US company → DPF / SCCs.
- Legal basis: Art. 6 (1) f (stable, secure operation).

## 10. Backups

- Nightly encrypted (GPG) database backup to **Cloudflare R2**.
- Kept: daily / weekly copies for a shorter time, monthly copies **190 days**.
  Deleted data (expired anonymous games, deleted accounts) disappears from
  backups at the latest after 190 days.
- Stored in **Western Europe** (R2 location hint). Encrypted before upload, so
  Cloudflare can't read the contents.

## 11. Monitoring (no personal data)

- **DigitalOcean Uptime / Monitoring**: checks /healthz and server CPU,
  memory, disk. No visitor data.
- **healthchecks.io**: receives a "job finished" ping from the backup and
  retention jobs. No visitor data.

You probably don't need to mention these, but it doesn't hurt.

## 12. Not used (good to say so explicitly)

- No advertising (yet), no social media plugins, no embedded videos or maps
  from other sites.
- No external fonts or scripts: the fonts (Fraunces and Libre Franklin,
  both SIL OFL) are served from our own server.
- No newsletter.
- No automated decision-making / profiling.

## 13. Coming later (update the Datenschutz before going live)

- **Google AdSense** + Google's consent banner (CMP): needs a full new section,
  a consent banner, and probably a lawyer review.
- **Paid plans**: payment provider (e.g. Stripe), invoices, tax retention
  periods (up to 8–10 years).

---

## Generator checklist (datenschutz-generator.de)

Tick / fill in:

- Controller: section 1
- Server logs / hosting: DigitalOcean; CDN: Cloudflare
- Cookies: only necessary cookies (section 4); no consent banner
- Registration / user account: our own login site login.dharamgames.com (no provider here); email sending for the contact form: Resend
- Contact form + email contact; email forwarding Cloudflare; mailbox Google
  (Gmail)
- Reach measurement: Umami (self-hosted, cookieless)
- Error monitoring: Sentry
- Backups / cloud storage: Cloudflare R2
- Data subject rights: include, and mention the self-service buttons on /login
- Skip: newsletter, social media, YouTube/Google Maps/Google Fonts, payment,
  ads (for now)

Then paste the result into `templates/datenschutz.html` (replace the placeholder
`<div>`), or send it to me and I'll put it in and check it against this sheet.
