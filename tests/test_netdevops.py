"""Pruebas de netdevops sin red: RESTCONF, NETCONF y Webex se simulan con dobles."""
import json
import xml.etree.ElementTree as ET

import pytest

from netdevops import auditoria, reportes
from netdevops.config import Dispositivo, Webex
from netdevops.modelo import ErrorEstado, Loopback, cargar_estado, validar
from netdevops.netconf import NS_IF, ClienteNetconf, ErrorNetconf, parsear_interfaces, xml_loopback
from netdevops.restconf import ClienteRestconf, ErrorRestconf, payload_loopback, validar_payload
from netdevops.webex import ClienteWebex, ErrorWebex

DISP = Dispositivo(host="sandbox.test", usuario="u", clave="secreta")
LB = Loopback("Loopback3101", "10.31.1.1", "255.255.255.255", "NetDevOps <prueba> & más")


# ------------------------------------------------------------------ dobles
class Respuesta:
    def __init__(self, status=200, cuerpo=None, headers=None):
        self.status_code = status
        self._cuerpo = cuerpo
        self.headers = headers or {}
        self.content = b"" if cuerpo is None else json.dumps(cuerpo).encode()
        self.text = self.content.decode()

    def json(self):
        if self._cuerpo is None:
            raise ValueError("sin cuerpo")
        return self._cuerpo


class SesionFalsa:
    """Responde según (método, fragmento de URL) y guarda cada llamada."""

    def __init__(self, rutas):
        self.rutas, self.llamadas, self.headers = rutas, [], {}
        self.auth = None

    def mount(self, *a):
        pass

    def request(self, metodo, url, **kwargs):
        self.llamadas.append((metodo, url, kwargs))
        for (m, fragmento), respuesta in self.rutas.items():
            if m == metodo and fragmento in url:
                return respuesta
        return Respuesta(404)


# ------------------------------------------------------------------ modelo
def test_estado_deseado_del_repo_es_valido():
    estado = cargar_estado()
    nombres = [lb.nombre for lista in estado.values() for lb in lista]
    assert len(nombres) == len(set(nombres)) >= 3
    assert all(lb.prefijo == 32 for lista in estado.values() for lb in lista)


@pytest.mark.parametrize("dato, error", [
    ({"nombre": "Gi1", "ip": "10.0.0.1", "mascara": "255.255.255.255"}, "LoopbackN"),
    ({"nombre": "Loopback1", "ip": "10.0.0.300", "mascara": "255.255.255.255"}, "IP inválida"),
    ({"nombre": "Loopback1", "ip": "10.0.0.1", "mascara": "255.0.255.0"}, "máscara"),
    ({"nombre": "Loopback1", "ip": "224.0.0.1", "mascara": "255.255.255.255"}, "no utilizable"),
    ({"nombre": "Loopback1", "ip": "10.0.0.1", "mascara": "255.255.255.255",
      "descripcion": "A | B"}, "no compatibles con la CLI"),
])
def test_validacion_rechaza_datos_invalidos(dato, error):
    assert any(error in e for e in validar(dato))


def test_estado_con_duplicados_falla(tmp_path):
    ruta = tmp_path / "estado.yaml"
    ruta.write_text("loopbacks:\n  restconf:\n    - {nombre: Loopback1, ip: 10.0.0.1, mascara: 255.255.255.255}\n"
                    "  netconf:\n    - {nombre: Loopback1, ip: 10.0.0.2, mascara: 255.255.255.255}\n")
    with pytest.raises(ErrorEstado):
        cargar_estado(str(ruta))


# ------------------------------------------------------------------ RESTCONF
def test_payload_cumple_esquema():
    validar_payload(payload_loopback(LB))


def test_payload_incompleto_se_rechaza():
    payload = payload_loopback(LB)
    del payload["ietf-interfaces:interface"]["enabled"]
    with pytest.raises(ErrorRestconf, match="enabled"):
        validar_payload(payload)


