#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Comparación exhaustiva entre dos CSV grandes.

Pensado para validar migraciones, reprocesos o copias de datasets tabulares
sin exponer el contenido completo de los archivos.

Uso:
  python compare_dna_csv.py archivo_original.csv archivo_copia.csv
  python compare_dna_csv.py orig.csv copia.csv --salida reporte.html --ordenado
  python compare_dna_csv.py orig.csv copia.csv --excluir-columnas year,month,day
  python compare_dna_csv.py orig.csv copia.csv --por-clave
  python compare_dna_csv.py orig.csv copia.csv --por-clave id --excluir-columnas updated_at
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import html
import json
import sys
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable, Iterator, Optional

try:
    from tqdm import tqdm

    _HAS_TQDM = True
except ImportError:
    _HAS_TQDM = False


def _e(s: str) -> str:
    return html.escape(s, quote=True)


def sniff_dialect(sample: str) -> csv.Dialect:
    try:
        return csv.Sniffer().sniff(sample, delimiters=",;\t|")
    except csv.Error:
        class _D(csv.Dialect):
            delimiter = ","
            quotechar = '"'
            escapechar = None
            doublequote = True
            skipinitialspace = False
            lineterminator = "\n"
            quoting = csv.QUOTE_MINIMAL

        return _D()


def read_text_sample(path: Path, encoding: str, nbytes: int = 65536) -> str:
    with path.open("r", encoding=encoding, errors="replace", newline="") as f:
        return f.read(nbytes)


def read_csv_header(path: Path, encoding: str) -> list[str]:
    """Lee solo la primera fila (cabecera) y cierra el archivo."""
    sample = read_text_sample(path, encoding)
    dialect = sniff_dialect(sample)
    with path.open("r", encoding=encoding, errors="replace", newline="") as f:
        reader = csv.reader(f, dialect=dialect)
        try:
            return next(reader)
        except StopIteration:
            return []


def row_fingerprint(cells: list[str]) -> str:
    """Huella estable de la fila (orden de columnas según CSV)."""
    payload = "\x1f".join(cells).encode("utf-8", errors="surrogateescape")
    return hashlib.sha256(payload).hexdigest()


def iter_rows_progress(
    reader: Iterable[list[str]],
    label: str,
    total_hint: Optional[int] = None,
) -> Iterator[list[str]]:
    if _HAS_TQDM:
        yield from tqdm(reader, desc=label, unit=" filas", total=total_hint)
    else:
        n = 0
        for row in reader:
            n += 1
            if n % 200_000 == 0:
                print(f"  {label}: {n:,} filas...", file=sys.stderr)
            yield row


def count_lines_quick(path: Path) -> int:
    """Cuenta líneas (aprox. progreso); incluye cabecera."""
    n = 0
    with path.open("rb") as f:
        for _ in f:
            n += 1
    return n


def parse_exclude_cols(arg: Optional[str]) -> set[str]:
    if not arg or not str(arg).strip():
        return set()
    return {x.strip().lower() for x in str(arg).split(",") if x.strip()}


def canonical_columns(header: list[str], exclude_lower: set[str]) -> list[str]:
    """Nombres de columna en el orden del CSV, sin las excluidas (comparación por nombre en minúsculas)."""
    return [h for h in header if h.strip().lower() not in exclude_lower]


def indices_for_canonical(header: list[str], canonical: list[str]) -> list[int]:
    lower_to_idx: dict[str, int] = {}
    for i, h in enumerate(header):
        lower_to_idx[h.strip().lower()] = i
    out: list[int] = []
    for name in canonical:
        key = name.strip().lower()
        if key not in lower_to_idx:
            raise KeyError(key)
        out.append(lower_to_idx[key])
    return out


def project_row(row: list[str], indices: list[int]) -> list[str]:
    return [row[i] if i < len(row) else "" for i in indices]


def compare_headers(h1: list[str], h2: list[str]) -> dict[str, Any]:
    same = h1 == h2
    only_a = [c for c in h1 if c not in h2]
    only_b = [c for c in h2 if c not in h1]
    order_diff = not same and set(h1) == set(h2) and h1 != h2
    return {
        "identicos": same,
        "solo_original": only_a,
        "solo_copia": only_b,
        "mismo_conjunto_distinto_orden": order_diff,
        "columnas_original": h1,
        "columnas_copia": h2,
    }


