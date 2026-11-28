# Deploying Tetherle

Same setup as Halfle and City Wordle, on its own droplet (the steps below
assume one; it can also share a droplet with another game if you set
`WEB_PORT` / `DB_PORT` in `.env` and give it its own Caddy site block):

```
player ─► Cloudflare (DNS, TLS, CDN) ─► Caddy on the droplet ─► uvicorn in Docker (127.0.0.1:8000)
                                              │                         │
                                              │                         └─► Postgres in Docker
                                              └─ /_p/* ─► analytics droplet (Umami, private network)

Login:   browser ─► login.dharamgames.com (email code) ─► /sso/callback ─► login.dharamgames.com/sso/token
Contact: /api/contact ─► Resend API ─► contact@dharamgames.com
Nightly: backup container ─► Cloudflare R2 (03:00 UTC)   jobs container ─► retention (04:00 UTC)
```

Do the accounts first (steps 1–5), then the droplet (6–8). Step 9 is the
launch-day checklist.

## 1. Cloudflare: the domain

Cloudflare runs `tetherle.com`'s DNS and sits in front of the droplet (TLS,
caching, attack filtering). The domain stays registered where you bought it;
only its **nameservers** move to Cloudflare. Steps 1a–1c can happen now; 1d
waits for the droplet (step 6) and 1e for Caddy (step 8).

### 1a. Before you start (registrar)

Log in where you bought `tetherle.com` (Spaceship for the other games) and
check two things on the domain's page:

* **DNSSEC: off.** If it's on, turn it off first and wait for that to apply,
  otherwise the domain stops resolving when the nameservers change. Cloudflare
  can turn DNSSEC back on later (1f).
* **No domain lock or pending transfer** blocking nameserver changes (an
  ordinary "transfer lock" is fine; it only stops transfers, not nameserver
  edits).

### 1b. Add the site to Cloudflare

1. dash.cloudflare.com → the same account as the other games → **Account
   Home → Add a domain** (older UI: *Add a site*).
2. Enter `tetherle.com` (no `www`, no `https://`). Keep **"Quick scan for DNS
   records"** selected → Continue.
