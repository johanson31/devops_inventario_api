#!/usr/bin/env bash
# Ejecuta cada trabajo del proyecto en la VM DEVASC y guarda una captura de la terminal
# en docs/evidencias/NN_nombre.png (evidencias del informe). Requiere .env con el sandbox.
# Uso: scripts/capturar_evidencias.sh            (todas)    |    scripts/capturar_evidencias.sh 07 09   (solo esas)
set -uo pipefail
cd "$(dirname "$0")/.."
DIR=docs/evidencias; mkdir -p "$DIR"
set -a; . ./.env; set +a
SOLO=" $* "

captura() {
  sleep 1.5
  if command -v gnome-screenshot >/dev/null; then gnome-screenshot -w -f "$DIR/$1.png"
  elif command -v xfce4-screenshooter >/dev/null; then xfce4-screenshooter -w -s "$DIR/$1.png"
  else import -window root "$DIR/$1.png"; fi
}
paso() {  # paso NN_nombre "Título" comando...
  local id="$1" titulo="$2"; shift 2
  [[ "$SOLO" == "  " || "$SOLO" == *" ${id%%_*} "* ]] || return 0
  clear
  printf '\033[1;36m== %s ==\033[0m   (%s)\n\033[2m$ %s\033[0m\n' "$titulo" "$(date '+%Y-%m-%d %H:%M')" "$*"
  bash -c "$*" 2>&1 | grep -v "Verificación TLS desactivada"
  captura "$id"
}

paso 01_repositorio "Repositorio Git: historial de la rama feature/netdevops" \
  "git log --oneline -15 && git remote -v | head -1"
paso 02_estado_deseado "Validación del estado deseado y de la topología CML (sin red)" \
  "python3 -m netdevops validar-estado && python3 -m netdevops cml validar"
paso 03_pruebas "Pruebas unitarias (pytest)" \
  "python3 -m pytest -q 2>&1 | tail -4"
paso 04_imagenes "Imágenes Docker multi-stage, usuario no-root" \
  "docker image ls --format 'table {{.Repository}}\t{{.Tag}}\t{{.Size}}' | grep -E 'REPOSITORY|^netdevops' | head -8; echo; docker image inspect netdevops:dev --format 'Usuario de netdevops:dev -> {{.Config.User}}'; docker run --rm netdevops:dev --version"
paso 05_restconf_lectura "Lectura del Cat8000v por RESTCONF" \
  "python3 -m netdevops estado --lector restconf"
paso 06_netconf_lectura "Lectura del Cat8000v por NETCONF" \
  "python3 -m netdevops estado --lector netconf"
paso 07_restconf_cambio "Cambio por RESTCONF: pre-check, PUT, post-check, reporte y Webex" \
  "python3 -m netdevops aplicar --metodo restconf"
paso 08_netconf_cambio "Cambio por NETCONF: lock, edit-config, unlock, verificación y Webex" \
  "python3 -m netdevops aplicar --metodo netconf"
paso 09_ansible_playbook "Ansible en contenedor: roles precheck, loopbacks y postcheck" \
  "scripts/ejecutar_contenedor.sh netdevops-ansible:dev playbooks/loopbacks.yml | grep -E '^(TASK|PLAY|ok|changed|skipping|fatal)|sandbox_c8k +:|msg' | tail -24"
paso 10_ansible_idempotencia "Ansible: segunda ejecución sin cambios (idempotencia)" \
  "scripts/ejecutar_contenedor.sh netdevops-ansible:dev playbooks/loopbacks.yml | grep -A1 -E 'TASK \[loopbacks' | grep -v '^--'; scripts/ejecutar_contenedor.sh netdevops-ansible:dev playbooks/loopbacks.yml | tail -3"
paso 11_auditoria "Auditoría independiente del playbook (RESTCONF) y aviso a Webex" \
  "python3 -m netdevops verificar --metodo ansible"
paso 12_inventario "Inventario y cumplimiento de la configuración (Ansible)" \
  "scripts/ejecutar_contenedor.sh netdevops-ansible:dev playbooks/inventario.yml | sed -n '/Resumen del inventario/,/^TASK \[Guardar la ficha/p' | head -24; echo; cat reportes/inventario.csv"
paso 13_respaldo "Mantenimiento: respaldo de running-config" \
  "scripts/ejecutar_contenedor.sh netdevops-ansible:dev playbooks/respaldo.yml | tail -6; ls -lh reportes/respaldos | tail -3"
paso 14_reversion "Reversión por RESTCONF con verificación" \
  "python3 -m netdevops eliminar --metodo restconf"
paso 15_reportes "Reportes de auditoría generados (JSON / Markdown / HTML)" \
  "ls -lt reportes | grep -E 'auditoria|inventario' | head -14"
paso 16_secretos "Gestión de secretos: permisos 600 y fuera de Git" \
  "ls -l .env jenkins/secrets/; echo; git check-ignore -v .env jenkins/secrets/iosxe_password; echo; grep -c PASSWORD .env.example; grep PASSWORD .env.example"
echo "Capturas en $DIR:"; ls -1 "$DIR"
