#!/usr/bin/env bash
# Lanza el job netdevops-pipeline por la API REST de Jenkins y sigue la consola.
# La clave del admin se lee del archivo de secretos (nunca se escribe en la línea de comandos).
# Uso: scripts/jenkins_ejecutar.sh [METODO] [ACCION]     (por defecto: restconf aplicar)
set -euo pipefail
cd "$(dirname "$0")/.."
URL=http://localhost:8080; JOB=netdevops-pipeline
METODO="${1:-restconf}"; ACCION="${2:-aplicar}"
NETRC=$(mktemp); COOKIES=$(mktemp); trap 'rm -f "$NETRC" "$COOKIES"' EXIT
printf 'machine localhost login admin password %s\n' "$(cat jenkins/secrets/jenkins_admin_password)" > "$NETRC"
C=(curl -sfg --netrc-file "$NETRC" -b "$COOKIES" -c "$COOKIES")
CRUMB=$("${C[@]}" "$URL/crumbIssuer/api/json" | python3 -c 'import json,sys;d=json.load(sys.stdin);print(d["crumbRequestField"]+":"+d["crumb"])')
SIGUIENTE=$("${C[@]}" "$URL/job/$JOB/api/json" | python3 -c 'import json,sys;print(json.load(sys.stdin)["nextBuildNumber"])')
if "${C[@]}" "$URL/job/$JOB/api/json?tree=property[parameterDefinitions[name]]" | grep -q METODO; then
  "${C[@]}" -X POST -H "$CRUMB" "$URL/job/$JOB/buildWithParameters" --data "METODO=$METODO&ACCION=$ACCION&DESPLEGAR=true"
else   # primera ejecución: Jenkins aún no conoce los parámetros del Jenkinsfile (usa los valores por defecto)
  "${C[@]}" -X POST -H "$CRUMB" "$URL/job/$JOB/build"
fi
echo "Build #$SIGUIENTE en cola ($METODO/$ACCION) -> $URL/job/$JOB/$SIGUIENTE/"
until "${C[@]}" "$URL/job/$JOB/$SIGUIENTE/api/json" >/dev/null 2>&1; do sleep 3; done
INICIO=0
while :; do
  RESP=$(curl -s --netrc-file "$NETRC" -D - "$URL/job/$JOB/$SIGUIENTE/logText/progressiveText?start=$INICIO")
  printf '%s' "$RESP" | sed '1,/^\r$/d'
  INICIO=$(printf '%s' "$RESP" | grep -i '^X-Text-Size:' | tr -dc '0-9')
  printf '%s' "$RESP" | grep -qi '^X-More-Data: true' || break
  sleep 3
done
"${C[@]}" "$URL/job/$JOB/$SIGUIENTE/api/json?tree=result" | python3 -c 'import json,sys;r=json.load(sys.stdin)["result"];print("RESULTADO:",r);sys.exit(0 if r=="SUCCESS" else 1)'
