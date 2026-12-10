"""Reportes automáticos de la auditoría en JSON, Markdown y HTML."""
import html
import json
import os
from datetime import datetime
from typing import Dict, List

from netdevops.config import DIR_REPORTES


def _nombre_base(resultado: Dict) -> str:
    return "auditoria_{}_{}_{}".format(resultado["metodo"], resultado["accion"],
                                       datetime.now().strftime("%Y%m%d_%H%M%S"))


def resumen_markdown(resultado: Dict) -> str:
    """Mensaje corto para Webex."""
    estado = "✅ ÉXITO" if resultado["exito"] else "❌ FALLA"
    lineas = [
        "**{}** · {} de loopbacks por **{}** en `{}` ({})".format(
            estado, resultado["accion"], resultado["metodo"].upper(), resultado["dispositivo"],
            resultado["post"]["hostname"]),
        "",
        "Duración: {} s · Interfaces antes/después: {} → {}".format(
            resultado["duracion_s"], len(resultado["pre"]["interfaces"]), len(resultado["post"]["interfaces"])),
    ]
    for v in resultado["verificacion"]:
        lineas.append("- {} `{}`: {}".format("✔" if v["ok"] else "✘", v["interfaz"], v["detalle"]))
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
              "- Equipo: `{}` ({}, IOS-XE {})".format(
                  resultado["dispositivo"], resultado["post"]["hostname"], resultado["post"]["version"]),
              "- Método: {} · Acción: {}".format(resultado["metodo"], resultado["accion"]),
              "- Pre-check: {} · Post-check: {}".format(resultado["pre"]["momento"], resultado["post"]["momento"]),
              "- Resultado: **{}** ({} s)".format("ÉXITO" if resultado["exito"] else "FALLA", resultado["duracion_s"]),
              "", "## Cambios aplicados", ""]
    filas_cambios = [[c["interfaz"], "sí" if c["ok"] else "no", c["detalle"]] for c in resultado["cambios"]]
    partes += _tabla_md(["Interfaz", "OK", "Detalle"],
                        filas_cambios or [["—", "—", "aplicado por Ansible / solo verificación"]])
    partes += ["", "## Verificación post-cambio", ""]
    partes += _tabla_md(["Interfaz", "OK", "Detalle"],
                        [[v["interfaz"], "sí" if v["ok"] else "no", v["detalle"]] for v in resultado["verificacion"]])
    partes += ["", "## Diferencias pre/post", "",
               "- Agregadas: {}".format(", ".join(d["agregadas"]) or "ninguna"),
               "- Eliminadas: {}".format(", ".join(d["eliminadas"]) or "ninguna"),
               "- Modificadas: {}".format(", ".join(m["interfaz"] for m in d["modificadas"]) or "ninguna"),
               "- Fuera de plan: {}".format(", ".join(resultado["fuera_de_plan"]) or "ninguno"),
               "", "## Interfaces después del cambio", ""]
    partes += _tabla_md(["Interfaz", "IP", "Máscara", "Habilitada", "Estado", "Descripción"],
                        [[n, i["ip"], i["netmask"], i["enabled"], i["oper"], i["description"]]
                         for n, i in sorted(resultado["post"]["interfaces"].items())])
    return "\n".join(partes) + "\n"


def html_reporte(resultado: Dict) -> str:
    e = html.escape

    def tabla(cabecera, filas):
        th = "".join("<th>{}</th>".format(e(c)) for c in cabecera)
        tr = "".join("<tr>{}</tr>".format("".join("<td>{}</td>".format(e(str(c))) for c in f)) for f in filas)
        return "<table><thead><tr>{}</tr></thead><tbody>{}</tbody></table>".format(th, tr)

    estado = "ÉXITO" if resultado["exito"] else "FALLA"
    cuerpo = [
        "<h1>Reporte de auditoría de red</h1>",
        "<p class='estado {}'>{}</p>".format("ok" if resultado["exito"] else "falla", estado),
        "<p>Equipo <code>{}</code> ({}) · método <b>{}</b> · acción <b>{}</b> · {} s</p>".format(
            e(resultado["dispositivo"]), e(resultado["post"]["hostname"]), e(resultado["metodo"]),
            e(resultado["accion"]), resultado["duracion_s"]),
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
            "<style>{}</style></head><body>{}</body></html>").format(estilo, "".join(cuerpo))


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
