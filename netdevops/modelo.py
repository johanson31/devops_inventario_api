"""Estado deseado y validación de interfaces antes de enviarlas al equipo.

Validar aquí evita enviar un payload que el router rechazaría (o peor,
aceptaría a medias): nombre de interfaz, IP, máscara y descripción se
comprueban antes de cualquier llamada RESTCONF o NETCONF.
"""
import ipaddress
import re
from dataclasses import asdict, dataclass
from typing import Dict, List

import yaml

from netdevops.config import ESTADO_DESEADO

PATRON_LOOPBACK = re.compile(r"^Loopback(\d{1,10})$")
METODOS = ("restconf", "netconf", "ansible")


class ErrorEstado(ValueError):
    def __init__(self, errores: List[str]):
        self.errores = errores
        super().__init__("; ".join(errores))


@dataclass(frozen=True)
class Loopback:
    nombre: str
    ip: str
    mascara: str
    descripcion: str = ""

    @property
    def numero(self) -> int:
        return int(PATRON_LOOPBACK.match(self.nombre).group(1))

    @property
    def prefijo(self) -> int:
        return ipaddress.IPv4Network("0.0.0.0/{}".format(self.mascara)).prefixlen

    def a_dict(self) -> Dict[str, str]:
        return asdict(self)


def validar(datos: Dict) -> List[str]:
    errores = []
    nombre = str(datos.get("nombre", ""))
    if not PATRON_LOOPBACK.match(nombre):
        errores.append("{}: el nombre debe ser LoopbackN".format(nombre or "<vacío>"))
    try:
        ip = ipaddress.IPv4Address(str(datos.get("ip", "")))
        if ip.is_multicast or ip.is_unspecified or ip.is_loopback:
            errores.append("{}: IP {} no utilizable".format(nombre, ip))
    except ValueError:
        errores.append("{}: IP inválida '{}'".format(nombre, datos.get("ip")))
    try:
        ipaddress.IPv4Network("0.0.0.0/{}".format(datos.get("mascara", "")))
    except ValueError:
        errores.append("{}: máscara inválida '{}'".format(nombre, datos.get("mascara")))
    descripcion = str(datos.get("descripcion", ""))
    if len(descripcion) > 200:
        errores.append("{}: descripción mayor a 200 caracteres".format(nombre))
    # IOS-XE: "|" y "?" son especiales en la CLI y, tras un cambio por CLI (Ansible),
    # la resincronización CLI -> YANG descarta la descripción (verificado en el Cat8kv).
    prohibidos = sorted(set(descripcion) & set("|?"))
    if prohibidos:
        errores.append("{}: descripción con caracteres no compatibles con la CLI: {}".format(
            nombre, " ".join(prohibidos)))
    return errores


def cargar_estado(ruta: str = ESTADO_DESEADO) -> Dict[str, List[Loopback]]:
    """Lee el YAML y devuelve {metodo: [Loopback, ...]} ya validado."""
    with open(ruta, encoding="utf-8") as archivo:
        crudo = yaml.safe_load(archivo) or {}
    resultado, errores, vistos = {}, [], set()
    for metodo in METODOS:
        lista = []
        for item in (crudo.get("loopbacks", {}) or {}).get(metodo, []) or []:
            problemas = validar(item)
            if not problemas and item["nombre"] in vistos:
                problemas = ["{}: definido más de una vez".format(item["nombre"])]
            if problemas:
                errores.extend(problemas)
                continue
            vistos.add(item["nombre"])
            lista.append(Loopback(item["nombre"], str(item["ip"]), str(item["mascara"]),
                                  str(item.get("descripcion", ""))))
        resultado[metodo] = lista
    if errores:
        raise ErrorEstado(errores)
    return resultado
