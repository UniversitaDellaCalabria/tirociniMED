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
11. [Login SAML2 (facoltativo)](#11-login-saml2-facoltativo)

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

In modalità `proxy` l'nginx del container non gestisce HTTPS: riceve le richieste in HTTP da un reverse proxy a monte, che termina HTTPS e ha i certificati. Due casi tipici:

- **nginx sull'host** (lo stesso server dei container): il caso più comune quando il server ospita più servizi;
- **proxy esterno** (es. il proxy di Ateneo): uguale, ma il proxy è su un'altra macchina.

### 9.1 Configurazione dello stack

Nel `.env`:

```
NGINX_MODE=proxy
# Solo su localhost: raggiungibile dall'nginx dell'host, non da fuori.
NGINX_HOST_HTTP_PORT=127.0.0.1:8080
# La porta 443 del container non è usata in modalità proxy, ma il compose la
# pubblica comunque: spostala su una porta libera per non occupare la 443
# dell'nginx dell'host.
NGINX_HOST_HTTPS_PORT=127.0.0.1:8443
# Da dove arrivano le richieste del proxy, viste dal container. Con nginx
# sull'host arrivano dal gateway della rete Docker: va bene il default
# 172.16.0.0/12 (se Docker usa reti 192.168.x, indica quella).
NGINX_TRUSTED_PROXY=172.16.0.0/12
```

Con un **proxy esterno** pubblica invece la porta sull'interfaccia raggiungibile dal proxy (es. `NGINX_HOST_HTTP_PORT=8080`), metti in `NGINX_TRUSTED_PROXY` l'indirizzo del proxy e limita la porta 8080 al solo proxy con il firewall.

Salta il punto 4 (certificati nel container) e avvia con `docker compose up -d`.

### 9.2 nginx sull'host

Certificati sull'host, con il plugin nginx di certbot (rinnovo e reload automatici):

```bash
sudo apt install -y nginx python3-certbot-nginx
```

`/etc/nginx/sites-available/gestionetirocini`:

```nginx
server {
    listen 80;
    listen [::]:80;
    server_name tirocini.example.it;
    return 301 https://$host$request_uri;
}

server {
    listen 443 ssl;
    listen [::]:443 ssl;
    http2 on;
    server_name tirocini.example.it;

    # Scritti da certbot (vedi sotto).
    ssl_certificate     /etc/letsencrypt/live/tirocini.example.it/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/tirocini.example.it/privkey.pem;

    add_header Strict-Transport-Security "max-age=31536000" always;

    # L'importazione delle iscrizioni accetta file fino a 2 MB.
    client_max_body_size 5m;

    location / {
        proxy_pass http://127.0.0.1:8080;
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_read_timeout 120s;
    }
}
```

```bash
sudo ln -s /etc/nginx/sites-available/gestionetirocini /etc/nginx/sites-enabled/
sudo certbot --nginx -d tirocini.example.it     # primo certificato; i rinnovi sono automatici
sudo nginx -t && sudo systemctl reload nginx
```

> Se certbot non trova ancora i file del certificato, commenta temporaneamente il blocco `443`, lancia certbot (che lo configura da sé) e riattivalo.

> [!IMPORTANT]
> Il proxy deve inviare `Host` e `X-Forwarded-Proto: https`: Django li usa per riconoscere il dominio (`DJANGO_ALLOWED_HOSTS`) e per sapere che la richiesta è sicura (cookie, CSRF, link assoluti). Gli URL SAML (`/saml2/...`) passano dallo stesso `location /`, senza configurazioni aggiuntive.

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

## 11. Login SAML2 (facoltativo)

Il servizio può fare da **Service Provider SAML2** verso l'IdP di Ateneo (SPID, CIE, credenziali istituzionali) con [djangosaml2](https://djangosaml2.readthedocs.io/). È già installato nell'immagine; si attiva con **`SAML_ENABLED=1`** nel `.env` e si configura con `saml/settings.py` nella cartella del progetto, montata nel container `web` in sola lettura (`/app/saml`).

| `.env` | Effetto |
|---|---|
| `SAML_ENABLED=0`, `LOCAL_LOGIN_ENABLED=1` | solo login con password (default) |
| `SAML_ENABLED=1`, `LOCAL_LOGIN_ENABLED=1` | login SAML come pagina di login del sito; la password resta valida, anche su `/admin/login/` |
| `SAML_ENABLED=1`, `LOCAL_LOGIN_ENABLED=0` | solo SAML: `/login/` e `/admin/login/` rimandano al login SAML, le sessioni aperte con password non valgono più |

Con `SAML_ENABLED=1` senza `saml/settings.py`, o con entrambi i login spenti, il container `web` non parte e il log spiega perché.

### 11.1 Configurazione

```bash
cd /opt/gestionetirocini
mkdir -p saml/certificates
cp docker/saml/settings.py.example saml/settings.py
nano saml/settings.py
```

Da adattare: `metadata` (URL o file dei metadata dell'IdP), `contact_person`, gli attributi richiesti e `SAML_ATTRIBUTE_MAPPING`, `SAML_CREATE_UNKNOWN_USER`. Il file spiega ogni voce.

> [!IMPORTANT]
> In questo progetto **username = codice fiscale** in maiuscolo (gli studenti importati con le iscrizioni hanno già questo username). Scegli l'attributo dell'IdP che porta il codice fiscale; lo SPID lo invia come `TINIT-<CF>` e il prefisso va tolto prima del confronto.

#### Mappe degli attributi

Le mappe traducono i nomi OID inviati dall'IdP (`urn:oid:...`) nei nomi brevi usati in `SAML_ATTRIBUTE_MAPPING` (`mail`, `sn`, `schacPersonalUniqueID`…). Senza configurazione si usano quelle incluse in pysaml2; per la mappa completa di Ateneo (eduPerson, SCHAC, SPID):

```bash
mkdir -p saml/attribute-maps
curl -fsSL -o saml/attribute-maps/saml_uri.py \
  https://raw.githubusercontent.com/UniversitaDellaCalabria/saml2_sp/main/attribute-maps/saml_uri.py
```

e in `saml/settings.py` togli il commento a `"attribute_map_dir": str(SAML_DIR / "attribute-maps")`.

> [!NOTE]
> La cartella **sostituisce** le mappe di pysaml2: ogni file `.py` al suo interno è caricato come mappa (non metterci altri file, nemmeno `__init__.py`). `saml_uri.py` copre il formato OID, standard per Shibboleth e IDEM; se l'IdP invia anche altri formati, copia lì le mappe corrispondenti da pysaml2 (`saml2/attributemaps/`: `basic.py`, `shibboleth_uri.py`…). Dopo aver cambiato una mappa: `touch saml/settings.py`.

> [!TIP]
> **Attributi richiesti nei metadata** (`optional_attributes` / `required_attributes` di `SAML_CONFIG`): gli IdP basati su pysaml2, come quelli di Ateneo, rilasciano **solo** gli attributi dichiarati, tra quelli che possiedono; senza dichiarazioni rilasciano tutto ciò che la loro politica prevede per l'SP. Dichiarali quindi solo per limitare ciò che ricevi, o per SPID/CIE, dove sono rilasciati solo quelli dichiarati nei metadata registrati. Dopo ogni modifica l'IdP deve ricaricare i metadata dell'SP.

### 11.2 Chiave e certificato del Service Provider

```bash
openssl req -x509 -nodes -newkey rsa:3072 -days 3650 \
  -keyout saml/certificates/private.key -out saml/certificates/public.cert \
  -subj "/CN=tirocini.example.it"

# uWSGI nel container gira come utente "app" (uid/gid 10001), non come te:
# la chiave deve essere leggibile anche da lui.
chmod 644 saml/certificates/private.key
```

I file restano del tuo utente: li gestisci e modifichi normalmente, il container li legge soltanto.

> [!TIP]
> Se sul server ci sono altri utenti o servizi che non devono leggere la chiave, rendila leggibile solo a te e al container (tramite il gruppo 10001):
> `sudo chown $USER:10001 saml/certificates/private.key && chmod 640 saml/certificates/private.key`

> [!WARNING]
> La cartella `saml/` contiene la chiave privata: è esclusa da git e dall'immagine Docker. Includila nei backup del server.

### 11.3 Attivazione e modifiche

Nel `.env` imposta `SAML_ENABLED=1` (e, se vuoi solo SAML, `LOCAL_LOGIN_ENABLED=0`), poi:

```bash
docker compose up -d        # ricrea web con le nuove variabili
```

- Metadata del Service Provider da registrare presso l'IdP: `https://tirocini.example.it/saml2/metadata/`.
- Login: `/saml2/login/`; diventa la pagina di login del sito (`LOGIN_URL`).
- **Modifiche a caldo**: salvando `saml/settings.py`, uWSGI ricarica i worker da solo (`touch-reload`). Se cambi solo certificati o metadata locali, ricarica a mano con `touch saml/settings.py`.
- Con `LOCAL_LOGIN_ENABLED=1` il login con password resta un accesso di emergenza (es. l'amministratore creato all'avvio) se l'IdP non risponde. Con `LOCAL_LOGIN_ENABLED=0` gli amministratori entrano anche in `/admin/` con SAML: il loro utente deve esistere con `is_staff` e username = codice fiscale.
- Per cambiare modalità: modifica `SAML_ENABLED` / `LOCAL_LOGIN_ENABLED` nel `.env` e `docker compose up -d` (le variabili d'ambiente, a differenza di `saml/settings.py`, si leggono solo alla creazione del container).
