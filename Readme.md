## Table of Contents

- [Project Requirements](#project-requirements)
- [Setup Without Docker (Linux/MacOS)](#setup-without-docker-linuxmacos)
- [Local media storage](#local-media-storage)
- [Heroku Setup](#heroku-setup)
- [Email in local development (Mailtrap)](#email-in-local-development-mailtrap)
- [Translations](#translations)
- [Setup With Docker (Windows)](#setup-with-docker-windows)
- [Management Commands](#management-commands)
- [Contributing](#contributing)
- [License](#license)

## Project Requirements
- Python 3.12
- PostgreSQL 14+ (Django 6 minimum; production runs PostgreSQL 18 + PostGIS 3.6) with the `postgis` extension enabled (see below)
- GeoDjango native libraries: GDAL, GEOS, PROJ (GDAL ≥ 3.0; any compatible recent version works — exact parity with production is not required)
- A Python virtual environment (`venv`)
- Docker Desktop (required on Windows, optional everywhere else)
- PyCharm (recommended) or any IDE of your choice

## Setup Without Docker (Linux/MacOS)
1. Install PostgreSQL 14+ (18 recommended, to match production) and PostGIS, with `pg_config` (PostgreSQL dev tools).
   On MacOS, [Postgres.app](https://postgresapp.com) ships PostgreSQL + PostGIS out of the box.
2. Install the GeoDjango native libraries (GDAL, GEOS, PROJ)
```bash
# On MacOS (GDAL pulls in GEOS and PROJ as dependencies)
brew install gdal
```
```bash
# On Linux
sudo apt-get update
sudo apt-get install gdal-bin libgdal-dev libgeos-dev libproj-dev
```
3. Create database on your system and enable `postgis` extension
```bash
sudo -u postgres psql
CREATE USER bg_user WITH PASSWORD 'bg_password';
ALTER USER bg_user CREATEDB;
CREATE DATABASE boardgamers OWNER bg_user;
\q
sudo -u postgres psql boardgamers
CREATE EXTENSION postgis;
\q
```
4. Make a copy of `.env_template`, name it `.env`, and add the right values.
   `GDAL_LIBRARY_PATH` / `GEOS_LIBRARY_PATH` must point to the libraries on your machine: the
   template has the Linux paths; on MacOS remove them to use the defaults in
   `boardGames/local_settings.py`, or set them to e.g.
   `/Applications/Postgres.app/Contents/Versions/latest/lib/libgdal.dylib` and `.../libgeos_c.dylib`.
   Optional integrations (Telegram bot, web push/VAPID, BGG API) read `TELEGRAM_*`, `VAPID_*` and
   `BGG_API_TOKEN` (see `boardGames/settings.py`); leave them unset if you don't need them.
5. Create and activate the virtual environment, then install the project's dependencies
```bash
python3.12 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
```
6. Run migrations
```bash
python manage.py migrate
```
7. (Optional) Fill the database with sample data
```bash
python manage.py populate_db
```
8. Run Django Server
```bash
python manage.py runserver
```

## Local media storage

With `boardGames.local_settings`, uploads go to `media/` by default. Django serves them under
`/media/` when `DEBUG=True`. Filesystem mode works without AWS credentials.

To test uploads against `boardgamers-staging-public`, set `USE_S3=True` in `.env` and configure
staging credentials with `AWS_S3_ACCESS_KEY_ID` and `AWS_S3_SECRET_ACCESS_KEY`. The selected
backend also reads existing uploads.

If a local database references files that exist only in S3, as a restored production dump does,
set `MEDIA_FALLBACK_URL` to the bucket's public media URL, for example
`MEDIA_FALLBACK_URL=https://boardgamers-prod-public.s3.amazonaws.com/media/`. Files missing from
`media/` are then read from the bucket, while uploads still go to `media/`: nothing is written to
S3 and no credentials are needed. Without it, missing local files return 404; you can also copy
the files you need into `media/`, preserving their paths relative to the bucket's `media/` prefix.

Uploaded images use `ManagedImageField` together with `ManagedImagesModel` (already inherited
by `DateTimeModel`). Covers, game images, avatars and affiliation logos share this lifecycle.
For a new image such as a banner cover, use `ManagedImageField(max_side=COVER_MAX_SIDE, ...)`
on a model inheriting `DateTimeModel`; normalization and cleanup are then automatic.

Opaque resized images use JPEG; transparent images keep their alpha channel in PNG. The crop
editor follows the same rule: extra space is white for opaque images, transparent otherwise.
Stored names get a unique suffix, so a deleted file's URL is never reused. Existing files are not rewritten
when other model fields are edited.

Replaced, cleared and deleted images are removed from the configured storage only after the
database transaction commits, and only when no image field still references the same file in
that storage. This includes files shared by different models. Avoid `QuerySet.update()` and raw
SQL for image replacements, since they bypass the model lifecycle; `resize_images` explicitly
uses the shared cleanup service for its bulk updates. Cleanup does not scan historical orphan
files, and uploads written before an outer transaction rolls back may still need a later audit.

S3 development credentials also need `s3:DeleteObject` for cleanup of unreferenced media files.

Use a dedicated IAM identity for development. This example permits listing the staging bucket
and managing objects under `media/`. `ListBucket` lets S3 return a 404 when the storage backend
checks a new filename, and `PutObjectAcl` permits uploads with `public-read` on buckets that allow
ACLs. See [HeadObject permissions](https://docs.aws.amazon.com/AmazonS3/latest/API/API_HeadObject.html)
and [PutObject permissions](https://docs.aws.amazon.com/AmazonS3/latest/API/API_PutObject.html).

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Effect": "Allow",
      "Action": "s3:ListBucket",
      "Resource": "arn:aws:s3:::boardgamers-staging-public"
    },
    {
      "Effect": "Allow",
      "Action": ["s3:GetObject", "s3:PutObject", "s3:PutObjectAcl", "s3:DeleteObject", "s3:AbortMultipartUpload"],
      "Resource": "arn:aws:s3:::boardgamers-staging-public/media/*"
    },
    {
      "Effect": "Deny",
      "Action": "s3:*",
      "Resource": ["arn:aws:s3:::boardgamers-prod-public", "arn:aws:s3:::boardgamers-prod-public/*"]
    }
  ]
}
```

## Heroku Setup

The production app is `boardgamers` (stack `heroku-26`, Heroku Postgres with PostGIS, Heroku Scheduler).
The Heroku pipeline is connected to `master`: **every push to `master` is deployed to production**.
Migrations run automatically in the release phase (`release: ./manage.py migrate` in the `Procfile`).

### PostGIS
```
heroku pg:psql DATABASE_URL -a <app-name>
CREATE EXTENSION postgis;
```
Heroku docs [HERE](https://devcenter.heroku.com/articles/heroku-postgres-extensions-postgis-full-text-search#postgis)

### GDAL / GEOS / PROJ (geo libraries)
The geo libraries are provided by the [heroku-geo-buildpack](https://github.com/heroku/heroku-geo-buildpack),
which must be added **before** the Python buildpack:
```bash
heroku buildpacks:add --index 1 https://github.com/heroku/heroku-geo-buildpack.git
heroku buildpacks:add heroku/python
```

#### Versions
By default the buildpack installs the latest version available for the current stack — this is the
recommended setup. You can optionally pin versions via config vars, **but only to versions that are
prebuilt for your stack** (see the buildpack's [available versions](https://github.com/heroku/heroku-geo-buildpack#available-versions)):
```bash
heroku config:set GDAL_VERSION=3.12.3 GEOS_VERSION=3.14.1 PROJ_VERSION=9.8.1 -a <app-name>
```

> ⚠️ **When upgrading the Heroku stack** (e.g. `heroku-24` → `heroku-26`): pinned versions that are
> not prebuilt for the new stack will fail the build with a `curl 403` error. Either update the
> config vars to versions available for the new stack, or unset them to use the defaults:
> ```bash
> heroku config:unset GDAL_VERSION GEOS_VERSION PROJ_VERSION -a <app-name>
> ```
> Then **purge the build cache** before redeploying (otherwise the failed download is reused):
> ```bash
> heroku builds:cache:purge -a <app-name>   # requires: heroku plugins:install heroku-builds
> ```

## Email in local development (Mailtrap)

For local development, emails are sent via [Mailtrap](https://mailtrap.io), an SMTP sandbox that captures outgoing emails without delivering them.

1. Sign up at [mailtrap.io](https://mailtrap.io) and create an inbox
2. Copy the SMTP credentials from your inbox and add them to `.env`:
   ```
   EMAIL_HOST=sandbox.smtp.mailtrap.io
   EMAIL_HOST_USER=<your-user>
   EMAIL_HOST_PASSWORD=<your-password>
   EMAIL_PORT=2525
   ```
3. All emails sent by the app will appear in your Mailtrap inbox

> In production, replace these with your SMTP provider credentials (e.g. AWS SES).

## Translations
To extract translatable strings (ignoring the virtualenv), run:
```
python manage.py makemessages -l it --no-location -i "venv/*"
```
Add your translations, then, in order to compile locales run:
```
python manage.py compilemessages
```

> **Why `--no-location`.** Without it the `.po` stores a `#: file:line` comment
> for every string; when code moves, those line numbers shift and the file
> shows a huge diff even when no translation changed. `--no-location` drops
> those comments so the diff only reflects real string changes. Trade-off: you
> lose the "where is this string used" context that tools like Poedit rely on.
> Use it **consistently** — mixing runs with and without the flag flips all the
> location comments back and forth. The first run after adopting it produces a
> one-time large diff that strips the existing location comments.
>
> `venv/*` is the only ignore that matters here (the virtualenv lives at
> `./venv`); there is no top-level `static/`, `migrations/`, or `node_modules/`
> to skip. Both `django.po` **and** the compiled `django.mo` are committed to
> git — production does not recompile them.

---

## Setup With Docker (Windows)

### 1. Environment variables

1. Copy the file `.env_template` and rename it to `.env`, and add the right values (secret key, AWS, reCAPTCHA, ...).

2. The database settings and the GDAL/GEOS paths for the container come from `.env_docker`
   (loaded by `docker-compose.yml`) and take precedence over `.env`: there `DB_HOST=db`, because
   Docker containers reach each other by service name, not `localhost`.

### 2. Build and start Docker containers
From the project root, run:
```bash
docker compose up -d
```
This command will:
- Build the Docker images
- Start the Django container (`web`)
- Start the PostgreSQL + PostGIS container (`db`)
- Apply migrations automatically

> **Upgrading from the old PostgreSQL 16 setup.** The database now runs PostgreSQL 18 + PostGIS 3.6
> (same as production) on a new volume, `postgres18_data`. Your old data is not migrated: after
> `docker compose up -d` the database starts empty, so run `populate_db` again (step 3). The old
> volume can then be removed with `docker volume ls` / `docker volume rm <project>_postgres_data`.

Wait until both of the containers are built.
You can verify their status with:
```bash
docker compose ps
```
### 3. Populate the database

Enter the `web` container:
```bash
docker compose exec web bash
```

Inside the container, run the following command to populate the database:
```bash
python manage.py populate_db
```

### 4. PyCharm configuration (optional)
The following steps are recommended for proper debugging and execution using **PyCharm**.

#### 4.1 Open the project folder in **PyCharm**.

#### 4.2 Configure the Docker Compose interpreter
Go to:
```bash
Settings → Project → Python Interpreter → Add Interpreter
```
Select:
```bash
Docker Compose
```
Then configure:
- Compose file: `docker-compose.yml`
- Service: `web`
- Python interpreter path: keep default
- Environment variables: keep default

Click **Next** and then **Apply**.

PyCharm will now use Python directly from the Docker container.

### 5. Run the project
If the containers are already running:

- Simply press the Run ▶️ or Debug 🐞 button in PyCharm.

If containers are not running, start them first using one of the following options:
```bash
docker compose up -d
```
or via **Docker Desktop UI**.

### 6. Access the application
Once Django is running, open your browser:
```bash
http://localhost:8000
```

### Notes
- Django runs inside Docker, not on your local machine.
- Always use 0.0.0.0:8000 inside containers.
- If environment variables change, restart containers:
```bash
docker compose up -d
```
- If Dockerfile or dependencies change:
```bash
docker compose up -d --build
```

If you need to access the container terminal, you can use:
```bash
docker compose exec web bash
```


## Management Commands

### Production Scheduled Jobs
In production, the following commands are scheduled via Heroku Scheduler:
- `update_table_status`: Runs **Hourly at :00**
- `send_comment_digests`: Runs **Hourly at :30**
- `send_queued_notifications`: Runs **Every 10 minutes**
- `cleanup_old_notifications`: Runs **Daily at 3:00 AM UTC**

The database is also backed up daily at 03:00 UTC by the `Heroku PG Backup` GitHub Actions workflow
(`.github/workflows/heroku-pg-backup.yml`).

### Utility Commands

Run with `python manage.py [command-name]`

- `setup_ses_template`
  - Creates or updates the AWS SES templates of the bulk emails, one per language (new table, tables
    added, events and festivals).
  - **Usage**: Run this after deploying a change to the base email template, to the templates of
    those emails or to their translations, and before the first send of a new template.

- `populate_db`
  - **Usage**: Run this **only locally** to generate test data in your local database.

- `seed_ui_personas [--reset]`
  - Creates one demo user for each audience (newcomer, player, member, location manager and a
    festival organizer who manages no location) and three locations: a shop open to everyone,
    an association with members-only tables and one that runs its nights as events. Adds tables,
    events, a festival and a pending membership. Runs only
    with `DEBUG`. The emails are printed at the end; the password is in
    `webapp/services/ui_personas.py`. `--reset` deletes the demo data and creates it again.

- `audit_legacy_events [--output FILE | --check-ready]` and `map_legacy_events <file> [--apply]`
  - Move the events created before organizing locations (legacy events) to the new model. The audit
    writes a JSON report with a blank `mapping` for each event; once reviewed, `map_legacy_events`
    checks it (dry run by default) and with `--apply` writes it in one transaction. Events keep
    their IDs, URLs, tables, catalog and participants. `--check-ready` fails while any event still
    has no organizer.
  - **Mapping**: `organizer_location_id` and a `classification`:
    - `standalone`: an event of its own;
    - `festival_child` with a `festival_slug`: an initiative of that festival;
    - `new_festival`: creates the festival equivalent to the event (name, description, cover,
      venue, days, contacts, owner, managers and sponsors), with the event as its first
      initiative. Optional: `festival_slug` (the event's slug by default), `festival_type`
      (`festival`, `fair` or `convention`) and `site_banner` (an inactive site banner, for a
      festival still to come). A published event makes a published festival, which needs
      `--approved-by <admin username>`, opening and closing times and a complete venue
      (`venue_location_id`, or `venue_name` with the event's address and coordinates).
      `festival_child` rows in the same report can join it. No notifications are sent.

- `send_test_new_table_email <recipient>`
  - Sends a test "new table" email through the SES template, to check subject/body after `setup_ses_template`.

- `manage_notifications`
  - Used to manage and clean up notifications.
  - **Functionality**: Can set notifications as read, sent, or delete them.

- `seed_faqs [--clear]`
  - Populates FAQ categories and questions (Italian and English). `--clear` deletes the existing ones first.

- `fill_missing_bgg_data [--dry-run]`
  - Fills missing game info (players, playtime, weight, year) from BoardGameGeek for games with a `bgg_code`.

- `flag_bgg_expansions [--dry-run]`
  - Sets `Game.is_expansion` from BoardGameGeek for games with a `bgg_code`. New imports set it on their own.

- `setup_telegram_bot`
  - Registers the bot's command list with Telegram. Run it when the bot commands change.

## Contributing

Pull requests are welcome: read [CONTRIBUTING.md](CONTRIBUTING.md) before opening one.
To report a security issue, see [SECURITY.md](SECURITY.md).

## License

Board Gamers is free software, released under the [GNU Affero General Public License v3.0](LICENSE).
