"""Cliente NETCONF (RFC 6241) con ncclient para IOS-XE.

- Consultas con filtros subtree: solo viaja lo que se pide.
- Cambios con edit-config estructurado (XML generado con ElementTree, nunca
  por concatenación de texto, para que una descripción no rompa el XML).
- Bloqueo del datastore (lock/unlock) mientras se edita: otro cliente no puede
  cambiar la configuración a la mitad de nuestro cambio.
- Si el equipo soporta :candidate se edita el candidato, se valida y se hace
  commit; ante un error se descartan los cambios (discard-changes).
"""
import logging
import xml.etree.ElementTree as ET  # solo construye XML; el parseo usa defusedxml  # nosec B405
from contextlib import contextmanager
from typing import Dict, Iterator, List, Optional

from defusedxml import ElementTree as SafeET  # para PARSEAR respuestas del equipo

from netdevops.config import Dispositivo
from netdevops.modelo import Loopback

log = logging.getLogger("netdevops.netconf")

NS_BASE = "urn:ietf:params:xml:ns:netconf:base:1.0"
NS_IF = "urn:ietf:params:xml:ns:yang:ietf-interfaces"
NS_IP = "urn:ietf:params:xml:ns:yang:ietf-ip"
NS_IANA = "urn:ietf:params:xml:ns:yang:iana-if-type"
NS_NATIVE = "http://cisco.com/ns/yang/Cisco-IOS-XE-native"

FILTRO_INTERFACES = f'<interfaces xmlns="{NS_IF}"/>'
FILTRO_HOSTNAME = f'<native xmlns="{NS_NATIVE}"><hostname/><version/></native>'


class ErrorNetconf(Exception):
    pass


def _filtro_interfaz(nombre: str) -> str:
    raiz = ET.Element("interfaces", xmlns=NS_IF)
    ET.SubElement(ET.SubElement(raiz, "interface"), "name").text = nombre
    return ET.tostring(raiz, encoding="unicode")


def xml_loopback(lb: Loopback, operacion: str = "merge") -> str:
    """<config> para crear/actualizar (merge) o borrar (delete) una loopback."""
    ET.register_namespace("nc", NS_BASE)
    config = ET.Element("{%s}config" % NS_BASE)
    interfaces = ET.SubElement(config, "{%s}interfaces" % NS_IF)
    interfaz = ET.SubElement(interfaces, "{%s}interface" % NS_IF)
    if operacion == "delete":
        interfaz.set("{%s}operation" % NS_BASE, "delete")
    ET.SubElement(interfaz, "{%s}name" % NS_IF).text = lb.nombre
    if operacion != "delete":
        ET.SubElement(interfaz, "{%s}description" % NS_IF).text = lb.descripcion
        tipo = ET.SubElement(interfaz, "{%s}type" % NS_IF)
        tipo.text = "ianaift:softwareLoopback"
        tipo.set("xmlns:ianaift", NS_IANA)
        ET.SubElement(interfaz, "{%s}enabled" % NS_IF).text = "true"
        ipv4 = ET.SubElement(interfaz, "{%s}ipv4" % NS_IP)
        direccion = ET.SubElement(ipv4, "{%s}address" % NS_IP)
        ET.SubElement(direccion, "{%s}ip" % NS_IP).text = lb.ip
        ET.SubElement(direccion, "{%s}netmask" % NS_IP).text = lb.mascara
    return ET.tostring(config, encoding="unicode")


def _texto(elemento: Optional[ET.Element]) -> str:
    return (elemento.text or "").strip() if elemento is not None else ""


def parsear_interfaces(xml_datos: str) -> List[Dict[str, str]]:
    raiz = SafeET.fromstring(xml_datos)
    resultado = []
    for intf in raiz.iter("{%s}interface" % NS_IF):
        ip = intf.find(".//{%s}address/{%s}ip" % (NS_IP, NS_IP))
        mascara = intf.find(".//{%s}address/{%s}netmask" % (NS_IP, NS_IP))
        resultado.append({
            "name": _texto(intf.find("{%s}name" % NS_IF)),
            "description": _texto(intf.find("{%s}description" % NS_IF)),
            "enabled": _texto(intf.find("{%s}enabled" % NS_IF)),
            "ip": _texto(ip),
            "netmask": _texto(mascara),
        })
    return resultado


