#!/usr/bin/env bash
# Ejecuta una imagen de netdevops y copia los reportes generados a ./reportes.
# Usa docker create + cp en lugar de montar volúmenes: funciona igual desde la
# VM y desde Jenkins (cuyo workspace no existe como ruta en el host Docker).
#
# Uso: scripts/ejecutar_contenedor.sh IMAGEN [argumentos...]
# Las credenciales se pasan con -e VAR (sin valor): Docker toma el valor del
# entorno actual, así nunca aparecen en la línea de comandos ni en `ps`.
set -euo pipefail
IMAGEN="$1"; shift
DESTINO="${REPORTES_DIR:-reportes}"
mkdir -p "$DESTINO"
VARS=(IOSXE_HOST IOSXE_USER IOSXE_PASSWORD IOSXE_RESTCONF_PORT IOSXE_NETCONF_PORT IOSXE_SSH_PORT
      IOSXE_VERIFY_TLS IOSXE_TIMEOUT WEBEX_TOKEN WEBEX_ROOM_ID WEBEX_ROOM_TITLE)
ARGS_ENV=()
for v in "${VARS[@]}"; do [[ -n "${!v:-}" ]] && ARGS_ENV+=(-e "$v"); done

CID=$(docker create "${ARGS_ENV[@]}" --cap-drop ALL --security-opt no-new-privileges:true "$IMAGEN" "$@")
trap 'docker rm -f "$CID" >/dev/null 2>&1 || true' EXIT
set +e
docker start -a "$CID"
CODIGO=$?
set -e
docker cp "$CID:/app/reportes/." "$DESTINO/" 2>/dev/null || true
exit "$CODIGO"
