FROM python:3.12-slim

RUN echo 'APT::Sandbox::User "root";' > /etc/apt/apt.conf.d/00sandbox && \
    apt-get update && apt-get install -y --no-install-recommends curl unzip tzdata git openssh-client rsync && \
    ARCH=$(uname -m) && \
    case "$ARCH" in \
        x86_64)  RCLONE_ARCH="amd64" ;; \
        aarch64) RCLONE_ARCH="arm64" ;; \
        armv7*)  RCLONE_ARCH="arm-v7" ;; \
    esac && \
    curl -fsSL "https://downloads.rclone.org/rclone-current-linux-${RCLONE_ARCH}.zip" -o /tmp/rclone.zip && \
    unzip /tmp/rclone.zip -d /tmp/rclone && \
    mv /tmp/rclone/*/rclone /usr/local/bin/rclone && \
    chmod +x /usr/local/bin/rclone && \
    rm -rf /tmp/rclone* && \
    apt-get clean && rm -rf /var/lib/apt/lists/*

# AES-256-GCM fuer den IMAP-Passwort-Vault (fest gepinnte Version; Wheels fuer x86_64 und aarch64)
RUN pip install --no-cache-dir --disable-pip-version-check cryptography==50.0.2 && \
    python3 -c "from cryptography.hazmat.primitives.ciphers.aead import AESGCM"

# restic fuer die verschluesselten Archive (feste Version, Pruefsumme je Architektur)
RUN ARCH=$(uname -m) && V=0.18.0 && \
    case "$ARCH" in \
        x86_64)  A=amd64; S=98f6dd8bf5b59058d04bfd8dab58e196cc2a680666ccee90275a3b722374438e ;; \
        aarch64) A=arm64; S=ce18179c25dc5f2e33e3c233ba1e580f9de1a4566d2977e8d9600210363ec209 ;; \
        armv7*)  A=arm;   S=a202b58cb23c7b40e2562d9b0804492f77278bd0d0bf043f5e02951f89c83eb5 ;; \
        *) echo "Architektur $ARCH wird nicht unterstuetzt"; exit 1 ;; \
    esac && \
    curl -fsSL "https://github.com/restic/restic/releases/download/v${V}/restic_${V}_linux_${A}.bz2" -o /tmp/restic.bz2 && \
    echo "${S}  /tmp/restic.bz2" | sha256sum -c - && \
    python3 -c "import bz2; open('/usr/local/bin/restic','wb').write(bz2.open('/tmp/restic.bz2').read())" && \
    chmod 755 /usr/local/bin/restic && rm /tmp/restic.bz2 && restic version

COPY scripts/                     /app/scripts/
COPY web/                         /app/web/
COPY entrypoint.sh                /entrypoint.sh
# liegt fuer den Notfall mit in der Cloud (scripts/cloud_copy.py, emergency)
COPY Dockerfile notfall.sh        /app/bau/

# kein "chmod -R": der Kernel der QNAP beantwortet den dafuer genutzten Systemaufruf (fchmodat2) mit "Bad address"
RUN chmod +x /app/scripts/*.sh /app/scripts/*.py /entrypoint.sh /app/web/server.py && \
    chmod +x /app/web/cgi-bin/*.py && \
    find /app -exec chmod a+rX {} + && \
    mkdir -p /data/config /data/logs /nas

ENV TZ=Europe/Berlin
EXPOSE 18080 18443
ENTRYPOINT ["/entrypoint.sh"]