class ClienteNetconf:
    def __init__(self, dispositivo: Dispositivo, conectar=None):
        self.disp = dispositivo
        self._conectar = conectar  # inyectable para pruebas
        self.m = None

    # ------------------------------------------------------------ conexión
    def __enter__(self) -> "ClienteNetconf":
        conectar = self._conectar
        if conectar is None:
            from ncclient import manager  # carga diferida  # pylint: disable=import-outside-toplevel
            conectar = manager.connect
        try:
            self.m = conectar(host=self.disp.host, port=self.disp.puerto_netconf,
                              username=self.disp.usuario, password=self.disp.clave,
                              hostkey_verify=False, look_for_keys=False, allow_agent=False,
                              device_params={"name": "iosxe"}, timeout=self.disp.timeout)
        except Exception as exc:  # ncclient lanza varios tipos (SSH, auth, timeout)
            raise ErrorNetconf(f"No se pudo abrir la sesión NETCONF con {self.disp.host}:"
                               f"{self.disp.puerto_netconf} ({type(exc).__name__})") from exc
        log.info("Sesión NETCONF %s abierta", getattr(self.m, "session_id", "?"))
        return self

    def __exit__(self, *exc) -> None:
        if self.m is not None:
            try:
                self.m.close_session()
            except Exception:  # la sesión puede estar ya cerrada por el equipo
                log.debug("close_session falló", exc_info=True)

    @property
    def usa_candidate(self) -> bool:
        return any(":candidate" in c for c in self.m.server_capabilities)

    # ------------------------------------------------------------ consultas
    def hostname_y_version(self) -> Dict[str, str]:
        datos = self.m.get_config(source="running", filter=("subtree", FILTRO_HOSTNAME)).data_xml
        raiz = SafeET.fromstring(datos)
        return {"hostname": _texto(raiz.find(".//{%s}hostname" % NS_NATIVE)),
                "version": _texto(raiz.find(".//{%s}version" % NS_NATIVE))}

    def interfaces(self) -> List[Dict[str, str]]:
        datos = self.m.get_config(source="running", filter=("subtree", FILTRO_INTERFACES)).data_xml
        return parsear_interfaces(datos)

    def interfaz(self, nombre: str) -> Optional[Dict[str, str]]:
        datos = self.m.get_config(source="running", filter=("subtree", _filtro_interfaz(nombre))).data_xml
        encontradas = parsear_interfaces(datos)
        return encontradas[0] if encontradas else None

    # ------------------------------------------------------------ cambios
    @contextmanager
    def _bloqueado(self, datastore: str) -> Iterator[None]:
        self.m.lock(target=datastore)
        log.info("Datastore %s bloqueado", datastore)
        try:
            yield
        finally:
            self.m.unlock(target=datastore)
            log.info("Datastore %s desbloqueado", datastore)

    def _editar(self, config_xml: str) -> str:
        datastore = "candidate" if self.usa_candidate else "running"
        with self._bloqueado(datastore):
            try:
                self.m.edit_config(target=datastore, config=config_xml)
                if datastore == "candidate":
                    self.m.validate(source="candidate")
                    self.m.commit()
            except Exception as exc:
                if datastore == "candidate":
                    self.m.discard_changes()
                    log.warning("Cambios descartados en candidate por error")
                raise ErrorNetconf(f"edit-config rechazado: {exc}") from exc
        return datastore

    def aplicar_loopback(self, lb: Loopback) -> str:
        return self._editar(xml_loopback(lb, "merge"))

    def eliminar_loopback(self, lb: Loopback) -> str:
        return self._editar(xml_loopback(lb, "delete"))
