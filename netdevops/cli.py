"""Punto de entrada: python -m netdevops <comando>

  estado [--lector restconf|netconf]   consulta hostname, versión e interfaces
  validar-estado                        valida estado_deseado.yaml (sin red; útil en CI)
  aplicar --metodo restconf|netconf     pre-check, cambio, post-check, reporte, Webex
  eliminar --metodo restconf|netconf    revierte las loopbacks del método
  verificar --metodo ansible [--accion aplicar|eliminar]  auditoría sin cambios (post-check del playbook)
  webex-prueba                          valida el token y envía un mensaje de prueba
  notificar --mensaje TEXTO [--adjunto RUTA]  envía un aviso a Webex (usado por el pipeline)

Códigos de salida: 0 éxito · 1 verificación fallida · 2 error de configuración o conexión.
"""
import argparse
import logging
import sys

from netdevops import __version__, auditoria, reportes
from netdevops.config import ErrorConfiguracion, dispositivo_desde_entorno, webex_desde_entorno
from netdevops.modelo import ErrorEstado, cargar_estado
from netdevops.netconf import ErrorNetconf
from netdevops.restconf import ErrorRestconf
from netdevops.webex import ClienteWebex, ErrorWebex

log = logging.getLogger("netdevops")
OK, FALLA, ERROR = 0, 1, 2


def _notificar(texto: str, adjunto: str = "") -> None:
    cfg = webex_desde_entorno()
    if cfg is None:
        log.warning("WEBEX_TOKEN no definido: se omite la notificación")
        return
    try:
        cliente = ClienteWebex(cfg)
        if adjunto:
            cliente.enviar_archivo(adjunto, texto)
        else:
            cliente.enviar(texto)
        print(f"Notificación enviada a Webex ({cfg.room_titulo})")
    except ErrorWebex as exc:  # una falla de Webex no invalida el cambio de red
        log.error("No se pudo notificar a Webex: %s", exc)


def cmd_estado(args) -> int:
    foto = auditoria.tomar_estado(dispositivo_desde_entorno(), args.lector)
    print(f"Equipo: {foto['hostname']}  IOS-XE {foto['version']}  "
          f"(leído por {foto['lector'].upper()} en {foto['duracion_s']} s)")
    print(f"{'INTERFAZ':<26} {'IP':<16} {'MÁSCARA':<16} {'ESTADO':<8} DESCRIPCIÓN")
    for nombre, i in sorted(foto["interfaces"].items()):
        print(f"{nombre:<26} {i['ip'] or '-':<16} {i['netmask'] or '-':<16} "
              f"{i['oper'] or '-':<8} {i['description'][:40]}")
    return OK


def cmd_validar_estado(_args) -> int:
    estado = cargar_estado()
    for metodo, lista in estado.items():
        loopbacks = ", ".join(f"{lb.nombre} {lb.ip}/{lb.prefijo}" for lb in lista)
        print(f"{metodo:<9} {loopbacks}")
    print("estado_deseado.yaml válido")
    return OK


def cmd_cambio(args, accion: str, solo_verificar: bool = False) -> int:
    loopbacks = cargar_estado()[args.metodo]
    resultado = auditoria.ejecutar(dispositivo_desde_entorno(), args.metodo, loopbacks, accion,
                                   solo_verificar=solo_verificar)
    rutas = reportes.guardar(resultado)
    print(reportes.resumen_markdown(resultado))
    print(f"\nReportes: {', '.join(rutas.values())}")
    if not args.sin_webex:
        _notificar(reportes.resumen_markdown(resultado), rutas["html"])
    return OK if resultado["exito"] else FALLA


def cmd_webex_prueba(_args) -> int:
    cfg = webex_desde_entorno()
    if cfg is None:
        raise ErrorConfiguracion("Defina WEBEX_TOKEN en .env")
    cliente = ClienteWebex(cfg)
    yo = cliente.identidad()
    print(f"Token válido: {yo.get('displayName')} ({', '.join(yo.get('emails', []))})")
    cliente.enviar(f"🔔 Prueba de integración NetDevOps v{__version__} desde `python -m netdevops`")
    print(f"Mensaje enviado al espacio '{cfg.room_titulo}'")
    return OK


def cmd_notificar(args) -> int:
    if webex_desde_entorno() is None:
        raise ErrorConfiguracion("Defina WEBEX_TOKEN")
    _notificar(args.mensaje, args.adjunto or "")
    return OK


def construir_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="netdevops", description="Automatización NetDevOps IOS-XE")
    p.add_argument("--version", action="version", version="%(prog)s " + __version__)
    p.add_argument("-v", "--verbose", action="store_true", help="registro detallado")
    sub = p.add_subparsers(dest="comando")
    sub.required = True

    s = sub.add_parser("estado")
    s.add_argument("--lector", choices=["restconf", "netconf"], default="restconf")
    s.set_defaults(func=cmd_estado)
    sub.add_parser("validar-estado").set_defaults(func=cmd_validar_estado)
    for nombre, accion in (("aplicar", "aplicar"), ("eliminar", "eliminar")):
        s = sub.add_parser(nombre)
        s.add_argument("--metodo", choices=["restconf", "netconf"], required=True)
        s.add_argument("--sin-webex", action="store_true")
        s.set_defaults(func=lambda a, acc=accion: cmd_cambio(a, acc))
    s = sub.add_parser("verificar")
    s.add_argument("--metodo", choices=["ansible", "restconf", "netconf"], default="ansible")
    s.add_argument("--accion", choices=["aplicar", "eliminar"], default="aplicar",
                   help="estado esperado: loopbacks presentes (aplicar) o ausentes (eliminar)")
    s.add_argument("--sin-webex", action="store_true")
    s.set_defaults(func=lambda a: cmd_cambio(a, a.accion, solo_verificar=True))
    sub.add_parser("webex-prueba").set_defaults(func=cmd_webex_prueba)
    s = sub.add_parser("notificar")
    s.add_argument("--mensaje", required=True)
    s.add_argument("--adjunto")
    s.set_defaults(func=cmd_notificar)
    return p


def main(argv=None) -> int:
    args = construir_parser().parse_args(argv)
    logging.basicConfig(level=logging.INFO if args.verbose else logging.WARNING,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    try:
        return args.func(args)
    except (ErrorConfiguracion, ErrorEstado) as exc:
        print(f"Configuración: {exc}", file=sys.stderr)
    except (ErrorRestconf, ErrorNetconf, ErrorWebex) as exc:
        detalle = getattr(exc, "detalle", "")
        print(f"Error: {exc}{(f' ({detalle})' if detalle else '')}", file=sys.stderr)
    except KeyboardInterrupt:
        print("Interrumpido", file=sys.stderr)
    return ERROR
