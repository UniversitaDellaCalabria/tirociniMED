# 🎓 Gestione Tirocini

![Python](https://img.shields.io/badge/Python-3.13-3776AB?logo=python&logoColor=white)
![Django](https://img.shields.io/badge/Django-6.1-0C4B33?logo=django&logoColor=white)
![Admin](https://img.shields.io/badge/admin-django--unfold-b71918)
![Temi](https://img.shields.io/badge/temi-Bootstrap%20Italia%20%7C%20Tabler-383838)
![Accessibilità](https://img.shields.io/badge/accessibilit%C3%A0-WCAG%202.1%20AA-2e7d32)

Sistema dell'**Università della Calabria** per la gestione dei **tirocini formativi**: configurazione delle strutture ospitanti, prenotazione dei turni, registrazione delle presenze, diario del tirocinio con revisione e validazione.

> [!TIP]
> 📘 **Cerchi come usare il sistema?** La guida per studenti, tutor, responsabili e ufficio tirocini è in **[docs/GUIDA_UTENTE.md](docs/GUIDA_UTENTE.md)**.
> Questo README contiene le informazioni tecniche.

## 🗂️ Indice

- [Funzionalità](#-funzionalità)
- [Architettura](#️-architettura)
- [Installazione](#-installazione)
- [Configurazione](#️-configurazione)
- [Database](#️-database)
- [Docker](#-docker)
- [Temi dell'interfaccia](#-temi-dellinterfaccia)
- [Attività pianificate (cron)](#-attività-pianificate-cron)
- [Log](#-log)
- [Traduzioni](#-traduzioni)
- [Test](#-test)

---

## ✨ Funzionalità

| | Area | In breve |
|---|---|---|
| 🎓 | **Studente** | tirocini in corso e conclusi, attività con avanzamento, prenotazione turni, lista d'attesa, diario validato |
| 🧑‍⚕️ | **Tutor** | giornata con turni e presenze, aggiunta di studenti non prenotati, diario con editor, invio in revisione |
| 🏅 | **Responsabile** | presa in carico, validazione, correzione o restituzione delle voci di diario, storico |
| 🛠️ | **Operatore** | admin con dashboard, inline annidati, importazione iscrizioni (testo o CSV), generatore di turni ricorrenti, correzione presenze |
| 📧 | **Notifiche** | email HTML con identità Unical per prenotazioni, presenze, diario, promemoria e riepiloghi |
| 🧾 | **Tracciabilità** | `created_by` / `updated_by` su ogni oggetto, storico degli stati e delle azioni sul diario |

## 🏗️ Architettura

| App | Contenuto |
|---|---|
| `core` | modelli astratti (timestamp, utente, attivo), utente corrente, temi, dashboard admin, template base |
| `accounts` | utente personalizzato (`AUTH_USER_MODEL`) |
| `structures` | enti, sedi, reparti, tipi di ente |
| `apprenticeship` | tirocini, attività, settori, reparti delle attività con responsabile, tutor |
| `booking` | iscrizioni, turni, prenotazioni, presenze, diario, notifiche, area studente/tutor/responsabile |

> [!NOTE]
> Le regole di business sono in **`booking/services.py`**: le view e l'admin non modificano prenotazioni e diario direttamente, ma chiamano i servizi, che verificano permessi e regole, scrivono lo storico e registrano i log.

## 🚀 Installazione

Requisiti: **Python 3.13** e [**uv**](https://docs.astral.sh/uv/).

```bash
uv sync
.venv/bin/python manage.py migrate
.venv/bin/python manage.py compilemessages --ignore=.venv
.venv/bin/python manage.py createsuperuser
.venv/bin/python manage.py runserver
```

- Frontend: `http://localhost:8000/`
- Amministrazione: `http://localhost:8000/admin/`

## ⚙️ Configurazione

Le impostazioni si danno con **variabili d'ambiente** o in un file di impostazioni locali.

| Impostazione | A cosa serve | Predefinito |
|---|---|---|
| 🐞 `DJANGO_DEBUG` | `0` in produzione | `1` |
| 🔑 `DJANGO_SECRET_KEY` | chiave segreta, obbligatoria con `DJANGO_DEBUG=0` | chiave di sviluppo |
| 🖥️ `DJANGO_ALLOWED_HOSTS` | host ammessi, separati da virgola | nessuno |
| 🎨 `FRONTEND_THEME` | tema dell'interfaccia: `bootstrap_italia`, `dashboard` | `dashboard` |
| 🌐 `SITE_URL` | indirizzo pubblico, per i link nelle email; con `https://` i cookie diventano solo HTTPS | `http://localhost:8000` |
| 🛡️ `DJANGO_CSRF_TRUSTED_ORIGINS` | origini fidate per il CSRF, separate da virgola | `SITE_URL` |
| 🍪 `DJANGO_SESSION_COOKIE_SECURE`, `DJANGO_CSRF_COOKIE_SECURE` | cookie di sessione e CSRF solo su HTTPS | `1` se `SITE_URL` è `https://` |
| ⏱️ `DJANGO_SESSION_EXPIRE_AT_BROWSER_CLOSE` | la sessione termina alla chiusura del browser | `1` |
| ⏳ `DJANGO_SESSION_COOKIE_AGE` | durata massima della sessione, in secondi | `28800` (8 ore) |
| 🔄 `DJANGO_SESSION_SAVE_EVERY_REQUEST` | `1`: la durata riparte a ogni richiesta (è il tempo massimo di inattività); `0`: durata fissa dal login | `1` |
| 🔒 `DJANGO_SECURE_SSL_REDIRECT`, `DJANGO_SECURE_HSTS_SECONDS`, `DJANGO_SECURE_HSTS_INCLUDE_SUBDOMAINS`, `DJANGO_SECURE_HSTS_PRELOAD` | redirect HTTPS e HSTS da Django; di solito li gestisce nginx | `0` |

> [!NOTE]
> Sempre attivi: cookie `HttpOnly` e `SameSite=Lax`, `X-Frame-Options: DENY`, `nosniff`, `Referrer-Policy` e `Cross-Origin-Opener-Policy` `same-origin`. Le sessioni scadute sono cancellate ogni notte alle 3:30 (`clearsessions`, dal cron di uWSGI).
| 🔀 `DJANGO_SECURE_PROXY_SSL_HEADER` | `1` dietro un proxy che imposta sempre `X-Forwarded-Proto` | `0` |
| 📁 `DJANGO_STATIC_ROOT` | cartella in cui `collectstatic` copia i file statici | `staticfiles/` |
| ✉️ `DEFAULT_FROM_EMAIL` | mittente delle email | `webmaster@localhost` |
| 📮 `EMAIL_HOST`, `EMAIL_PORT`, `EMAIL_HOST_USER`, `EMAIL_HOST_PASSWORD`, `EMAIL_USE_TLS`, `EMAIL_USE_SSL` | server SMTP; senza `EMAIL_HOST` le email sono stampate in console | console |
| 🚨 `DJANGO_ADMINS`, `SERVER_EMAIL`, `EMAIL_SUBJECT_PREFIX` | destinatari, mittente e prefisso dell'oggetto delle email sugli errori 500 (vedi [Log](#-log)) | nessuno, `DEFAULT_FROM_EMAIL`, `[Gestione Tirocini]` |
| 📜 `DJANGO_LOG_LEVEL` | livello dei log | `DEBUG` in sviluppo, altrimenti `INFO` |
| 🗄️ `DJANGO_LOG_TO_FILE` | `0` per non scrivere in `logs/` | `1` |

> [!WARNING]
> In produzione imposta `DJANGO_DEBUG=0`, `DJANGO_SECRET_KEY`, `DJANGO_ALLOWED_HOSTS`, il database, `SITE_URL`, `DEFAULT_FROM_EMAIL` e il server di posta. Con Docker sono tutte nel file `.env` (vedi [Docker](#-docker)).

## 🗃️ Database

SQLite in sviluppo; **PostgreSQL** o **MariaDB/MySQL** in produzione, con le variabili `DB_*` (vedi `app/database_config.py`). Il codice usa solo funzionalità portabili, quindi per cambiare database basta cambiare le variabili.

| Variabile | A cosa serve | Predefinito |
|---|---|---|
| `DB_ENGINE` | `sqlite`, `postgresql`, `mysql` / `mariadb` | `sqlite` |
| `DB_NAME` | nome del database (SQLite: percorso del file) | `db.sqlite3` / `gestionetirocini` |
| `DB_USER`, `DB_PASSWORD` | credenziali | vuoti |
| `DB_HOST`, `DB_PORT` | server | `localhost`, porta standard |
| `DB_CONN_MAX_AGE` | secondi di vita di una connessione | `60` |

> [!NOTE]
> Con Docker `DB_NAME`, `DB_USER` e `DB_PASSWORD` servono anche a MariaDB per creare database e utente al primo avvio; `DB_ENGINE`, `DB_HOST` e `DB_PORT` li imposta il compose. In più serve solo `MARIADB_ROOT_PASSWORD`.

Driver (dipendenze opzionali):

```bash
uv sync --extra postgresql   # psycopg
uv sync --extra mysql        # mysqlclient: servono libmariadb-dev (o libmysqlclient-dev) e pkg-config
```

> [!TIP]
> **MariaDB/MySQL**: crea il database in `utf8mb4` (es. `CREATE DATABASE gestionetirocini CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;`). La connessione usa già `utf8mb4` e lo strict mode. Le tabelle dei fusi orari di MariaDB **non** servono: i filtri per giorno convertono i limiti in UTC nel codice (`core/dates.py`).

> [!IMPORTANT]
> Regole per mantenere la portabilità:
> - niente vincoli condizionali (`UniqueConstraint(condition=...)`): MariaDB/MySQL non li creano. Usa un campo nullable `unique` (es. `Organization.tax_code` vuoto = `NULL`, `Site.headquarters_of`);
> - niente lookup `__date`, `__day`, `__month`, `__year` né `date_hierarchy` sui `DateTimeField`: usa `core.dates.local_day_filter` / `local_day_range` e, in admin, `core.admin.LocalDayRangeFilter`;
> - niente SQL scritto a mano.
>
> Prima del rilascio esegui i test anche sul database di produzione (es. `DB_ENGINE=mariadb ... manage.py test`).

## 🐳 Docker

> [!TIP]
> Procedura completa di messa in produzione (server, certificati, aggiornamenti, backup): **[docker/DEPLOY.md](docker/DEPLOY.md)**.

Quattro container, definiti in `docker-compose.yml`:

| Servizio | Immagine | Ruolo |
|---|---|---|
| `db` | `mariadb:10.11` | database (`utf8mb4`), esposto solo su `127.0.0.1` dell'host |
| `web` | `Dockerfile` | Django + uWSGI; all'avvio `collectstatic`, `migrate` e superuser opzionale |
| `nginx` | `nginx:stable-alpine` | file statici e proxy verso uWSGI (protocollo uwsgi) |
| `logrotate` | `docker/logrotate/` | rotazione notturna dei log (30 giorni, compressi) |

```bash
cp .env.example .env             # poi compila .env
mkdir -p logs/nginx logs/uwsgi logs/mysql certbot/www
docker compose up -d --build
```

- **nginx** ha due modalità (`NGINX_MODE`):
  - `standalone`: HTTPS con i certificati Let's Encrypt dell'host (`LETSENCRYPT_DIR/live/DOMAIN_NAME/`); la porta 80 serve solo la challenge di certbot (webroot `./certbot/www`) e il redirect;
  - `proxy`: dietro un reverse proxy che termina HTTPS; IP del client da `X-Forwarded-For` solo se arriva da `NGINX_TRUSTED_PROXY`.
- **Rinnovo dei certificati**: certbot gira sull'host (`certbot renew --webroot -w ./certbot/www`), poi `docker compose exec nginx nginx -s reload`, ad esempio come `--deploy-hook`.
- **Notifiche giornaliere**: le lancia il master di uWSGI (`cron2` in `docker/web/uwsgi.ini`) alle `NOTIFICATIONS_HOUR:NOTIFICATIONS_MINUTE`, ora italiana; non serve un cron sull'host.
- **Log** sull'host in `logs/`: `nginx/`, `uwsgi/` (richieste e log di Django) e `mysql/error.log`. La rotazione usa `copytruncate`, così il container logrotate non ha bisogno del socket Docker.
- uWSGI gira come utente non privilegiato `app` (uid/gid 10001); l'applicazione non riceve la password root di MariaDB.
- **Login**: `SAML_ENABLED=1` attiva il login SAML2 (djangosaml2, sempre installato nell'immagine), configurato da `saml/settings.py`, montato in `/app/saml` in sola lettura insieme a certificati e mappe degli attributi (esempio in `docker/saml/settings.py.example`; salvando il file uWSGI si ricarica da solo). `LOCAL_LOGIN_ENABLED=0` disattiva il login con password, anche su `/admin/login/`: entrambe le pagine di login rimandano a SAML. Almeno uno dei due deve restare attivo, altrimenti l'avvio si ferma con un errore. Fuori da Docker serve `uv sync --extra saml`; i test usano sempre il login locale. Procedura in [DEPLOY.md](docker/DEPLOY.md#11-login-saml2-facoltativo).

> [!TIP]
> Backup del database: `docker compose exec db sh -c 'mariadb-dump -u root -p"$MARIADB_ROOT_PASSWORD" "$MARIADB_DATABASE"' > backup.sql`.

## 🎨 Temi dell'interfaccia

Il tema si sceglie con `FRONTEND_THEME`. Ogni app tiene i template di un tema in `templates/<tema>/` (es. `booking/templates/dashboard/…`): il loader `core.template_loaders.ThemeLoader` li cerca lì per primi.

| Tema | Stile | JavaScript |
|---|---|---|
| 🏛️ `bootstrap_italia` | Bootstrap Italia, stile portale pubblico PA | quello del tema |
| 📊 `dashboard` | Tabler, menu laterale chiaro, tessere riepilogative | solo Bootstrap 5 |

> [!IMPORTANT]
> Le pagine esistono **in una copia per tema**: una modifica a una pagina va riportata in entrambi i temi.

## ⏰ Attività pianificate (cron)

Con Docker il comando parte da solo (vedi [Docker](#-docker)). Altrimenti, una volta al giorno, ad esempio alle 18:

```cron
0 18 * * *  cd /percorso/del/progetto && .venv/bin/python manage.py send_daily_notifications
```

- ⏰ **promemoria** dei turni del giorno dopo, una sola volta per prenotazione;
- 📋 **riepilogo** dei diari da compilare e da rivedere per tutor e responsabili.
- 🗓️ **riepiloghi degli studenti prenotati** programmati in admin (*Turni e studenti → Riepiloghi studenti prenotati*), una sola volta per periodo.

Con `--dry-run` il comando mostra cosa invierebbe, senza inviare né salvare nulla.

## 📜 Log

I logger delle app scrivono in console (raccolta da uWSGI in produzione) e, se `DJANGO_LOG_TO_FILE` è attivo, in `logs/gestionetirocini.log` (file a rotazione). Ogni operazione dei servizi registra chiamata, esito o motivo del rifiuto.

> [!NOTE]
> I log sono raccolti solo dall'Ateneo e **contengono i dati degli utenti**: codice fiscale, cognome, nome ed email accanto all'id (`core/log_format.py`). Prenotazioni, iscrizioni e voci di diario indicano anche lo studente. Esempio: `ActivityUserLogBook#5(status=3) [User#8 RSSMRA80A01D086X Rossi Mario <mario.rossi@unical.it>]: validated by User#3 VRDLGI70A01D086Z Verdi Luigi <luigi.verdi@unical.it> (manager)`. I testi liberi (diario, note) sono indicati solo dalla lunghezza.

| Dove | Cosa | Rotazione |
|---|---|---|
| `logs/gestionetirocini.log` (senza Docker) | log di Django | 5 MB × 10 file |
| `logs/uwsgi/uwsgi.log` (Docker) | richieste, log di Django, notifiche giornaliere | ogni notte, 30 giorni |
| `logs/nginx/access.log`, `error.log` (Docker) | accessi (esclusi gli statici) ed errori di nginx | ogni notte, 30 giorni |
| `logs/mysql/error.log` (Docker) | avvio, arresto ed errori di MariaDB | ogni notte, 30 giorni |
| `docker compose logs` | solo l'output dei container (es. avvio di `web`) | 3 × 10 MB per container |

📧 **Errori 500 per email**: con `DJANGO_DEBUG=0`, gli errori del server e i rifiuti di sicurezza sono inviati agli indirizzi di `DJANGO_ADMINS` (separati da virgola; vuoto = nessuno), dal mittente `SERVER_EMAIL`. Il report è ridotto (`core/error_reporting.py`): metodo e percorso senza parametri, `User#id` e traceback, senza variabili locali né dati della richiesta, così l'email non contiene dati personali.

## 🌍 Traduzioni

I testi sono scritti in inglese nel codice e tradotti in italiano in `locale/it/`.

```bash
.venv/bin/python manage.py makemessages -l it --ignore=.venv
.venv/bin/python manage.py compilemessages --ignore=.venv
```

## 🧪 Test

```bash
.venv/bin/python manage.py test
```

> [!TIP]
> Per provare tutti i temi, esegui i test con ciascun valore di `FRONTEND_THEME` (ad esempio con un modulo di impostazioni che lo imposta e `--settings`).
