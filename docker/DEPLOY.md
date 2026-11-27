# 🚀 Deploy con Docker

Guida per mettere in produzione **Gestione Tirocini** su un server Linux (Ubuntu o Debian) con lo stack di `docker-compose.yml`: `db` (MariaDB), `web` (Django + uWSGI), `nginx` e `logrotate`. I dettagli dei container sono nel [README](../README.md#-docker).

> [!NOTE]
> Nei comandi, `tirocini.example.it` è il dominio del servizio e `/opt/gestionetirocini` la cartella del progetto sul server: sostituiscili con i valori reali.

## 🗂️ Indice

1. [Preparare il server](#1-preparare-il-server)
2. [Scaricare il progetto](#2-scaricare-il-progetto)
3. [Configurare il file .env](#3-configurare-il-file-env)
4. [Certificati HTTPS](#4-certificati-https)
5. [Avviare i container](#5-avviare-i-container)
6. [Verifiche dopo l'avvio](#6-verifiche-dopo-lavvio)
7. [Aggiornare l'applicazione](#7-aggiornare-lapplicazione)
8. [Backup e ripristino del database](#8-backup-e-ripristino-del-database)
9. [Dietro un reverse proxy (modalità proxy)](#9-dietro-un-reverse-proxy-modalità-proxy)
10. [Problemi frequenti](#10-problemi-frequenti)

---

## 1. Preparare il server

### Aggiornamenti

```bash
sudo apt update && sudo apt upgrade -y
```

> Se chiede di riavviare dei servizi, conferma il default con Invio.

### Docker Engine e Compose

Dal repository ufficiale di Docker (le versioni nei repository della distribuzione sono spesso vecchie). Esempio per **Ubuntu**; per **Debian** sostituisci `ubuntu` con `debian` negli indirizzi.

```bash
sudo apt install -y ca-certificates curl
sudo install -m 0755 -d /etc/apt/keyrings
sudo curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
sudo chmod a+r /etc/apt/keyrings/docker.asc

echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] \
https://download.docker.com/linux/ubuntu $(. /etc/os-release && echo "${UBUNTU_CODENAME:-$VERSION_CODENAME}") stable" \
  | sudo tee /etc/apt/sources.list.d/docker.list > /dev/null

sudo apt update
sudo apt install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
```

Verifica: `docker compose version`.

### Usare Docker senza sudo (facoltativo)

```bash
sudo usermod -aG docker $USER
```

Poi esci e rientra (o `su - $USER`).

> [!WARNING]
> Il gruppo `docker` equivale a root sul server: aggiungi solo gli utenti che amministrano il servizio.

### Git, certbot e firewall

```bash
sudo apt install -y git certbot
```

Se il server usa `ufw`, apri solo le porte web (e SSH):

```bash
sudo ufw allow OpenSSH
sudo ufw allow 80/tcp
sudo ufw allow 443/tcp
sudo ufw enable
```

> [!NOTE]
> La porta 3306 di MariaDB è pubblicata solo su `127.0.0.1`: non è raggiungibile dall'esterno e non va aperta.

## 2. Scaricare il progetto

```bash
sudo mkdir -p /opt/gestionetirocini
sudo chown $USER: /opt/gestionetirocini
git clone <URL del repository> /opt/gestionetirocini
cd /opt/gestionetirocini
```

> Se il repository è privato, git chiede username e token di accesso.

Crea le cartelle dei log e della challenge di certbot:

```bash
mkdir -p logs/nginx logs/uwsgi logs/mysql certbot/www
```

> [!TIP]
> Non servono `chmod 666` o `777` sulle cartelle dei log: uWSGI apre il suo log come root prima di passare all'utente `app`, e il container `db` assegna `logs/mysql` all'utente di MariaDB a ogni avvio.

## 3. Configurare il file .env

```bash
cp .env.example .env
chmod 600 .env
nano .env
```

Valori da impostare sicuramente:

| Variabile | Valore |
|---|---|
| `DOMAIN_NAME` | il dominio, es. `tirocini.example.it` |
| `DJANGO_ALLOWED_HOSTS` | lo stesso dominio (più domini separati da virgola) |
| `SITE_URL` | `https://` + dominio, usato nei link delle email |
| `DJANGO_SECRET_KEY` | una chiave casuale, vedi sotto |
| `DB_PASSWORD`, `MARIADB_ROOT_PASSWORD` | password robuste e diverse: la prima è dell'utente dell'applicazione, la seconda di root di MariaDB |
| `DB_NAME`, `DB_USER` | nome del database e utente (default `gestionetirocini`) |
| `EMAIL_HOST` e seguenti | server SMTP di Ateneo; senza, le email finiscono solo nel log |
| `DJANGO_ADMINS` | chi riceve per email gli errori del server (500), separati da virgola |
| `DEFAULT_FROM_EMAIL` | mittente delle notifiche |
| `FRONTEND_THEME` | `bootstrap_italia` o `dashboard` |
| `NOTIFICATIONS_HOUR` | ora dell'invio giornaliero delle notifiche (default 18) |

Generare la chiave segreta:

```bash
python3 -c "import secrets; print(secrets.token_urlsafe(50))"
```

Per creare il primo amministratore all'avvio compila `DJANGO_SUPERUSER_USERNAME`, `DJANGO_SUPERUSER_PASSWORD` e `DJANGO_SUPERUSER_EMAIL`. Dopo il primo avvio puoi svuotare la password nel file: l'utente resta.

> [!IMPORTANT]
> Il file `.env` contiene segreti: non va mai messo in git (è già in `.gitignore`).

## 4. Certificati HTTPS

Necessari in modalità `NGINX_MODE=standalone` (nginx esposto direttamente). Se il server sta dietro un reverse proxy che gestisce HTTPS, salta al [punto 9](#9-dietro-un-reverse-proxy-modalità-proxy).

Il procedimento ha due fasi: il **primo certificato** si ottiene con certbot in modalità standalone (nginx non può partire senza certificato), poi i **rinnovi** passano da nginx (webroot) senza fermarlo.

### 4.1 Primo certificato

La porta 80 deve essere libera (nessun container o altro web server avviato):

```bash
sudo certbot certonly --standalone -d tirocini.example.it
```

I file vengono creati in `/etc/letsencrypt/live/tirocini.example.it/`: il nome della cartella deve coincidere con `DOMAIN_NAME`.

### 4.2 Avvia lo stack

Vedi il [punto 5](#5-avviare-i-container). Da qui nginx risponde sulla porta 80 alla challenge di certbot (`certbot/www`) e reindirizza tutto il resto su HTTPS.

### 4.3 Rinnovi automatici

Passa il certificato al metodo webroot e aggiungi l'hook che ricarica nginx:

```bash
sudo certbot reconfigure --cert-name tirocini.example.it \
  --webroot -w /opt/gestionetirocini/certbot/www \
  --deploy-hook "docker exec gestionetirocini-nginx nginx -s reload"
```

> `gestionetirocini-nginx` è `${PROJECT_NAME}-nginx`: adattalo se hai cambiato `PROJECT_NAME`.
> Con versioni di certbot senza `reconfigure` (precedenti alla 2.3), usa lo stesso comando con `certonly` al posto di `reconfigure --cert-name …` e aggiungi `-d tirocini.example.it --force-renewal`.

Prova il rinnovo senza emettere certificati:

```bash
sudo certbot renew --dry-run
```

Il pacchetto `certbot` installa già un timer di systemd che tenta il rinnovo due volte al giorno (i certificati si rinnovano quando mancano meno di 30 giorni alla scadenza).

> [!NOTE]
> Basta `nginx -s reload`, senza riavviare il container: lo stack monta tutta `/etc/letsencrypt`, quindi i collegamenti di `live/` puntano sempre ai file nuovi in `archive/`. Nessuna interruzione del servizio.

## 5. Avviare i container

```bash
cd /opt/gestionetirocini
docker compose up -d --build
```

La prima volta servono alcuni minuti: scaricamento delle immagini e compilazione di `mysqlclient` e uWSGI. All'avvio il container `web`:

1. copia i file statici nel volume condiviso con nginx (`collectstatic`);
2. applica le migrazioni del database (`migrate`);
3. crea l'amministratore, se configurato e non ancora presente;
4. avvia uWSGI.

Il servizio è poi raggiungibile su `https://tirocini.example.it/`, l'amministrazione su `/admin/`.

> [!NOTE]
> Tutti i container hanno `restart: always`: ripartono da soli dopo un riavvio del server, se il servizio Docker è abilitato (`sudo systemctl enable docker`, già attivo di default).

## 6. Verifiche dopo l'avvio

```bash
docker compose ps                       # tutti "running", db "healthy"
docker compose logs -f web              # avvio di Django e uWSGI
tail -f logs/uwsgi/uwsgi.log            # richieste e log dell'applicazione
tail -f logs/nginx/error.log
docker compose exec web python manage.py check --deploy
```

Controlli funzionali:

- [ ] la home e `/admin/` si aprono in HTTPS, con certificato valido;
- [ ] il login all'admin funziona con l'amministratore creato;
- [ ] i file statici (stili, icone) si caricano;
- [ ] le email partono: prova le notifiche senza inviarle con
  `docker compose exec web python manage.py send_daily_notifications --dry-run`.

> [!TIP]
> `check --deploy` segnala ancora HSTS e redirect HTTPS (`security.W004`, `W008`): in modalità standalone li gestisce nginx, quindi si possono ignorare.

## 7. Aggiornare l'applicazione

```bash
cd /opt/gestionetirocini
# 1. backup del database (punto 8)
git pull
docker compose up -d --build
```

Il container `web` viene ricostruito e al riavvio applica le nuove migrazioni e aggiorna i file statici. Gli altri container ripartono solo se cambia la loro configurazione.

Per eliminare le immagini vecchie rimaste dopo gli aggiornamenti:

```bash
docker image prune -f
```

## 8. Backup e ripristino del database

I dati di MariaDB sono nel volume Docker `db_data`, che sopravvive a `docker compose down` (ma **non** a `docker compose down -v`).

Backup:

```bash
mkdir -p backup
docker compose exec -T db sh -c 'mariadb-dump -u root -p"$MARIADB_ROOT_PASSWORD" --single-transaction "$MARIADB_DATABASE"' \
  | gzip > backup/gestionetirocini-$(date +%F).sql.gz
```

Ripristino (sovrascrive i dati attuali):

```bash
gunzip -c backup/gestionetirocini-AAAA-MM-GG.sql.gz \
  | docker compose exec -T db sh -c 'mariadb -u root -p"$MARIADB_ROOT_PASSWORD" "$MARIADB_DATABASE"'
```

> [!TIP]
> Pianifica il backup con il cron dell'host (es. ogni notte) e copia la cartella `backup/` su un altro sistema: un backup sullo stesso server non protegge dalla perdita del server.

## 9. Dietro un reverse proxy (modalità proxy)

Se HTTPS è gestito da un reverse proxy a monte (es. il proxy di Ateneo):

1. nel `.env` imposta `NGINX_MODE=proxy` e `NGINX_TRUSTED_PROXY` con l'indirizzo o la rete del proxy;
2. pubblica solo la porta HTTP, ad esempio `NGINX_HOST_HTTP_PORT=8080`, e configura il proxy perché inoltri a quella porta passando `Host`, `X-Forwarded-For` e `X-Forwarded-Proto: https`;
3. salta il punto 4: certificati e certbot non servono su questo server.

> [!IMPORTANT]
> Il proxy deve inviare `X-Forwarded-Proto: https`: Django lo usa per sapere che la richiesta è sicura (cookie, CSRF, link assoluti).

## 10. Problemi frequenti

| Sintomo | Causa probabile | Soluzione |
|---|---|---|
| nginx si riavvia in continuazione | certificato assente o cartella diversa da `DOMAIN_NAME` | controlla `/etc/letsencrypt/live/<DOMAIN_NAME>/`; vedi `docker compose logs nginx` |
| `web` non parte: `Set DJANGO_SECRET_KEY…` | chiave mancante con `DJANGO_DEBUG=0` | compila `DJANGO_SECRET_KEY` nel `.env` |
| errore 400 Bad Request | dominio non presente in `DJANGO_ALLOWED_HOSTS` | aggiungilo e `docker compose up -d` |
| errore 403 CSRF al login | `SITE_URL` diverso dall'indirizzo usato nel browser | correggi `SITE_URL` (o `DJANGO_CSRF_TRUSTED_ORIGINS`) |
| pagine senza stile | file statici non copiati | `docker compose logs web` (fase `collectstatic`), poi `docker compose restart web` |
| email non ricevute | `EMAIL_HOST` vuoto o SMTP non raggiungibile | con `EMAIL_HOST` vuoto le email sono solo in `logs/uwsgi/uwsgi.log` |
| porta 3306 già in uso | un altro stack MariaDB sullo stesso server | cambia `DB_HOST_PORT` nel `.env` |

## 🔐 SAML (da completare)

Il login SAML di Ateneo non è ancora configurato nel progetto. Quando verrà aggiunto, questa sezione descriverà la generazione del certificato per firmare le richieste e il volume da montare nel container `web`.
