"""Cliente RESTCONF (RFC 8040) para IOS-XE con modelos YANG en JSON.

- Cada payload se construye a partir de un Loopback ya validado y además se
  comprueba contra un esquema mínimo antes de enviarlo (validación de payload).
- PUT es idempotente: aplicar dos veces el mismo estado deja el equipo igual.
- Los errores del equipo (ietf-restconf:errors) se traducen a ErrorRestconf
  con el código HTTP y el mensaje YANG, sin exponer credenciales.
"""
import logging
from typing import Any, Dict, List, Optional
from urllib.parse import quote

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from netdevops.config import Dispositivo
from netdevops.modelo import Loopback

log = logging.getLogger("netdevops.restconf")

YANG_JSON = "application/yang-data+json"
RUTA_INTERFACES = "/data/ietf-interfaces:interfaces"
RUTA_INTERFACES_OPER = "/data/ietf-interfaces:interfaces-state"
RUTA_HOSTNAME = "/data/Cisco-IOS-XE-native:native/hostname"
RUTA_VERSION = "/data/Cisco-IOS-XE-native:native/version"

ESQUEMA_INTERFAZ = {
    "name": str, "description": str, "type": str, "enabled": bool, "ietf-ip:ipv4": dict,
}


class ErrorRestconf(Exception):
    def __init__(self, mensaje: str, status: Optional[int] = None, detalle: str = ""):
        super().__init__(mensaje)
        self.status = status
        self.detalle = detalle


def payload_loopback(lb: Loopback) -> Dict[str, Any]:
    return {
        "ietf-interfaces:interface": {
            "name": lb.nombre,
            "description": lb.descripcion,
            "type": "iana-if-type:softwareLoopback",
            "enabled": True,
            "ietf-ip:ipv4": {"address": [{"ip": lb.ip, "netmask": lb.mascara}]},
        }
    }


def validar_payload(payload: Dict[str, Any]) -> None:
    """Comprueba claves y tipos del payload antes de enviarlo al equipo."""
    errores = []
    interfaz = payload.get("ietf-interfaces:interface")
    if not isinstance(interfaz, dict):
        raise ErrorRestconf("Payload inválido: falta 'ietf-interfaces:interface'")
    for clave, tipo in ESQUEMA_INTERFAZ.items():
        if clave not in interfaz:
            errores.append(f"falta '{clave}'")
        elif not isinstance(interfaz[clave], tipo):
            errores.append(f"'{clave}' debe ser {tipo.__name__}")
    direcciones = interfaz.get("ietf-ip:ipv4", {}).get("address", [])
    if not direcciones or not all({"ip", "netmask"} <= set(d) for d in direcciones):
        errores.append("ipv4.address debe tener ip y netmask")
    if errores:
        raise ErrorRestconf("Payload inválido: " + "; ".join(errores))


