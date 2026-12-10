"""netdevops: automatización de configuración y monitoreo de equipos Cisco IOS-XE.

Módulos:
    config      -> configuración y secretos desde variables de entorno / .env
    modelo      -> estado deseado (YAML) y validación de cada interfaz
    restconf    -> cliente RESTCONF (requests, YANG JSON, validación de payload)
    netconf     -> cliente NETCONF (ncclient, filtros XML, lock/unlock, rollback)
    webex       -> notificaciones a Webex (API REST, reintentos ante 429)
    auditoria   -> pre-check, aplicación, post-check y verificación de cambios
    reportes    -> reporte JSON, Markdown y HTML
    cli         -> punto de entrada: python -m netdevops <comando>
"""

__version__ = "3.0.0"
