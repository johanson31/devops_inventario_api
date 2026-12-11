"""Laboratorio en Cisco Modeling Labs (CML/VIRL 2) con el SDK oficial virl2_client.

La topología vive en topologia_cml.yaml (topología como código). Este módulo:
  * valida el archivo y arma el plan (nodos, enlaces, configuración inicial);
  * crea el lab de forma idempotente (si ya existe con ese título, lo reutiliza);
  * lo enciende, espera a que converja y exporta la topología como evidencia;
  * lo detiene y elimina al terminar (solo el lab con nuestro título).

virl2_client se importa al conectar, así las pruebas usan un cliente falso y el
resto del paquete funciona aunque el SDK no esté instalado.
"""
import base64
import hashlib
import ipaddress
import logging
import os
import secrets
from dataclasses import dataclass, field
from datetime import datetime
from typing import Callable, Dict, List, Optional

import yaml

from netdevops.config import DIR_REPORTES, ErrorConfiguracion, _bool

log = logging.getLogger(__name__)

TOPOLOGIA = os.path.join(os.path.dirname(os.path.abspath(__file__)), "topologia_cml.yaml")

# Nombre de las interfaces de gestión y P2P según la imagen (primera y segunda interfaz)
INTERFACES = {
    "iol-xe": ("Ethernet0/0", "Ethernet0/1"),
    "csr1000v": ("GigabitEthernet1", "GigabitEthernet2"),
    "cat8000v": ("GigabitEthernet1", "GigabitEthernet2"),
    "iosv": ("GigabitEthernet0/0", "GigabitEthernet0/1"),
}

_STD_B64 = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/"
_CISCO_B64 = "./0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz"


class ErrorCml(RuntimeError):
    """Fallo al hablar con el controlador CML o topología inválida."""


@dataclass(frozen=True)
class AccesoCml:
    url: str
    usuario: str
    clave: str = field(repr=False)
    verificar_tls: bool = False
    ca_bundle: Optional[str] = None

    @property
    def ssl_verify(self):
        return self.ca_bundle or self.verificar_tls


def acceso_desde_entorno() -> AccesoCml:
    faltan = [v for v in ("CML_URL", "CML_USER", "CML_PASSWORD") if not os.getenv(v)]
    if faltan:
        raise ErrorConfiguracion(f"Faltan variables para CML: {', '.join(faltan)} (defínalas en .env)")
    return AccesoCml(url=os.environ["CML_URL"].rstrip("/"), usuario=os.environ["CML_USER"],
                     clave=os.environ["CML_PASSWORD"],
                     verificar_tls=_bool(os.getenv("CML_VERIFY_TLS", "false")),
                     ca_bundle=os.getenv("CML_CA_BUNDLE") or None)


def credenciales_nodos() -> Dict[str, str]:
    clave = os.getenv("CML_NODE_PASSWORD", "")
    if len(clave) < 10:
        raise ErrorConfiguracion("Defina CML_NODE_PASSWORD (mínimo 10 caracteres) en .env")
    return {"usuario": os.getenv("CML_NODE_USER", "netdevops"), "clave": clave}


def hash_tipo8(clave: str, sal: Optional[str] = None) -> str:
    """Hash IOS tipo 8 (PBKDF2-HMAC-SHA256, 20000 iteraciones, sal de 14 caracteres)."""
    sal = sal or "".join(secrets.choice(_CISCO_B64) for _ in range(14))
    derivada = hashlib.pbkdf2_hmac("sha256", clave.encode(), sal.encode(), 20000, 32)
    codificada = base64.b64encode(derivada).decode().translate(str.maketrans(_STD_B64, _CISCO_B64))
    return f"$8${sal}${codificada.rstrip('=')}"


# ----------------------------------------------------------------------------- topología
def cargar_topologia(ruta: str = TOPOLOGIA) -> Dict:
    with open(ruta, encoding="utf-8") as archivo:
        topo = yaml.safe_load(archivo) or {}
    errores = []
    nodos = topo.get("nodos") or []
    if len(nodos) != 2:
        errores.append("la topología define exactamente dos routers (r1 y r2)")
    try:
        gestion = ipaddress.IPv4Network(f"{topo['gestion']['gateway']}/{topo['gestion']['mascara']}",
                                        strict=False)
        p2p = ipaddress.IPv4Network(topo["enlace_p2p"])
        if p2p.prefixlen != 30:
            errores.append("enlace_p2p debe ser un /30")
    except (KeyError, TypeError, ValueError) as exc:
        raise ErrorCml(f"topologia_cml.yaml inválido: {exc}") from exc
    etiquetas, ips = set(), set()
    for nodo in nodos:
        etiqueta, ip = str(nodo.get("etiqueta", "")), nodo.get("ip_gestion")
        try:
            if ipaddress.IPv4Address(str(ip)) not in gestion:
                errores.append(f"{etiqueta}: {ip} fuera de la red de gestión {gestion}")
        except ValueError:
            errores.append(f"{etiqueta}: IP de gestión inválida '{ip}'")
        if not etiqueta.isidentifier() or etiqueta in etiquetas or ip in ips:
            errores.append(f"{etiqueta or '<vacío>'}: etiqueta o IP repetida/no válida")
        etiquetas.add(etiqueta)
        ips.add(ip)
    if errores:
        raise ErrorCml("topologia_cml.yaml: " + "; ".join(errores))
    return topo