class ClienteRestconf:
    def __init__(self, dispositivo: Dispositivo, sesion: Optional[requests.Session] = None):
        self.disp = dispositivo
        self.base = f"https://{dispositivo.host}:{dispositivo.puerto_restconf}/restconf"
        self.sesion = sesion or self._crear_sesion()

    def _crear_sesion(self) -> requests.Session:
        sesion = requests.Session()
        sesion.auth = (self.disp.usuario, self.disp.clave)
        sesion.headers.update({"Accept": YANG_JSON, "Content-Type": YANG_JSON})
        reintentos = Retry(total=3, backoff_factor=1, status_forcelist=(429, 502, 503, 504),
                           respect_retry_after_header=True, raise_on_status=False)
        sesion.mount("https://", HTTPAdapter(max_retries=reintentos))
        if not self.disp.verify:
            # El aviso de urllib3 se reemplaza por un único warning en el log
            requests.packages.urllib3.disable_warnings()  # pylint: disable=no-member
            log.warning("Verificación TLS desactivada para %s (certificado autofirmado del sandbox)",
                        self.disp.host)
        return sesion

    # ------------------------------------------------------------ núcleo
    def _solicitar(self, metodo: str, ruta: str, **kwargs) -> requests.Response:
        url = self.base + ruta
        try:
            r = self.sesion.request(metodo, url, timeout=self.disp.timeout,
                                    verify=self.disp.verify, **kwargs)
        except requests.exceptions.SSLError as exc:
            raise ErrorRestconf(f"Fallo TLS con {self.disp.host}: configure IOSXE_CA_BUNDLE o IOSXE_VERIFY_TLS",
                                detalle=str(exc)[:200]) from exc
        except requests.exceptions.Timeout as exc:
            raise ErrorRestconf(f"Tiempo agotado con {url} (¿sandbox caído o puerto bloqueado?)") from exc
        except requests.exceptions.ConnectionError as exc:
            raise ErrorRestconf(f"No se pudo conectar con {url}", detalle=str(exc)[:200]) from exc
        log.info("RESTCONF %s %s -> %s", metodo, ruta, r.status_code)
        if r.status_code >= 400:
            raise ErrorRestconf(f"{metodo} {ruta} -> HTTP {r.status_code}",
                                r.status_code, self._mensaje_yang(r))
        return r

    @staticmethod
    def _mensaje_yang(r: requests.Response) -> str:
        try:
            errores = r.json()["ietf-restconf:errors"]["error"]
            return "; ".join(e.get("error-message", e.get("error-tag", "")) for e in errores)
        except (ValueError, KeyError, TypeError):
            return {401: "credenciales inválidas", 403: "sin permiso",
                    404: "recurso inexistente"}.get(r.status_code, r.text[:200])

    @staticmethod
    def _ruta_interfaz(nombre: str) -> str:
        return f"{RUTA_INTERFACES}/interface={quote(nombre, safe='')}"

    # ------------------------------------------------------------ consultas
    def hostname(self) -> str:
        return self._solicitar("GET", RUTA_HOSTNAME).json().get("Cisco-IOS-XE-native:hostname", "")

    def version(self) -> str:
        try:
            return str(self._solicitar("GET", RUTA_VERSION).json().get("Cisco-IOS-XE-native:version", ""))
        except ErrorRestconf:
            return ""

    def interfaces(self) -> List[Dict[str, Any]]:
        datos = self._solicitar("GET", RUTA_INTERFACES).json()
        return datos.get("ietf-interfaces:interfaces", {}).get("interface", [])

    def interfaces_oper(self) -> Dict[str, Dict[str, Any]]:
        """Estado operativo por nombre; vacío si el equipo no expone el modelo."""
        try:
            datos = self._solicitar("GET", RUTA_INTERFACES_OPER).json()
        except ErrorRestconf as exc:
            log.warning("interfaces-state no disponible: %s", exc)
            return {}
        lista = datos.get("ietf-interfaces:interfaces-state", {}).get("interface", [])
        return {i["name"]: {"oper-status": i.get("oper-status"), "admin-status": i.get("admin-status")}
                for i in lista}

    def interfaz(self, nombre: str) -> Optional[Dict[str, Any]]:
        try:
            datos = self._solicitar("GET", self._ruta_interfaz(nombre)).json()
        except ErrorRestconf as exc:
            if exc.status == 404:
                return None
            raise
        return datos.get("ietf-interfaces:interface")

    # ------------------------------------------------------------ cambios
    def aplicar_loopback(self, lb: Loopback) -> int:
        payload = payload_loopback(lb)
        validar_payload(payload)
        r = self._solicitar("PUT", self._ruta_interfaz(lb.nombre), json=payload)
        return r.status_code  # 201 creado, 204 ya existía y se reemplazó

    def eliminar_loopback(self, nombre: str) -> bool:
        try:
            self._solicitar("DELETE", self._ruta_interfaz(nombre))
            return True
        except ErrorRestconf as exc:
            if exc.status == 404:
                return False
            raise