def multiset_from_file_ctx(
    path: Path,
    encoding: str,
    label: str,
    line_hint: Optional[int],
    col_indices: Optional[list[int]] = None,
):
    sample = read_text_sample(path, encoding)
    dialect = sniff_dialect(sample)
    bad_rows = 0
    with path.open("r", encoding=encoding, errors="replace", newline="") as f:
        reader = csv.reader(f, dialect=dialect)
        try:
            header = next(reader)
        except StopIteration:
            header = []
        ctr: Counter[str] = Counter()
        for row in iter_rows_progress(reader, label, total_hint=line_hint):
            if len(row) != len(header) and header:
                bad_rows += 1
            if col_indices is not None:
                ctr[row_fingerprint(project_row(row, col_indices))] += 1
            else:
                ctr[row_fingerprint(row)] += 1
    return header, ctr, bad_rows, dialect


def key_index_in_canonical(canon_names: list[str], join_key_lower: str) -> int:
    matches = [i for i, n in enumerate(canon_names) if n.strip().lower() == join_key_lower]
    if not matches:
        raise SystemExit(
            f"No existe la columna clave {join_key_lower!r} entre las columnas comparadas."
        )
    if len(matches) > 1:
        raise SystemExit(f"Columna clave ambigua: {join_key_lower!r}")
    return matches[0]


def key_multiset_from_file_ctx(
    path: Path,
    encoding: str,
    label: str,
    line_hint: Optional[int],
    col_indices: list[int],
    canon_names: list[str],
    join_key_lower: str,
):
    """Por cada valor de clave (cliente), contador de huellas de fila proyectada."""
    sample = read_text_sample(path, encoding)
    dialect = sniff_dialect(sample)
    key_i = key_index_in_canonical(canon_names, join_key_lower)
    by_key: dict[str, Counter[str]] = defaultdict(Counter)
    bad_rows = 0
    with path.open("r", encoding=encoding, errors="replace", newline="") as f:
        reader = csv.reader(f, dialect=dialect)
        try:
            header = next(reader)
        except StopIteration:
            header = []
        for row in iter_rows_progress(reader, label, total_hint=line_hint):
            if len(row) != len(header) and header:
                bad_rows += 1
            proj = project_row(row, col_indices)
            key_val = proj[key_i] if key_i < len(proj) else ""
            by_key[key_val][row_fingerprint(proj)] += 1
    return header, by_key, bad_rows, dialect


def diff_key_counters(
    da: dict[str, Counter[str]],
    db: dict[str, Counter[str]],
    max_sample_keys: int,
) -> dict[str, Any]:
    set_a, set_b = set(da), set(db)
    only_a = sorted(set_a - set_b)
    only_b = sorted(set_b - set_a)
    mismatch_keys = sorted(k for k in (set_a & set_b) if da[k] != db[k])
    return {
        "clientes_solo_original": len(only_a),
        "clientes_solo_copia": len(only_b),
        "clientes_mismo_id_datos_distintos": len(mismatch_keys),
        "muestra_solo_original": only_a[:max_sample_keys],
        "muestra_solo_copia": only_b[:max_sample_keys],
        "muestra_claves_distinto": mismatch_keys[:max_sample_keys],
    }


def collect_rows_for_keys_ctx(
    path: Path,
    encoding: str,
    label: str,
    line_hint: Optional[int],
    col_indices: list[int],
    canon_names: list[str],
    join_key_lower: str,
    keys: set[str],
    max_rows_per_key: int,
) -> dict[str, list[list[str]]]:
    """Segunda pasada acotada: recupera filas reales solo para IDs con diferencias."""
    sample = read_text_sample(path, encoding)
    dialect = sniff_dialect(sample)
    key_i = key_index_in_canonical(canon_names, join_key_lower)
    rows_by_key: dict[str, list[list[str]]] = {k: [] for k in keys}
    with path.open("r", encoding=encoding, errors="replace", newline="") as f:
        reader = csv.reader(f, dialect=dialect)
        try:
            next(reader)
        except StopIteration:
            return rows_by_key
        for row in iter_rows_progress(reader, label, total_hint=line_hint):
            proj = project_row(row, col_indices)
            key_val = proj[key_i] if key_i < len(proj) else ""
            if key_val in rows_by_key and len(rows_by_key[key_val]) < max_rows_per_key:
                rows_by_key[key_val].append(proj)
    return rows_by_key


def summarize_key_column_diffs(
    rows_a: dict[str, list[list[str]]],
    rows_b: dict[str, list[list[str]]],
    canon_names: list[str],
    max_keys: int,
    max_columns: int,
) -> list[dict[str, Any]]:
    details: list[dict[str, Any]] = []
    for key in sorted(set(rows_a) & set(rows_b))[:max_keys]:
        left = sorted(rows_a.get(key, []))
        right = sorted(rows_b.get(key, []))
        compared = min(len(left), len(right))
        columns: dict[str, dict[str, str]] = {}
        for row_a, row_b in zip(left[:compared], right[:compared]):
            for i, col in enumerate(canon_names):
                va = row_a[i] if i < len(row_a) else ""
                vb = row_b[i] if i < len(row_b) else ""
                if va != vb and col not in columns:
                    columns[col] = {"original": va, "copia": vb}
                if len(columns) >= max_columns:
                    break
            if len(columns) >= max_columns:
                break
        details.append(
            {
                "clave": key,
                "filas_original": len(left),
                "filas_copia": len(right),
                "filas_comparadas": compared,
                "columnas_diferentes": [
                    {
                        "columna": col,
                        "original": sample["original"],
                        "copia": sample["copia"],
                    }
                    for col, sample in columns.items()
                ],
                "columnas_diferentes_total_muestra": len(columns),
            }
        )
    return details


