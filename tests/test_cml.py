"""Pruebas del laboratorio CML con un cliente virl2_client falso (sin red)."""
import os

import pytest
import yaml

from netdevops import cml
from netdevops.config import BASE_DIR

CRED = {"usuario": "netdevops", "clave": "ClaveDePrueba-123"}
ACCESO = cml.AccesoCml("https://cml.lab", "dev", "secreta")


class NodoFalso:
    def __init__(self, label, definicion):
        self.label, self.node_definition, self.state = label, definicion, "DEFINED_ON_CORE"
        self.configuration = None


class LabFalso:
    def __init__(self, titulo):
        self.id, self.title, self.description = "lab-1", titulo, ""
        self._nodos, self.enlaces, self.acciones = [], [], []

    def create_node(self, label, definicion, x=0, y=0):
        nodo = NodoFalso(label, definicion)
        self._nodos.append(nodo)
        return nodo

    def connect_two_nodes(self, a, b):
        self.enlaces.append((a.label, b.label))

    def nodes(self):
        return list(self._nodos)

    def start(self, wait=None):
        self.acciones.append("start")
        for n in self._nodos:
            n.state = "BOOTED"

    def download(self):
        return yaml.safe_dump({"lab": {"title": self.title}})

    def stop(self, wait=None):
        self.acciones.append("stop")

    def wipe(self, wait=None):
        self.acciones.append("wipe")

    def remove(self):
        self.acciones.append("remove")


class ClienteFalso:
    def __init__(self, url, usuario, clave, ssl_verify=True, imagenes=("iol-xe", "csr1000v")):
        self.labs = []
        imgs = [{"id": i} for i in list(imagenes) + ["external_connector", "unmanaged_switch"]]
        self.definitions = type("D", (), {"node_definitions": staticmethod(lambda: imgs)})()

    def system_info(self):
        return {"version": "2.9.0"}

    def find_labs_by_title(self, titulo):
        return [lab for lab in self.labs if lab.title == titulo]

    def create_lab(self, titulo):
        lab = LabFalso(titulo)
        self.labs.append(lab)
        return lab


def test_topologia_del_repo_es_valida_y_coincide_con_el_inventario():
    topo = cml.cargar_topologia()
    with open(os.path.join(BASE_DIR, "ansible", "inventory", "hosts.yml"), encoding="utf-8") as f:
        inventario = yaml.safe_load(f)["all"]["children"]["cml"]["hosts"]
    assert {n["etiqueta"]: n["ip_gestion"] for n in topo["nodos"]} == \
        {h: v["ansible_host"] for h, v in inventario.items()}


def test_topologia_invalida(tmp_path):
    topo = yaml.safe_load(open(cml.TOPOLOGIA, encoding="utf-8"))
    topo["nodos"][1]["ip_gestion"] = "192.168.1.5"
    ruta = tmp_path / "t.yaml"
    ruta.write_text(yaml.safe_dump(topo))
    with pytest.raises(cml.ErrorCml, match="fuera de la red de gestión"):
        cml.cargar_topologia(str(ruta))


def test_hash_tipo8_formato_y_sin_texto_plano():
    h = cml.hash_tipo8(CRED["clave"], sal="abcdefghijklmn")
    assert h == cml.hash_tipo8(CRED["clave"], sal="abcdefghijklmn")  # determinista con la misma sal
    assert h.startswith("$8$abcdefghijklmn$") and len(h.split("$")[3]) == 43
    config = cml.configuracion_inicial(cml.cargar_topologia(), 0, "iol-xe", CRED)
    assert CRED["clave"] not in config and "secret 8 $8$" in config
    assert "interface Ethernet0/0" in config and "ip address 172.16.12.1 255.255.255.252" in config


def test_crear_arma_la_topologia_y_es_idempotente():
    cliente = cml.ClienteCml(ACCESO, fabrica=ClienteFalso)
    topo = cml.cargar_topologia()
    lab, definicion, creado = cliente.crear(topo, CRED)
    assert creado and definicion == "iol-xe"
    assert [n.label for n in lab.nodes()] == ["internet", "sw-gestion", "r1", "r2"]
    assert lab.enlaces == [("internet", "sw-gestion"), ("sw-gestion", "r1"), ("sw-gestion", "r2"), ("r1", "r2")]
    assert lab.nodes()[0].configuration == "System Bridge"
    assert "hostname r2" in lab.nodes()[3].configuration
    _, _, creado2 = cliente.crear(topo, CRED)
    assert not creado2 and len(cliente.cl.labs) == 1
    cliente.iniciar(lab)
    assert all(f["estado"] == "BOOTED" for f in cliente.resumen(lab, topo))


def test_elige_la_siguiente_imagen_disponible():
    cliente = cml.ClienteCml(ACCESO, fabrica=lambda *a, **k: ClienteFalso(*a, imagenes=("csr1000v",), **k))
    assert cliente.elegir_router(cml.cargar_topologia()) == "csr1000v"
    sin_imagen = cml.ClienteCml(ACCESO, fabrica=lambda *a, **k: ClienteFalso(*a, imagenes=(), **k))
    with pytest.raises(cml.ErrorCml):
        sin_imagen.elegir_router(cml.cargar_topologia())


def test_exportar_y_eliminar(tmp_path):
    cliente = cml.ClienteCml(ACCESO, fabrica=ClienteFalso)
    lab, _, _ = cliente.crear(cml.cargar_topologia(), CRED)
    ruta = cliente.exportar(lab, str(tmp_path))
    assert "NetDevOps-IDAT" in open(ruta, encoding="utf-8").read()
    assert cliente.eliminar("NetDevOps-IDAT") and lab.acciones == ["stop", "wipe", "remove"]
    assert cliente.eliminar("otro-lab") is False


def test_fallo_de_conexion_se_traduce(monkeypatch):
    def falla(*_a, **_k):
        raise ConnectionError("sin VPN")
    with pytest.raises(cml.ErrorCml, match="No se pudo conectar"):
        cml.ClienteCml(ACCESO, fabrica=falla)


def test_credenciales_de_nodos_obligatorias(monkeypatch):
    monkeypatch.delenv("CML_NODE_PASSWORD", raising=False)
    with pytest.raises(Exception, match="CML_NODE_PASSWORD"):
        cml.credenciales_nodos()
    assert "secreta" not in repr(ACCESO)
