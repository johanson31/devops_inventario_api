"""Punto de entrada: python -m netdevops <comando>

  estado [--lector restconf|netconf]   consulta hostname, versión e interfaces
  validar-estado                        valida estado_deseado.yaml (sin red; útil en CI)
  aplicar --metodo restconf|netconf     pre-check, cambio, post-check, reporte, Webex
  eliminar --metodo restconf|netconf    revierte las loopbacks del método
  verificar --metodo ansible [--accion aplicar|eliminar]  auditoría sin cambios (post-check del playbook)
  webex-prueba                          valida el token y envía un mensaje de prueba
  notificar --mensaje TEXTO [--adjunto RUTA]  envía un aviso a Webex (usado por el pipeline)
  cml diagnostico|crear|estado|exportar|eliminar  laboratorio CML (VIRL 2) con el SDK virl2_client

Códigos de salida: 0 éxito · 1 verificación fallida · 2 error de configuración o conexión.
"""
import argparse
import logging
import sys

from netdevops import __version__, auditoria, cml, reportes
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


def cmd_cml(args) -> int:
    topo = cml.cargar_topologia()
    if args.accion == "validar":  # sin red: útil en CI
        print(f"topologia_cml.yaml válido: lab {topo['lab']}, "
              f"{', '.join(n['etiqueta'] + ' ' + n['ip_gestion'] for n in topo['nodos'])}")
        return OK
    cliente = cml.ClienteCml(cml.acceso_desde_entorno())
    print(f"Controlador CML {cliente.acceso.url} (versión {cliente.version()})")
    if args.accion == "diagnostico":
        print(f"Imágenes de nodo: {', '.join(cliente.definiciones())}")
        print(f"Conectores externos: {', '.join(cliente.conectores_externos()) or '(no informados)'}")
        print(f"Router elegido para el lab: {cliente.elegir_router(topo)}")
        return OK
    if args.accion == "eliminar":
        print("Lab eliminado" if cliente.eliminar(topo["lab"]) else "El lab no existe")
        return OK
    if args.accion == "crear":
        lab, definicion, creado = cliente.crear(topo, cml.credenciales_nodos())
        print(f"Lab {topo['lab']} ({lab.id}) {'creado' if creado else 'ya existía'} · routers {definicion}")
        print("Encendiendo y esperando a que todos los nodos arranquen (puede tardar varios minutos)...")
        cliente.iniciar(lab)
    else:
        lab = cliente.buscar_lab(topo["lab"])
        if lab is None:
            raise cml.ErrorCml(f"No existe el lab {topo['lab']}: ejecute 'cml crear'")
    filas = cliente.resumen(lab, topo)
    for f in filas:
        print(f"  {f['nodo']:<12} {f['tipo']:<20} {f['estado']:<10} {f['ip_gestion']}")
    if args.accion in ("crear", "exportar"):
        ruta = cliente.exportar(lab)
        print(f"Topología exportada: {ruta}")
        if args.accion == "crear" and not args.sin_webex:
            nodos = "\n".join(f"- `{f['nodo']}` {f['tipo']} · {f['estado']} · {f['ip_gestion']}" for f in filas)
            _notificar(f"🧪 **Lab CML listo** · `{topo['lab']}` ({cliente.acceso.url})\n{nodos}", ruta)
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
    s = sub.add_parser("cml", help="laboratorio CML (VIRL 2) con virl2_client")
    s.add_argument("accion", choices=["validar", "diagnostico", "crear", "estado", "exportar", "eliminar"])
    s.add_argument("--sin-webex", action="store_true")
    s.set_defaults(func=cmd_cml)
    return p


def main(argv=None) -> int:
    args = construir_parser().parse_args(argv)
    logging.basicConfig(level=logging.INFO if args.verbose else logging.WARNING,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    try:
        return args.func(args)
    except (ErrorConfiguracion, ErrorEstado) as exc:
        print(f"Configuración: {exc}", file=sys.stderr)
    except (ErrorRestconf, ErrorNetconf, ErrorWebex, cml.ErrorCml) as exc:
        detalle = getattr(exc, "detalle", "")
        print(f"Error: {exc}{(f' ({detalle})' if detalle else '')}", file=sys.stderr)
    except KeyboardInterrupt:
        print("Interrumpido", file=sys.stderr)
    return ERROR