def counter_diff(
    ca: Counter[str], cb: Counter[str], max_samples: int
) -> dict[str, Any]:
    only_a = ca - cb
    only_b = cb - ca
    # filas con misma huella pero distinto conteo
    mismatched_counts: list[tuple[str, int, int]] = []
    common_keys = set(ca.keys()) & set(cb.keys())
    for k in common_keys:
        if ca[k] != cb[k]:
            mismatched_counts.append((k, ca[k], cb[k]))
    return {
        "huellas_solo_original": sum(only_a.values()),
        "huellas_solo_copia": sum(only_b.values()),
        "claves_distinto_conteo": len(mismatched_counts),
        "muestra_solo_original": list(only_a.elements())[:max_samples],
        "muestra_solo_copia": list(only_b.elements())[:max_samples],
        "muestra_conteo_distinto": mismatched_counts[:max_samples],
    }


def compare_ordered(
    path_a: Path,
    path_b: Path,
    encoding: str,
    max_report: int,
    idx_a: Optional[list[int]] = None,
    idx_b: Optional[list[int]] = None,
) -> dict[str, Any]:
    sample_a = read_text_sample(path_a, encoding)
    sample_b = read_text_sample(path_b, encoding)
    da = sniff_dialect(sample_a)
    db = sniff_dialect(sample_b)

    mismatches: list[dict[str, Any]] = []
    n = 0
    mism = 0
    extra_a = 0
    extra_b = 0

    def read_row(reader: Iterator[list[str]]) -> Optional[list[str]]:
        try:
            return next(reader)
        except StopIteration:
            return None

    with path_a.open("r", encoding=encoding, errors="replace", newline="") as fa, path_b.open(
        "r", encoding=encoding, errors="replace", newline=""
    ) as fb:
        ra = csv.reader(fa, dialect=da)
        rb = csv.reader(fb, dialect=db)
        try:
            next(ra)
        except StopIteration:
            pass
        try:
            next(rb)
        except StopIteration:
            pass

        while True:
            row_a = read_row(ra)
            row_b = read_row(rb)
            if row_a is None and row_b is None:
                break
            n += 1
            if row_a is None:
                extra_b += 1
                mism += 1
                if len(mismatches) < max_report:
                    mismatches.append(
                        {"linea_datos": n, "tipo": "solo_copia", "detalle": row_b}
                    )
                continue
            if row_b is None:
                extra_a += 1
                mism += 1
                if len(mismatches) < max_report:
                    mismatches.append(
                        {"linea_datos": n, "tipo": "solo_original", "detalle": row_a}
                    )
                continue
            pa = project_row(row_a, idx_a) if idx_a is not None else row_a
            pb = project_row(row_b, idx_b) if idx_b is not None else row_b
            if row_fingerprint(pa) != row_fingerprint(pb):
                mism += 1
                if len(mismatches) < max_report:
                    mismatches.append(
                        {
                            "linea_datos": n,
                            "tipo": "distinto",
                            "original": pa,
                            "copia": pb,
                        }
                    )

    return {
        "filas_comparadas_hasta_fin_menor": n - extra_a - extra_b,
        "diferencias": mism,
        "solo_filas_original_al_final": extra_a,
        "solo_filas_copia_al_final": extra_b,
        "muestra": mismatches,
    }


