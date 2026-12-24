# Sending email from the instance

Workspace can send mail **on its own behalf**, from its own address. This is
unrelated to the Mail module, which sends as each user through their own
mailbox and needs nothing from this page.

Out of the box nothing is configured and **the instance sends no email at
all**: every attempt is logged and dropped, and features that would send tell
the user why they can't. Everything below is opt-in.

## 1. Point the instance at a relay

Use an SMTP relay rather than delivering straight to recipients' mail servers:
a transactional provider (Amazon SES, Postmark, Mailgun, SendGrid, Brevo...),
your organisation's mail server, or a local Postfix that relays to one. A relay
handles the retries, the per-domain throttling and the IP reputation that
direct delivery would leave to you, and most residential or cloud IPs are
blocklisted for direct delivery anyway.

```bash
EMAIL_HOST=smtp.relay.example           # Setting it turns sending on
EMAIL_PORT=587                          # Default; 465 when EMAIL_USE_SSL is on
EMAIL_USE_TLS=true                      # STARTTLS, the default
EMAIL_HOST_USER=workspace
EMAIL_HOST_PASSWORD=...
EMAIL_TIMEOUT=15                        # Seconds per SMTP operation

DEFAULT_FROM_EMAIL="Workspace <noreply@notify.example.com>"
SERVER_EMAIL="Workspace ops <ops@example.com>"   # Django's own error mails
EMAIL_REPLY_TO=support@example.com      # Optional, comma-separated
EMAIL_BASE_URL=https://workspace.example.com     # Public origin, for links in mails
```

For a relay that expects implicit TLS, replace the port and `EMAIL_USE_TLS`
lines - the instance refuses to start with both modes on:

```bash
EMAIL_PORT=465
EMAIL_USE_SSL=true
```

| Variable | Default | Meaning |
|---|---|---|
| `EMAIL_HOST` | empty | SMTP relay. Empty keeps sending off. |
| `EMAIL_BACKEND` | derived | Any Django email backend path. Derived from `EMAIL_HOST`: SMTP when set, the console backend in development, a backend that sends nothing otherwise. |
| `EMAIL_ENABLED` | derived | Force sending off (`false`) while keeping a relay configured. |
| `EMAIL_BASE_URL` | empty | Public origin of the instance, for the links in mails. |
| `EMAIL_RATE_LIMIT_PER_RECIPIENT` | `20` | Mails accepted per address per rolling hour. |
| `EMAIL_RATE_LIMIT_GLOBAL` | `500` | Mails accepted for the whole instance per rolling hour. Keep it under your relay's own quota. |
| `EMAIL_DELIVERY_RETENTION_DAYS` | `90` | Days a send record is kept. |

The SMTP password is redacted from logs and from error reports. Keep it in your
secret store like any other credential.

Delivery happens in a Celery worker: a slow or unreachable relay never holds
up a page. A mail the relay refuses temporarily (a 4xx reply, a timeout,
a dropped connection) is retried five times over about half an hour; a
permanent refusal (5xx) is recorded as failed at once. The worker reads the
same `EMAIL_*` variables as the web process, so set them on both.

In development (`DEBUG` on) there is no worker: the mail goes out inside the
request that sent it, with a single attempt.

### Check it works

In the admin dashboard, the **Outgoing email** panel has a **Send a test
email** button. It mails the address of the signed-in administrator through the
normal path and shows the result once the worker has handled it (reload the
page): *sent*, or the relay's exact error. Every mail the instance sends, test
or not, is listed under **Email > Deliveries** with its feature, status and
error.

## 2. DNS for the sending domain

Mailbox providers (Gmail, Outlook, Yahoo) reject or spam-folder mail that is
not authenticated. Publish three records for the domain in `DEFAULT_FROM_EMAIL`
- in the examples, `notify.example.com`. Your relay's documentation gives the
exact values; the shapes are always these.

**SPF** - which servers may send for the domain. One TXT record on the domain
itself, naming the relay:

```
notify.example.com.  TXT  "v=spf1 include:spf.relay.example -all"
```

**DKIM** - the relay signs every message with a key whose public half you
publish under a *selector*. The relay tells you the selector and the key; the
record lives at `<selector>._domainkey.<domain>`:

```
wksp2026._domainkey.notify.example.com.  TXT  "v=DKIM1; k=rsa; p=MIIBIjANBgkq..."
```

(Many relays give you a CNAME to their own key instead - same place, same
effect, and they rotate the key for you.)

**DMARC** - what receivers do when SPF or DKIM fail, and where they send
reports. Start with `p=none` to collect reports, move to `quarantine` then
`reject` once the reports show only your relay:

```
_dmarc.notify.example.com.  TXT  "v=DMARC1; p=none; rua=mailto:dmarc-reports@example.com; adkim=s; aspf=r"
```

**Alignment** - DMARC passes only if the domain of the `From:` header matches
the domain that DKIM signs for (`d=` in the signature) or the SPF envelope
domain. Configure the relay to sign with `d=notify.example.com` - its "custom
domain" or "domain authentication" setting - and use the same domain in
`DEFAULT_FROM_EMAIL`. A relay signing with its own domain leaves you
unaligned, and DMARC fails however good the SPF record is.

Check a real message with the "Show original" view in Gmail: `SPF: PASS`,
`DKIM: PASS` and `DMARC: PASS` should all be there.

## 3. Bounces

The instance records what the relay answers during the SMTP exchange, nothing
later: a mail the relay accepted and that bounced afterwards still reads *sent*
under **Email > Deliveries**. Look in the relay's own dashboard for bounces and
spam complaints.