def test_restconf_put_idempotente_y_url_codificada():
    sesion = SesionFalsa({("PUT", "interface=Loopback3101"): Respuesta(201)})
    assert ClienteRestconf(DISP, sesion).aplicar_loopback(LB) == 201
    metodo, url, kwargs = sesion.llamadas[0]
    assert url.endswith("/restconf/data/ietf-interfaces:interfaces/interface=Loopback3101")
    assert kwargs["json"]["ietf-interfaces:interface"]["ietf-ip:ipv4"]["address"][0]["ip"] == "10.31.1.1"


def test_restconf_traduce_errores_yang():
    error = {"ietf-restconf:errors": {"error": [{"error-tag": "invalid-value", "error-message": "bad mask"}]}}
    sesion = SesionFalsa({("PUT", "interface="): Respuesta(400, error)})
    with pytest.raises(ErrorRestconf) as exc:
        ClienteRestconf(DISP, sesion).aplicar_loopback(LB)
    assert exc.value.status == 400 and "bad mask" in exc.value.detalle


def test_restconf_eliminar_inexistente_devuelve_false():
    assert ClienteRestconf(DISP, SesionFalsa({})).eliminar_loopback("Loopback9") is False


def test_credenciales_no_aparecen_en_repr():
    assert "secreta" not in repr(DISP)


# ------------------------------------------------------------------ NETCONF
def test_xml_loopback_escapa_descripcion_y_es_valido():
    raiz = ET.fromstring(xml_loopback(LB))
    assert raiz.find(".//{%s}description" % NS_IF).text == LB.descripcion
    assert "<prueba>" not in xml_loopback(LB)  # escapado como &lt;prueba&gt;


def test_xml_delete_usa_operacion_nc():
    assert 'operation="delete"' in xml_loopback(LB, "delete")


def test_parsear_interfaces():
    datos = ('<data xmlns="urn:ietf:params:xml:ns:netconf:base:1.0"><interfaces xmlns="{0}"><interface>'
             '<name>Loopback3102</name><description>d</description><enabled>true</enabled>'
             '<ipv4 xmlns="urn:ietf:params:xml:ns:yang:ietf-ip"><address><ip>10.31.2.1</ip>'
             '<netmask>255.255.255.255</netmask></address></ipv4></interface></interfaces></data>').format(NS_IF)
    assert parsear_interfaces(datos) == [{"name": "Loopback3102", "description": "d", "enabled": "true",
                                          "ip": "10.31.2.1", "netmask": "255.255.255.255"}]


class ManagerFalso:
    def __init__(self, candidate=True, falla=False):
        self.server_capabilities = ["urn:ietf:params:netconf:capability:candidate:1.0"] if candidate else []
        self.falla, self.ops = falla, []
        self.session_id = "42"

    def lock(self, target):
        self.ops.append(("lock", target))

    def unlock(self, target):
        self.ops.append(("unlock", target))

    def edit_config(self, target, config):
        self.ops.append(("edit", target))
        if self.falla:
            raise RuntimeError("rpc-error")

    def validate(self, source):
        self.ops.append(("validate", source))

    def commit(self):
        self.ops.append(("commit",))

    def discard_changes(self):
        self.ops.append(("discard",))

    def close_session(self):
        self.ops.append(("close",))


def test_netconf_candidate_bloquea_valida_y_confirma():
    m = ManagerFalso(candidate=True)
    with ClienteNetconf(DISP, conectar=lambda **kw: m) as nc:
        assert nc.aplicar_loopback(LB) == "candidate"
    assert [o[0] for o in m.ops] == ["lock", "edit", "validate", "commit", "unlock", "close"]


def test_netconf_error_descarta_y_desbloquea():
    m = ManagerFalso(candidate=True, falla=True)
    with ClienteNetconf(DISP, conectar=lambda **kw: m) as nc:
        with pytest.raises(ErrorNetconf):
            nc.aplicar_loopback(LB)
    assert ("discard",) in m.ops and ("unlock", "candidate") in m.ops


def test_netconf_running_cuando_no_hay_candidate():
    m = ManagerFalso(candidate=False)
    with ClienteNetconf(DISP, conectar=lambda **kw: m) as nc:
        assert nc.aplicar_loopback(LB) == "running"
    assert ("lock", "running") in m.ops and ("commit",) not in m.ops


def test_netconf_fallo_de_conexion():
    def falla(**kw):
        raise OSError("refused")
    with pytest.raises(ErrorNetconf, match="No se pudo abrir"):
        with ClienteNetconf(DISP, conectar=falla):
            pass


