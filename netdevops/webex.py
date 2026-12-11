"""Notificaciones a Cisco Webex mediante su API REST.

Autenticación con token Bearer de un bot (nunca en el código: WEBEX_TOKEN).
Se usa la API REST con requests en lugar del SDK para no atar la versión de
Python: el mismo módulo corre en la VM DEVASC (Python 3.8) y en el contenedor
(Python 3.12). El cliente:
  * valida el token (GET /people/me) antes de enviar,
  * localiza el espacio por ID o por título,
  * envía mensajes Markdown y adjunta el reporte como archivo,
  * reintenta ante 429 respetando Retry-After (límite de la API).
"""
import logging
import mimetypes
import os
from typing import Dict, Optional

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from netdevops.config import Webex

log = logging.getLogger("netdevops.webex")

API = "https://webexapis.com/v1"
LIMITE_MARKDOWN = 7000  # Webex admite ~7439 bytes por mensaje


class ErrorWebex(Exception):
    def __init__(self, mensaje: str, status: Optional[int] = None):
        super().__init__(mensaje)
        self.status = status


def _politica_reintentos() -> Retry:
    parametros = {"total": 4, "backoff_factor": 1, "status_forcelist": (429,),
                  "respect_retry_after_header": True, "raise_on_status": False}
    metodos = frozenset({"GET", "POST"})  # 429 significa que no se procesó: reintentar es seguro
    try:
        return Retry(allowed_methods=metodos, **parametros)
    except TypeError:  # urllib3 < 1.26 (VM DEVASC)
        return Retry(method_whitelist=metodos, **parametros)  # pylint: disable=unexpected-keyword-arg


class ClienteWebex:
    def __init__(self, cfg: Webex, sesion: Optional[requests.Session] = None, timeout: float = 15.0):
        self.cfg = cfg
        self.timeout = timeout
        self.sesion = sesion or requests.Session()
        self.sesion.headers.update({"Authorization": "Bearer " + cfg.token})
        self.sesion.mount("https://", HTTPAdapter(max_retries=_politica_reintentos()))
        self._room_id = cfg.room_id or None

    def _solicitar(self, metodo: str, ruta: str, **kwargs) -> Dict:
        try:
            r = self.sesion.request(metodo, API + ruta, timeout=self.timeout, **kwargs)
        except requests.RequestException as exc:
            raise ErrorWebex(f"Sin conexión con Webex: {type(exc).__name__}") from exc
        log.info("Webex %s %s -> %s (trackingId=%s)", metodo, ruta, r.status_code,
                 r.headers.get("trackingid", "-"))
        if r.status_code == 401:
            raise ErrorWebex("Token de Webex inválido o vencido (WEBEX_TOKEN)", 401)
        if r.status_code == 404:
            raise ErrorWebex("Espacio no encontrado o el bot no es miembro", 404)
        if r.status_code >= 400:
            raise ErrorWebex(f"Webex respondió HTTP {r.status_code}: {r.text[:200]}", r.status_code)
        return r.json() if r.content else {}

    def identidad(self) -> Dict:
        return self._solicitar("GET", "/people/me")

    def room_id(self) -> str:
        if self._room_id:
            return self._room_id
        salas = self._solicitar("GET", "/rooms", params={"max": 100, "sortBy": "lastactivity"})
        for sala in salas.get("items", []):
            if sala.get("title") == self.cfg.room_titulo:
                self._room_id = sala["id"]
                return self._room_id
        raise ErrorWebex(f"El bot no está en un espacio llamado '{self.cfg.room_titulo}'", 404)

    def enviar(self, markdown: str) -> str:
        if len(markdown.encode("utf-8")) > LIMITE_MARKDOWN:
            markdown = markdown.encode("utf-8")[:LIMITE_MARKDOWN].decode("utf-8", "ignore") + "\n\n…(recortado)"
        return self._solicitar("POST", "/messages", json={"roomId": self.room_id(), "markdown": markdown})["id"]

    def enviar_archivo(self, ruta: str, texto: str) -> str:
        tipo = mimetypes.guess_type(ruta)[0] or "application/octet-stream"
        with open(ruta, "rb") as archivo:
            datos = {"roomId": self.room_id(), "markdown": texto}
            archivos = {"files": (os.path.basename(ruta), archivo, tipo)}
            return self._solicitar("POST", "/messages", data=datos, files=archivos)["id"]
