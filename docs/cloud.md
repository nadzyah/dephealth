# Cloud Deployment

The application runs on [Render](https://render.com), described entirely by
`render.yaml` at the root of this repository. Render calls that file a
Blueprint and reads it from the default branch, so the deployed resources
cannot drift from what is committed: a push that changes the file changes the
deployment.

Everything is on a free plan. There is no payment method on the account, which
is also the reason nothing can quietly start costing money.

## Architecture

```
                         browser
                            |
                       HTTPS, 443
                            |
            +---------------+---------------+
            |                               |
   dephealth.nadzeya.me          api.dephealth.nadzeya.me
   static site                   web service
   built bundle on a CDN         axum in a container
   no instance, never sleeps     listens on 8080 inside
            |                               |
            |                      private network, TLS
            |                               |
            |                      dephealth-db
            |                      Render Postgres 18
            |                      reachable on 5432 only
            |                      from the allowed addresses
            |
      (the bundle calls the API address it was built with)
```

The two tiers are deployed differently on purpose. The browser application is
static files, so it is served from a CDN with no instance behind it and no
cold start. The service is a container, so it holds no replica while nobody is
asking, which is what keeps it inside the free allowance.

The consequence of that second choice is a delay of about a minute on the
first request after fifteen idle minutes. [Keeping The Service
Awake](#keeping-the-service-awake) below removes it without leaving the free
allowance.

## Deployed Resources

| Resource | Type | Plan | Why it is there |
| --- | --- | --- | --- |
| `dephealth-db` | Render Postgres 18 | Free, 1 GB | The managed service. Holds the serving schema |
| `dephealth` | Database inside it | n/a | What the migrations create |
| `dephealth-api` | Web service, Docker runtime | Free | The axum service, built from `api/Dockerfile` |
| `dephealth-web` | Static site | Free | The built bundle, served from a CDN |
| `dephealth.nadzeya.me` | Custom domain on the static site | Included | The public address |
| `api.dephealth.nadzeya.me` | Custom domain on the web service | Included | The address the bundle is built against |
| TLS certificates | Managed, Let's Encrypt | Included | Issued and renewed by Render for both domains |
| `dephealth` | Blueprint | n/a | The sync between `render.yaml` and the three resources above |

That is the complete list. The Hobby workspace includes two custom domains and
both are used.

Each service also keeps its `onrender.com` address alongside the custom one,
so `dephealth-web.onrender.com` and `dephealth-api.onrender.com` continue to
work. They are a fallback rather than part of the published interface.

## Network and Access

| Path | Port | Who may reach it |
| --- | --- | --- |
| Browser to the static site | 443 | Anyone. TLS terminated by Render |
| Browser to the service | 443 | Anyone. TLS terminated by Render |
| Render ingress to the container | 8080 | Render only. The port is not published |
| Service to the database | 5432, private network | The container, by the internal hostname |
| Anything on the internet to the database | 5432 | Only the addresses in the inbound rule list |

That last row needs unpacking, because a managed platform differs here from a
virtual machine.

The database carries an inbound rule list, managed under **dephealth-db →
Networking** and declared in `render.yaml`. It holds the address of the
workstation that applies migrations, and `192.0.2.1/32`, an address reserved
for documentation that routes nowhere and serves as the committed default.
Connections are also protected by TLS and a SCRAM credential, so an address on
the list still needs the password.

Render offers a second list at workspace level, which applies on top of this
one. It belongs to a paid plan and is not in use here.

Neither list governs the private network. The service reaches the database by
its internal hostname whatever the rules say, which is why the deployed system
keeps working while the database is closed to the internet.

Migrations are the one thing needing an exception, because a free plan offers
no shell and no pre-deploy command, so the only machine that can apply them is
a workstation. The procedure is to add that machine's address by hand, run the
migration, and delete the entry again. A later blueprint sync restores the
committed list on its own, which fails in the safe direction.

The container publishes nothing of its own. `API_BIND` is `0.0.0.0:8080`
because inside a container a loopback bind would refuse Render's ingress, and
8080 is reachable from Render's network alone.

## Secrets

Nothing secret is in the repository, and nothing secret is in `render.yaml`.

| Secret | Where it lives | How it got there |
| --- | --- | --- |
| `API_DATABASE_URL` | Service environment, `dephealth-api` | `sync: false` in the blueprint, so Render asks for it once in the dashboard and never reads it from the repository |
| `MANIFEST_SALT` | Service environment, `dephealth-api` | `generateValue: true`, so Render invented it and keeps it. It exists in no file anywhere |
| `API_ADMIN_TOKEN` | Service environment, `dephealth-api` | `generateValue: true`, the same |
| Database administrator password | Render Postgres, shown in the dashboard | Generated by Render when the database was created |
| The three login role passwords | Generated on a workstation, used once | Never transmitted except inside the connection string pasted into the dashboard |

The service never connects as the database administrator. `API_DATABASE_URL`
carries `dephealth_app_login`, one of the three login roles the schema grants
separately, and the administrator connection string is used only from a
workstation to apply migrations. [The role
documentation](../db/roles/README.md) describes what each role may do.

To confirm the repository is clean:

```
grep -rniE '(password|secret|token) *[:=]' render.yaml
```

It returns nothing. The only values the blueprint holds are addresses, plan
names and port numbers.

`MANIFEST_SALT` must not change once a report exists: the fingerprint of a
stored manifest is derived from it, and a new salt stops an existing
fingerprint matching. `generateValue` produces the value once and keeps it
across deployments, which is why it is used rather than a variable set by
hand.

## Before The First Deploy

None of the following costs anything.

1. A GitHub repository holding this code, with `render.yaml` at its root on
   the default branch. Render deploys from a connected repository and not from
   a workstation.
2. A Render account. Sign in with GitHub, create a workspace, choose the
   **Hobby** plan. No card, no phone number and no address are requested at
   any point.
3. `psql` and `sqlx-cli` on the workstation that will apply the migrations.
4. A domain, if the deployment is to have one. Two DNS records are needed and
   they are given in step 7.

## Deploying From Nothing

### 1. Give Render access to the repository

**New → Blueprint** prompts for it. Choose **Only select repositories** and
pick this one alone.

### 2. Create the blueprint

**New → Blueprint**, select the repository, set the branch to the default one,
leave the path as `render.yaml`. Render parses the file and lists what it will
create: one database, one web service, one static site.

It then asks for the value of `API_DATABASE_URL`, because the blueprint marks
it `sync: false`. The database does not exist yet, so enter a placeholder:

```
postgresql://pending:pending@localhost:5432/pending
```

Apply. The database comes up in a couple of minutes and the static site
shortly after. The service builds and then fails, which is correct at this
stage: it constructs its connection pool at startup and exits if it cannot
reach a database, so it will keep restarting until step 5.

### 3. Open the database to the workstation

**dephealth-db → Networking → PostgreSQL Inbound IP Rules → Add source**, with
the workstation's address and `/32` after it:

```fish
curl -s https://api.ipify.org
```

If the workspace list still holds `0.0.0.0/0` this step changes nothing,
because the database is already reachable. Narrowing that list is step 8.

### 4. Apply the schema

Copy the **External Database URL** from the database's Connect panel.

```fish
set -x ADMIN_URL "<the external URL>?sslmode=require"

set -x INGEST_PASSWORD (openssl rand -base64 24)
set -x APP_PASSWORD (openssl rand -base64 24)
set -x PUBLIC_READ_PASSWORD (openssl rand -base64 24)
```

Record those three outside the repository before continuing. Postgres stores
only a SCRAM hash, so none of them can be read back.

```fish
sqlx migrate run --source db/migrations --database-url $ADMIN_URL

psql $ADMIN_URL -v ON_ERROR_STOP=1 \
  -v ingest_password="$INGEST_PASSWORD" \
  -v app_password="$APP_PASSWORD" \
  -v public_read_password="$PUBLIC_READ_PASSWORD" \
  -f db/roles/create_login_roles.sql

psql $ADMIN_URL -v ON_ERROR_STOP=1 \
  -f db/seed/reference.sql \
  -f db/seed/test_data.sql \
  -f db/seed/registry_snapshot.sql

psql $ADMIN_URL -v ON_ERROR_STOP=1 -f db/tests/integrity.sql
```

The last command reports every integrity test passing. If it stops at the privilege
tests with `permission denied to set role`, the grant at the end of
`db/roles/create_login_roles.sql` did not run: a managed server's
administrator is not a superuser, and since PostgreSQL 16 creating a role no
longer carries the right to switch to it.

The free database holds 1 GB, which is ample for the seeded snapshot and far
too small for the full registry. A deployment loaded from real sources needs a
paid plan or a different host.

### 5. Point the service at its own role

Copy the **Internal Database URL**, which is the private-network address, and
take the host out of it. The application password is base64 and may contain
characters a URL reads as structure, so escape them:

```fish
set INTERNAL_HOST "<the host alone, for example dpg-xxxxxxxx-a>"
set enc (string replace -a '+' '%2B' $APP_PASSWORD | string replace -a '/' '%2F')
echo "postgresql://dephealth_app_login:$enc@$INTERNAL_HOST/dephealth?sslmode=require"
```

Paste the result into **dephealth-api → Environment → `API_DATABASE_URL`**,
replacing the placeholder, and save. Render redeploys, this time with the
dependency compile already cached.

### 6. Verify

```fish
curl -fsS https://api.dephealth.nadzeya.me/health/live
curl -fsS https://api.dephealth.nadzeya.me/health/ready
curl -s 'https://api.dephealth.nadzeya.me/api/v1/packages?limit=3'
```

`ready` answers 200 only once the service has reached the database as the
application role, so it is the single check that covers the whole path.

### 7. The domains

Add the two names to the services in `render.yaml`:

```yaml
    domains:
      - dephealth.nadzeya.me
```

Push, which registers them, then create two records at the DNS host:

| Type | Name | Value |
| --- | --- | --- |
| CNAME | `dephealth` | `dephealth-web.onrender.com` |
| CNAME | `api.dephealth` | `dephealth-api.onrender.com` |

Remove any `AAAA` record for those names, and if the zone is on Cloudflare
leave the records unproxied until the certificate is issued. Render verifies
the domains and issues the certificates without further action.

The addresses then move together, in a second push, because the API address
is compiled into the bundle at build time and the service decides for itself
which origins it answers:

| Variable | Service | Value |
| --- | --- | --- |
| `API_PUBLIC_BASE_URL` | `dephealth-api` | `https://dephealth.nadzeya.me` |
| `API_CORS_ORIGINS` | `dephealth-api` | both origins, comma separated |
| `VITE_API_BASE_URL` | `dephealth-web` | `https://api.dephealth.nadzeya.me` |

`API_PUBLIC_BASE_URL` is the address of the browser application and not of the
service, because a report link is opened by the browser application, which
owns the `/r/` route.

Confirm the bundle was rebuilt against the new address rather than falling
back to the development default:

```fish
set asset (curl -s https://dephealth.nadzeya.me/ | grep -oE '/assets/[^"]+\.js' | head -1)
curl -s "https://dephealth.nadzeya.me$asset" | grep -c 'api.dephealth.nadzeya.me'
```

A count of zero means the variable was not present at build time, and the
bundle is calling `http://localhost:8080`.

### 8. Narrow the inbound list

Leave only the addresses that have to reach the database from outside. The
deployment itself needs none of them, because the service connects over the
private network, which this list does not govern. An address belongs here only
while a migration has to be run from that machine.

A later blueprint sync restores the committed list, so an entry added by hand
is removed by the next push. That fails in the safe direction, but it is worth
knowing before a migration stops halfway.

## Keeping The Service Awake

A free web service sleeps after fifteen idle minutes and takes about a minute
to wake. The free allowance is 750 instance hours a month and a full month is
744, so one service can stay awake continuously and remain inside it.

Any free scheduler does the job. Point `cron-job.org` or `uptimerobot.com` at:

```
https://api.dephealth.nadzeya.me/health/live
```

every ten minutes. That endpoint touches no database and allocates nothing, so
the cost of keeping the service warm is one request per ten minutes.

The static site has no instance and never sleeps, so the page itself is always
immediate.

## Reading the Logs

The service logs in JSON, one object per line, through `tracing`. Both
services stream to **Logs** on their dashboard page, which is searchable and
keeps a recent window.

```
dephealth-api → Logs
dephealth-web → Logs   (build output only; a static site runs nothing)
```

Each response carries an `x-request-id`, and the same value appears on every
log line belonging to that request, so a reported failure can be traced from a
browser's network panel to the lines that produced it.

## Removing Everything

Nothing here is a paid resource, so nothing has to be removed to stop a
charge. To remove it anyway:

1. **dephealth → Settings → Delete Blueprint**, which detaches the sync.
2. Delete each of the three resources from its own **Settings** page.
3. Delete the two DNS records.

The free database is deleted on its own thirty days after creation in any
case, with fourteen further days in which it can be recovered by upgrading.
Note the creation date: a deployment that has to outlive that window needs a
paid database or a different host.

## Criterion Table

| Declared in the criterion | Where it is implemented | How to verify |
| --- | --- | --- |
| Public link to the deployed application, reachable throughout the review | `dephealth-web`, served at `dephealth.nadzeya.me`, kept awake as described above | Open it. No credentials needed |
| Repository with visible commit history | This repository | The commit log |
| No keys, passwords or tokens in the repository | `render.yaml` uses `sync: false` and `generateValue`, and `.env` is ignored at `.gitignore:2` | The `grep` under [Secrets](#secrets) returns no values |
| Step by step deployment and configuration, sufficient to reproduce the environment | [Deploying From Nothing](#deploying-from-nothing) | Follow it against an empty Render account |
| Cloud architecture description | [Architecture](#architecture) | The diagram and the resource table |
| List of all deployed resources | [Deployed Resources](#deployed-resources) | Compare against the workspace dashboard, which lists exactly these |
| At least one managed cloud service | Render Postgres 18, `dephealth-db` | Its own dashboard page: version, plan, backups and connection details are all managed by the provider |
| Secrets in a cloud secret store or service environment variables | Service environment of `dephealth-api`, listed under [Secrets](#secrets) | **dephealth-api → Environment** shows them, and the repository holds none of their values |
| Network settings, firewall rules, open ports | [Network and Access](#network-and-access) | **dephealth-db → Networking** lists the inbound rules, and the port table above covers which port each path uses |
| No leftover paid resources after the review | Every resource is on a free plan and the account has no payment method | **Workspace settings → Billing** shows no payment method and nothing billable |
