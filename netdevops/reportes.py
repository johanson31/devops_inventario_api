"""Reportes automáticos de la auditoría en JSON, Markdown y HTML."""
import html
import json
import os
from datetime import datetime
from typing import Dict, List

from netdevops.config import DIR_REPORTES


def _nombre_base(resultado: Dict) -> str:
    return f"auditoria_{resultado['metodo']}_{resultado['accion']}_{datetime.now().strftime('%Y%m%d_%H%M%S')}"


def resumen_markdown(resultado: Dict) -> str:
    """Mensaje corto para Webex."""
    estado = "✅ ÉXITO" if resultado["exito"] else "❌ FALLA"
    lineas = [
        f"**{estado}** · {resultado['accion']} de loopbacks por **{resultado['metodo'].upper()}** "
        f"en `{resultado['dispositivo']}` ({resultado['post']['hostname']})",
        "",
        f"Duración: {resultado['duracion_s']} s · Interfaces antes/después: "
        f"{len(resultado['pre']['interfaces'])} → {len(resultado['post']['interfaces'])}",
    ]
    for v in resultado["verificacion"]:
        lineas.append(f"- {'✔' if v['ok'] else '✘'} `{v['interfaz']}`: {v['detalle']}")
    if resultado["errores"]:
        lineas.append("")
        lineas.append("Errores: " + "; ".join(resultado["errores"]))
    if resultado["fuera_de_plan"]:
        lineas.append("Cambios fuera de plan (otros usuarios del sandbox): " + ", ".join(resultado["fuera_de_plan"]))
    return "\n".join(lineas)


def _tabla_md(cabecera: List[str], filas: List[List]) -> List[str]:
    salida = ["| " + " | ".join(cabecera) + " |", "|" + "---|" * len(cabecera)]
    salida += ["| " + " | ".join(str(c).replace("|", "\\|") for c in fila) + " |" for fila in filas]
    return salida


def markdown(resultado: Dict) -> str:
    d = resultado["diff"]
    partes = ["# Reporte de auditoría de red", "",
              f"- Equipo: `{resultado['dispositivo']}` ({resultado['post']['hostname']}, "
              f"IOS-XE {resultado['post']['version']})",
              f"- Método: {resultado['metodo']} · Acción: {resultado['accion']}",
              f"- Pre-check: {resultado['pre']['momento']} · Post-check: {resultado['post']['momento']}",
              f"- Resultado: **{'ÉXITO' if resultado['exito'] else 'FALLA'}** ({resultado['duracion_s']} s)",
              "", "## Cambios aplicados", ""]
    filas_cambios = [[c["interfaz"], "sí" if c["ok"] else "no", c["detalle"]] for c in resultado["cambios"]]
    partes += _tabla_md(["Interfaz", "OK", "Detalle"],
                        filas_cambios or [["—", "—", "aplicado por Ansible / solo verificación"]])
    partes += ["", "## Verificación post-cambio", ""]
    partes += _tabla_md(["Interfaz", "OK", "Detalle"],
                        [[v["interfaz"], "sí" if v["ok"] else "no", v["detalle"]] for v in resultado["verificacion"]])
    partes += ["", "## Diferencias pre/post", "",
               f"- Agregadas: {', '.join(d['agregadas']) or 'ninguna'}",
               f"- Eliminadas: {', '.join(d['eliminadas']) or 'ninguna'}",
               f"- Modificadas: {', '.join((m['interfaz'] for m in d['modificadas'])) or 'ninguna'}",
               f"- Fuera de plan: {', '.join(resultado['fuera_de_plan']) or 'ninguno'}",
               "", "## Interfaces después del cambio", ""]
    partes += _tabla_md(["Interfaz", "IP", "Máscara", "Habilitada", "Estado", "Descripción"],
                        [[n, i["ip"], i["netmask"], i["enabled"], i["oper"], i["description"]]
                         for n, i in sorted(resultado["post"]["interfaces"].items())])
    return "\n".join(partes) + "\n"


def html_reporte(resultado: Dict) -> str:
    e = html.escape

    def tabla(cabecera, filas):
        th = "".join(f"<th>{e(c)}</th>" for c in cabecera)
        tr = "".join("<tr>" + "".join(f"<td>{e(str(c))}</td>" for c in f) + "</tr>" for f in filas)
        return f"<table><thead><tr>{th}</tr></thead><tbody>{tr}</tbody></table>"

    estado = "ÉXITO" if resultado["exito"] else "FALLA"
    cuerpo = [
        "<h1>Reporte de auditoría de red</h1>",
        f"<p class='estado {'ok' if resultado['exito'] else 'falla'}'>{estado}</p>",
        f"<p>Equipo <code>{e(resultado['dispositivo'])}</code> ({e(resultado['post']['hostname'])}) · "
        f"método <b>{e(resultado['metodo'])}</b> · acción <b>{e(resultado['accion'])}</b> · "
        f"{resultado['duracion_s']} s</p>",
        "<h2>Verificación post-cambio</h2>",
        tabla(["Interfaz", "OK", "Detalle"],
              [[v["interfaz"], "sí" if v["ok"] else "no", v["detalle"]] for v in resultado["verificacion"]]),
        "<h2>Interfaces después del cambio</h2>",
        tabla(["Interfaz", "IP", "Máscara", "Estado", "Descripción"],
              [[n, i["ip"], i["netmask"], i["oper"], i["description"]]
               for n, i in sorted(resultado["post"]["interfaces"].items())]),
    ]
    estilo = ("body{font-family:Arial,sans-serif;margin:32px;color:#1a1a1a}table{border-collapse:collapse;"
              "width:100%;margin:8px 0 24px}th,td{border:1px solid #999;padding:6px 8px;text-align:left;"
              "font-size:14px}th{background:#e6e6e6}.estado{font-size:20px;font-weight:bold}"
              ".ok{color:#1b5e20}.falla{color:#b71c1c}code{background:#f2f2f2;padding:1px 4px}")
    return ("<!DOCTYPE html><html lang='es'><head><meta charset='utf-8'><title>Auditoría de red</title>"
            f"<style>{estilo}</style></head><body>{''.join(cuerpo)}</body></html>")


def guardar(resultado: Dict, directorio: str = DIR_REPORTES) -> Dict[str, str]:
    os.makedirs(directorio, exist_ok=True)
    base = os.path.join(directorio, _nombre_base(resultado))
    rutas = {"json": base + ".json", "md": base + ".md", "html": base + ".html"}
    with open(rutas["json"], "w", encoding="utf-8") as f:
        json.dump(resultado, f, indent=2, ensure_ascii=False)
    with open(rutas["md"], "w", encoding="utf-8") as f:
        f.write(markdown(resultado))
    with open(rutas["html"], "w", encoding="utf-8") as f:
        f.write(html_reporte(resultado))
    for ruta in rutas.values():
        os.chmod(ruta, 0o640)
    return rutas
