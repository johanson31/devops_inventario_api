"""Configuración por variables de entorno.

Ninguna credencial está en el código: se leen de variables de entorno, que
llegan desde un archivo .env local (permiso 600, excluido de Git), desde
`docker run --env-file`, o desde Jenkins Credentials en el pipeline.
"""
import os
import stat
import warnings
from dataclasses import dataclass, field
from typing import Optional

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ESTADO_DESEADO = os.path.join(os.path.dirname(os.path.abspath(__file__)), "estado_deseado.yaml")


class ErrorConfiguracion(ValueError):
    """Falta un dato obligatorio o tiene un valor inválido."""


def cargar_env(ruta: str = os.path.join(BASE_DIR, ".env")) -> None:
    """Carga CLAVE=valor de .env sin pisar variables ya exportadas."""
    if not os.path.isfile(ruta):
        return
    if stat.S_IMODE(os.stat(ruta).st_mode) & 0o077:
        warnings.warn("{} es legible por otros usuarios; use chmod 600".format(ruta))
    with open(ruta, encoding="utf-8") as archivo:
        for linea in archivo:
            linea = linea.strip()
            if linea and not linea.startswith("#") and "=" in linea:
                clave, valor = linea.split("=", 1)
                os.environ.setdefault(clave.strip(), valor.strip().strip('"').strip("'"))


def _bool(valor: str) -> bool:
    return valor.strip().lower() in ("1", "true", "si", "sí", "yes")


@dataclass(frozen=True)
class Dispositivo:
    host: str
    usuario: str
    clave: str = field(repr=False)          # nunca aparece en repr() ni en logs
    puerto_restconf: int = 443
    puerto_netconf: int = 830
    verificar_tls: bool = False             # el sandbox usa certificado autofirmado
    ca_bundle: Optional[str] = None
    timeout: float = 15.0

    @property
    def verify(self):
        """Valor para requests: ruta a la CA si existe, si no True/False."""
        if self.ca_bundle:
            return self.ca_bundle
        return self.verificar_tls


@dataclass(frozen=True)
class Webex:
    token: str = field(repr=False)
    room_id: str = ""
    room_titulo: str = "NetDevOps - Inventario"


def dispositivo_desde_entorno() -> Dispositivo:
    cargar_env()
    faltan = [v for v in ("IOSXE_HOST", "IOSXE_USER", "IOSXE_PASSWORD") if not os.getenv(v)]
    if faltan:
        raise ErrorConfiguracion("Faltan variables de entorno: {} (ver .env.example)".format(", ".join(faltan)))
    try:
        return Dispositivo(
            host=os.environ["IOSXE_HOST"],
            usuario=os.environ["IOSXE_USER"],
            clave=os.environ["IOSXE_PASSWORD"],
            puerto_restconf=int(os.getenv("IOSXE_RESTCONF_PORT", "443")),
            puerto_netconf=int(os.getenv("IOSXE_NETCONF_PORT", "830")),
            verificar_tls=_bool(os.getenv("IOSXE_VERIFY_TLS", "false")),
            ca_bundle=os.getenv("IOSXE_CA_BUNDLE") or None,
            timeout=float(os.getenv("IOSXE_TIMEOUT", "15")),
        )
    except ValueError as exc:
        raise ErrorConfiguracion("Valor numérico inválido en la configuración: {}".format(exc))


def webex_desde_entorno() -> Optional[Webex]:
    """Devuelve None si Webex no está configurado (las notificaciones se omiten)."""
    cargar_env()
    token = os.getenv("WEBEX_TOKEN", "")
    if not token:
        return None
    return Webex(token=token, room_id=os.getenv("WEBEX_ROOM_ID", ""),
                 room_titulo=os.getenv("WEBEX_ROOM_TITLE", "NetDevOps - Inventario"))


DIR_REPORTES = os.getenv("NETDEVOPS_REPORTES", os.path.join(BASE_DIR, "reportes"))