3. Plan: **Free** → Continue.
4. Review the imported DNS records. Anything the registrar added for its own
   parking page (A / AAAA / CNAME records pointing at the registrar's IPs, e.g.
   Spaceship's `34.216.117.25` and `54.149.79.189`) is not yours: **delete
   it**. Keep only email records (MX, TXT with `v=spf1`, DKIM) if you set any
   up yourself. An empty list is fine. → Continue.
5. Cloudflare shows **two nameservers**, like `xxx.ns.cloudflare.com` and
   `yyy.ns.cloudflare.com`. They are specific to your account; copy them
   exactly. They're also on the domain's **Overview** page later.

### 1c. Point the registrar at Cloudflare

1. At the registrar: the domain → **Nameservers** → **Custom** (Spaceship:
   Domains → tetherle.com → Nameservers → Custom DNS).
2. Replace all existing nameservers with the two from 1b. Save.
3. Back in Cloudflare → the domain → Overview → **Check nameservers now**.

It takes from minutes to a few hours (rarely up to 24 h). Cloudflare emails
you when the domain is **Active**. To check yourself, on the laptop:

```sh
dig NS tetherle.com +short      # the two *.ns.cloudflare.com names = done
```

While you wait, set the zone's security defaults (the domain → SSL/TLS):

* **SSL/TLS → Overview → Configure → Full (strict)**: Cloudflare talks HTTPS
  to Caddy and checks its certificate. (Same as whichcity.net and
  dharamgames.com; never "Flexible", which would make Caddy's redirect loop.)
* **SSL/TLS → Edge Certificates → Minimum TLS Version: 1.2**.
* Leave **Always Use HTTPS off for now**; it's turned on in 1e.

### 1d. DNS records (once the droplet exists, step 6)

The domain → **DNS → Records → Add record**, twice:

| Type | Name | IPv4 address | Proxy status | TTL |
|---|---|---|---|---|
| A | `@` (shows as `tetherle.com`) | droplet IPv4 | **DNS only (grey cloud) for now** | Auto |
| A | `www` | droplet IPv4 | **DNS only (grey cloud) for now** | Auto |

The droplet IPv4 is on DigitalOcean → Droplets → tetherle (the `ipv4` line,
not the private `10.x` one). Grey first, so Caddy can fetch its first
certificate directly from Let's Encrypt in step 8. Check from the laptop:

```sh
dig tetherle.com +short         # the droplet's IP
dig www.tetherle.com +short     # the same IP
```

### 1e. Switch on the proxy (after step 8 works)

Once `curl -sI https://tetherle.com/healthz` returns 200 with the records
still grey (Caddy has its certificate):

1. DNS → Records → edit each of the two A records → Proxy status **Proxied
   (orange cloud)** → Save.
2. SSL/TLS → Edge Certificates → **Always Use HTTPS: on** (see step 7 for
   why).
3. Check again from the laptop:

   ```sh
   dig tetherle.com +short                     # now Cloudflare addresses (104.x / 172.6x), not the droplet
   curl -sI https://tetherle.com/healthz        # 200, with a "server: cloudflare" header
   curl -sI http://tetherle.com/                # 301 to https://
   curl -sI https://www.tetherle.com/           # 301 to https://tetherle.com/
   ```

Caddy renews its certificate by itself about 30 days before it expires; it
works behind the proxy for the other games. If a renewal ever fails
(`sudo journalctl -u caddy | grep -i -E "error|obtain"`), grey both records,
`sudo systemctl reload caddy`, wait for the "certificate obtained" line, and
switch them back to orange.

### 1f. Optional, any time after it's Active

* **DNSSEC**: the domain → DNS → Settings → Enable DNSSEC; Cloudflare shows a
  DS record to paste at the registrar (Spaceship: the domain → DNSSEC).
* **Bot Fight Mode** (Security → Bots): leave **off**. It challenges the
  server-to-server calls with login.dharamgames.com (step 3), which then
  fail.
* **Email**: Tetherle doesn't need mail on its own domain (contact mail goes
  through dharamgames.com, step 2). If you want `@tetherle.com` addresses,
  Email → Email Routing sets up the MX records for you.

## 2. Resend

**Contact form: the shared dharamgames.com sender.** The form sends from
`Tetherle contact form <contact-form@dharamgames.com>` to `contact@dharamgames.com`
(Cloudflare Email Routing forwards it to the owner's inbox). dharamgames.com is
verified in Resend once for all the games (LangClang's `docs/deploy.md`,
step 2, has the steps; nothing to redo for Tetherle). Put the shared `dharamgames-contact-forms` key ("Sending access", domain
dharamgames.com) in `.env` as `RESEND_API_KEY`. The sender name and the subject
(`tetherle.com contact form: <name>`) say which game a message came from.

**Login emails** aren't sent from here: login.dharamgames.com sends them
(step 3).

## 3. Login: the shared dharamgames account

Tetherle has no login of its own. Players log in at login.dharamgames.com
(the `dharamgames-login` repo, on its own droplet), and the two servers share
one secret. The login site must also know Tetherle as a client (its
`tetherle` client id and `https://tetherle.com/sso/callback`), as it does for
the other games:

1. Make a secret: `python3 -c "import secrets; print(secrets.token_urlsafe(32))"`.
2. **Login droplet:** add `CLIENT_SECRET_TETHERLE=<secret>` to its `.env`, then
   `docker compose up -d web jobs`.
3. **This droplet:** the same line in `.env`, then `docker compose up -d web`.

Until both have it, login stays off here: the account icon is hidden.

What the two servers call on each other, so both must be reachable through
Cloudflare without a challenge page:

* Tetherle → `https://login.dharamgames.com/sso/token` and
  `/sso/session-status` (when a player logs in, and about every 12 hours per
  logged-in player).
* The login site → `https://tetherle.com/internal/account-deleted` (when a
  player deletes their dharamgames account; signed with the secret).

If login fails with a line like `sso: code refused (403 …)` in
`docker compose logs web`, Cloudflare is turning the server's call away:
check Security → Events for the blocked request and add a rule to skip the
check for that path.

## 4. Cloudflare R2: a backup bucket

R2 → Create bucket `tetherle-backups`, location hint Western Europe. Lifecycle
rules and the restricted API token exactly as in
[backup-restore.md](backup-restore.md) (token limited to this one bucket).
Put the token and account id in `.env` (`R2_*`), and generate
`BACKUP_PASSPHRASE` (`openssl rand -hex 32`, keep it in your password manager).

## 5. Sentry, healthchecks.io, Umami

* Sentry: new project, Python / FastAPI, EU region → `SENTRY_DSN`.
* healthchecks.io: two checks, `tetherle backup` (daily, grace 1 h) →
  `HEALTHCHECK_URL`, `tetherle retention` (daily, grace 1 h) →
  `RETENTION_HEALTHCHECK_URL`.
* Umami (stats.dharamgames.com): Settings → Websites → Add website `Tetherle`,
  domain `tetherle.com` → `ANALYTICS_WEBSITE_ID`. Follow
  `dharamgames-analytics/docs/connect-a-game.md` (same region, firewall rule
  for the new droplet).

## 6. The droplet

**Commands marked *laptop* run on your own computer; everything else runs on
the droplet.**

### 6a. An SSH key just for this droplet (laptop)

```sh
ssh-keygen -t ed25519 -f ~/.ssh/tetherle_droplet -C "tetherle-droplet"   # set a passphrase, keep it in your password manager
cat ~/.ssh/tetherle_droplet.pub                                        # the line to give DigitalOcean
```

Don't load it into `ssh-agent`: the passphrase prompt is what keeps anything
else running on the laptop from using it.

### 6b. Create it

DigitalOcean → Create Droplet:

* Region **Frankfurt (FRA1)**, in the same VPC as the analytics droplet, or
  `/_p/*` can't reach it over the private network.
* Ubuntu 24.04 LTS, Basic 1 GB / 1 vCPU (`WEB_CONCURRENCY=2`), monitoring on,
  hostname `tetherle`.
* Authentication: SSH key → New SSH Key → paste the `tetherle_droplet.pub` line,
  name it `tetherle-droplet`, then tick **only** that key.

Then Networking → Firewalls: add it to the same Cloud Firewall as City
Wordle's droplet (SSH from your IP, 80/443 from anywhere).

### 6c. The `tetherledep` user

City Wordle runs as `deploy`; Tetherle runs as `tetherledep`. First login as root
(laptop):

```sh
ssh -i ~/.ssh/tetherle_droplet root@<droplet-ip>
```

On the droplet, as root:

```sh
apt update && apt upgrade -y
curl -fsSL https://get.docker.com | sh                    # Docker (official script)

adduser tetherledep                                         # password is for sudo; keep it in your password manager
usermod -aG sudo,docker tetherledep
rsync --archive --chown=tetherledep:tetherledep ~/.ssh /home/tetherledep   # same SSH key works for tetherledep
```

**Before going on**, check from a second terminal on the laptop:

```sh
ssh -i ~/.ssh/tetherle_droplet tetherledep@<droplet-ip>
sudo whoami      # root
docker ps        # empty table, no permission error
```

Then, back in the root session, turn off root and password logins:

```sh
cat > /etc/ssh/sshd_config.d/99-tetherle.conf <<'CONF'
PermitRootLogin no
PasswordAuthentication no
CONF
sshd -t && systemctl restart ssh
```

Confirm a fresh `ssh … tetherledep@<droplet-ip>` still works before closing the
root session. From now on, everything is done as `tetherledep`.

Optional (laptop), so `ssh tetherle` is enough — add to `~/.ssh/config`:

```
Host tetherle
  HostName <droplet-ip>
  User tetherledep
  IdentityFile ~/.ssh/tetherle_droplet
```

### 6d. Caddy, the repo, `.env`

As `tetherledep`:

```sh
# Caddy (official apt repo)
sudo apt install -y debian-keyring debian-archive-keyring apt-transport-https curl
curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/gpg.key' | sudo gpg --dearmor -o /usr/share/keyrings/caddy-stable-archive-keyring.gpg
curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/debian.deb.txt' | sudo tee /etc/apt/sources.list.d/caddy-stable.list
sudo apt update && sudo apt install -y caddy

# A read-only deploy key so the droplet can clone the private repo
ssh-keygen -t ed25519 -f ~/.ssh/tetherle_deploy -N "" -C "tetherle-droplet-deploy"
cat ~/.ssh/tetherle_deploy.pub
```

Add that line on GitHub: rmdotka92/tetherle → Settings → Deploy keys → Add
deploy key, title `tetherle-deploy-key`, **"Allow write access" unticked**. Then:

```sh
cat >> ~/.ssh/config <<'CONF'
Host github.com
  IdentityFile ~/.ssh/tetherle_deploy
  IdentitiesOnly yes
CONF
chmod 600 ~/.ssh/config
ssh -T git@github.com     # "Hi rmdotka92/tetherle! You've successfully authenticated"
git clone git@github.com:rmdotka92/tetherle.git ~/tetherle    # → /home/tetherledep/tetherle
cd ~/tetherle
cp .env.example .env
chmod 600 .env
```

Fill in `.env` with everything from steps 2–5, plus:

| Variable | Production value |
|---|---|
| `SECRET_KEY` | `openssl rand -hex 32` (never change it afterwards) |
| `DB_PASSWORD` | `openssl rand -hex 24` |
| `COOKIE_SECURE` | `true` |
| `RATE_LIMIT_MODE` | `log` (switch to `enforce` after a few days) |
| `ADMIN_EMAIL` | your email |
| `ADMIN_TOKEN` | a **new** `openssl rand -hex 24`, not the one in your local `.env` |

## 7. Caddy

Copy the **global options block** (the `{ ... }` at the top, with
`trusted_proxies` / `client_ip_headers` for Cloudflare) from City Wordle's
`/etc/caddy/Caddyfile`, so `{client_ip}` is the visitor's real IP. Then add
Tetherle's site block (the analytics droplet's private IP in place of
`10.x.x.x`):

```
www.tetherle.com {
    redir https://tetherle.com{uri} permanent
}

tetherle.com {
    handle_path /_p/* {
        reverse_proxy http://10.x.x.x:3000
    }
    handle {
        reverse_proxy 127.0.0.1:8000 {
            header_up X-Real-IP {client_ip}
        }
    }
}
```

```sh
sudo caddy validate --config /etc/caddy/Caddyfile && sudo systemctl reload caddy
```

`X-Real-IP` matters: the rate limiter (ratelimit.py) keys on it.

`www` redirects to the bare domain with a 301 (`permanent`), so there is one
address for search and link previews. Cloudflare's **Always Use HTTPS**
(turned on in step 1e) answers `http://` with a 301 itself. Without it, Caddy's own redirect is a 308, which some
link-preview bots don't follow.

## 8. Start it

```sh
cd ~/tetherle
docker compose up -d --build
docker compose ps                      # web, db, jobs, backup: all running; web "healthy"
docker compose logs web | head         # "database schema is up to date (revision 0001)"
curl -sI https://tetherle.com/healthz    # 200 (records still grey: straight from Caddy)
docker compose exec backup backup.sh manual   # first backup, checks the R2 credentials
```

Now switch Cloudflare's proxy on: step 1e.

Then on your phone: open tetherle.com, play a guess, log in with your
`ADMIN_EMAIL`, open `/admin` with the new `ADMIN_TOKEN`, and check Umami → Tetherle → Realtime. Exclude your own devices
with `localStorage.setItem("umami.disabled", "1")` in the browser console.

## 9. Before launch day

* **Freeze `data/`.** Rebuilding `data/puzzles.json` (another `--seed`, or a
  changed `data/answers.txt`) renumbers every puzzle and voids the admin
  votes. After launch only ever add puzzles with `--append`.
* **Queue puzzles** on `/admin`: review and upvote 2–4 weeks' worth. Upvoted
  puzzles go to the next unpicked days, oldest vote first.
* **Set the epoch** (the date of puzzle No. 1) to launch day: edit `"epoch"`
  in `data/puzzles.json` (don't rerun `build_puzzles.py` for this),
  commit, deploy.
* **Clear the test days' schedule** so puzzles shown before launch go back
  into the pool: `docker compose exec db psql -U tetherle -d tetherle_db -c "DELETE FROM
  daily_schedule WHERE puzzle_date < '<launch day>';"` (the day before
  launch keeps its pick: players may be mid-game).

## 10. Deploying a change

As `tetherledep`:

```sh
cd ~/tetherle && git pull
docker compose exec backup backup.sh manual     # before anything that touches the schema
docker compose up -d --build web jobs
```

More puzzles (`python tools/build_puzzles.py --count <n> --append`, see the
README) are just the one file `data/puzzles.json`: commit it and deploy like
any other change.