def build_html_report(payload: dict[str, Any]) -> str:
    css = """
    :root { --ok:#0d7d4d; --bad:#b42318; --muted:#5c5c5c; --bg:#f6f7fb; --card:#fff; }
    body { font-family: system-ui, Segoe UI, Roboto, sans-serif; background: var(--bg); color:#1a1a1a; margin:0; padding:24px; }
    h1 { font-size:1.35rem; margin:0 0 8px; }
    .sub { color: var(--muted); font-size:0.95rem; margin-bottom:24px; }
    .grid { display:grid; gap:16px; grid-template-columns: repeat(auto-fit,minmax(240px,1fr)); }
    .card { background:var(--card); border-radius:12px; padding:16px 18px; box-shadow:0 1px 3px rgba(0,0,0,.08); }
    .badge { display:inline-block; padding:4px 10px; border-radius:999px; font-size:0.8rem; font-weight:600; }
    .ok { background:#d1fae5; color: var(--ok); }
    .bad { background:#fee4e2; color: var(--bad); }
    table { width:100%; border-collapse:collapse; font-size:0.88rem; margin-top:8px; }
    th, td { text-align:left; padding:8px 10px; border-bottom:1px solid #e8e8ef; vertical-align:top; }
    th { background:#f0f2fa; font-weight:600; }
    code { font-size:0.82rem; background:#eef1f8; padding:2px 6px; border-radius:4px; }
    .mono { font-family: ui-monospace, Consolas, monospace; font-size:0.78rem; white-space:pre-wrap; word-break:break-all; }
    .progress-wrap { margin-top:12px; height:28px; overflow:hidden; border-radius:999px; background:#fee4e2; display:flex; border:1px solid #e8e8ef; }
    .progress-ok { background:#12b76a; color:#fff; display:flex; align-items:center; justify-content:center; font-weight:700; min-width:0; transition:width .2s ease; }
    .progress-bad { background:#f04438; color:#fff; display:flex; align-items:center; justify-content:center; font-weight:700; min-width:0; }
    .legend { display:flex; gap:16px; flex-wrap:wrap; margin-top:10px; font-size:.9rem; }
    .dot { display:inline-block; width:10px; height:10px; border-radius:999px; margin-right:6px; }
    footer { margin-top:28px; font-size:0.8rem; color:var(--muted); }
    """

    res = payload["resultado"]
    ok = res["archivos_equivalentes_contenido"]
    badge = f'<span class="badge ok">COINCIDEN</span>' if ok else f'<span class="badge bad">HAY DIFERENCIAS</span>'

    if res["modo"] == "multiset":
        modo_help = '<br/><span class="sub">multiset: mismo conjunto de filas aunque cambie el orden</span>'
    elif res["modo"] == "ordenado":
        modo_help = '<br/><span class="sub">ordenado: fila 1 con fila 1, etc.</span>'
    else:
        ck = res.get("columna_clave", "")
        modo_help = f'<br/><span class="sub">Por cliente (<code>{_e(ck)}</code>): mismas filas por ID en ambos archivos (orden de filas irrelevante).</span>'
    extra_cli = ""
    if res["modo"] == "por_clave":
        extra_cli = (
            f'<br/><span class="sub">Clientes únicos (distintos {res.get("columna_clave", "ID")}): '
            f'original {res.get("clientes_distintos_original", 0):,} · '
            f"copia {res.get('clientes_distintos_copia', 0):,}</span>"
        )
    rows_summary = f"""
    <div class="grid">
      <div class="card"><strong>Filas de datos</strong><br/>Original: <code>{res["filas_original"]:,}</code><br/>Copia: <code>{res["filas_copia"]:,}</code>{extra_cli}</div>
      <div class="card"><strong>Cabeceras</strong><br/>{"Iguales" if res["cabeceras"]["identicos"] else "Distintas o distinto orden"}</div>
      <div class="card"><strong>Modo</strong><br/><code>{_e(res["modo"])}</code>{modo_help}</div>
    </div>
    """
    chart_title = "Coincidencia"
    chart_unit = "elementos"
    chart_total = 0
    chart_match = 0
    chart_mismatch = 0
    if res["modo"] == "por_clave" and res.get("diff_por_clave"):
        dk = res["diff_por_clave"]
        chart_unit = f"clientes ({res.get('columna_clave', 'ID')})"
        chart_total = int(res.get("clientes_distintos_original", 0)) + int(
            dk.get("clientes_solo_copia", 0)
        )
        chart_mismatch = (
            int(dk.get("clientes_solo_original", 0))
            + int(dk.get("clientes_solo_copia", 0))
            + int(dk.get("clientes_mismo_id_datos_distintos", 0))
        )
        chart_match = max(0, chart_total - chart_mismatch)
    elif res["modo"] == "multiset" and res.get("diff_multiset"):
        d = res["diff_multiset"]
        chart_unit = "filas"
        chart_total = max(int(res.get("filas_original", 0)), int(res.get("filas_copia", 0)))
        chart_match = max(0, int(res.get("filas_original", 0)) - int(d.get("huellas_solo_original", 0)))
        chart_mismatch = max(0, chart_total - chart_match)
    elif res["modo"] == "ordenado" and res.get("diff_ordenado"):
        d = res["diff_ordenado"]
        chart_unit = "filas"
        chart_total = max(int(res.get("filas_original", 0)), int(res.get("filas_copia", 0)))
        chart_mismatch = min(chart_total, int(d.get("diferencias", 0)))
        chart_match = max(0, chart_total - chart_mismatch)

    if chart_total:
        pct_match = (chart_match / chart_total) * 100
        pct_mismatch = 100 - pct_match
    else:
        pct_match = 0.0
        pct_mismatch = 0.0
    chart_block = f"""
    <div class="card" style="margin-top:16px">
      <h2 style="margin-top:0">{chart_title}</h2>
      <p class="sub">Base del grafico: {chart_total:,} {chart_unit}. Coinciden: <strong>{chart_match:,}</strong> ({pct_match:.2f}%). No coinciden: <strong>{chart_mismatch:,}</strong> ({pct_mismatch:.2f}%).</p>
      <div class="progress-wrap" aria-label="Porcentaje de coincidencia">
        <div class="progress-ok" style="width:{pct_match:.4f}%">{pct_match:.1f}%</div>
        <div class="progress-bad" style="width:{pct_mismatch:.4f}%">{pct_mismatch:.1f}%</div>
      </div>
      <div class="legend">
        <span><span class="dot" style="background:#12b76a"></span>Coincidencia</span>
        <span><span class="dot" style="background:#f04438"></span>No coincidencia</span>
      </div>
    </div>
    """
    ancho_block = ""
    if "filas_mal_ancho_original" in res:
        ancho_block = f"""
    <div class="card" style="margin-top:16px">
      <strong>Filas con distinto número de columnas que la cabecera</strong><br/>
      Original: <code>{res["filas_mal_ancho_original"]:,}</code> ·
      Copia: <code>{res["filas_mal_ancho_copia"]:,}</code>
    </div>
    """

    hdr = res["cabeceras"]
    hdr_html = ""
    if not hdr["identicos"]:
        col_a = ", ".join(_e(c) for c in hdr["columnas_original"][:80])
        col_b = ", ".join(_e(c) for c in hdr["columnas_copia"][:80])
        extras = ""
        if hdr["solo_original"]:
            extras += f"<p><strong>Solo en original:</strong> {_e(', '.join(hdr['solo_original'][:50]))}</p>"
        if hdr["solo_copia"]:
            extras += f"<p><strong>Solo en copia:</strong> {_e(', '.join(hdr['solo_copia'][:50]))}</p>"
        hdr_html = f"""
        <h2>Cabeceras</h2>
        <div class="card">
          <p class="mono">Original: {col_a}</p>
          <p class="mono">Copia: {col_b}</p>
          {extras}
        </div>
        """

    diff_block = ""
    if res["modo"] == "multiset" and res.get("diff_multiset"):
        d = res["diff_multiset"]
        diff_block = f"""
        <h2>Contenido (orden irrelevante)</h2>
        <div class="card">
          <p>Filas (huellas) solo en original: <strong>{d["huellas_solo_original"]:,}</strong></p>
          <p>Filas (huellas) solo en copia: <strong>{d["huellas_solo_copia"]:,}</strong></p>
          <p>Huellas repetidas distinto número de veces: <strong>{d["claves_distinto_conteo"]:,}</strong></p>
          <p class="sub">Muestra acotada a {payload["max_muestras"]} huellas (sha256); ampliar en consola si necesita export crudo.</p>
        </div>
        """
    if res["modo"] == "ordenado" and res.get("diff_ordenado"):
        d = res["diff_ordenado"]
        diff_block += f"""
        <h2>Comparación en el mismo orden de filas</h2>
        <div class="card">
          <p>Diferencias detectadas: <strong>{d["diferencias"]:,}</strong></p>
          <p>Solo al final en original: {d["solo_filas_original_al_final"]:,} · Solo al final en copia: {d["solo_filas_copia_al_final"]:,}</p>
        </div>
        """
        if d.get("muestra"):
            rows = []
            for m in d["muestra"][:50]:
                if m["tipo"] == "distinto":
                    rows.append(
                        f"<tr><td>{m['linea_datos']}</td><td>distinto</td><td class='mono'>{_e(json.dumps(m['original'], ensure_ascii=False))}</td><td class='mono'>{_e(json.dumps(m['copia'], ensure_ascii=False))}</td></tr>"
                    )
                else:
                    rows.append(
                        f"<tr><td>{m['linea_datos']}</td><td>{_e(m['tipo'])}</td><td colspan='2' class='mono'>{_e(json.dumps(m.get('detalle'), ensure_ascii=False))}</td></tr>"
                    )
            diff_block += f"""
            <div class="card"><h3 style="margin-top:0">Primeras muestras</h3>
            <table><thead><tr><th>#</th><th>Tipo</th><th>Original / detalle</th><th>Copia</th></tr></thead><tbody>{''.join(rows)}</tbody></table></div>
            """

    if res["modo"] == "por_clave" and res.get("diff_por_clave"):
        dk = res["diff_por_clave"]
        muestra_o = ", ".join(_e(str(x)) for x in dk.get("muestra_solo_original", [])[:40])
        muestra_c = ", ".join(_e(str(x)) for x in dk.get("muestra_solo_copia", [])[:40])
        muestra_d = ", ".join(_e(str(x)) for x in dk.get("muestra_claves_distinto", [])[:40])
        diff_block += f"""
        <h2>Por columna clave (cliente)</h2>
        <div class="card">
          <p>Clientes solo en original: <strong>{dk["clientes_solo_original"]:,}</strong></p>
          <p>Clientes solo en copia: <strong>{dk["clientes_solo_copia"]:,}</strong></p>
          <p>Clientes en ambos pero distintos datos (multiset de filas): <strong>{dk["clientes_mismo_id_datos_distintos"]:,}</strong></p>
          <p class="sub">Muestras (máx. {payload["max_muestras"]} IDs cada lista):</p>
          <p class="mono">Solo original: {muestra_o or "—"}</p>
          <p class="mono">Solo copia: {muestra_c or "—"}</p>
          <p class="mono">Mismo ID, datos distintos: {muestra_d or "—"}</p>
        </div>
        """
        detalles = dk.get("detalle_columnas_distintas") or []
        if detalles:
            detail_rows = []
            for item in detalles[:50]:
                cols = item.get("columnas_diferentes") or []
                if cols:
                    col_html = "<br/>".join(
                        "<strong>"
                        + _e(str(c["columna"]))
                        + "</strong>: "
                        + "original=<code>"
                        + _e(str(c["original"]))
                        + "</code> · copia=<code>"
                        + _e(str(c["copia"]))
                        + "</code>"
                        for c in cols
                    )
                else:
                    col_html = (
                        "No se pudo alinear una fila de muestra; revisar cantidad "
                        "de filas o duplicados para este cliente."
                    )
                detail_rows.append(
                    f"<tr><td><code>{_e(str(item['clave']))}</code></td>"
                    f"<td>{item['filas_original']:,}</td>"
                    f"<td>{item['filas_copia']:,}</td>"
                    f"<td>{col_html}</td></tr>"
                )
            diff_block += f"""
            <div class="card">
              <h3 style="margin-top:0">Columnas distintas por cliente (muestra)</h3>
              <p class="sub">Se muestran valores de ejemplo para los primeros clientes con datos distintos. Si un cliente tiene varias filas, se comparan filas ordenadas por contenido dentro del límite configurado.</p>
              <table>
                <thead><tr><th>{_e(str(res.get("columna_clave", "ID")))}</th><th>Filas original</th><th>Filas copia</th><th>Columnas con diferencia</th></tr></thead>
                <tbody>{''.join(detail_rows)}</tbody>
              </table>
            </div>
            """

    meta = payload["meta"]
    excl_html = ""
    if meta.get("excluir_columnas"):
        excl_html = (
            '<p class="sub">Columnas excluidas de la comparación: <code>'
            + _e(", ".join(meta["excluir_columnas"]))
            + "</code></p>"
        )
    if meta.get("por_clave"):
        excl_html += (
            '<p class="sub">Comparación por clave: <code>'
            + _e(str(meta["por_clave"]))
            + "</code></p>"
        )

    doc = f"""<!DOCTYPE html>
<html lang="es">
<head>
  <meta charset="utf-8"/>
  <meta name="viewport" content="width=device-width, initial-scale=1"/>
  <title>Informe comparacion CSV</title>
  <style>{css}</style>
</head>
<body>
  <h1>Informe de comparacion CSV</h1>
  <p class="sub">Generado: {_e(meta["generado_en"])} · {badge}</p>
  <p class="sub">Dataset original: <code>{_e(meta["dataset_original"])}</code><br/>
     Dataset a validar: <code>{_e(meta["dataset_copia"])}</code></p>
  <p class="sub">Archivos:<br/>Original: <code>{_e(str(meta["path_original"]))}</code><br/>Copia: <code>{_e(str(meta["path_copia"]))}</code></p>
  {excl_html}

  {rows_summary}
  {chart_block}
  {ancho_block}
  {hdr_html}
  {diff_block}

  <footer>Script compare_dna_csv.py — comparación por filas parseadas (módulo csv) y huella SHA-256 por fila.</footer>
</body>
</html>
"""
    return doc


