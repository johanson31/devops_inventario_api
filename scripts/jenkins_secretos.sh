#!/usr/bin/env bash
# Genera los secretos de Jenkins (JCasC) a partir de .env, con permisos 600.
# La clave del usuario admin de Jenkins se genera al azar la primera vez.
# Uso: scripts/jenkins_secretos.sh && docker compose up -d --build jenkins
set -euo pipefail
cd "$(dirname "$0")/.."
DIR=jenkins/secrets
umask 077
mkdir -p "$DIR"
leer() { grep -E "^$1=" .env | head -1 | cut -d= -f2- | sed -e 's/^"//' -e 's/"$//' -e "s/^'//" -e "s/'$//"; }
for par in iosxe_user:IOSXE_USER iosxe_password:IOSXE_PASSWORD webex_token:WEBEX_TOKEN; do
  archivo="${par%%:*}"; variable="${par##*:}"
  valor="$(leer "$variable")"
  [[ -n "$valor" ]] || { echo "Falta $variable en .env" >&2; exit 2; }
  printf '%s' "$valor" > "$DIR/$archivo"
done
[[ -s "$DIR/jenkins_admin_password" ]] || openssl rand -base64 18 | tr -d '\n' > "$DIR/jenkins_admin_password"
chmod 600 "$DIR"/*
# El usuario jenkins del contenedor es uid 1000; si no coincide con el dueño, se le da
# lectura por ACL (el resto de usuarios sigue sin acceso).
if [[ "$(id -u)" != "1000" ]]; then
  command -v setfacl >/dev/null || sudo apt-get install -y -qq acl >/dev/null
  setfacl -m u:1000:r "$DIR"/*
fi
echo "Secretos de Jenkins listos en $DIR (usuario de Jenkins: admin; su clave está en $DIR/jenkins_admin_password)"