# ------------------------------------------------------------------ Webex
def test_webex_busca_espacio_por_titulo_y_envia():
    sesion = SesionFalsa({
        ("GET", "/rooms"): Respuesta(200, {"items": [{"id": "R1", "title": "NetDevOps - Inventario"}]}),
        ("POST", "/messages"): Respuesta(200, {"id": "M1"}),
    })
    cliente = ClienteWebex(Webex(token="t"), sesion)
    assert cliente.enviar("hola") == "M1"
    assert sesion.llamadas[-1][2]["json"] == {"roomId": "R1", "markdown": "hola"}
    assert sesion.headers["Authorization"] == "Bearer t"


def test_webex_token_invalido():
    sesion = SesionFalsa({("GET", "/people/me"): Respuesta(401, {})})
    with pytest.raises(ErrorWebex, match="Token"):
        ClienteWebex(Webex(token="t"), sesion).identidad()


def test_webex_recorta_mensajes_largos():
    sesion = SesionFalsa({("POST", "/messages"): Respuesta(200, {"id": "M"})})
    ClienteWebex(Webex(token="t", room_id="R"), sesion).enviar("x" * 10000)
    assert len(sesion.llamadas[0][2]["json"]["markdown"]) < 7100


# ------------------------------------------------------------------ auditoría y reportes
def _foto(interfaces):
    return {"momento": "t", "lector": "restconf", "duracion_s": 0, "hostname": "Cat8000V",
            "version": "17.15", "interfaces": interfaces}


def test_ejecutar_restconf_completo(monkeypatch, tmp_path):
    lb_ok = {"description": LB.descripcion, "enabled": "true", "ip": LB.ip, "netmask": LB.mascara, "oper": "up"}
    fotos = iter([_foto({"Gi1": {"description": "", "enabled": "true", "ip": "10.0.0.1",
                                 "netmask": "255.255.255.0", "oper": "up"}}),
                  _foto({"Gi1": {"description": "", "enabled": "true", "ip": "10.0.0.1",
                                 "netmask": "255.255.255.0", "oper": "up"}, "Loopback3101": lb_ok,
                         "Loopback7": lb_ok})])
    monkeypatch.setattr(auditoria, "tomar_estado", lambda d, lector: next(fotos))
    monkeypatch.setattr(auditoria.ClienteRestconf, "aplicar_loopback", lambda self, lb: 201)
    resultado = auditoria.ejecutar(DISP, "restconf", [LB], "aplicar")
    assert resultado["exito"]
    assert resultado["diff"]["agregadas"] == ["Loopback3101", "Loopback7"]
    assert resultado["fuera_de_plan"] == ["Loopback7"]  # cambio de otro usuario del sandbox

    rutas = reportes.guardar(resultado, str(tmp_path))
    assert json.loads(open(rutas["json"]).read())["exito"] is True
    assert "Loopback3101" in open(rutas["md"]).read()
    assert "&lt;prueba&gt;" in open(rutas["html"]).read()  # HTML escapado


def test_verificar_detecta_diferencias():
    post = {"Loopback3101": {"ip": "10.31.1.9", "netmask": LB.mascara, "description": LB.descripcion}}
    v = auditoria.verificar(post, [LB], "aplicar")
    assert not v[0]["ok"] and "ip actual=10.31.1.9" in v[0]["detalle"]
    assert auditoria.verificar({}, [LB], "eliminar")[0]["ok"]


def test_solo_verificar_no_toca_el_equipo(monkeypatch):
    monkeypatch.setattr(auditoria, "tomar_estado", lambda d, lector: _foto({}))

    def prohibido(*_a, **_k):
        raise AssertionError("verificar no debe enviar cambios")
    monkeypatch.setattr(auditoria.ClienteRestconf, "aplicar_loopback", prohibido)
    monkeypatch.setattr(auditoria.ClienteRestconf, "eliminar_loopback", prohibido)
    resultado = auditoria.ejecutar(DISP, "restconf", [LB], "eliminar", solo_verificar=True)
    assert resultado["exito"] and resultado["accion"] == "verificar-eliminar"