def run_compare(args: argparse.Namespace) -> dict[str, Any]:
    path_a = Path(args.original).resolve()
    path_b = Path(args.copia).resolve()
    encoding = args.encoding

    meta = {
        "generado_en": datetime.now().isoformat(timespec="seconds"),
        "dataset_original": "source_dataset",
        "dataset_copia": "target_dataset",
        "path_original": str(path_a),
        "path_copia": str(path_b),
        "excluir_columnas": sorted(parse_exclude_cols(getattr(args, "excluir_columnas", None))),
        "por_clave": "",
    }

    if not path_a.is_file():
        raise SystemExit(f"No existe el archivo original: {path_a}")
    if not path_b.is_file():
        raise SystemExit(f"No existe el archivo copia: {path_b}")

    print("Contando líneas (referencia de progreso)...", file=sys.stderr)
    lines_a = count_lines_quick(path_a)
    lines_b = count_lines_quick(path_b)
    data_lines_a = max(0, lines_a - 1)
    data_lines_b = max(0, lines_b - 1)

    header_a = read_csv_header(path_a, encoding)
    header_b = read_csv_header(path_b, encoding)
    excl = parse_exclude_cols(getattr(args, "excluir_columnas", None))
    idx_a: Optional[list[int]] = None
    idx_b: Optional[list[int]] = None
    canon: list[str] = []
    if excl:
        canon = canonical_columns(header_a, excl)
        names_b_lower = {h.strip().lower() for h in header_b}
        missing_b = [c for c in canon if c.strip().lower() not in names_b_lower]
        if missing_b:
            raise SystemExit(
                "En la copia faltan columnas que sí tiene el original (tras excluir): "
                + ", ".join(missing_b[:30])
            )
        idx_a = indices_for_canonical(header_a, canon)
        idx_b = indices_for_canonical(header_b, canon)
        hdr_info = compare_headers(
            [header_a[i] for i in idx_a],
            [header_b[i] for i in idx_b],
        )
    else:
        hdr_info = compare_headers(header_a, header_b)
        if hdr_info["identicos"]:
            canon = list(header_a)
            idx_a = list(range(len(header_a)))
            idx_b = list(range(len(header_b)))

    por_clave_raw = getattr(args, "por_clave", None)
    join_key_lower: Optional[str] = None
    if por_clave_raw is not None:
        s = str(por_clave_raw).strip()
        join_key_lower = (s or "accs_mthd_cd").lower()

    columna_clave: Optional[str] = None
    if join_key_lower:
        if idx_a is None or idx_b is None or not canon:
            raise SystemExit(
                "Para --por-clave los dos CSV deben tener las mismas columnas comparables: "
                "cabeceras idénticas o use --excluir-columnas year,month,day hasta alinear."
            )
        _ki = key_index_in_canonical(canon, join_key_lower)
        columna_clave = canon[_ki]

    if join_key_lower and args.ordenado:
        print(
            "Aviso: con --por-clave la comparación es por cliente; --ordenado se ignora.",
            file=sys.stderr,
        )

    modo_str = "por_clave" if join_key_lower else ("ordenado" if args.ordenado else "multiset")

    resultado: dict[str, Any] = {
        "filas_original": data_lines_a,
        "filas_copia": data_lines_b,
        "cabeceras": hdr_info,
        "modo": modo_str,
        "archivos_equivalentes_contenido": False,
        "diff_multiset": None,
        "diff_ordenado": None,
        "diff_por_clave": None,
        "excluir_columnas_aplicadas": sorted(excl),
        "columna_clave": columna_clave,
    }

    meta["por_clave"] = columna_clave or join_key_lower or ""

    if join_key_lower:
        print(f"Modo por clave ({columna_clave}): leyendo original...", file=sys.stderr)
        ha, ka, bad_a, _ = key_multiset_from_file_ctx(
            path_a,
            encoding,
            "Original",
            data_lines_a or None,
            idx_a,
            canon,
            join_key_lower,
        )
        print(f"Modo por clave ({columna_clave}): leyendo copia...", file=sys.stderr)
        hb, kb, bad_b, _ = key_multiset_from_file_ctx(
            path_b,
            encoding,
            "Copia",
            data_lines_b or None,
            idx_b,
            canon,
            join_key_lower,
        )
        if not excl:
            hdr_info = compare_headers(ha, hb)
        resultado["cabeceras"] = hdr_info
        resultado["filas_original"] = sum(sum(c.values()) for c in ka.values())
        resultado["filas_copia"] = sum(sum(c.values()) for c in kb.values())
        resultado["clientes_distintos_original"] = len(ka)
        resultado["clientes_distintos_copia"] = len(kb)
        resultado["filas_mal_ancho_original"] = bad_a
        resultado["filas_mal_ancho_copia"] = bad_b
        dk = diff_key_counters(ka, kb, args.max_muestras)
        mismatch_sample = set(dk["muestra_claves_distinto"])
        if mismatch_sample:
            print(
                "Recuperando columnas distintas para muestra de clientes...",
                file=sys.stderr,
            )
            rows_a = collect_rows_for_keys_ctx(
                path_a,
                encoding,
                "Original (detalle columnas)",
                data_lines_a or None,
                idx_a,
                canon,
                join_key_lower,
                mismatch_sample,
                args.max_filas_por_cliente,
            )
            rows_b = collect_rows_for_keys_ctx(
                path_b,
                encoding,
                "Copia (detalle columnas)",
                data_lines_b or None,
                idx_b,
                canon,
                join_key_lower,
                mismatch_sample,
                args.max_filas_por_cliente,
            )
            dk["detalle_columnas_distintas"] = summarize_key_column_diffs(
                rows_a,
                rows_b,
                canon,
                args.max_muestras,
                args.max_columnas_detalle,
            )
        else:
            dk["detalle_columnas_distintas"] = []
        resultado["diff_por_clave"] = dk
        mismo_contenido = (
            hdr_info["identicos"]
            and dk["clientes_solo_original"] == 0
            and dk["clientes_solo_copia"] == 0
            and dk["clientes_mismo_id_datos_distintos"] == 0
        )
        resultado["archivos_equivalentes_contenido"] = mismo_contenido
    elif args.ordenado:
        print("Modo ordenado: comparando fila a fila...", file=sys.stderr)
        diff_o = compare_ordered(
            path_a, path_b, encoding, args.max_muestras, idx_a, idx_b
        )
        resultado["diff_ordenado"] = diff_o
        mismo_contenido = (
            hdr_info["identicos"]
            and diff_o["diferencias"] == 0
            and diff_o["solo_filas_original_al_final"] == 0
            and diff_o["solo_filas_copia_al_final"] == 0
        )
        resultado["archivos_equivalentes_contenido"] = mismo_contenido
    else:
        print("Modo multiset: leyendo original...", file=sys.stderr)
        ha, ca, bad_a, _ = multiset_from_file_ctx(
            path_a, encoding, "Original", data_lines_a or None, idx_a
        )
        print("Modo multiset: leyendo copia...", file=sys.stderr)
        hb, cb, bad_b, _ = multiset_from_file_ctx(
            path_b, encoding, "Copia", data_lines_b or None, idx_b
        )
        if not excl:
            hdr_info = compare_headers(ha, hb)
        resultado["cabeceras"] = hdr_info
        resultado["filas_original"] = sum(ca.values())
        resultado["filas_copia"] = sum(cb.values())
        resultado["filas_mal_ancho_original"] = bad_a
        resultado["filas_mal_ancho_copia"] = bad_b

        diff = counter_diff(ca, cb, args.max_muestras)
        resultado["diff_multiset"] = diff
        mismo_contenido = (
            hdr_info["identicos"]
            and diff["huellas_solo_original"] == 0
            and diff["huellas_solo_copia"] == 0
            and diff["claves_distinto_conteo"] == 0
        )
        resultado["archivos_equivalentes_contenido"] = mismo_contenido

    payload = {
        "meta": meta,
        "resultado": resultado,
        "max_muestras": args.max_muestras,
    }

    out_path = Path(args.salida).resolve()
    out_path.write_text(build_html_report(payload), encoding="utf-8")
    print(f"Informe HTML: {out_path}", file=sys.stderr)
    print(json.dumps(resultado, ensure_ascii=False, indent=2, default=str))
    return payload


