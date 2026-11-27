# Image of the "logrotate" service: rotates every day the logs of nginx,
# uWSGI (with the Django logs) and MariaDB, kept in ./logs on the host.
#
# copytruncate everywhere: the files are copied and emptied in place, so no
# signal has to reach the other containers and the Docker socket is not
# needed (mounting it would give this container root access to the host).
FROM alpine:3.22

RUN apk add --no-cache logrotate tzdata

ENV TZ=Europe/Rome

# Configuration baked in the image: logrotate wants root-owned 0644 files.
COPY logrotate.conf /etc/logrotate.d/gestionetirocini
RUN chmod 0644 /etc/logrotate.d/gestionetirocini \
    && echo "0 0 * * * /usr/sbin/logrotate --force --state /var/lib/logrotate/status /etc/logrotate.d/gestionetirocini" > /etc/crontabs/root \
    && mkdir -p /var/lib/logrotate

CMD ["crond", "-f", "-l", "8"]
