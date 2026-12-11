"""Flujo de cambio verificado: pre-check -> aplicar -> post-check -> verificación.

1. Pre-check: foto del estado (hostname, interfaces con IP y estado).
2. Aplicar: el cambio por el método elegido (RESTCONF o NETCONF). Ansible
   aplica con su playbook y aquí solo se verifica (método "ansible").
3. Post-check: nueva foto del estado.
4. Verificación: cada interfaz deseada existe con la IP, máscara y
   descripción esperadas (o ya no existe, si se pidió eliminar), y el diff
   pre/post no muestra cambios fuera de lo planificado.
El resultado alimenta el reporte (JSON/Markdown/HTML) y la notificación Webex.
"""
import logging
import time
from datetime import datetime, timezone
from typing import Dict, List

from netdevops.config import Dispositivo
from netdevops.modelo import Loopback
from netdevops.netconf import ClienteNetconf
from netdevops.restconf import ClienteRestconf

log = logging.getLogger("netdevops.auditoria")

Estado = Dict[str, Dict[str, str]]


def _normalizar_restconf(interfaces: List[Dict], oper: Dict[str, Dict]) -> Estado:
    estado = {}
    for i in interfaces:
        direcciones = (i.get("ietf-ip:ipv4") or {}).get("address") or [{}]
        estado[i["name"]] = {
            "description": i.get("description", ""),
            "enabled": str(i.get("enabled", "")).lower(),
            "ip": direcciones[0].get("ip", ""),
            "netmask": direcciones[0].get("netmask", ""),
            "oper": (oper.get(i["name"]) or {}).get("oper-status", ""),
        }
    return estado


def tomar_estado(disp: Dispositivo, lector: str = "restconf") -> Dict:
    """Foto del equipo. `lector` = restconf o netconf (la misma forma de datos)."""
    inicio = time.monotonic()
    if lector == "netconf":
        with ClienteNetconf(disp) as nc:
            info = nc.hostname_y_version()
            estado = {i["name"]: {"description": i["description"], "enabled": i["enabled"],
                                  "ip": i["ip"], "netmask": i["netmask"], "oper": ""}
                      for i in nc.interfaces()}
    else:
        rc = ClienteRestconf(disp)
        info = {"hostname": rc.hostname(), "version": rc.version()}
        estado = _normalizar_restconf(rc.interfaces(), rc.interfaces_oper())
    return {"momento": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "lector": lector, "duracion_s": round(time.monotonic() - inicio, 2),
            "hostname": info.get("hostname", ""), "version": info.get("version", ""),
            "interfaces": estado}


def diferencias(pre: Estado, post: Estado) -> Dict[str, List]:
    comunes = set(pre) & set(post)
    modificadas = []
    for nombre in sorted(comunes):
        cambios = {k: [pre[nombre].get(k), post[nombre].get(k)]
                   for k in ("description", "enabled", "ip", "netmask")
                   if pre[nombre].get(k) != post[nombre].get(k)}
        if cambios:
            modificadas.append({"interfaz": nombre, "cambios": cambios})
    return {"agregadas": sorted(set(post) - set(pre)),
            "eliminadas": sorted(set(pre) - set(post)),
            "modificadas": modificadas}


def verificar(post: Estado, loopbacks: List[Loopback], accion: str) -> List[Dict]:
    verificaciones = []
    for lb in loopbacks:
        actual = post.get(lb.nombre)
        if accion == "eliminar":
            ok, detalle = actual is None, "ausente" if actual is None else "sigue presente"
        elif actual is None:
            ok, detalle = False, "no existe en el equipo"
        else:
            esperado = {"ip": lb.ip, "netmask": lb.mascara, "description": lb.descripcion}
            difiere = {k: (actual.get(k), v) for k, v in esperado.items() if actual.get(k) != v}
            ok = not difiere
            detalle = "coincide" if ok else "difiere: " + ", ".join(
                f"{k} actual={a} esperado={e}" for k, (a, e) in difiere.items())
        verificaciones.append({"interfaz": lb.nombre, "ok": ok, "detalle": detalle})
    return verificaciones


def fuera_de_plan(diff: Dict[str, List], loopbacks: List[Loopback]) -> List[str]:
    """Cambios del diff que no corresponden a las interfaces planificadas."""
    planificadas = {lb.nombre for lb in loopbacks}
    tocadas = set(diff["agregadas"]) | set(diff["eliminadas"]) | {m["interfaz"] for m in diff["modificadas"]}
    return sorted(tocadas - planificadas)


def ejecutar(disp: Dispositivo, metodo: str, loopbacks: List[Loopback], accion: str = "aplicar",
             solo_verificar: bool = False) -> Dict:
    """Pre-check -> cambio -> post-check. Con solo_verificar (o método ansible, que aplica el
    playbook) no se toca el equipo: solo se audita que el estado sea el de `accion`."""
    lector = "netconf" if metodo == "netconf" else "restconf"
    etiqueta = f"verificar-{accion}" if solo_verificar else accion
    resultado = {"metodo": metodo, "accion": etiqueta, "dispositivo": disp.host,
                 "planificado": [lb.a_dict() for lb in loopbacks], "cambios": [], "errores": []}
    inicio = time.monotonic()

    resultado["pre"] = tomar_estado(disp, lector)
    log.info("Pre-check: %d interfaces en %s", len(resultado["pre"]["interfaces"]),
             resultado["pre"]["hostname"])

    if metodo in ("restconf", "netconf") and not solo_verificar:
        _aplicar(disp, metodo, loopbacks, accion, resultado)

    resultado["post"] = tomar_estado(disp, lector)
    resultado["diff"] = diferencias(resultado["pre"]["interfaces"], resultado["post"]["interfaces"])
    resultado["verificacion"] = verificar(resultado["post"]["interfaces"], loopbacks, accion)
    resultado["fuera_de_plan"] = fuera_de_plan(resultado["diff"], loopbacks)
    resultado["duracion_s"] = round(time.monotonic() - inicio, 2)
    resultado["exito"] = (not resultado["errores"]
                          and all(v["ok"] for v in resultado["verificacion"]))
    return resultado


def _aplicar(disp, metodo, loopbacks, accion, resultado) -> None:
    if metodo == "restconf":
        rc = ClienteRestconf(disp)
        for lb in loopbacks:
            try:
                if accion == "eliminar":
                    detalle = "eliminada" if rc.eliminar_loopback(lb.nombre) else "no existía"
                else:
                    detalle = f"HTTP {rc.aplicar_loopback(lb)}"
                resultado["cambios"].append({"interfaz": lb.nombre, "ok": True, "detalle": detalle})
            except Exception as exc:  # se registra y se sigue con las demás
                resultado["cambios"].append({"interfaz": lb.nombre, "ok": False, "detalle": str(exc)})
                resultado["errores"].append(f"{lb.nombre}: {exc}")
    else:
        with ClienteNetconf(disp) as nc:
            for lb in loopbacks:
                try:
                    if accion == "eliminar":
                        datastore = nc.eliminar_loopback(lb)
                    else:
                        datastore = nc.aplicar_loopback(lb)
                    resultado["cambios"].append({"interfaz": lb.nombre, "ok": True,
                                                 "detalle": f"edit-config en {datastore} con lock"})
                except Exception as exc:
                    resultado["cambios"].append({"interfaz": lb.nombre, "ok": False, "detalle": str(exc)})
                    resultado["errores"].append(f"{lb.nombre}: {exc}")