def configuracion_inicial(topo: Dict, indice: int, definicion: str, credenciales: Dict[str, str]) -> str:
    """Día 0 del router: hostname, gestión, P2P, usuario con hash y SSH."""
    nodo, par = topo["nodos"][indice], topo["nodos"][1 - indice]
    if_gestion, if_p2p = INTERFACES[definicion]
    p2p_ip = list(ipaddress.IPv4Network(topo["enlace_p2p"]).hosts())[indice]
    lineas = [
        f"hostname {nodo['etiqueta']}",
        "no ip domain lookup",
        "ip domain name netdevops.lab",
        f"username {credenciales['usuario']} privilege 15 secret 8 {hash_tipo8(credenciales['clave'])}",
        f"interface {if_gestion}",
        " description Gestion - bridge a la red del sandbox",
        f" ip address {nodo['ip_gestion']} {topo['gestion']['mascara']}",
        " no shutdown",
        f"interface {if_p2p}",
        f" description P2P hacia {par['etiqueta']}",
        f" ip address {p2p_ip} 255.255.255.252",
        " no shutdown",
        f"ip route 0.0.0.0 0.0.0.0 {topo['gestion']['gateway']}",
        "ip ssh version 2",
        "crypto key generate rsa modulus 2048",
        "line vty 0 4",
        " login local",
        " transport input ssh",
        "end",
    ]
    return "\n".join(lineas) + "\n"


# ----------------------------------------------------------------------------- cliente
class ClienteCml:
    def __init__(self, acceso: AccesoCml, fabrica: Optional[Callable] = None):
        self.acceso = acceso
        if fabrica is None:
            try:
                from virl2_client import ClientLibrary  # pylint: disable=import-outside-toplevel
            except ImportError as exc:
                raise ErrorCml("Instale el SDK: pip install virl2-client") from exc
            fabrica = ClientLibrary
        try:
            self.cl = fabrica(acceso.url, acceso.usuario, acceso.clave, ssl_verify=acceso.ssl_verify)
        except Exception as exc:  # el SDK lanza tipos variados (auth, TLS, versión)
            raise ErrorCml(f"No se pudo conectar a CML {acceso.url}: {type(exc).__name__}: {exc}") from exc

    # -- información
    def version(self) -> str:
        return str(self.cl.system_info().get("version", "?"))

    def definiciones(self) -> List[str]:
        return sorted(d.get("id", "") for d in self.cl.definitions.node_definitions())

    def conectores_externos(self) -> List[str]:
        try:
            return [c.get("label") or c.get("device_name", "?")
                    for c in self.cl.system_management.get_external_connectors()]
        except Exception:  # API no disponible en versiones antiguas
            return []

    def elegir_router(self, topo: Dict) -> str:
        disponibles = set(self.definiciones())
        for definicion in topo["router_definiciones"]:
            if definicion in disponibles and definicion in INTERFACES:
                return definicion
        raise ErrorCml(f"Ninguna imagen de router disponible: {topo['router_definiciones']}")

    def buscar_lab(self, titulo: str):
        labs = self.cl.find_labs_by_title(titulo)
        return labs[0] if labs else None

    # -- ciclo de vida
    def crear(self, topo: Dict, credenciales: Dict[str, str]):
        """Crea el lab si no existe. Devuelve (lab, definición del router, creado?)."""
        existente = self.buscar_lab(topo["lab"])
        if existente is not None:
            log.info("El lab %s ya existe (%s): se reutiliza", topo["lab"], existente.id)
            routers = [n for n in existente.nodes() if n.label in {x["etiqueta"] for x in topo["nodos"]}]
            return existente, (routers[0].node_definition if routers else "?"), False
        definicion = self.elegir_router(topo)
        lab = self.cl.create_lab(topo["lab"])
        lab.description = topo.get("descripcion", "")
        conector = lab.create_node("internet", "external_connector", 0, -200)
        conector.configuration = topo["gestion"]["conector"]
        switch = lab.create_node("sw-gestion", "unmanaged_switch", 0, 0)
        lab.connect_two_nodes(conector, switch)
        routers = []
        for indice, nodo in enumerate(topo["nodos"]):
            router = lab.create_node(nodo["etiqueta"], definicion, nodo.get("x", 0), nodo.get("y", 200))
            router.configuration = configuracion_inicial(topo, indice, definicion, credenciales)
            lab.connect_two_nodes(switch, router)  # 1.ª interfaz del router = gestión
            routers.append(router)
        lab.connect_two_nodes(routers[0], routers[1])  # 2.ª interfaz = P2P
        log.info("Lab %s creado con %s", lab.id, definicion)
        return lab, definicion, True

    @staticmethod
    def iniciar(lab) -> None:
        lab.start(wait=True)  # el SDK espera a que todos los nodos estén BOOTED

    @staticmethod
    def resumen(lab, topo: Dict) -> List[Dict]:
        ips = {n["etiqueta"]: n["ip_gestion"] for n in topo["nodos"]}
        return [{"nodo": n.label, "tipo": n.node_definition, "estado": n.state,
                 "ip_gestion": ips.get(n.label, "-")} for n in lab.nodes()]

    @staticmethod
    def exportar(lab, directorio: str = DIR_REPORTES) -> str:
        os.makedirs(directorio, exist_ok=True)
        ruta = os.path.join(directorio, f"cml_topologia_{datetime.now():%Y%m%d_%H%M%S}.yaml")
        with open(ruta, "w", encoding="utf-8") as archivo:
            archivo.write(lab.download())
        os.chmod(ruta, 0o640)
        return ruta

    def eliminar(self, titulo: str) -> bool:
        lab = self.buscar_lab(titulo)
        if lab is None:
            return False
        lab.stop(wait=True)
        lab.wipe(wait=True)
        lab.remove()
        return True