def main() -> None:
    p = argparse.ArgumentParser(
        description="Compara dos CSV grandes (DNA) y genera informe HTML."
    )
    p.add_argument("original", help="CSV exportado de dna_prepaid_cwc (referencia)")
    p.add_argument("copia", help="CSV exportado de final_dna_correct_types (a validar)")
    p.add_argument(
        "--salida",
        default="informe_comparacion_dna.html",
        help="Ruta del informe HTML (default: informe_comparacion_dna.html)",
    )
    p.add_argument("--encoding", default="utf-8-sig", help="Codificación (default utf-8-sig)")
    p.add_argument(
        "--ordenado",
        action="store_true",
        help="Comparar fila N con fila N (exige mismo orden; más estricto)",
    )
    p.add_argument(
        "--max-muestras",
        type=int,
        default=200,
        help="Máximo de diferencias detalladas en modo ordenado (default 200)",
    )
    p.add_argument(
        "--excluir-columnas",
        default=None,
        metavar="NOMBRES",
        help="Lista separada por comas de columnas a ignorar (ej: year,month,day)",
    )
    p.add_argument(
        "--por-clave",
        nargs="?",
        const="accs_mthd_cd",
        default=None,
        metavar="COLUMNA",
        help="Comparar agrupando por esta columna (ID cliente). Sin valor: accs_mthd_cd.",
    )
    p.add_argument(
        "--max-columnas-detalle",
        type=int,
        default=25,
        help="Máximo de columnas distintas a mostrar por cliente (default 25).",
    )
    p.add_argument(
        "--max-filas-por-cliente",
        type=int,
        default=20,
        help="Máximo de filas por cliente a recuperar para detallar diferencias (default 20).",
    )
    args = p.parse_args()
    payload = run_compare(args)
    if not payload["resultado"]["archivos_equivalentes_contenido"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
